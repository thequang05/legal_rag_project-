"""Serve a local side-by-side PDF and raw chunk reviewer."""
import argparse
from pathlib import Path
import sys

import uvicorn

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ingestion.review import create_review_app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    uvicorn.run(create_review_app(args.data_dir), host="127.0.0.1", port=args.port, access_log=False)
