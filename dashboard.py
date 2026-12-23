"""Local Streamlit view of the paper experiment."""

import sqlite3
from contextlib import closing

import pandas as pd
import streamlit as st

from experiment import ROOT

st.set_page_config(page_title="NSE Paper Trading", layout="wide")
st.title("NSE Paper Trading")
st.caption("End-of-day data · virtual orders and fills")


@st.fragment(run_every="30s")
def show_experiment():
    database = ROOT / "data" / "experiment.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        phase, = db.execute("SELECT phase FROM experiment WHERE id=1").fetchone()
        accounts = pd.read_sql_query("SELECT * FROM paper_accounts ORDER BY strategy", db)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        equity = pd.read_sql_query("SELECT * FROM equity ORDER BY day", db) if "equity" in tables else pd.DataFrame()
        details = {}
        for table, fields, order in [
            ("orders", "strategy,symbol,signal_day,session,recorded_at,quantity,reference/100.0 AS reference_inr,status", "id DESC"),
            ("fills", "strategy,symbol,day,side,quantity,price/100.0 AS price_inr,fee/100.0 AS fee_inr,reason,reconciled_at,realized/100.0 AS realized_inr", "rowid DESC"),
            ("positions", "strategy,symbol,quantity,entry/100.0 AS entry_inr,entry_day,cost/100.0 AS cost_inr", "strategy,symbol"),
            ("forecasts", "*", "day DESC,symbol"),
        ]:
            if table in tables:
                details[table] = pd.read_sql_query(f"SELECT {fields} FROM {table} ORDER BY {order}", db)
        if "positions" in details:
            holdings = details["positions"].rename(columns={
                "entry_inr": "Buy price per share (₹)", "cost_inr": "Total bought for incl. fees (₹)",
            })
            if "holding_quotes" in tables:
                quotes = pd.read_sql_query(
                    'SELECT symbol, price_paise / 100.0 AS "Latest price (₹)", quoted_at AS "Price as of" '
                    "FROM holding_quotes", db,
                )
                holdings = holdings.merge(quotes, on="symbol", how="left", validate="many_to_one")
            else:
                holdings["Latest price (₹)"] = float("nan")
                holdings["Price as of"] = None
            holdings["Current value (₹)"] = (holdings["Latest price (₹)"] * holdings["quantity"]).round(2)
            details["positions"] = holdings

    st.subheader(phase.replace("_", " ").title())
    st.caption(f"Latest reconciled data: {equity.day.iloc[-1] if not equity.empty else 'Awaiting first run'}")
    st.caption("Portfolio values use the latest reconciled close. Orders, fills, and cash refresh during the session.")
    names = {"ml": "ML", "ml_monte_carlo": "ML + Monte Carlo", "momentum": "Momentum"}
    for column, account in zip(st.columns(3), accounts.itertuples(), strict=True):
        history = equity[equity.strategy == account.strategy] if not equity.empty else equity
        holdings = int(history.holdings.iloc[-1]) if not history.empty else 0
        total = int(history.cash.iloc[-1]) + holdings if not history.empty else account.starting_cash_paise
        column.metric(names[account.strategy], f"₹{total / 100:,.2f}",
                      f"{100 * (total / account.starting_cash_paise - 1):+.2f}%")
        column.caption(f"Cash ₹{account.cash_paise / 100:,.2f}")
    if not equity.empty:
        equity["return_pct"] = equity.apply(
            lambda row: 100 * ((row.cash + row.holdings) /
                               accounts.set_index("strategy").at[row.strategy, "starting_cash_paise"] - 1), axis=1
        )
        series = equity.pivot(index="day", columns="strategy", values="return_pct").rename(columns=names)
        index = equity.drop_duplicates("day").set_index("day").benchmark
        series["Nifty 50 price index"] = 100 * (index / index.iloc[0] - 1)
        st.line_chart(series, y_label="Return (%)")
    for tab, name in zip(st.tabs(["Orders", "Fills", "Holdings", "Forecasts"]),
                         ("orders", "fills", "positions", "forecasts"), strict=True):
        with tab:
            data = details.get(name)
            if data is None or data.empty:
                st.info("No records yet.")
            else:
                if name == "positions":
                    st.caption("Current value uses the latest available intraday quote × shares, before selling fees. Check the quote timestamp.")
                st.dataframe(data, hide_index=True, use_container_width=True)


try:
    show_experiment()
except sqlite3.Error as error:
    st.warning(f"Paper ledger is unavailable. {error}")
