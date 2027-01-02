"""Extract raw PDF chunks and validate their token mappings using the local baseline."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from backend.ingestion.parser_adapter import parse_corpus
from backend.vectors import VectorIndex


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--model-cache", type=Path, default=Path("data/model-cache/hub"))
    args = parser.parse_args()
    config = json.loads((ROOT / "evals/baseline.yaml").read_text())
    digest = sha256((ROOT / "backend/parsing.py").read_bytes()).hexdigest()
    if digest != config["parser"]["sha256"]:
        parser.error("Parser differs from the pinned baseline")
    embedding = config["embedding"]
    model = args.model_cache / ("models--" + embedding["name"].replace("/", "--")) / "snapshots" / embedding["revision"]
    if not model.is_dir():
        parser.error(f"Missing local model snapshot: {model}")
    start = perf_counter()
    index = VectorIndex(None, str(model.resolve()))
    # Fail before modifying the registry if the pinned model is unavailable.
    if index._load_embedder().max_seq_length != embedding["max_seq_length"]:
        parser.error("Unexpected token limit")
    result = parse_corpus(args.data_dir, index)
    result.update(parser_sha256=digest, model_revision=embedding["revision"],
                  elapsed_seconds=round(perf_counter() - start, 2))
    if sys.platform.startswith(("darwin", "linux")):
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result["peak_rss_mib"] = round(peak / (1048576 if sys.platform == "darwin" else 1024), 1)
    print(json.dumps(result, indent=2))
    return int(result["parsed"] != result["files"] or result["page_errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
