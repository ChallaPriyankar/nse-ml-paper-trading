"""Fill queued paper buys using recent completed one-minute NSE bars."""

import json
import math
import sqlite3
import tomllib
from contextlib import closing
from datetime import datetime, time, timedelta
from urllib.request import Request, urlopen

from experiment import ROOT
from market_data import IST
from paper import fee, fill, paise


def recent_price(symbol, now):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.NS?range=5d&interval=1m&events=div%2Csplits"
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12) as response:
        chart = json.load(response)["chart"]["result"][0]
    for events in chart.get("events", {}).values():
        if any(datetime.fromtimestamp(event["date"], IST).date() == now.date() for event in events.values()):
            return None
    bars = zip(chart["timestamp"], chart["indicators"]["quote"][0]["close"], strict=True)
    for timestamp, price in reversed(list(bars)):
        minute = datetime.fromtimestamp(timestamp, IST)
        if minute.date() == now.date() and time(9, 15) <= minute.time() < time(15, 30):
            if timedelta(minutes=1) <= now - minute <= timedelta(minutes=20) and price and math.isfinite(price) and price > 0:
                return minute, price
    return None


def main():
    pilot = tomllib.loads((ROOT / "config" / "pilot.toml").read_text(encoding="utf-8"))
    now = datetime.now(IST)
    day = now.date()
    if not (pilot["first_session"] <= day <= pilot["end_date"] and day.weekday() < 5
            and day not in pilot["closed_dates"] and time(9, 16) <= now.time() < time(15, 30)):
        return
    with closing(sqlite3.connect(ROOT / "data" / "experiment.sqlite3", timeout=30)) as db:
        orders = db.execute(
            "SELECT id,strategy,symbol,quantity,reference FROM orders WHERE session=? AND status='queued' ORDER BY id",
            (day.isoformat(),),
        ).fetchall()
        positions = db.execute(
            "SELECT p.strategy,p.symbol,p.quantity,p.entry,p.cost,f.reconciled_at "
            "FROM positions p JOIN fills f ON f.strategy=p.strategy AND f.symbol=p.symbol "
            "AND f.day=p.entry_day AND f.side='buy' WHERE p.entry_day=?", (day.isoformat(),)
        ).fetchall()
        quotes = {}
        held_symbols = [row[0] for row in db.execute("SELECT DISTINCT symbol FROM positions")]
        for symbol in dict.fromkeys([order[2] for order in orders] + held_symbols):
            try:
                quotes[symbol] = recent_price(symbol, datetime.now(IST))
            except (OSError, KeyError, TypeError, ValueError) as error:
                print(f"{symbol}: {error}", flush=True)
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS holding_quotes (
                symbol TEXT PRIMARY KEY, quoted_at TEXT NOT NULL, price_paise INTEGER NOT NULL
            )""")
            db.executemany("""
                INSERT INTO holding_quotes VALUES (?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    quoted_at=excluded.quoted_at, price_paise=excluded.price_paise
                WHERE excluded.quoted_at >= holding_quotes.quoted_at
            """, [(symbol, quote[0].isoformat(), paise(quote[1]))
                  for symbol, quote in quotes.items() if quote is not None])
            for strategy, symbol, quantity, entry, cost, recorded in positions:
                quote = quotes.get(symbol)
                now = datetime.now(IST)
                if not quote or now.time() >= time(15, 30) or now - quote[0] > timedelta(minutes=20):
                    continue
                minute, raw_price = quote
                if minute < datetime.fromisoformat(recorded) or raw_price > entry / 100 * (1 - pilot["stop_pct"]):
                    continue
                if not db.execute("SELECT 1 FROM positions WHERE strategy=? AND symbol=?", (strategy, symbol)).fetchone():
                    continue
                fill(db, strategy, symbol, day, "sell", quantity, raw_price,
                     f"intraday stop {minute.isoformat()}", now, pilot, cost)
                db.execute("DELETE FROM positions WHERE strategy=? AND symbol=?", (strategy, symbol))
            for order_id, strategy, symbol, quantity, reference in orders:
                quote = quotes.get(symbol)
                now = datetime.now(IST)
                if not quote or now.time() >= time(15, 30) or now - quote[0] > timedelta(minutes=20):
                    continue
                if db.execute("SELECT status FROM orders WHERE id=?", (order_id,)).fetchone() != ("queued",):
                    continue
                minute, raw_price = quote
                price = paise(raw_price * (1 + pilot["slippage_bps_per_side"] / 10000))
                if abs(price / reference - 1) > pilot["entry_tolerance_pct"]:
                    continue
                cash, = db.execute("SELECT cash_paise FROM paper_accounts WHERE strategy=?", (strategy,)).fetchone()
                value = price * quantity
                if value + fee(value, "buy", pilot) > cash:
                    continue
                entry, cost = fill(db, strategy, symbol, day, "buy", quantity, raw_price,
                                   f"intraday bar {minute.isoformat()}", now, pilot)
                db.execute("INSERT INTO positions VALUES (?,?,?,?,?,?)",
                           (strategy, symbol, quantity, entry, day.isoformat(), cost))
                db.execute("UPDATE orders SET status='filled' WHERE id=?", (order_id,))
                print(f"{strategy}: bought {quantity} {symbol} at INR {entry / 100:.2f}")


if __name__ == "__main__":
    main()
