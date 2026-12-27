from hashlib import sha256
from pathlib import Path

import pytest

from evals.run_retrieval import CONFIG
from test_api import stack, upload, wait_status


def test_parser_matches_frozen_baseline():
    path = Path(__file__).resolve().parents[1] / "backend/parsing.py"
    assert sha256(path.read_bytes()).hexdigest() == CONFIG["parser"]["sha256"]


@pytest.mark.parametrize(
    ("dense", "bm25", "expected"),
    [(True, False, False), (False, True, True), (True, True, True)],
    ids=["dense-only", "bm25-only", "both-channels"],
)
def test_search_applies_keyword_margin_even_when_also_in_dense(stack, monkeypatch, dense, bm25, expected):
    client, service, _ = stack
    document_id = upload(client).json()["document"]["id"]
    wait_status(client, document_id)
    chunk = service.registry.all_chunks(document_id)[0]
    chunk_id = chunk["chunk_id"]
    monkeypatch.setattr(service.index, "search", lambda *_: [{**chunk, "distance": 0.6}] if dense else [])
    monkeypatch.setattr(service.lexical, "search", lambda *_: [chunk_id] if bm25 else [])
    monkeypatch.setattr(service.index, "distances", lambda _, ids: {cid: 0.6 for cid in ids})
    response = client.post("/search", json={"question": "capital", "max_distance": 0.5})
    assert response.status_code == 200
    sources = response.json()["sources"]
    assert [s["chunk_id"] for s in sources] == ([chunk_id] if expected else [])


def expansion_fixture(service, monkeypatch, cost):
    documents = ["a", "b", "c", "z"]
    chunks = {
        (doc, i): {
            "chunk_id": f"{doc}:{i}", "document_id": doc, "distance": 0.3,
            "article": "Điều 1", "clause": "1", "point": "", "page": i + 1,
            "text": f"{doc} chunk {i}", "start_char": 0, "end_char": len(f"{doc} chunk {i}"),
        }
        for doc in documents for i in range(25)
    }
    monkeypatch.setattr(service.registry, "chunk_range", lambda doc, start, end: [
        chunks[doc, i].copy() for i in range(max(0, start), min(end, 25))
    ])
    monkeypatch.setattr(service, "evidence", lambda doc, chunk_id: chunks[doc, int(chunk_id.rsplit(":", 1)[1])].copy())
    monkeypatch.setattr(service.index, "context_token_counts", lambda texts: [cost] * len(texts))
    return [chunks[doc, 12].copy() for doc in reversed(documents)]


def test_expansion_keeps_all_ranked_seeds_under_evidence_cap(stack, monkeypatch):
    _, service, _ = stack
    seeds = expansion_fixture(service, monkeypatch, cost=1)
    expanded = service._expand(seeds)
    ids = {c["chunk_id"] for c in expanded}
    assert len(expanded) == 60
    assert {seed["chunk_id"] for seed in seeds} <= ids
    assert [c["citation_id"] for c in expanded] == [str(i) for i in range(1, 61)]


def test_expansion_spends_token_budget_on_ranked_neighbors_after_seeds(stack, monkeypatch):
    _, service, _ = stack
    seeds = expansion_fixture(service, monkeypatch, cost=10)
    monkeypatch.setattr(service, "EXPAND_TOKEN_BUDGET", 60)
    expanded = service._expand(seeds)
    assert {c["chunk_id"] for c in expanded} == {"a:12", "b:12", "c:12", "z:11", "z:12", "z:13"}


def test_expansion_does_not_drop_seeds_that_fill_the_budget(stack, monkeypatch):
    _, service, _ = stack
    seeds = expansion_fixture(service, monkeypatch, cost=10)
    monkeypatch.setattr(service, "EXPAND_TOKEN_BUDGET", 40)
    expanded = service._expand(seeds)
    assert {c["chunk_id"] for c in expanded} == {s["chunk_id"] for s in seeds}


def test_expansion_does_not_mutate_original_seed_when_merging(stack, monkeypatch):
    _, service, _ = stack
    base = {"document_id": "a", "page": 1, "article": "Điều 1", "clause": "1", "point": "", "distance": 0.3}
    seed = {**base, "chunk_id": "a:0", "text": "alpha beta", "start_char": 0, "end_char": 10}
    neighbor = {**base, "chunk_id": "a:1", "text": "beta gamma", "start_char": 6, "end_char": 16}
    monkeypatch.setattr(service.registry, "chunk_range", lambda *_: [seed, neighbor])
    monkeypatch.setattr(service, "evidence", lambda *_: neighbor)
    expanded = service._expand([seed])
    assert [s["text"] for s in expanded] == ["alpha beta gamma"]
    assert seed["text"] == "alpha beta"
    assert seed["end_char"] == 10
