from datetime import date, datetime, timedelta
import sqlite3
import tomllib

import numpy as np
import pandas as pd

from experiment import ROOT, initialize
from market_data import IST
from paper import SCHEMA, historical_replay, run, write_report


def test_forward_orders_reconcile_once_without_backfilling(tmp_path):
    config = ROOT / "config" / "experiment.toml"
    settings = tomllib.loads(config.read_text())
    pilot = tomllib.loads((ROOT / "config" / "pilot.toml").read_text())
    days = pd.bdate_range("2025-09-01", "2026-12-07").date
    steps = np.arange(len(days))
    returns = 0.003 + 0.012 * np.sin(steps / 9)
    returns[-30:] = 0.004
    prices = 200 * np.exp(np.cumsum(returns))
    frame = pd.DataFrame({
        "open": prices, "high": prices * 1.005, "low": prices * 0.995,
        "close": prices, "adjusted": prices, "action": False,
    }, index=days)
    dec2, dec3, dec4, dec7 = (date(2026, 12, day) for day in (2, 3, 4, 7))
    frame.loc[dec3, ["open", "close", "adjusted"]] = frame.at[dec2, "close"]
    frame.at[dec3, "low"] = frame.at[dec2, "close"] * 0.99
    frame.at[dec4, "low"] = frame.at[dec3, "close"] * 0.85
    frame.at[dec4, "high"] = frame.at[dec3, "close"] * 1.20
    frame.at[dec4, "open"] = frame.at[dec3, "close"] * 0.93

    path = tmp_path / "test.sqlite3"
    initialize(path, config)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)

        def tick(day):
            history = frame.loc[:day]
            now = datetime.combine(day, datetime.min.time(), IST) + timedelta(hours=17)
            with db:
                run(db, {"TEST": history}, history, now, settings, pilot, "test")

        tick(dec2)
        queued = db.execute("SELECT count(*) FROM orders WHERE session='2026-12-03'").fetchone()[0]
        assert queued >= 1
        assert db.execute("SELECT count(*) FROM fills").fetchone()[0] == 0
        tick(dec3)
        fill_count = db.execute("SELECT count(*) FROM fills WHERE side='buy'").fetchone()[0]
        assert fill_count == queued
        tick(dec3)
        assert db.execute("SELECT count(*) FROM fills").fetchone()[0] == fill_count
        tick(dec7)
        assert db.execute("SELECT count(*) FROM fills WHERE day='2026-12-04' AND reason='stop'").fetchone()[0] == queued
        assert db.execute("SELECT count(*) FROM orders WHERE signal_day='2026-12-04'").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM equity").fetchone()[0] == 12
        write_report(db, tmp_path / "reports", datetime(2026, 12, 7, 17, tzinfo=IST))
        assert "Nifty 50 price index" in (tmp_path / "reports" / "2026-12-07.txt").read_text()
    comparison = historical_replay({"TEST": frame}, frame, settings, pilot)
    assert comparison["momentum"]["simulated_fills"] > 0
    assert "nifty_50_price_index" in comparison
