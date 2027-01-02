"""Exercise comparisons against generated PDFs and two isolated SQLite indexes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import Barrier
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.ingestion.comparison import _review_db, create_comparison_app
from backend.ingestion.manifest import build_manifest
from backend.ingestion.parser_adapter import parse_corpus
from backend.ingestion.structure_store import build_index


LOCAL = {"X-Review": "local"}
HEADER = "CÔNG BÁO/Số 559 + 560/Ngày "
TOKENIZER = SimpleNamespace(encode=lambda text, add_special_tokens=False: text.split())


def test_review_storage_refuses_hardlink_to_source(corpus):
    path = corpus.structural.with_name("comparisons.sqlite3")
    path.hardlink_to(corpus.original)
    with pytest.raises(ValueError, match="Unsafe review"):
        create_comparison_app(corpus.root)


def test_journal_can_disappear_during_review_storage_check(tmp_path, monkeypatch):
    db = tmp_path / "reviews.sqlite3"
    journal = db.with_name(db.name + "-journal")
    journal.touch()
    stat = Path.stat

    def commit_during_stat(path, *args, **kwargs):
        result = stat(path, *args, **kwargs)
        if path == journal and kwargs.get("follow_symlinks", True):
            journal.unlink()
        return result

    monkeypatch.setattr(Path, "stat", commit_during_stat)
    with _review_db(db) as connection:
        assert connection.execute("SELECT 1").fetchone()[0] == 1


@pytest.fixture
def corpus(tmp_path, vietnamese_font, request):
    # Some fonts expose a hyphen as U+00AD during PDF extraction.
    heading = HEADER + getattr(request, "param", "17/7/2019")
    with pymupdf.open() as pdf:
        for text in (f"12    {heading}\nĐiều 2. Hồ sơ\n1. Đăng ký",
                     f"{heading}    13\ntại cơ quan.\n2. Bổ sung hồ sơ."):
            page = pdf.new_page()
            page.insert_font(fontname="vn", fontfile=vietnamese_font)
            page.insert_text((50, 70), text, fontname="vn")
        content = pdf.tobytes()
    with ZipFile(tmp_path / "input.zip", "w") as archive:
        archive.writestr("sample.pdf", content)
    build_manifest(tmp_path / "input.zip", tmp_path)
    parse_corpus(tmp_path, SimpleNamespace(prepare_chunks=lambda chunks: chunks))
    build_index(tmp_path, TOKENIZER)
    original = tmp_path / "ingestion/ingestion.sqlite3"
    with closing(sqlite3.connect(original)) as db:
        fid, key = db.execute("SELECT file_id,storage_key FROM source_files").fetchone()
    return SimpleNamespace(root=tmp_path, original=original, source=tmp_path / key,
                           structural=tmp_path / "chunking/structure.sqlite3", fid=fid,
                           content=content, endpoint=f"/api/pages/{fid}/1")


def decision(snapshot, revision=0, verdict="v2", note="Đọc đủ câu"):
    return dict(snapshot=snapshot, revision=revision, verdict=verdict, note=note)


@pytest.mark.parametrize("corpus", ["17-7-2019", "17/7/2019"], indirect=True)
def test_same_pdf_page_different_boundaries_and_exact_highlights(corpus):
    with TestClient(create_comparison_app(corpus.root)) as client, \
            pymupdf.open(stream=corpus.content, filetype="pdf") as pdf:
        library = client.get("/api/library").json()
        assert library["files"] == [dict(file_id=corpus.fid, filename="sample.pdf", page_count=2)]
        assert sorted(row["page"] for row in library["sample"]) == [1, 2]
        assert client.get("/api/library").json()["sample"] == library["sample"]
        texts = {n: page.get_text("text", sort=True) for n, page in enumerate(pdf, 1)}
        joined = []
        for n, phrase in [(1, "Đăng ký"), (2, "tại cơ quan.")]:
            url = f"/api/pages/{corpus.fid}/{n}"
            image = client.get(url + "/image")
            assert image.headers["content-type"] == "image/png"
            assert image.content.startswith(b"\x89PNG")
            result = client.get(url).json()
            assert result["snapshot"] == library["snapshot"]
            assert result["review"]["verdict"] == "pending"
            assert any("CÔNG BÁO" in row["text"] for row in result["v1"])
            assert all(row["page"] == n and row["parts"] >= 1 for row in result["v1"])
            assert all("CÔNG BÁO" not in row["text"] for row in result["v2"])
            omitted, = result["omitted"]
            assert omitted["reason"] == "gazette"
            assert omitted["text"] == texts[n][omitted["start_char"]:omitted["end_char"]]
            for row in result["v1"] + result["v2"]:
                spans = row["spans"]
                assert any(span["page"] == n for span in spans)
                assert row["text"] == "\n".join(
                    texts[s["page"]][s["start_char"]:s["end_char"]] for s in spans)
            selected, = [row for row in result["v2"] if phrase in row["text"]]
            joined.append(selected["id"])
            assert (selected["article"], selected["clause"]) == ("Điều 2", "1")
            assert [s["page"] for s in selected["spans"]] == [1, 2]
            page = pdf[n-1]
            hit, = page.search_for(phrase)
            x, y = (hit.x0 + hit.x1) / (2*page.rect.width), (hit.y0 + hit.y1) / (2*page.rect.height)
            assert any(a <= x <= a+w and b <= y <= b+h for a, b, w, h in selected["boxes"])
        assert joined[0] == joined[1]


def test_revision_conflicts_and_export_never_mutate_either_index(corpus):
    before = [p.read_bytes() for p in (corpus.original, corpus.structural)]
    url = corpus.endpoint
    for_version = create_comparison_app(corpus.root)
    with TestClient(for_version) as client:
        snapshot = client.get(url).json()["snapshot"]
        assert client.get("/api/export").json() == []
        assert client.put(url, json=decision(snapshot)).status_code == 403
        assert client.put(url, headers=LOCAL, json=decision("stale")).status_code == 409
        assert client.put(url, headers=LOCAL, json=decision(snapshot)).json()["revision"] == 1
        assert client.put(url, headers=LOCAL, json=decision(snapshot, verdict="v1")).status_code == 409
    with TestClient(create_comparison_app(corpus.root)) as client:
        review = client.get(url).json()["review"]
        assert review["note"] == "Đọc đủ câu" and review["verdict"] == "v2"
        assert client.get("/api/library").json()["reviews"] == [review]
        export = client.get("/api/export")
        assert "attachment" in export.headers["content-disposition"]
        row, = export.json()
        assert row == dict(review, filename="sample.pdf", sha256=sha256(corpus.content).hexdigest())
        assert (row["file_id"], row["page"]) == (corpus.fid, 1)
        assert client.get(url[:-1] + "2").json()["review"]["revision"] == 0
        assert client.put(url, headers=LOCAL, json=decision(snapshot, 1, "equal")).status_code == 200
        clear = decision(snapshot, 2, "pending", "")
        assert client.put(url, headers=LOCAL, json=clear).json()["revision"] == 3
        assert client.put(url, headers=LOCAL, json=clear).status_code == 409
        assert client.get("/api/export").json() == []
        assert client.get("/api/library").json()["reviews"] == []
    assert before == [p.read_bytes() for p in (corpus.original, corpus.structural)]
    assert corpus.source.read_bytes() == corpus.content


def test_two_clients_cannot_overwrite_the_same_revision(corpus):
    with TestClient(create_comparison_app(corpus.root)) as client:
        gate = Barrier(2)

        def save(which):
            state = client.get(corpus.endpoint).json()
            body = decision(state["snapshot"], state["review"]["revision"], which)
            gate.wait(timeout=5)
            return client.put(corpus.endpoint, headers=LOCAL, json=body)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(save, ["v1", "v2"]))
        assert sorted(r.status_code for r in attempts) == [200, 409]
        winner = next(r.json()["verdict"] for r in attempts if r.status_code == 200)
        assert client.get("/api/export").json()[0]["verdict"] == winner


def test_invalid_page_or_modified_pdf_cannot_be_reviewed(corpus):
    with TestClient(create_comparison_app(corpus.root)) as client:
        body = decision(client.get("/api/library").json()["snapshot"])
        for page in [0, 3]:
            url = f"/api/pages/{corpus.fid}/{page}"
            assert client.get(url).status_code == 404
            assert client.get(url + "/image").status_code == 404
            assert client.put(url, json=body, headers=LOCAL).status_code == 404
        corpus.source.write_bytes(b"replacement")
        assert client.get(corpus.endpoint).status_code == 409
        assert client.get(corpus.endpoint + "/image").status_code == 409
        assert client.put(corpus.endpoint, json=body, headers=LOCAL).status_code == 409
        assert client.get("/api/export").json() == []


def test_rebuild_with_other_chunk_boundaries_invalidates_stale_reviews(corpus):
    with TestClient(create_comparison_app(corpus.root)) as client:
        initial = client.get("/api/library").json()["snapshot"]
        assert client.put(corpus.endpoint, headers=LOCAL, json=decision(initial)).status_code == 200
        build_index(corpus.root, TOKENIZER, budget=4)
        assert client.put(corpus.endpoint, headers=LOCAL, json=decision(initial, 1)).status_code == 409
    with TestClient(create_comparison_app(corpus.root)) as client:
        assert client.get("/api/library").json()["snapshot"] != initial
        assert client.put(corpus.endpoint, headers=LOCAL, json=decision(initial)).status_code == 409
        assert client.get("/api/export").json() == []


@pytest.mark.parametrize("target,statement", [
    ("structural", "UPDATE spans SET text='Mismatch' WHERE page=2"),
    ("structural", "UPDATE omitted SET text='Mismatch' WHERE page=1"),
    ("original", "UPDATE raw_chunks SET text='Mismatch' WHERE page=1"),
])
def test_mismatch_even_on_continuation_page_prevents_view_and_save(corpus, target, statement):
    with closing(sqlite3.connect(getattr(corpus, target))) as db, db:
        assert db.execute(statement).rowcount > 0
    with TestClient(create_comparison_app(corpus.root)) as client:
        snapshot = client.get("/api/library").json()["snapshot"]
        assert client.get(corpus.endpoint).status_code == 409
        assert client.put(corpus.endpoint, headers=LOCAL, json=decision(snapshot)).status_code == 409
        assert client.get("/api/export").json() == []


def test_disappearing_index_invalidates_session_without_server_error(corpus):
    with TestClient(create_comparison_app(corpus.root), raise_server_exceptions=False) as client:
        snapshot = client.get("/api/library").json()["snapshot"]
        corpus.structural.rename(corpus.structural.with_suffix(".moved"))
        assert client.get("/api/library").status_code == 409
        assert client.put(corpus.endpoint, headers=LOCAL, json=decision(snapshot)).status_code == 409
