"""Download and validate daily research bars."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))


def validate(frame, ticker, now):
    cutoff = now.date() if now.time() >= time(16, 30) else now.date() - timedelta(days=1)
    frame = frame.loc[frame.index <= cutoff].dropna().sort_index()
    prices = frame[["open", "high", "low", "close", "adjusted"]]
    bad_bars = (
        (~prices.map(lambda price: 0 < price < float("inf"))).any(axis=1)
        | (frame["low"] > frame[["open", "close"]].min(axis=1))
        | (frame["high"] < frame[["open", "close"]].max(axis=1))
    )
    if len(frame) < 200 or not frame.index.is_unique or bad_bars.any():
        raise ValueError(f"Invalid or insufficient history for {ticker}.")
    return frame


def fetch_symbol(ticker, now):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker, safe='')}"
    request = Request(url + "?range=2y&interval=1d&events=div%2Csplits",
                      headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=20) as response:
        result = json.load(response)["chart"]["result"][0]
    dates = [datetime.fromtimestamp(stamp, IST).date() for stamp in result["timestamp"]]
    indicators = result["indicators"]
    frame = pd.DataFrame(indicators["quote"][0], index=dates)
    frame["adjusted"] = indicators["adjclose"][0]["adjclose"]
    frame["action"] = False
    for event_type in ("splits", "dividends"):
        for event in result.get("events", {}).get(event_type, {}).values():
            day = datetime.fromtimestamp(event["date"], IST).date()
            if day in frame.index:
                frame.loc[day, "action"] = True
    return validate(frame, ticker, now)


def fetch_market(symbols, benchmark, now):
    with ThreadPoolExecutor(max_workers=4) as pool:
        tickers = [f"{symbol}.NS" for symbol in symbols] + [benchmark]
        frames = list(pool.map(lambda ticker: fetch_symbol(ticker, now), tickers))
    return dict(zip(symbols, frames[:-1], strict=True)), frames[-1]


def load_market(folder, symbols, benchmark, now):
    def read(symbol):
        columns = ["date", "open", "high", "low", "close", "adjusted", "action"]
        frame = pd.read_csv(folder / f"{symbol}.csv", usecols=columns, dtype={"action": str})
        frame.index = pd.to_datetime(frame.pop("date"), format="%Y-%m-%d").dt.date
        frame["action"] = frame["action"].str.lower().map({"true": True, "false": False})
        if frame.isna().any().any():
            raise ValueError(f"Missing data or an invalid action flag in {symbol}.csv.")
        return validate(frame, symbol, now)

    return {symbol: read(symbol) for symbol in symbols}, read(benchmark)
