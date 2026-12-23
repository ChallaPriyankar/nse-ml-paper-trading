"""Initialize and inspect the local paper-trading experiment."""

import argparse
import hashlib
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parent
STRATEGIES = ("ml", "ml_monte_carlo", "momentum")


def initialize(database: Path, config: Path) -> None:
    raw_config = config.read_bytes()
    settings = tomllib.loads(raw_config.decode("utf-8"))
    starting_cash = settings["experiment"]["starting_cash_paise"]
    if type(starting_cash) is not int or starting_cash <= 0:
        raise ValueError("Starting cash must be a positive integer in paise.")
    fingerprint = hashlib.sha256(raw_config).hexdigest()
    database.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS experiment (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                config_sha256 TEXT NOT NULL,
                phase TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_accounts (
                strategy TEXT PRIMARY KEY,
                starting_cash_paise INTEGER NOT NULL CHECK (starting_cash_paise > 0),
                cash_paise INTEGER NOT NULL CHECK (cash_paise >= 0)
            )
        """)
        existing = connection.execute(
            "SELECT config_sha256 FROM experiment WHERE id = 1"
        ).fetchone()
        if existing is not None:
            if existing[0] != fingerprint:
                raise ValueError("This database was initialized with a different configuration.")
            return
        connection.execute(
            "INSERT INTO experiment VALUES (1, ?, 'setup')", (fingerprint,)
        )
        connection.executemany(
            "INSERT INTO paper_accounts VALUES (?, ?, ?)",
            [(strategy, starting_cash, starting_cash) for strategy in STRATEGIES],
        )


def status(database: Path) -> None:
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        phase, = connection.execute("SELECT phase FROM experiment WHERE id = 1").fetchone()
        print(f"Experiment phase: {phase}")
        for strategy, cash in connection.execute(
            "SELECT strategy, cash_paise FROM paper_accounts ORDER BY strategy"
        ):
            rupees, paise = divmod(cash, 100)
            print(f"{strategy}: INR {rupees:,}.{paise:02d}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "status"))
    parser.add_argument("--database", type=Path, default=ROOT / "data" / "experiment.sqlite3")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "experiment.toml")
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.database, args.config)
        status(args.database)
    except (OSError, KeyError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Experiment error: {error}\n")


if __name__ == "__main__":
    main()
