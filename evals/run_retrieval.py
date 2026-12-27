"""Run from the repo root with python -m evals.run_retrieval."""
import argparse
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import subprocess
from time import perf_counter
from types import ModuleType, SimpleNamespace

from backend.config import Settings
from backend.parsing import extract_chunks
from backend.service import DocumentService

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "evals/baseline.yaml").read_text(encoding="utf-8"))
DEFAULT_CORPUS = ROOT / "data/VietLegal-Searchable-PDF"
DEFAULT_CACHE = ROOT / "data/model-cache"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def baseline_service():
    # The original search and expansion execute against the current parser/index snapshot.
    # Check the retrieval/index files that both versions must share before comparing.
    files = ["parsing.py", "documents.py", "lexical.py", "rerank.py"]
    for filename in files:
        path = f"backend/{filename}"
        original = git_show(path)
        if original != (ROOT / path).read_bytes():
            raise ValueError(f"Shared baseline dependency changed: {path}")
    module = ModuleType("backend._p0_baseline")
    file = "backend/service.py"
    exec(compile(git_show(file), f"{CONFIG['git_base']}:{file}", "exec"), module.__dict__)
    return module.DocumentService


def git_show(path):
    return subprocess.check_output(["git", "show", f"{CONFIG['git_base']}:{path}"], cwd=ROOT)


def environment():
    actual = {
        "python": platform.python_version(),
        "packages": {name: version(name) for name in CONFIG["packages"]},
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python_hash_seed": os.getenv("PYTHONHASHSEED"),
    }
    for key in ("python", "packages", "python_hash_seed"):
        if actual[key] != CONFIG[key]:
            raise ValueError(f"{key} differs from evals/baseline.yaml: {actual[key]}")
    return actual


def local_model(spec, cache):
    repo = "models--" + spec["name"].replace("/", "--")
    snapshot = cache / "hub" / repo / "snapshots" / spec["revision"]
    for name in ("config.json", "model.safetensors", "tokenizer.json"):
        if not (snapshot / name).is_file():
            raise ValueError(f"Missing local model file: {snapshot / name}")
    return str(snapshot)


def service_for(directory, cache, rerank):
    import torch
    from sentence_transformers import CrossEncoder, SentenceTransformer

    torch.set_num_threads(CONFIG["torch_threads"])
    embedding = CONFIG["embedding"]
    reranker = CONFIG["reranker"]
    settings = Settings(
        data_dir=directory,
        embedding_model=embedding["name"],
        reranker_model=reranker["name"] if rerank else "",
        max_pages=CONFIG["parser"]["max_pages"],
    )
    service = DocumentService(settings)
    model = SentenceTransformer(local_model(embedding, cache), device=CONFIG["device"], local_files_only=True)
    tokenizer = type(model.tokenizer).__name__
    if model.max_seq_length != embedding["max_seq_length"] or tokenizer != embedding["tokenizer"]:
        raise ValueError(f"Unexpected embedding tokenizer/limit: {tokenizer}/{model.max_seq_length}")
    service.index._embedder = model
    if rerank:
        service.reranker._model = CrossEncoder(
            local_model(reranker, cache), device=CONFIG["device"], local_files_only=True,
            max_length=reranker["max_length"],
        )
    return service


def list_corpus(directory, scope):
    names = CONFIG["corpus"]["development"]
    paths = sorted(directory.glob("*.pdf")) if scope == "full" else sorted(directory / f"{name}.pdf" for name in names)
    if scope == "full" and len(paths) != CONFIG["corpus"]["pdfs"]:
        raise ValueError(f"Expected {CONFIG['corpus']['pdfs']} PDFs, found {len(paths)}")
    files = [{"pdf": p.name, "sha256": digest(p), "bytes": p.stat().st_size} for p in paths]
    if len({f["sha256"] for f in files}) != len(files):
        raise ValueError("Duplicate PDF bytes in corpus")
    return files


def index_corpus(args, files):
    from filelock import FileLock

    args.work_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(str(args.work_dir / "benchmark.lock"), timeout=0):
        index_config_path = args.work_dir / "config.json"
        index_config = {key: CONFIG[key] for key in ("git_base", "parser", "embedding", "python", "packages", "device", "torch_threads")}
        if index_config_path.exists() and json.loads(index_config_path.read_text()) != index_config:
            raise ValueError("Index configuration changed. Use a fresh --work-dir")
        write_json(index_config_path, index_config)
        service = service_for(args.work_dir, args.model_cache, rerank=False)
        counts_path = args.work_dir / "raw_counts.json"
        raw_counts = json.loads(counts_path.read_text()) if counts_path.exists() else {}
        for order, file in enumerate(files, start=1):
            pdf = file["pdf"]
            document_id = file["sha256"]
            existing = service.registry.get(document_id)
            if (
                existing and existing["status"] == "ready" and existing["review_status"] == "approved"
                and existing["filename"] == pdf and document_id in raw_counts
            ):
                continue
            path = args.corpus / pdf
            if not existing:
                with path.open("rb") as stream:
                    service.upload(SimpleNamespace(filename=pdf, file=stream))
            elif existing["filename"] != pdf:
                raise ValueError(f"PDF renamed in existing snapshot: {pdf}")
            else:
                service.registry.update(document_id, status="queued")
            # Record the exact parser count before VectorIndex.prepare_chunks can split chunks.
            options = CONFIG["parser"]
            pages, chunks = extract_chunks(path, options["max_pages"], options["chunk_chars"], options["overlap"])
            service.process(document_id)
            doc = service.registry.get(document_id)
            if doc["status"] != "ready" or doc["page_count"] != pages:
                raise ValueError(f"Could not index {pdf}: {doc['error']}")
            raw_counts[document_id] = len(chunks)
            write_json(counts_path, raw_counts)
            # Eligibility is local to the evaluation snapshot of public PDFs.
            service.registry.mutate(
                document_id, doc["revision"], {"review_status": "approved"},
                "benchmark_eligible", "P0", "Include public PDF in the local retrieval benchmark",
            )
            print(f"{order}/{len(files)} {pdf} pages={pages} raw={len(chunks)} indexed={doc['chunk_count']}", flush=True)

        snapshot = snapshot_for(service, files, raw_counts)
        if args.scope == "full":
            for key in ("pdfs", "pages", "raw_chunks"):
                if snapshot["totals"][key] != CONFIG["corpus"][key]:
                    raise ValueError(f"Full corpus {key} differs from baseline")
        write_json(args.work_dir / f"{args.scope}.json", snapshot)
        print(snapshot["totals"], flush=True)


def snapshot_for(service, files, raw_counts):
    documents = []
    for file in files:
        document_id = file["sha256"]
        doc = service.registry.get(document_id)
        if (not doc or doc["filename"] != file["pdf"] or doc["status"] != "ready"
                or doc["review_status"] != "approved" or document_id not in raw_counts):
            raise ValueError(f"Run index first for {file['pdf']}")
        documents.append({
            **file, "pages": doc["page_count"], "raw_chunks": raw_counts[document_id],
            "indexed_chunks": doc["chunk_count"],
        })
    return {"files": documents, "totals": {"pdfs": len(documents), **{
        key: sum(doc[key] for doc in documents) for key in ("pages", "raw_chunks", "indexed_chunks")
    }}}


CASES = ROOT / "evals/cases.jsonl"


def validate_cases(corpus):
    from contextlib import ExitStack

    import pymupdf

    cases = read_jsonl(CASES)
    if not 30 <= len(cases) <= 50 or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Expected 30–50 uniquely identified cases")
    with ExitStack() as stack:
        documents = {}
        spans = 0
        for case in cases:
            evidence = case["evidence"]
            if case["expected"] == "insufficient_evidence":
                if evidence or not case.get("reason"):
                    raise ValueError(f"Invalid missing-evidence label: {case['id']}")
                continue
            if case["expected"] != "evidence" or not evidence:
                raise ValueError(f"Missing evidence labels: {case['id']}")
            for span in evidence:
                filename = span["pdf"]
                if filename not in documents:
                    path = corpus / filename
                    documents[filename] = digest(path), stack.enter_context(pymupdf.open(path))
                file_hash, doc = documents[filename]
                page_number = span["page"]
                if span["sha256"] != file_hash or not 1 <= page_number <= len(doc):
                    raise ValueError(f"Wrong PDF/page in {case['id']}: {filename} page {page_number}")
                page = doc[page_number - 1].get_text("text", sort=True)
                start, end = span["start_char"], span["end_char"]
                if not 0 <= start < end <= len(page) or page[start:end] != span["text"]:
                    raise ValueError(f"Incorrect text offsets in {case['id']}: {filename} page {page_number}")
                spans += 1
    print(f"Validated {len(cases)} questions and {spans} evidence spans", flush=True)
    return cases


def covers(sources, label):
    """A span may be covered by multiple overlapping or neighboring chunks."""
    until = label["start_char"]
    intervals = sorted(
        (s["start_char"], s["end_char"]) for s in sources
        if s["sha256"] == label["sha256"] and s["page"] == label["page"]
    )
    for start, end in intervals:
        if start > until:
            break
        until = max(until, end)
        if until >= label["end_char"]:
            return True
    return False


def measure(service, case, scope, filenames):
    from unittest.mock import patch

    params = CONFIG["retrieval"]

    def record(function):
        def wrapped(*args, **kwargs):
            wrapped.result = function(*args, **kwargs)
            return wrapped.result
        return wrapped

    dense = record(service.index.search)
    distances = record(service.index.distances)
    lexical = record(service.lexical.search)
    with (
        patch.object(service.index, "search", dense),
        patch.object(service.index, "distances", distances),
        patch.object(service.lexical, "search", lexical),
    ):
        start = perf_counter()
        sources = service.search(case["question"], scope, params["top_k"], params["max_distance"])
        search_time = perf_counter() - start
        expanded = service._expand(sources) if sources else []
        elapsed = perf_counter() - start

    # Inspect the actual channel outputs without issuing extra retrieval requests.
    dense_hits = dense.result
    bm25_ids = lexical.result
    extra_distances = distances.result
    bm25_ranks = {chunk_id: rank for rank, chunk_id in enumerate(bm25_ids, 1)}
    candidate_distances = {**extra_distances, **{h["chunk_id"]: h["distance"] for h in dense_hits}}

    def evidence_summary(source):
        return {
            **{key: source[key] for key in ("chunk_id", "page", "article", "clause", "point", "start_char", "end_char", "distance")},
            "pdf": filenames[source["sha256"]],
        }

    labels = case["evidence"]
    ranks = [rank for rank in range(1, len(sources) + 1) if any(covers(sources[:rank], label) for label in labels)]
    return {
        "search_ms": round(search_time * 1000, 3),
        "expand_ms": round((elapsed - search_time) * 1000, 3),
        "total_ms": round(elapsed * 1000, 3),
        "dense": [
            {"chunk_id": h["chunk_id"], "rank": rank, "distance": h["distance"]}
            for rank, h in enumerate(dense_hits, 1)
        ],
        "bm25": [
            {"chunk_id": chunk_id, "rank": rank, "distance": candidate_distances.get(chunk_id)}
            for chunk_id, rank in bm25_ranks.items()
        ],
        "top_k": [
            {**evidence_summary(s), "rank": rank, "bm25_rank": bm25_ranks.get(s["chunk_id"])}
            for rank, s in enumerate(sources, 1)
        ],
        "expanded": [evidence_summary(s) for s in expanded],
        "gold_spans_top_k": [i for i, label in enumerate(labels) if covers(sources, label)],
        "gold_spans_expanded": [i for i, label in enumerate(labels) if covers(expanded, label)],
        "first_gold_rank": ranks[0] if ranks else None,
        "seeds_lost_after_expansion": [
            s["chunk_id"] for s in sources if not covers(expanded, s)
        ],
    }


def compare(args, files, env):
    from filelock import FileLock

    cases = validate_cases(args.corpus)
    if not args.work_dir.is_dir():
        raise ValueError("Run index before compare")
    with FileLock(str(args.work_dir / "benchmark.lock"), timeout=0):
        snapshot_path = args.work_dir / f"{args.scope}.json"
        index_snapshot = json.loads(snapshot_path.read_text())
        raw_counts = json.loads((args.work_dir / "raw_counts.json").read_text())
        service = service_for(args.work_dir, args.model_cache, rerank=True)
        snapshot = snapshot_for(service, files, raw_counts)
        if snapshot != index_snapshot:
            raise ValueError("Current corpus does not match the indexed snapshot")
        before = baseline_service()(
            service.settings, index=service.index, generator=service.generator, reranker=service.reranker
        )
        before.registry = service.registry
        before.lexical = service.lexical
        variants = {"before": before, "after": service}
        names = {f["sha256"]: f["pdf"] for f in files}
        scope = sorted(names)
        expected_ids = {
            f"{doc['sha256']}:{position}"
            for doc in snapshot["files"] for position in range(doc["indexed_chunks"])
        }
        with service.registry.connection() as db:
            selected_ids = {row["id"] for row in db.execute("SELECT id, document_id FROM chunks") if row["document_id"] in names}
        dense_ids = service.index.collection.get(where={"document_id": {"$in": scope}}, include=[])["ids"]
        if expected_ids != selected_ids or expected_ids != set(dense_ids):
            raise ValueError("Registry and vector index do not match the corpus snapshot")
        # Warm both channels and the reranker using the same index and a non-benchmark query.
        for variant in variants.values():
            warm = variant.search("Quy định về phạm vi điều chỉnh", scope, 5, 2)
            if warm:
                variant._expand(warm)
        if service.reranker._failed:
            raise ValueError("Reranker unavailable")

        results = []
        for index, case in enumerate(cases):
            order = ("before", "after") if index % 2 == 0 else ("after", "before")
            row = {**{k: case[k] for k in ("id", "group", "question", "expected")}, "gold_count": len(case["evidence"])}
            for mode in order:
                row[mode] = measure(variants[mode], case, scope, names)
            if service.reranker._failed:
                raise ValueError(f"Reranker failed on {case['id']}")
            results.append(row)
            print(f"{case['id']} {row['before']['total_ms']} ms / {row['after']['total_ms']} ms", flush=True)

    args.output.mkdir(parents=True, exist_ok=True)
    stem = args.output / args.scope
    write_json(stem.with_suffix(".json"), {
        "config": CONFIG, "environment": env, "scope": args.scope, "snapshot": snapshot,
        "cases_sha256": digest(CASES),
        "before_service_sha256": sha256(git_show("backend/service.py")).hexdigest(),
        "after_service_sha256": digest(ROOT / "backend/service.py"),
        "after_vectors_sha256": digest(ROOT / "backend/vectors.py"),
        "runner_sha256": digest(Path(__file__)),
        "metrics": metrics(results),
    })
    with stem.with_suffix(".jsonl").open("w", encoding="utf-8") as stream:
        for row in results:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def metrics(results):
    from math import ceil

    grouped = {"all": results}
    for group in sorted({r["group"] for r in results}):
        grouped[group] = [row for row in results if row["group"] == group]
    summary = {}
    for group, rows in grouped.items():
        summary[group] = {}
        for mode in ("before", "after"):
            answerable = [r for r in rows if r["gold_count"]]
            observed = sorted(r[mode]["total_ms"] for r in rows)
            summary[group][mode] = {
                "questions": len(rows), "answerable": len(answerable),
                "hit_top_k": sum(r[mode]["first_gold_rank"] is not None for r in answerable),
                "all_gold_top_k": sum(len(r[mode]["gold_spans_top_k"]) == r["gold_count"] for r in answerable),
                "all_gold_expanded": sum(len(r[mode]["gold_spans_expanded"]) == r["gold_count"] for r in answerable),
                "mrr": round(sum(1 / r[mode]["first_gold_rank"] for r in answerable if r[mode]["first_gold_rank"]) / len(answerable), 4) if answerable else None,
                "missing_with_hits": sum(bool(r[mode]["top_k"]) for r in rows if not r["gold_count"]),
                "queries_with_lost_seed": sum(bool(r[mode]["seeds_lost_after_expansion"]) for r in rows),
                "p95_ms": observed[ceil(len(observed) * 0.95) - 1],
            }
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("index", "compare", "validate"))
    parser.add_argument("--scope", choices=("development", "full"), default="development")
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--model-cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "data/p0-index")
    parser.add_argument("--output", type=Path, default=ROOT / "evals/results")
    args = parser.parse_args()
    if args.command == "validate":
        validate_cases(args.corpus)
        return
    env = environment()
    baseline_service()
    files = list_corpus(args.corpus, args.scope)
    if args.command == "index":
        index_corpus(args, files)
    else:
        compare(args, files, env)


if __name__ == "__main__":
    main()
