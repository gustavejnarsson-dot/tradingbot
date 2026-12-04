import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"


def load_config() -> dict:
    return json.loads((ROOT / "config.json").read_text())


def log(msg: str) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    with (DATA_DIR / "bot.log").open("a") as f:
        f.write(line + "\n")
