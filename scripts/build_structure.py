"""Create the legal structure and retrieval chunks from verified pages."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from backend.ingestion.structure_store import LocalTokenizer, build_index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--model-cache", type=Path, default=Path("data/model-cache/hub"))
    args = parser.parse_args()
    embedding = json.loads((ROOT / "evals/baseline.yaml").read_text())["embedding"]
    cache = "models--" + embedding["name"].replace("/", "--")
    revision = embedding["revision"]
    tok = LocalTokenizer(args.model_cache / cache / "snapshots" / revision / "tokenizer.json")
    budget = embedding["max_seq_length"] - tok.tokenizer.num_special_tokens_to_add(False) - 8
    report = build_index(args.data_dir, tok, budget, revision)
    print(json.dumps(dict(report, token_budget=budget, revision=revision), indent=2))


if __name__ == "__main__":
    main()
