from collections import defaultdict
from math import log2
import sqlite3

import pytest

from evals.compare_chunking import Chunk, Experiment, _load, evaluate, fusion, summarize


def span(start, end, page=1, sha="pdf"):
    return {"sha256": sha, "page": page, "start_char": start, "end_char": end}


def chunk(key, *spans, parent=None):
    return Chunk(key, "source", "search-only", parent, list(spans))


def score(chunks, labels, extras=()):
    return evaluate({"top10": chunks, "expanded": [*chunks, *extras], "search_ms": 1,
                     "total_ms": 2, "context_tokens": 20}, labels)


def test_exact_interval_union_requires_same_page_hash_and_no_gaps():
    labels = [span(3, 14)]
    hits = [chunk("wrong", span(0, 20, sha="wrong")),
            chunk("other", span(0, 20, page=2)),
            chunk("first", span(2, 10), span(11, 16))]
    assert score(hits, labels)["gold_ranks"] == [None]
    complete = score(hits + [chunk("bridge", span(9, 12))], labels)
    assert complete["gold_ranks"] == [4]
    assert complete["hit5"] == [0] and complete["rr10"] == .25
    assert complete["span_ndcg10"] == pytest.approx(1/log2(5))


def test_repeated_hits_do_not_duplicate_credit_and_late_hits_only_count_at_ten():
    labels = [span(10, 20), span(10, 20, page=2)]
    hits = [chunk(str(i), labels[0]) for i in range(5)]
    v1 = score(hits, labels, [chunk("next", labels[1])])
    assert v1["recall5"] == .5 and v1["expanded_hit"] == [0, 1]
    late = score(hits + [chunk("late", labels[1])], labels)
    assert late["recall5"] == .5 and late["gold_ranks"] == [1, 6]
    v2 = score([chunk("complete", *labels)], labels)
    assert v2["span_ndcg10"] == 1
    missing = score(hits, [])
    stats = summarize([{"v1": v1, "v2": v2, "labels": 2},
                       {"v1": missing, "v2": missing, "labels": 0}])
    assert stats["recall5_changes"] == {"better": 1, "same": 0, "worse": 0}
    assert stats["v1"]["recall5"] == .5 and stats["v1"]["unanswerable_with_candidates"] == 1
    assert stats["v1"]["all5"] == 0 and stats["v1"]["all_expanded"] == 1
    assert summarize([{"v1": missing, "v2": missing, "labels": 0}])["v1"]["mrr10"] is None


def test_exact_dense_lexical_fusion_applies_larger_gate_only_to_bm25_hits():
    assert fusion([1, 2], [.51, .6, .71, .2]) == [1, 3]


def test_expansion_restricts_source_and_parent_and_protects_seeds():
    run = Experiment.__new__(Experiment)
    run.tokenizer = lambda texts, **kwargs: {"length": [1500] * len(texts)}
    run.parents = defaultdict(list, {("pdf", "parent"): [0, 3, 4]})
    run.chunks = [chunk("0", span(0, 10), parent="parent"), chunk("1", span(0, 10, sha="other")),
                  chunk("2", span(10, 15), parent="other"), chunk("3", span(15, 19), parent="parent"),
                  chunk("4", span(19, 24), parent="parent")]
    run.version = "v1"
    assert run.expand([0]) == ([0, 2], 3000)
    run.version = "v2"
    assert run.expand([0]) == ([0, 3], 3000)
    assert run.expand([0, 4]) == ([0, 4], 3000)


def test_structured_reader_rejects_bad_span_or_assembled_text():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE pages(file_id, page, text);
        INSERT INTO pages VALUES (1, 1, 'one'), (1, 2, 'two');
        CREATE TABLE chunks(chunk_id, file_id, chunk_index, text, context, parent_id);
        INSERT INTO chunks VALUES ('id', 1, 0, 'one'||char(10)||'two', 'ctx', 'parent');
        CREATE TABLE spans(chunk_id, seq, page, start_char, end_char, text);
        INSERT INTO spans VALUES ('id', 1, 2, 0, 3, 'two'), ('id', 0, 1, 0, 3, 'one');
    """)
    source = {"file_id": 1, "filename": "example.pdf", "sha256": "pdf"}
    row, = _load(db, "v2", db, source)
    assert row.spans == [span(0, 3), span(0, 3, page=2)]
    db.execute("UPDATE chunks SET text='changed'")
    with pytest.raises(ValueError, match="Text differs"):
        list(_load(db, "v2", db, source))
    db.execute("UPDATE spans SET start_char=1")
    with pytest.raises(ValueError, match="Wrong source span"):
        list(_load(db, "v2", db, source))
    db.close()
