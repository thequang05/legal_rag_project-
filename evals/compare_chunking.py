"""Paired, offline chunk retrieval experiment. Run with python -m evals.compare_chunking."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sqlite3
from statistics import mean
from time import perf_counter
from types import SimpleNamespace

from backend.lexical import LexicalIndex, terms
from backend.parsing import build_contexts
from backend.rerank import Reranker
from backend.service import DocumentService
from backend.vectors import VectorIndex
from evals.run_retrieval import (
    CASES, CONFIG, DEFAULT_CACHE, DEFAULT_CORPUS, ROOT, covers, digest, environment,
    list_corpus, local_model, validate_cases, write_json,
)


PARAMS = CONFIG["retrieval"]
POOL = max(PARAMS["top_k"] * PARAMS["candidate_pool_factor"], PARAMS["candidate_pool_min"])


@dataclass
class Chunk:
    key: str
    text: str
    context: str
    parent: str | None
    spans: list[dict]


def _load(db, version, sources, file):
    file_id = file["file_id"]
    pages = dict(sources.execute("SELECT page,text FROM pages WHERE file_id=?", (file_id,)))
    if version == "v1":
        rows = [dict(r) for r in sources.execute("""
            SELECT r.article,r.clause,r.point,r.page,t.text,t.start_char,t.end_char,
                   t.raw_id || ':' || t.part_index AS chunk_id
            FROM raw_chunks r JOIN token_chunks t USING(raw_id)
            WHERE r.file_id=? ORDER BY r.chunk_index,t.part_index""", (file_id,))]
        for row, context in zip(rows, build_contexts(rows), strict=True):
            row.update(context=context, parent_id=None)
    else:
        rows = db.execute("""
            SELECT c.chunk_id,c.text,c.context,c.parent_id
            FROM chunks c WHERE c.file_id=? ORDER BY c.chunk_index""", (file_id,)).fetchall()
    if not rows:
        raise ValueError(f"Missing {version} chunks for {file['filename']}")
    spans = defaultdict(list)
    fragments = rows if version == "v1" else db.execute("""
        SELECT s.* FROM chunks c JOIN spans s USING(chunk_id)
        WHERE c.file_id=? ORDER BY c.chunk_index,s.seq""", (file_id,))
    for fragment in fragments:
        p, a, b = (fragment[k] for k in ("page", "start_char", "end_char"))
        if p not in pages or not 0 <= a < b <= len(pages[p]) or pages[p][a:b] != fragment["text"]:
            raise ValueError(f"Wrong source span for {file['filename']} page {p}")
        spans[fragment["chunk_id"]].append(
            {"sha256": file["sha256"], "page": p, "start_char": a, "end_char": b})
    for row in rows:
        key = row["chunk_id"]
        if not spans[key]:
            raise ValueError(f"Unmapped {version} chunk {key}")
        source = "\n".join(pages[s["page"]][s["start_char"]:s["end_char"]] for s in spans[key])
        if source != row["text"]:
            raise ValueError(f"Text differs from {version} source spans: {key}")
        yield Chunk(key, row["text"], row["context"] or "", row["parent_id"], spans[key])


def readonly(path):
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    return closing(db)


def models(hybrid, rerank):
    import torch
    from transformers import AutoTokenizer

    torch.set_num_threads(CONFIG["torch_threads"])
    device = CONFIG["device"]
    name = local_model(CONFIG["embedding"], DEFAULT_CACHE)
    tok = AutoTokenizer.from_pretrained(name, local_files_only=True)
    index, scorer = None, None
    if rerank:
        from sentence_transformers import CrossEncoder
        spec = CONFIG["reranker"]
        scorer = Reranker(spec["name"], spec["max_length"])
        scorer._model = CrossEncoder(local_model(spec, DEFAULT_CACHE), device=device,
                                     max_length=spec["max_length"], local_files_only=True)
    if hybrid:
        from sentence_transformers import SentenceTransformer
        index = VectorIndex(None, name)
        index._embedder = SentenceTransformer(name, device=device, local_files_only=True)
        if index._embedder.max_seq_length != CONFIG["embedding"]["max_seq_length"]:
            raise ValueError("Unexpected embedding token limit")
    return tok, index, scorer


def fusion(lexical, distances):
    """Exact cosine + BM25; use the same RRF and distance gates as DocumentService."""
    dense = sorted(range(len(distances)), key=lambda i: (distances[i], i))[:POOL]
    scores = Counter()
    for ranking in [dense, lexical]:
        for rank, i in enumerate(ranking):
            scores[i] += 1 / (PARAMS["rrf_k"] + rank)
    selected = []
    for i in sorted(scores, key=lambda k: (-scores[k], k)):
        margin = PARAMS["lexical_distance_margin"] if i in lexical else 0
        if distances[i] <= PARAMS["max_distance"] + margin:
            selected.append(i)
    return selected[:POOL]


class Experiment:
    def __init__(self, version, files, vocab, resources):
        self.version = version
        self.tokenizer, self.encoder, self.reranker = resources
        self.chunks, self.doc_ids = [], []
        self.lexical = LexicalIndex(None)
        self.parents = defaultdict(list)
        snapshot = sha256()
        data = ROOT / "data"
        with (readonly(data / "ingestion/ingestion.sqlite3") as sources,
              readonly(data / "chunking/structure.sqlite3") as db):
            for expected in files:
                file = sources.execute("""SELECT * FROM source_files WHERE scope='legal'
                    AND parse_status='parsed' AND sha256=?""", (expected["sha256"],)).fetchone()
                if not file or file["filename"] != expected["pdf"]:
                    raise ValueError(f"Wrong PDF snapshot for {expected['pdf']}")
                ids, lengths, postings = [], [], defaultdict(list)
                for pos, row in enumerate(_load(db, version, sources, file)):
                    counts = Counter(terms(f"{row.context} {row.text}"))
                    lengths.append(sum(counts.values()))
                    # Retain only postings needed by this fixed query set. No labels enter scoring.
                    for term in counts.keys() & vocab:
                        postings[term].append((pos, counts[term]))
                    i = len(self.chunks)
                    ids.append(i)
                    self.chunks.append(row)
                    if row.parent is not None:
                        self.parents[file["sha256"], row.parent].append(i)
                    snapshot.update(json.dumps([row.key, row.text, row.context, row.spans, row.parent],
                                               ensure_ascii=False).encode())
                self.doc_ids.append(file["sha256"])
                self.lexical._docs[file["sha256"]] = ids, lengths, postings
        self.digest = snapshot.hexdigest()
        if self.encoder:
            import numpy as np
            texts = [self.encoder.with_context(c.context, c.text) for c in self.chunks]
            self.vectors = np.array(self.encoder.embed(texts), dtype=np.float32)

    def expand(self, seeds):
        """Equal allowance: up to four neighbors per seed, same global content token cap."""
        ids = list(seeds)
        for i in seeds:
            item = self.chunks[i]
            doc = item.spans[0]["sha256"]
            if self.version == "v2" and item.parent is not None:
                candidates = self.parents[doc, item.parent]
            else:
                candidates = range(max(0, i - 2), min(len(self.chunks), i + 3))
            neighbors = [j for j in candidates if j != i and self.chunks[j].spans[0]["sha256"] == doc]
            for j in sorted(neighbors, key=lambda n: (abs(n - i), n))[:4]:
                if j not in ids:
                    ids.append(j)
        if not ids:
            return [], 0
        lengths = self.tokenizer([self.chunks[i].text for i in ids], add_special_tokens=False,
                                 truncation=False, return_length=True, verbose=False)["length"]
        selected, cost = [], 0
        for i, size in zip(ids, lengths, strict=True):
            if cost + size <= PARAMS["after_expand_token_budget"] and len(selected) < PARAMS["max_evidence"]:
                selected.append(i)
                cost += size
        if selected[:len(seeds)] != list(seeds):
            raise ValueError("Seeds exceed expansion budget")
        return selected, cost

    def query(self, question):
        start = perf_counter()
        ranking = self.lexical.search(question, self.doc_ids, POOL)
        if self.encoder:
            import numpy as np
            vector = np.array(self.encoder.embed_query(question), dtype=np.float32)
            ranking = fusion(ranking, 1.0 - self.vectors @ vector)
        if self.reranker:
            candidates = [{"i": i, "text": self.chunks[i].text} for i in ranking]
            order = DocumentService._rerank(SimpleNamespace(reranker=self.reranker), question, candidates)
            if self.reranker._failed:
                raise ValueError("Reranking unavailable")
            ranking = [r["i"] for r in order]
        elapsed = perf_counter() - start
        expanded, cost = self.expand(ranking[:5])
        total = perf_counter() - start
        return {
            "search_ms": round(1000 * elapsed, 3), "total_ms": round(1000 * total, 3),
            "context_tokens": cost, "top10": [self.chunks[i] for i in ranking[:10]],
            "expanded": [self.chunks[i] for i in expanded],
        }


def evaluate(result, labels):
    """Per-span binary nDCG. A span gains once, at the prefix that first covers it."""
    top, expanded = result["top10"], result["expanded"]
    ranks = [None] * len(labels)
    prefix = []
    for rank, chunk in enumerate(top[:10], 1):
        prefix.extend(chunk.spans)
        for i, label in enumerate(labels):
            if ranks[i] is None and covers(prefix, label):
                ranks[i] = rank
    hit = [i for i, rank in enumerate(ranks) if rank and rank <= 5]
    spans = [s for c in expanded for s in c.spans]
    after = [i for i, label in enumerate(labels) if covers(spans, label)]
    first = min((r for r in ranks if r), default=None)
    return {
        **result, "top10": [{"id": c.key, "spans": c.spans} for c in top],
        "expanded": [{"id": c.key, "spans": c.spans} for c in expanded],
        "gold_ranks": ranks, "hit5": hit, "expanded_hit": after,
        "recall5": len(hit) / len(labels) if labels else None,
        "rr10": (1/first if first else 0) if labels else None,
        "span_ndcg10": mean(1/math.log2(1+r) if r else 0 for r in ranks) if labels else None,
    }


def summarize(rows):
    scored = [r for r in rows if r["labels"]]
    output = {"questions": len(rows), "answerable": len(scored)}
    for version in ("v1", "v2"):
        answers = [r[version] for r in scored]
        p95 = math.ceil(.95 * len(rows)) - 1
        output[version] = {
            "any5": sum(bool(a["hit5"]) for a in answers),
            "all5": sum(len(r[version]["hit5"]) == r["labels"] for r in scored),
            "all_expanded": sum(len(r[version]["expanded_hit"]) == r["labels"] for r in scored),
            "unanswerable_with_candidates": sum(bool(r[version]["top10"]) for r in rows if not r["labels"]),
            **{name: round(mean(a[k] for a in answers), 6) if answers else None
               for name, k in (("recall5", "recall5"), ("mrr10", "rr10"), ("span_ndcg10", "span_ndcg10"))},
            "mean_tokens": round(mean(r[version]["context_tokens"] for r in rows), 2),
            **{f"p95_{k}": sorted(r[version][k] for r in rows)[p95] for k in ("search_ms", "total_ms")},
        }
    delta = [r["v2"]["recall5"] - r["v1"]["recall5"] for r in scored]
    output["recall5_changes"] = {"better": sum(d > 0 for d in delta), "same": delta.count(0),
                                 "worse": sum(d < 0 for d in delta)}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=["development", "full"], default="full")
    parser.add_argument("--hybrid", action="store_true", help="Add exact cosine retrieval to BM25")
    parser.add_argument("--rerank", action="store_true", help="Apply the backend cross-encoder policy")
    args = parser.parse_args()
    for flag in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ[flag] = "1"
    env = environment()
    if digest(ROOT/"backend/parsing.py") != CONFIG["parser"]["sha256"]:
        raise ValueError("Unexpected parser checksum")
    files = list_corpus(DEFAULT_CORPUS, args.scope)
    cases = validate_cases(DEFAULT_CORPUS)
    if not {e["sha256"] for case in cases for e in case["evidence"]} <= {f["sha256"] for f in files}:
        raise ValueError("Evaluation labels fall outside selected corpus")
    vocab = {term for case in cases for term in terms(case["question"])}
    resources = models(args.hybrid, args.rerank)
    variants = {}
    for version in ("v1", "v2"):
        variants[version] = Experiment(version, files, vocab, resources)
        print(version, len(variants[version].chunks), flush=True)
        variants[version].query(cases[0]["question"])
    rows = []
    for i, case in enumerate(cases):
        labels = case["evidence"]
        row = {"id": case["id"], "group": case["group"], "labels": len(labels)}
        for version in (["v2", "v1"] if i % 2 else ["v1", "v2"]):
            row[version] = evaluate(variants[version].query(case["question"]), labels)
        rows.append(row)
    report = {
        "options": vars(args), "config": CONFIG, "environment": env, "pdfs": len(files),
        "cases_sha256": digest(CASES), "runner_sha256": digest(Path(__file__)),
        "snapshot": {v: {"sha256": run.digest, "chunks": len(run.chunks)} for v, run in variants.items()},
        "all": summarize(rows),
        "groups": {g: summarize([r for r in rows if r["group"] == g]) for g in sorted({r["group"] for r in rows})},
    }
    out = ROOT / "evals/results/chunking"
    out.mkdir(parents=True, exist_ok=True)
    name = args.scope + ("-hybrid" if args.hybrid else "-bm25") + ("-rerank" if args.rerank else "")
    write_json(out / f"{name}.json", report)
    with (out / f"{name}.jsonl").open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(report["all"], indent=2))


if __name__ == "__main__":
    main()
