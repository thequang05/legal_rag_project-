"""Inspect both versions on the same source page without modifying the baseline."""
import argparse
from pathlib import Path
import sys

import uvicorn

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ingestion.comparison import create_comparison_app

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    uvicorn.run(create_comparison_app(args.data_dir), host="127.0.0.1", port=args.port, access_log=False)
