"""Exercise the PDF-to-SQLite boundary offline using only generated PDFs."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
import pytest

from backend import parsing
from backend.ingestion import parser_adapter
from backend.ingestion.manifest import build_manifest
from backend.vectors import VectorIndex


class CharacterTokenizer:
    def num_special_tokens_to_add(self, pair=False):
        return 2

    def __call__(self, text, **kwargs):
        return {"offset_mapping": [(i, i + 1) for i in range(len(text))]}


@pytest.fixture
def index(tmp_path):
    # Exercise the actual overlapping split without loading a network model.
    vector_index = VectorIndex(tmp_path / "unused", "offline")
    vector_index._embedder = SimpleNamespace(tokenizer=CharacterTokenizer(), max_seq_length=64)
    return vector_index


def pdf_bytes(*texts, font=None):
    with pymupdf.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            if font:
                page.insert_font(fontname="vn", fontfile=font)
            if text:
                page.insert_text((50, 70), text, fontname="vn" if font else "helv")
        return pdf.tobytes()


def register(root, files):
    path = root / "corpus.zip"
    with ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    summary = build_manifest(path, root)
    assert summary["rejected"] == 0
    db = sqlite3.connect(root / "ingestion/ingestion.sqlite3")
    db.row_factory = sqlite3.Row
    return closing(db)


def assert_queued(db, filename, *, pages=None):
    file = db.execute("SELECT * FROM source_files WHERE filename = ?", (filename,)).fetchone()
    assert file["parse_status"] == "error"
    assert file["review_status"] == "draft"
    key = (file["file_id"],)
    errors = db.execute("SELECT page, reason FROM page_errors WHERE file_id = ?", key).fetchall()
    assert errors and all(e["reason"].strip() for e in errors)
    if pages is not None:
        assert sorted(e["page"] for e in errors) == pages
    assert not db.execute("SELECT 1 FROM raw_chunks WHERE file_id = ?", key).fetchone()
    assert not db.execute("""
        SELECT 1 FROM token_chunks t LEFT JOIN raw_chunks r ON t.raw_id = r.raw_id
        WHERE r.raw_id IS NULL
    """).fetchone()


def test_pages_raw_chunks_context_and_children_match_original_pdf(tmp_path, vietnamese_font, index):
    content = pdf_bytes(
        "Điều 3. Phạm vi\n1. Hồ sơ bao gồm\na) Giấy xác nhận",
        "Nội dung kiểm tra trích xuất phải được giữ nguyên từng ký tự.\n" * 16
        + "b) Văn bản khác\n2. Bổ sung khi cần",
        font=vietnamese_font,
    )
    with register(tmp_path, {"law.pdf": content, "copy.pdf": content}) as db:
        source = db.execute("SELECT * FROM source_files").fetchone()
        path = tmp_path / source["storage_key"]
        with pymupdf.open(stream=content, filetype="pdf") as original:
            pages = {i: p.get_text("text", sort=True) for i, p in enumerate(original, 1)}
        _, expected = parsing.extract_chunks(path)
        contexts = parsing.build_contexts(expected)
        # Fixture must contain overlapping raw spans and a point continued across pages.
        assert any(a["page"] == b["page"] and a["end_char"] > b["start_char"]
                   for a, b in zip(expected, expected[1:]))
        assert any(c["page"] == 2 and c["point"] == "a" and "Hồ sơ" in context
                   for c, context in zip(expected, contexts))

        for _ in range(2):
            assert isinstance(parser_adapter.parse_corpus(tmp_path, index), dict)
            assert path.read_bytes() == content
            status, = db.execute("SELECT parse_status, review_status FROM source_files").fetchall()
            assert tuple(status) == ("parsed", "draft")
            assert not db.execute("SELECT 1 FROM page_errors").fetchone()
            stored_pages = db.execute("SELECT page, text FROM pages ORDER BY page").fetchall()
            assert [tuple(row) for row in stored_pages] == list(pages.items())
            raw = db.execute("SELECT * FROM raw_chunks ORDER BY chunk_index").fetchall()
            assert len(raw) == len(expected) == len({row["raw_id"] for row in raw})
            assert len({row["chunk_index"] for row in raw}) == len(raw)
            fields = ("page", "text", "start_char", "end_char", "article", "clause", "point", "paragraph_id")
            for row, reference, context in zip(raw, expected, contexts):
                assert row["file_id"] == source["file_id"]
                assert all(row[k] == reference[k] for k in fields)
                assert row["context"] == context
                assert row["text"] == pages[row["page"]][row["start_char"]:row["end_char"]]

            parents = [{**chunk, "raw_id": row["raw_id"]} for chunk, row in zip(expected, raw)]
            parts = index.prepare_chunks(parents)
            assert len(parts) > len(raw)
            stored = db.execute("""
                SELECT t.raw_id, t.start_char, t.end_char, t.text
                FROM token_chunks t JOIN raw_chunks r ON t.raw_id = r.raw_id
                ORDER BY r.chunk_index, t.part_index
            """).fetchall()
            assert [tuple(row) for row in stored] == [
                (p["raw_id"], p["start_char"], p["end_char"], p["text"]) for p in parts
            ]
            assert db.execute("SELECT count(*) FROM token_chunks").fetchone()[0] == len(parts)


def test_blank_pages_are_all_queued_and_other_documents_are_parsed(tmp_path, index):
    inputs = {
        "partial.pdf": pdf_bytes("Read this.", "", "Still readable.", ""),
        "healthy.pdf": pdf_bytes("Separate source."),
    }
    with register(tmp_path, inputs) as db:
        with db:
            db.execute("UPDATE source_files SET review_status='approved' WHERE filename='healthy.pdf'")
        for _ in range(2):
            parser_adapter.parse_corpus(tmp_path, index)
            assert_queued(db, "partial.pdf", pages=[2, 4])
            healthy = db.execute("SELECT * FROM source_files WHERE filename='healthy.pdf'").fetchone()
            assert healthy["parse_status"] == "parsed" and healthy["review_status"] == "approved"
            assert db.execute("SELECT count(*) FROM raw_chunks").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM page_errors").fetchone()[0] == 2


@pytest.mark.parametrize("failure", ["missing", "changed"])
def test_missing_or_replaced_source_is_queued_then_recoverable(tmp_path, index, failure):
    original = pdf_bytes("Original.")
    with register(tmp_path, {"law.pdf": original}) as db:
        path = tmp_path / db.execute("SELECT storage_key FROM source_files").fetchone()[0]
        if failure == "missing":
            path.unlink()
        else:
            path.write_bytes(pdf_bytes("Replaced."))
        parser_adapter.parse_corpus(tmp_path, index)
        assert_queued(db, "law.pdf")

        path.write_bytes(original)
        parser_adapter.parse_corpus(tmp_path, index)
        assert not db.execute("SELECT 1 FROM page_errors").fetchone()
        assert db.execute("SELECT parse_status FROM source_files").fetchone()[0] == "parsed"
        assert db.execute("SELECT text FROM raw_chunks").fetchone()[0] == "Original."


def test_raw_text_mismatch_is_rejected_on_its_pdf_page(tmp_path, index, monkeypatch):
    original_extract = parsing.extract_chunks

    def damaged_extract(*args, **kwargs):
        pages, chunks = original_extract(*args, **kwargs)
        chunks[-1]["start_char"] += 1
        return pages, chunks

    monkeypatch.setattr(parsing, "extract_chunks", damaged_extract)
    if hasattr(parser_adapter, "extract_chunks"):
        monkeypatch.setattr(parser_adapter, "extract_chunks", damaged_extract)
    with register(tmp_path, {"law.pdf": pdf_bytes("First.", "Second.")}) as db:
        parser_adapter.parse_corpus(tmp_path, index)
        assert_queued(db, "law.pdf", pages=[2])


@pytest.mark.parametrize("fault", ["wrong-text", "wrong-parent", "missing-child"])
def test_broken_token_mapping_is_not_published(tmp_path, index, monkeypatch, fault):
    split = index.prepare_chunks

    def damaged_split(chunks):
        parts = [dict(part) for part in split(chunks)]
        if fault == "wrong-text":
            parts[-1]["text"] = "Unrelated text."
        elif fault == "wrong-parent":
            parts[-1]["raw_id"] = "unknown-parent"
        else:
            parts.pop()
        return parts

    monkeypatch.setattr(index, "prepare_chunks", damaged_split)
    with register(tmp_path, {"law.pdf": pdf_bytes("First.", "Second.")}) as db:
        parser_adapter.parse_corpus(tmp_path, index)
        assert_queued(db, "law.pdf")


def test_missing_middle_part_of_a_raw_chunk_is_queued(tmp_path, index, monkeypatch):
    split = index.prepare_chunks

    def incomplete_split(chunks):
        parts = split(chunks)
        assert len(parts) >= 3
        parts.pop(1)
        assert chunks[0]["text"][parts[0]["end_char"]:parts[1]["start_char"]].strip()
        return parts

    monkeypatch.setattr(index, "prepare_chunks", incomplete_split)
    content = pdf_bytes("Original long sentence. " * 4 + "\n" + "Continuation of the same paragraph. " * 2)
    with register(tmp_path, {"law.pdf": content}) as db:
        parser_adapter.parse_corpus(tmp_path, index)
        assert_queued(db, "law.pdf", pages=[1])


def test_source_replaced_after_verification_cannot_be_published(tmp_path, index, monkeypatch):
    original = pdf_bytes("Original.")
    replacement = pdf_bytes("Replaced.")
    read_pages = parser_adapter._read_pages
    observed = []
    with register(tmp_path, {"law.pdf": original}) as db:
        path = tmp_path / db.execute("SELECT storage_key FROM source_files").fetchone()[0]

        def replace_then_read(snapshot, expected):
            path.write_bytes(replacement)
            texts = read_pages(snapshot, expected)
            observed.append(texts[1].strip())
            return texts

        monkeypatch.setattr(parser_adapter, "_read_pages", replace_then_read)
        parser_adapter.parse_corpus(tmp_path, index)
        assert observed == ["Original."]
        assert path.read_bytes() == replacement
        assert_queued(db, "law.pdf", pages=[0])
        assert not db.execute("SELECT 1 FROM pages").fetchone()


def test_summary_excludes_pages_chunks_and_errors_of_other_scopes(tmp_path, index):
    files = {
        "law.pdf": pdf_bytes("Legal."),
        "other.pdf": pdf_bytes("Other.", "Second page."),
        "blank.pdf": pdf_bytes(""),
    }
    with register(tmp_path, files) as db:
        initial = parser_adapter.parse_corpus(tmp_path, index)
        assert initial["parsed"] == 2 and initial["page_errors"] == 1
        with db:
            db.execute("UPDATE source_files SET scope='private' WHERE filename != 'law.pdf'")

        summary = parser_adapter.parse_corpus(tmp_path, index)
        for metric in ("files", "parsed", "pages", "raw_chunks", "token_chunks"):
            assert summary[metric] == 1, metric
        assert summary["page_errors"] == 0
        # Other scopes must remain intact even when they are excluded from this run.
        for table in ("pages", "raw_chunks", "token_chunks", "page_errors"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == initial[table]


@pytest.mark.parametrize("name", [
    "ingestion.lock", "ingestion.sqlite3-wal", "ingestion.sqlite3-shm", "ingestion.sqlite3-journal",
])
def test_registry_rejects_symlinked_lock_and_sqlite_sidecars(tmp_path, index, name):
    with register(tmp_path, {"law.pdf": pdf_bytes("Original.")}):
        pass
    sentinel = tmp_path / "unrelated"
    sentinel.write_bytes(b"must remain intact")
    link = tmp_path / "ingestion" / name
    link.unlink(missing_ok=True)
    link.symlink_to(sentinel)
    with pytest.raises(ValueError, match="symlink"):
        parser_adapter.parse_corpus(tmp_path, index)
    assert link.is_symlink()
    assert sentinel.read_bytes() == b"must remain intact"
