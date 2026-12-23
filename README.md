# NSE paper-trading experiment

How do three strategies behave under the same cash and risk limits? This Python
pilot compares independent ₹10,000 virtual accounts across 20 NSE stocks.
It records simulated orders and fills in SQLite. There is no broker connection
or public API.

| Account | Signal |
| --- | --- |
| ML | Ridge return forecast and logistic direction score |
| ML + Monte Carlo | ML signals with a simulated loss probability cap of 42% |
| Momentum | 20-session price momentum |

## How it works

```mermaid
flowchart LR
    A[Daily CSV or Yahoo Finance] --> B[market_data.py]
    B --> C[paper.py]
    C --> D[Validation and historical replay]
    C --> E[(SQLite ledger)]
    C --> F[Text reports]
    G[Yahoo Finance minute bars] --> H[intraday.py]
    H <--> E
    E --> I[Streamlit dashboard]
```

- `config/experiment.toml` sets starting capital, research parameters and risk limits.
- `config/pilot.toml` sets symbols, dates, holidays, simulated costs and trade thresholds.
- `experiment.py` initializes accounts and displays cash balances.
- `paper.py` uses NumPy, pandas and scikit-learn to model returns, replay history,
  reconcile daily results and queue orders for the next session.
- `intraday.py` checks quotes, simulates entries and checks entry-day stops.
- `dashboard.py` and `run_dashboard.py` provide the local viewer.
- `run_scheduled.py`, `run-paper.ps1` and `register-paper-task.ps1` support Windows runs.
- `test_paper.py` exercises simulated trades and reporting with synthetic prices.
- `data/` holds local inputs, the ledger, logs and reports. Keep it private.

## Offline quick start

Use Python 3.11–3.13 and pip. Run from the project root in PowerShell.
On macOS or Linux, activate with `source .venv/bin/activate`.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python experiment.py init
python experiment.py status
```

A fresh database prints the following balances.

```text
Experiment phase: setup
ml: INR 10,000.00
ml_monte_carlo: INR 10,000.00
momentum: INR 10,000.00
```

Reinitializing with the same configuration preserves balances. Cash is stored
in paise. For tests, install the development requirements and run pytest.

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Validate and replay daily data

No API keys are required. For offline analysis, provide authorized CSV files
in `data/bars/`, one per configured symbol (such as `TCS.csv`) plus `^NSEI.csv`.
This synthetic row illustrates the format.

```csv
date,open,high,low,close,adjusted,action
2026-11-30,100,104,99,102,102,false
```

Use unique ISO dates, tradable prices, adjusted close and a true/false flag
for splits or dividends. Include at least 200 common completed sessions
through the training cutoff of 30 November 2026. Append completed bars for
forward runs.

```powershell
python paper.py --csv-dir data/bars --validate --backtest
```

This prints validation and replay results as JSON and exits before updating
the ledger. Omitting `--csv-dir` requests daily data from Yahoo Finance.
Check provider permissions before using or sharing market data.

## Run the forward pilot

The configured window runs from 3 December 2026 through 1 January 2027.
All times below are IST. Review dates and exchange holidays before reuse.

1. After 16:30 on a trading day, run `python paper.py` or
   `python paper.py --csv-dir data/bars`. This creates the trading tables,
   reconciles completed sessions, writes summaries to `data/reports/` and
   can queue next-session orders. The first signal date is 2 December.
2. During the next eligible session, run `python intraday.py` repeatedly
   from 09:16 until before 15:30. Each invocation checks once. It uses
   Yahoo Finance even when the daily runner uses CSV.
3. Repeat the daily run after close. **Queued orders without an intraday
   fill are skipped.** Missed signals are never backfilled.
4. Run `python run_dashboard.py` and open [the dashboard](http://127.0.0.1:8501).
   It refreshes every 30 seconds and shows account values, orders, fills,
   holdings and forecasts.

The default ledger is `data/experiment.sqlite3`. The daily runner checks
fingerprints of configuration, source files and data source. Use a separate
project copy with a fresh ledger when changing them. Only `experiment.py`
and `paper.py` accept `--database`. The dashboard and intraday runner always
use the default ledger.

### Optional Windows scheduling

`register-paper-task.ps1` registers weekday **daily runs only** at 17:00,
18:00 and 19:00 IST for the hardcoded pilot period. Review the script dates
before registering. Schedule intraday checks separately using
`python run_scheduled.py --intraday`. The wrapper logs to `data/runner.log`.

For daily CSV runs via the wrapper or `run-paper.ps1`, set
`NSE_PAPER_CSV_DIR` to an absolute folder path in the executing account's
environment. See `.env.example`. No script loads dotenv files automatically.

## Limitations and possible improvements

- The benchmark feed is the Nifty 50 price index. The configured total-return
  benchmark remains a future improvement.
- Scores are uncalibrated. Estimated fees, slippage and delayed bars limit
  execution realism. Historical replay uses daily bars and can differ from
  intraday fills.
- The trading calendar is maintained manually. Automated holiday checks and
  offline tests for the intraday quote path would improve coverage.
