"""End-of-day research forecasts and transactional paper execution."""

import argparse
import hashlib
import json
import math
import sqlite3
import tomllib
from contextlib import closing
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.preprocessing import StandardScaler

from experiment import ROOT, STRATEGIES, initialize
from market_data import IST, fetch_market, load_market

SCHEMA = """
CREATE TABLE IF NOT EXISTS pilot (id INTEGER PRIMARY KEY CHECK(id=1), fingerprint TEXT, model TEXT);
CREATE TABLE IF NOT EXISTS forecasts (
    day TEXT, symbol TEXT, recorded_at TEXT, expected REAL, probability REAL,
    momentum REAL, loss_probability REAL, low REAL, high REAL, PRIMARY KEY(day,symbol)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, strategy TEXT, symbol TEXT, signal_day TEXT,
    session TEXT, recorded_at TEXT, quantity INTEGER, reference INTEGER, status TEXT,
    UNIQUE(strategy,symbol,session)
);
CREATE TABLE IF NOT EXISTS positions (
    strategy TEXT, symbol TEXT, quantity INTEGER, entry INTEGER, entry_day TEXT,
    cost INTEGER, PRIMARY KEY(strategy,symbol)
);
CREATE TABLE IF NOT EXISTS fills (
    strategy TEXT, symbol TEXT, day TEXT, side TEXT, quantity INTEGER, price INTEGER,
    fee INTEGER, reason TEXT, reconciled_at TEXT, realized INTEGER
);
CREATE TABLE IF NOT EXISTS equity (
    day TEXT, strategy TEXT, cash INTEGER, holdings INTEGER, benchmark REAL,
    PRIMARY KEY(day,strategy)
);
"""


def next_session(day, closed):
    day += timedelta(days=1)
    while day.weekday() >= 5 or day in closed:
        day += timedelta(days=1)
    return day


def features(frame):
    close = frame.adjusted
    returns = close.pct_change()
    return pd.DataFrame({
        "ret_1": returns,
        "ret_5": close.pct_change(5),
        "ret_20": close.pct_change(20),
        "vol_20": returns.rolling(20).std(),
        "trend": close / close.rolling(50).mean() - 1,
    })


def fit_models(market, cutoff, horizon):
    samples = []
    for frame in market.values():
        history = frame.loc[:cutoff]
        target = history.adjusted.shift(-horizon) / history.adjusted - 1
        samples.append(features(history).assign(target=target).dropna())
    training = pd.concat(samples)
    x = training.drop(columns="target")
    y = training.target
    scaler = StandardScaler().fit(x)
    scaled = scaler.transform(x)
    ridge = Ridge(alpha=10).fit(scaled, y)
    logistic = LogisticRegression().fit(scaled, y > 0)
    return {
        "mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
        "ridge": ridge.coef_.tolist(), "ridge_bias": float(ridge.intercept_),
        "logistic": logistic.coef_[0].tolist(), "logistic_bias": float(logistic.intercept_[0]),
    }


def validate_models(market, pilot, settings):
    horizon = settings["research"]["prediction_horizon_sessions"]
    cutoff = pilot["training_cutoff"]
    common_days = sorted(set.intersection(*(set(frame.loc[:cutoff].index) for frame in market.values())))
    if len(common_days) < 200:
        raise ValueError("Need at least 200 common completed sessions through the model cutoff.")
    errors = []
    directions = []
    validation_days = common_days[-60:-horizon]
    for offset in range(0, len(validation_days), 20):
        block = validation_days[offset:offset + 20]
        model = fit_models(market, common_days[common_days.index(block[0]) - 1], horizon)
        for symbol, source in market.items():
            history = source.loc[:cutoff]
            targets = history.adjusted.shift(-horizon) / history.adjusted - 1
            for day in block:
                expected, probability, *_ = forecast(history, day, symbol, model, settings)
                actual = targets.at[day]
                errors.append((abs(actual - expected), abs(actual)))
                directions.append((probability > 0.5) == (actual > 0))
    model_mae, baseline_mae = np.mean(errors, axis=0)
    return {
        "observations": len(errors),
        "ridge_mae_pct": round(100 * model_mae, 3),
        "zero_return_mae_pct": round(100 * baseline_mae, 3),
        "direction_accuracy_pct": round(100 * float(np.mean(directions)), 2),
    }


def forecast(frame, day, symbol, models, settings):
    history = frame.loc[:day]
    values = features(history).iloc[-1]
    scaled = (values.to_numpy() - models["mean"]) / models["scale"]
    expected = float(scaled @ models["ridge"] + models["ridge_bias"])
    logit = float(scaled @ models["logistic"] + models["logistic_bias"])
    probability = 1 / (1 + math.exp(-max(-700, min(700, logit))))
    horizon = settings["research"]["prediction_horizon_sessions"]
    seed = settings["research"]["random_seed"]
    rng = np.random.default_rng(seed + day.toordinal() + sum(map(ord, symbol)))
    volatility = np.log(history.adjusted).diff().tail(60).std()
    simulated = np.expm1(
        math.log1p(max(expected, -0.99))
        - 0.5 * horizon * volatility**2
        + volatility * math.sqrt(horizon) * rng.standard_normal(settings["research"]["monte_carlo_paths"])
    )
    low, high = np.quantile(simulated, [0.05, 0.95]) * frame.at[day, "close"] + frame.at[day, "close"]
    return expected, probability, float(values.ret_20), float(np.mean(simulated < 0)), float(low), float(high)


def paise(value):
    return round(float(value) * 100)


def fee(value, side, pilot):
    return math.ceil(value * pilot["cost_bps_per_side"] / 10000) + (
        pilot["sell_fixed_paise"] if side == "sell" else 0
    )


def fill(db, strategy, symbol, day, side, quantity, raw_price, reason, now, pilot, prior_cost=0):
    factor = 1 + (1 if side == "buy" else -1) * pilot["slippage_bps_per_side"] / 10000
    price = paise(raw_price * factor)
    value = price * quantity
    charge = fee(value, side, pilot)
    change = value - charge if side == "sell" else -value - charge
    db.execute("UPDATE paper_accounts SET cash_paise=cash_paise+? WHERE strategy=?", (change, strategy))
    realized = change - prior_cost if side == "sell" else None
    db.execute("INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?,?)",
               (strategy, symbol, day.isoformat(), side, quantity, price, charge, reason, now.isoformat(), realized))
    return price, -change


def reconcile(db, market, day, now, pilot, intraday_entries=False):
    session = day.isoformat()
    existing = db.execute("SELECT * FROM positions").fetchall()
    for strategy, symbol, quantity, entry, entry_day, cost in existing:
        if entry_day >= session:
            continue
        frame = market[symbol]
        bar = frame.loc[day]
        stop, target = entry / 100 * (1 - pilot["stop_pct"]), entry / 100 * (1 + pilot["target_pct"])
        age = sum(entry_day < date.isoformat() <= session for date in frame.index)
        if bar.action:
            raise ValueError(f"Corporate action requires manual reconciliation for {symbol} on {day}.")
        if bar.low <= stop:
            exit_price, reason = min(bar.open, stop), "stop"
        elif bar.high >= target:
            exit_price, reason = target, "target"
        elif age >= pilot["holding_sessions"]:
            exit_price, reason = bar.close, "holding period"
        else:
            continue
        fill(db, strategy, symbol, day, "sell", quantity, exit_price, reason, now, pilot, cost)
        db.execute("DELETE FROM positions WHERE strategy=? AND symbol=?", (strategy, symbol))

    if intraday_entries:
        db.execute("UPDATE orders SET status='skipped: no intraday fill' WHERE session=? AND status='queued'", (session,))
        return
    orders = db.execute(
        "SELECT id,strategy,symbol,quantity,reference FROM orders WHERE session=? AND status='queued' ORDER BY id",
        (session,),
    ).fetchall()
    for order_id, strategy, symbol, quantity, reference in orders:
        bar = market[symbol].loc[day]
        cash, = db.execute("SELECT cash_paise FROM paper_accounts WHERE strategy=?", (strategy,)).fetchone()
        price = paise(bar.open * (1 + pilot["slippage_bps_per_side"] / 10000))
        value = price * quantity
        if bar.action or abs(price / reference - 1) > pilot["entry_tolerance_pct"]:
            state = "skipped: corporate action or opening gap"
        elif value + fee(value, "buy", pilot) > cash:
            state = "skipped: cash"
        else:
            entry, cost = fill(db, strategy, symbol, day, "buy", quantity, bar.open, "next open", now, pilot)
            db.execute("INSERT INTO positions VALUES (?,?,?,?,?,?)", (strategy, symbol, quantity, entry, session, cost))
            stop = entry / 100 * (1 - pilot["stop_pct"])
            if bar.low <= stop:
                fill(db, strategy, symbol, day, "sell", quantity, stop, "entry-day stop", now, pilot, cost)
                db.execute("DELETE FROM positions WHERE strategy=? AND symbol=?", (strategy, symbol))
            state = "filled"
        db.execute("UPDATE orders SET status=? WHERE id=?", (state, order_id))


def mark(db, market, benchmark, day):
    for strategy, cash in db.execute("SELECT strategy,cash_paise FROM paper_accounts"):
        positions = db.execute("SELECT symbol,quantity FROM positions WHERE strategy=?", (strategy,))
        holdings = sum(quantity * paise(market[symbol].at[day, "close"]) for symbol, quantity in positions)
        db.execute("INSERT INTO equity VALUES (?,?,?,?,?)",
                   (day.isoformat(), strategy, cash, holdings, float(benchmark.at[day, "close"])))


def queue(db, market, day, upcoming, now, pilot, settings, models):
    risk = settings["risk"]
    scores = {symbol: forecast(frame, day, symbol, models, settings) for symbol, frame in market.items()}
    for symbol, values in scores.items():
        db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?,?,?,?)",
                   (day.isoformat(), symbol, now.isoformat(), *values))
    for strategy in STRATEGIES:
        starting, cash = db.execute(
            "SELECT starting_cash_paise,cash_paise FROM paper_accounts WHERE strategy=?", (strategy,)
        ).fetchone()
        positions = {symbol: quantity for symbol, quantity in db.execute(
            "SELECT symbol,quantity FROM positions WHERE strategy=?", (strategy,)
        )}
        equity = cash + sum(quantity * paise(market[symbol].at[day, "close"]) for symbol, quantity in positions.items())
        peak, = db.execute("SELECT MAX(cash+holdings) FROM equity WHERE strategy=?", (strategy,)).fetchone()
        peak = max(peak or 0, starting)
        if equity <= peak * (1 - risk["entry_pause_drawdown_bps"] / 10000):
            continue
        slots = risk["max_positions"] - len(positions)
        reserve = equity * risk["minimum_cash_bps"] / 10000
        score_index = 2 if strategy == "momentum" else 0
        ranking = sorted(scores, key=lambda symbol: scores[symbol][score_index], reverse=True)
        for symbol in ranking:
            expected, probability, momentum, loss_probability, _, _ = scores[symbol]
            qualifies = momentum > 0.01 if strategy == "momentum" else expected > 0.005 and probability > 0.50
            if strategy == "ml_monte_carlo":
                qualifies = qualifies and loss_probability <= pilot["monte_carlo_max_loss_probability"]
            if not qualifies or symbol in positions or slots <= 0:
                continue
            reference = paise(market[symbol].at[day, "close"])
            ceiling = math.ceil(reference * (1 + pilot["entry_tolerance_pct"]))
            max_position = min(equity * risk["max_allocation_bps"] / 10000, cash - reserve)
            per_share_risk = ceiling * (pilot["stop_pct"] + 2 * (
                pilot["cost_bps_per_side"] + pilot["slippage_bps_per_side"]
            ) / 10000)
            budget = equity * risk["planned_trade_risk_bps"] / 10000 - pilot["sell_fixed_paise"]
            quantity = min(math.floor(max_position / (ceiling * (1 + pilot["cost_bps_per_side"] / 10000))),
                           math.floor(budget / per_share_risk))
            if quantity <= 0:
                continue
            db.execute(
                "INSERT INTO orders(strategy,symbol,signal_day,session,recorded_at,quantity,reference,status)"
                " VALUES (?,?,?,?,?,?,?,'queued')",
                (strategy, symbol, day.isoformat(), upcoming.isoformat(), now.isoformat(), quantity, reference),
            )
            slots -= 1
            cash -= ceiling * quantity + fee(ceiling * quantity, "buy", pilot)


def run(db, market, benchmark, now, settings, pilot, fingerprint, intraday_entries=False):
    latest = min(frame.index[-1] for frame in [*market.values(), benchmark])
    if any(latest not in frame.index for frame in [*market.values(), benchmark]):
        raise ValueError(f"Inconsistent market coverage for {latest}.")
    if now.weekday() < 5 and now.date() not in pilot["closed_dates"] and now.time() >= time(16, 30):
        if latest < min(now.date(), pilot["end_date"]):
            raise ValueError(f"Feed is stale. Latest complete market date is {latest}.")
    db.execute("BEGIN IMMEDIATE")
    saved = db.execute("SELECT fingerprint,model FROM pilot WHERE id=1").fetchone()
    if saved and saved[0] != fingerprint:
        raise ValueError("The pilot configuration or implementation changed after model freeze.")
    if saved:
        models = json.loads(saved[1])
    else:
        print("Walk-forward diagnostics:", json.dumps(validate_models(market, pilot, settings)))
        models = fit_models(market, pilot["training_cutoff"], settings["research"]["prediction_horizon_sessions"])
        db.execute("INSERT INTO pilot VALUES (1,?,?)", (fingerprint, json.dumps(models)))
    today = now.date()
    first, end = pilot["first_session"], pilot["end_date"]
    if today < first - timedelta(days=1):
        return "Models frozen. The forward window has not started."
    common_days = set.intersection(*(set(frame.index) for frame in [*market.values(), benchmark]))
    baseline = max(day for day in common_days if day < first)
    if not db.execute("SELECT 1 FROM equity WHERE day=?", (baseline.isoformat(),)).fetchone():
        if not db.execute("SELECT 1 FROM equity LIMIT 1").fetchone():
            mark(db, market, benchmark, baseline)
    day = first
    while day <= min(latest, end):
        if day not in common_days:
            raise ValueError(f"Missing completed session {day}; reconciliation paused.")
        if first <= day <= min(latest, end) and not db.execute(
            "SELECT 1 FROM equity WHERE day=?", (day.isoformat(),)
        ).fetchone():
            reconcile(db, market, day, now, pilot, intraday_entries)
            mark(db, market, benchmark, day)
        day = next_session(day, pilot["closed_dates"])
    upcoming = next_session(latest, pilot["closed_dates"])
    if first <= upcoming <= end and latest == today and now.time() >= time(16, 30):
        if not db.execute("SELECT 1 FROM forecasts WHERE day=?", (latest.isoformat(),)).fetchone():
            queue(db, market, latest, upcoming, now, pilot, settings, models)
    db.execute("UPDATE experiment SET phase=? WHERE id=1",
               ("complete" if today > end else "paper pilot" if today >= first else "queued setup",))
    return f"Processed market data through {latest}."


def historical_replay(market, benchmark, settings, pilot):
    cutoff = pilot["training_cutoff"]
    days = sorted(set.intersection(*(set(frame.loc[:cutoff].index) for frame in [*market.values(), benchmark])))
    if len(days) < 200:
        raise ValueError("Need at least 200 common sessions for historical replay.")
    baseline, *sessions = days[-61:]
    models = fit_models(market, baseline, settings["research"]["prediction_horizon_sessions"])
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("""CREATE TABLE paper_accounts (
            strategy TEXT PRIMARY KEY, starting_cash_paise INTEGER, cash_paise INTEGER
        )""")
        cash = settings["experiment"]["starting_cash_paise"]
        db.executemany("INSERT INTO paper_accounts VALUES (?,?,?)",
                       [(strategy, cash, cash) for strategy in STRATEGIES])
        db.executescript(SCHEMA)
        mark(db, market, benchmark, baseline)
        for day, upcoming in zip([baseline, *sessions], sessions + [None], strict=True):
            timestamp = datetime.combine(day, time(17), IST)
            if day != baseline:
                reconcile(db, market, day, timestamp, pilot)
                mark(db, market, benchmark, day)
            if upcoming is not None:
                queue(db, market, day, upcoming, timestamp, pilot, settings, models)
        comparison = {}
        for strategy in STRATEGIES:
            values = np.array([row[0] for row in db.execute(
                "SELECT cash+holdings FROM equity WHERE strategy=? ORDER BY day", (strategy,)
            )])
            comparison[strategy] = {
                "return_pct": round(100 * (values[-1] / cash - 1), 3),
                "max_drawdown_pct": round(100 * float(np.max(1 - values / np.maximum.accumulate(values))), 3),
                "simulated_fills": db.execute("SELECT count(*) FROM fills WHERE strategy=?", (strategy,)).fetchone()[0],
            }
        comparison["nifty_50_price_index"] = {
            "return_pct": round(100 * (benchmark.at[sessions[-1], "close"] / benchmark.at[baseline, "close"] - 1), 3)
        }
        return comparison


def write_report(db, destination, now):
    latest, = db.execute("SELECT MAX(day) FROM equity").fetchone()
    if latest is None:
        return
    phase, = db.execute("SELECT phase FROM experiment WHERE id=1").fetchone()
    lines = [
        f"NSE paper trading | {latest}", f"Generated {now.isoformat()} | {phase}",
        "End-of-day data. Equity includes open positions marked at the close.", "",
    ]
    for strategy, cash, holdings, starting in db.execute(
        "SELECT e.strategy,e.cash,e.holdings,a.starting_cash_paise FROM equity e "
        "JOIN paper_accounts a USING(strategy) WHERE e.day=? ORDER BY e.strategy", (latest,)
    ):
        total = cash + holdings
        lines.append(f"{strategy}: INR {total / 100:,.2f} ({(total / starting - 1):+.2%}) "
                     f"| Cash INR {cash / 100:,.2f} | Holdings INR {holdings / 100:,.2f}")
    first, = db.execute("SELECT benchmark FROM equity ORDER BY day LIMIT 1").fetchone()
    last, = db.execute("SELECT benchmark FROM equity ORDER BY day DESC LIMIT 1").fetchone()
    lines.append(f"Nifty 50 price index: {(last / first - 1):+.2%}")
    lines.append("")
    for strategy, symbol, side, quantity, price, reason in db.execute(
        "SELECT strategy,symbol,side,quantity,price,reason FROM fills WHERE day=? ORDER BY rowid", (latest,)
    ):
        lines.append(f"{strategy}: {side} {quantity} {symbol} at INR {price / 100:,.2f} ({reason})")
    for strategy, symbol, session, status in db.execute(
        "SELECT strategy,symbol,session,status FROM orders WHERE session=? OR status='queued' ORDER BY id",
        (latest,),
    ):
        lines.append(f"{strategy}: {symbol} order for {session}, {status}")
    destination.mkdir(parents=True, exist_ok=True)
    report = destination / ("final.txt" if phase == "complete" else f"{latest}.txt")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination, delete=False) as output:
        output.write("\n".join(lines) + "\n")
    Path(output.name).replace(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=lambda name: ROOT / name, default=ROOT / "data" / "experiment.sqlite3")
    parser.add_argument("--csv-dir", type=lambda name: ROOT / name)
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--backtest", action="store_true")
    args = parser.parse_args()
    config = ROOT / "config" / "experiment.toml"
    pilot_file = ROOT / "config" / "pilot.toml"
    settings, pilot = [tomllib.loads(path.read_text(encoding="utf-8")) for path in (config, pilot_file)]
    fingerprint = hashlib.sha256(b"".join(path.read_bytes() for path in
        (config, pilot_file, ROOT / "paper.py", ROOT / "market_data.py"))
        + (str(args.csv_dir.resolve()) if args.csv_dir else "yahoo").encode()).hexdigest()
    now = datetime.now(IST)
    try:
        if args.csv_dir:
            market, benchmark = load_market(args.csv_dir, pilot["symbols"], pilot["benchmark_feed"], now)
        else:
            market, benchmark = fetch_market(pilot["symbols"], pilot["benchmark_feed"], now)
        if args.validate:
            print(json.dumps(validate_models(market, pilot, settings), indent=2))
        if args.backtest:
            print(json.dumps(historical_replay(market, benchmark, settings, pilot), indent=2))
        if args.validate or args.backtest:
            return
        initialize(args.database, config)
        with closing(sqlite3.connect(args.database, timeout=30)) as db:
            db.executescript(SCHEMA)
            with db:
                print(run(db, market, benchmark, now, settings, pilot, fingerprint, intraday_entries=True))
            write_report(db, args.database.parent / "reports", now)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Paper runner: {error}\n")


if __name__ == "__main__":
    main()
