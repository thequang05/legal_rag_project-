"""Offline checks of the local reviewer against generated PDF sources."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pymupdf
import pytest

from backend.ingestion.manifest import build_manifest
from backend.ingestion.parser_adapter import parse_corpus
from backend.ingestion.review import create_review_app


LOCAL = {"X-Review": "local"}
INDEX = SimpleNamespace(prepare_chunks=lambda chunks: chunks)


def pdf_bytes(*texts, font=None):
    with pymupdf.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            if font:
                page.insert_font(fontname="vn", fontfile=font)
            if text:
                page.insert_text((50, 70), text, fontname="vn" if font else "helv")
        return pdf.tobytes()


def build_app(root, content):
    archive = root / "corpus.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("law.pdf", content)
        z.writestr("empty.pdf", pdf_bytes(""))
    assert build_manifest(archive, root)["rejected"] == 0
    assert parse_corpus(root, INDEX)["parsed"] == 1
    return create_review_app(root)


@pytest.fixture
def review(tmp_path):
    app = build_app(tmp_path, pdf_bytes("Source.", "Other sentence."))
    with TestClient(app) as client, closing(sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3")) as db:
        key = db.execute("SELECT raw_id FROM raw_chunks WHERE page=1").fetchone()[0]
        yield client, db, f"/api/chunks/{key}"


def test_decision_survives_reparse_and_clear_invalidates_old_revisions(review, tmp_path):
    client, db, url = review
    detail = client.get(url).json()
    assert (detail["verdict"], detail["note"], detail["revision"]) == ("pending", "", 0)
    assert detail["match"] and detail["parts"][0]["text"] == detail["text"] == "Source."
    preview = client.get(url + "/page")
    assert preview.headers["content-type"] == "image/png"
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")
    decision = {"verdict": "pass", "note": "Đã đối chiếu"}
    assert client.put(url, json=decision).status_code == 403
    response = client.put(url, headers=LOCAL, json=decision)
    assert response.status_code == 200 and response.json()["revision"] == 1

    parse_corpus(tmp_path, INDEX)
    saved = client.get(url).json()
    assert (saved["verdict"], saved["note"], saved["revision"]) == ("pass", decision["note"], 1)
    exported, = client.get("/api/export").json()
    for key in ("raw_id", "sha256", "page", "text", "start_char", "end_char", "verdict", "note"):
        assert exported[key] == saved[key]
    clear = {"verdict": "pending", "note": "", "revision": saved["revision"]}
    assert client.put(url, headers=LOCAL, json=clear).json()["revision"] == 2
    assert client.get("/api/export").json() == []
    for revision in (0, 1):
        stale = dict(decision, revision=revision)
        assert client.put(url, headers=LOCAL, json=stale).status_code == 409
    cleared = client.get(url).json()
    assert (cleared["verdict"], cleared["note"], cleared["revision"]) == ("pending", "", 2)
    assert db.execute("SELECT DISTINCT review_status FROM source_files").fetchall() == [("draft",)]


def test_filter_reviews_and_list_unreadable_pages(review):
    client, _, url = review
    decision = {"verdict": "fail", "note": "Thiếu chữ", "revision": 0}
    assert client.put(url, headers=LOCAL, json=decision).status_code == 200
    listing = client.get("/api/chunks", params={"status": "fail", "q": "SOURCE"}).json()
    assert listing["total"] == 1 and listing["items"][0]["note"] == decision["note"]
    assert listing["counts"]["fail"] == listing["counts"]["pending"] == 1
    assert client.get("/api/chunks?status=pass").json()["total"] == 0
    assert client.get("/api/chunks?status=pending&q=LAW.PDF").json()["items"][0]["page"] == 2
    assert client.get("/api/chunks?status=fail&q=other").json()["total"] == 0
    assert listing["errors"] == 1
    error, = client.get("/api/errors").json()
    assert error["filename"] == "empty.pdf" and error["page"] == 1 and error["reason"]


def test_sample_is_repeatable_and_all_scope_can_page_past_sample(tmp_path):
    app = build_app(tmp_path, pdf_bytes(*(f"Paragraph {n}." for n in range(51))))
    with TestClient(app) as client:
        first = client.get("/api/chunks").json()
        assert first["total"] == len(first["items"]) == 50
        assert first["items"] == client.get("/api/chunks?scope=sample").json()["items"]
        last = client.get("/api/chunks?scope=all&offset=50").json()
        assert last["total"] == 51 and len(last["items"]) == 1
        assert last["items"][0]["page"] == 51


def test_repeated_text_highlight_uses_selected_occurrence(tmp_path, vietnamese_font):
    phrase = "1. Lặp lại"
    content = pdf_bytes(f"Điều 1. Phạm vi\n{phrase}\n{phrase}", font=vietnamese_font)
    app = build_app(tmp_path, content)
    with TestClient(app) as client, pymupdf.open(stream=content, filetype="pdf") as pdf:
        page = pdf[0]
        hits = page.search_for(phrase)
        rows = client.get("/api/chunks?scope=all").json()["items"]
        matches = [r for r in rows if r["excerpt"] == phrase]
        assert len(matches) == len(hits) == 2
        for row, expected in zip(matches, hits):
            detail = client.get("/api/chunks/" + row["raw_id"]).json()
            assert detail["match"]
            (x, y, width, height), = detail["boxes"]
            assert 0 <= x < x + width <= 1 and 0 <= y < y + height <= 1
            assert expected.contains(pymupdf.Point((x + width/2) * page.rect.width,
                                                   (y + height/2) * page.rect.height))


def test_cannot_pass_text_that_no_longer_matches_the_pdf(review):
    client, db, url = review
    with db:
        db.execute("UPDATE raw_chunks SET text='Edited.' WHERE page=1")
    detail = client.get(url).json()
    assert not detail["match"] and not detail["boxes"]
    decision = {"verdict": "pass", "revision": detail["revision"]}
    assert client.put(url, headers=LOCAL, json=decision).status_code == 409
    assert client.get("/api/export").json() == []
    assert client.get(url).json()["revision"] == 0


@pytest.mark.parametrize("page", [0, 3])
@pytest.mark.parametrize("suffix", ["", "/page"])
def test_invalid_pdf_page_is_a_conflict(review, page, suffix):
    client, db, url = review
    with db:
        db.execute("UPDATE raw_chunks SET page=? WHERE page=1", (page,))
    assert client.get(url + suffix).status_code == 409


def test_concurrent_tabs_can_only_save_once_at_same_revision(review):
    client, _, url = review
    barrier = Barrier(2)

    def save(verdict):
        revision = client.get(url).json()["revision"]
        barrier.wait(timeout=5)
        return client.put(url, headers=LOCAL, json={"verdict": verdict, "revision": revision})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ["pass", "fail"]))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json()["verdict"] for r in results if r.status_code == 200)
    detail = client.get(url).json()
    assert detail["revision"] == 1 and detail["verdict"] == winner


def test_offset_is_limited_to_sqlite_integer_range(review):
    client, _, _ = review
    assert client.get("/api/chunks", params={"offset": 2**63}).status_code == 422
    assert client.get("/api/chunks", params={"offset": 2**63 - 1}).status_code == 200


def test_existing_note_survives_revision_upgrade(review, tmp_path):
    _, db, url = review
    with db:
        db.execute("ALTER TABLE chunk_reviews DROP COLUMN revision")
        db.execute("INSERT INTO chunk_reviews(raw_id,verdict,note) VALUES(?, 'fail', 'Check text')",
                   (url.rsplit('/', 1)[1],))
    with TestClient(create_review_app(tmp_path)) as client:
        item = client.get(url).json()
        assert (item["revision"], item["note"], item["verdict"]) == (1, "Check text", "fail")
