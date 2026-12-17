"""Windows daily task entry point. Inherit the user profile, never a temporary directory."""
import os
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    root = Path(os.environ["LOCALAPPDATA"]) / "OntologyPlatform"
    sys.path.insert(0, str(root / "runtime"))
    os.environ["MARKET_DB"] = str(root / "history.sqlite")
    os.environ["FINBERT_DIR"] = str(root / "finbert")
    if len(sys.argv) == 1:
        os.environ["MARKET_SCHEDULED"] = "1"
        if (root/"forecast-libs").is_dir():
            os.environ["MARKET_TRAIN"] = "1"
    runpy.run_path(str(Path(__file__).with_name("collect_markets.py")), run_name="__main__")
