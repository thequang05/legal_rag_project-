"""Build the legal PDF manifest from a ZIP, without parsing or indexing."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from filelock import Timeout

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ingestion.manifest import build_manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip_path", type=Path)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--expected-sha256", help="Reject a ZIP that differs from this known SHA-256")
    args = parser.parse_args(argv)
    try:
        summary = build_manifest(args.zip_path, args.data_dir, expected_sha256=args.expected_sha256)
    except (ValueError, OSError, sqlite3.Error, Timeout) as exc:
        parser.exit(2, f"Manifest error: {exc}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if summary["rejected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
