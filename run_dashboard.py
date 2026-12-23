"""Host Streamlit without a Windows console and retain its startup log."""

import sys

from experiment import ROOT


if __name__ == "__main__":
    with (ROOT / "data" / "dashboard.log").open("a", encoding="utf-8", buffering=1) as log:
        sys.stdout = sys.stderr = log
        from streamlit.web.cli import main

        sys.argv = [
            "streamlit", "run", str(ROOT / "dashboard.py"),
            "--server.address", "127.0.0.1", "--server.port", "8501",
            "--server.headless", "true", "--browser.gatherUsageStats", "false",
        ]
        main()
