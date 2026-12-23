"""Run the paper pilot from Task Scheduler and capture its output."""

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from experiment import ROOT


if __name__ == "__main__":
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    if now.weekday() >= 5:
        sys.exit(0)

    log_path = ROOT / "data" / "runner.log"
    log_path.parent.mkdir(exist_ok=True)
    intraday = "--intraday" in sys.argv[1:]
    command = [sys.executable, str(ROOT / ("intraday.py" if intraday else "paper.py"))]
    if not intraday and (csv_dir := os.environ.get("NSE_PAPER_CSV_DIR")):
        command.extend(["--csv-dir", csv_dir])
    with log_path.open("a", encoding="utf-8") as log:
        print(datetime.now().astimezone().isoformat(), file=log, flush=True)
        result = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    sys.exit(result.returncode)
