"""Offline ZIP ingestion tests. All inputs are created here, without reference data."""
from hashlib import sha256
import json
import sqlite3
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pymupdf
import pytest
from filelock import FileLock, Timeout

from backend.ingestion.manifest import InvalidArchive, Limits, build_manifest
from scripts.ingest_corpus import main


def pdf_bytes(*, password=False, pages=1):
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page().insert_text((50, 70), "Legal PDF fixture")
        if password:
            return pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="admin", user_pw="reader")
        return pdf.tobytes()


def write_zip(path, files):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in files:
            archive.writestr(name, content)
    return path


def read_records(root, name="manifest"):
    return [json.loads(line) for line in (root / "ingestion" / f"{name}.jsonl").read_text().splitlines()]


def test_cli_builds_manifest_without_reference_files(tmp_path, capsys):
    root = tmp_path / "data"
    content = pdf_bytes(pages=2)
    path = write_zip(tmp_path / "laws.zip", [("laws/", b""), ("laws/a.PDF", content)])
    digest = sha256(path.read_bytes()).hexdigest()
    assert main([str(path), "--data-dir", str(root), "--expected-sha256", digest]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "archive": "laws.zip", "archive_sha256": digest, "pdf_entries": 1,
        "unique_pdfs": 1, "pages": 2, "bytes": len(content), "duplicates": 0, "rejected": 0,
    }
    row, = read_records(root)
    assert row["filename"] == "laws/a.PDF"
    assert row["sha256"] == sha256(content).hexdigest()
    assert row["archive_sha256"] == digest
    assert row["size_bytes"] == len(content)
    assert row["page_count"] == 2
    assert row["scope"] == "legal" and row["review_status"] == "draft"
    assert row["parse_status"] == "pending"
    assert (root / row["storage_key"]).read_bytes() == content
    assert read_records(root, "rejected") == []


def test_same_bytes_have_one_id_and_preserve_independent_states(tmp_path):
    content = pdf_bytes()
    path = write_zip(tmp_path / "laws.zip", [("b.pdf", content), ("a.pdf", content)])
    stats = build_manifest(path, tmp_path)
    assert stats["unique_pdfs"] == stats["duplicates"] == stats["pages"] == 1
    a, b = read_records(tmp_path)
    assert a["file_id"] == b["file_id"]
    assert {a["filename"], b["filename"]} == {"a.pdf", "b.pdf"}
    assert len(list((tmp_path / "raw/legal").glob("*.pdf"))) == 1
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM source_files").fetchone() == (1,)
        db.execute("UPDATE source_files SET parse_status='parsed'")
    renamed = write_zip(tmp_path / "renamed.zip", [("new-name.pdf", content)])
    build_manifest(renamed, tmp_path)
    row, = read_records(tmp_path)
    assert row["file_id"] == a["file_id"]
    assert row["parse_status"] == "parsed" and row["review_status"] == "draft"
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        db.execute("UPDATE source_files SET review_status='approved'")
    build_manifest(renamed, tmp_path)
    assert read_records(tmp_path)[0]["review_status"] == "approved"


@pytest.mark.parametrize("bad_name", [
    "../outside.pdf", "folder/../../outside.pdf", "/outside.pdf", "C:/outside.pdf",
    r"folder\..\outside.pdf", "nested/report.csv", "tool.exe", "a.pdf:other.pdf",
    "A.PDF", "folder//a.pdf",
])
def test_whole_zip_is_quarantined_before_extraction(tmp_path, bad_name, monkeypatch):
    root = tmp_path / "data"
    path = write_zip(tmp_path / "bad.zip", [("a.pdf", pdf_bytes()), (bad_name, b"invalid")])
    monkeypatch.setattr(ZipFile, "open", lambda *_: pytest.fail("Opened member before completing preflight"))
    with pytest.raises(InvalidArchive):
        build_manifest(path, root)
    assert read_records(root, "rejected")[0]["status"] == "quarantined"
    assert not (root / "ingestion/manifest.jsonl").exists()
    assert not (root / "ingestion/ingestion.sqlite3").exists()
    assert not (root / "raw").exists()
    assert not (tmp_path / "outside.pdf").exists()


def test_zip_symlink_is_quarantined(tmp_path):
    link = ZipInfo("link.pdf")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    path = write_zip(tmp_path / "links.zip", [(link, b"../../target")])
    with pytest.raises(InvalidArchive, match="regular PDF"):
        build_manifest(path, tmp_path)


@pytest.mark.parametrize("limit", [
    Limits(max_archive_bytes=10), Limits(max_members=1),
    Limits(max_pdf_bytes=20), Limits(max_total_bytes=1000),
])
def test_compressed_member_count_pdf_and_total_limits(tmp_path, limit):
    path = write_zip(tmp_path / "laws.zip", [("a.pdf", pdf_bytes()), ("b.pdf", pdf_bytes())])
    with pytest.raises(InvalidArchive, match="limit"):
        build_manifest(path, tmp_path, limits=limit)
    assert not (tmp_path / "raw").exists()


def test_invalid_pdfs_are_reported_and_excluded(tmp_path, capsys):
    root = tmp_path / "data"
    files = [
        ("ok.pdf", pdf_bytes()), ("fake.pdf", b"CSV text"), ("broken.pdf", b"%PDF-1.7\nbad"),
        ("locked.pdf", pdf_bytes(password=True)), ("zero.pdf", b""),
    ]
    path = write_zip(tmp_path / "mixed.zip", files)
    assert main([str(path), "--data-dir", str(root)]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["unique_pdfs"] == 1 and summary["rejected"] == 4
    assert [row["filename"] for row in read_records(root)] == ["ok.pdf"]
    rejected = read_records(root, "rejected")
    assert {row["filename"] for row in rejected} == {name for name, _ in files[1:]}
    assert all(row["reason"] and row["sha256"] for row in rejected)
    assert len(list((root / "raw/legal").glob("*.pdf"))) == 1


def test_pdf_page_limit(tmp_path):
    path = write_zip(tmp_path / "laws.zip", [("long.pdf", pdf_bytes(pages=2))])
    stats = build_manifest(path, tmp_path, limits=Limits(max_pages=1))
    assert stats["rejected"] == 1 and stats["unique_pdfs"] == 0
    assert not (tmp_path / "ingestion/manifest.jsonl").exists()


def test_quarantine_preserves_previous_manifest(tmp_path):
    path = write_zip(tmp_path / "valid.zip", [("a.pdf", pdf_bytes())])
    build_manifest(path, tmp_path)
    before = read_records(tmp_path)
    with pytest.raises(InvalidArchive, match="SHA-256"):
        build_manifest(path, tmp_path, expected_sha256="0" * 64)
    assert read_records(tmp_path) == before
    assert read_records(tmp_path, "rejected")[0]["status"] == "quarantined"
    bad = tmp_path / "invalid.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(SystemExit) as exc:
        main([str(bad), "--data-dir", str(tmp_path)])
    assert exc.value.code == 2
    assert read_records(tmp_path) == before
    assert read_records(tmp_path, "rejected")[0]["archive"] == bad.name


def test_late_crc_error_does_not_publish_earlier_pdf(tmp_path):
    path = tmp_path / "corrupt.zip"
    first, second = pdf_bytes(), pdf_bytes(pages=2)
    with ZipFile(path, "w") as archive:
        archive.writestr("a.pdf", first)
        archive.writestr("b.pdf", second)
    path.write_bytes(path.read_bytes().replace(second, b"!" + second[1:], 1))
    with pytest.raises(InvalidArchive, match="CRC"):
        build_manifest(path, tmp_path)
    assert not (tmp_path / "raw").exists()
    assert not (tmp_path / "ingestion/ingestion.sqlite3").exists()


def test_rerun_detects_modified_storage_without_overwriting(tmp_path):
    content = pdf_bytes()
    path = write_zip(tmp_path / "laws.zip", [("b.pdf", content)])
    build_manifest(path, tmp_path)
    row, = read_records(tmp_path)
    target = tmp_path / row["storage_key"]
    target.write_bytes(b"changed")
    write_zip(path, [("a.pdf", pdf_bytes(pages=2)), ("b.pdf", content)])
    with pytest.raises(ValueError, match="checksum mismatch"):
        build_manifest(path, tmp_path)
    assert target.read_bytes() == b"changed"
    assert list(target.parent.glob("*.pdf")) == [target]
    assert read_records(tmp_path) == [row]
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM source_files").fetchone() == (1,)


def test_refuses_external_storage_symlink(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "raw").symlink_to(outside, target_is_directory=True)
    path = write_zip(tmp_path / "laws.zip", [("a.pdf", pdf_bytes())])
    with pytest.raises(ValueError, match="symlink"):
        build_manifest(path, root)
    assert not list(outside.iterdir())


def test_two_ingestion_processes_cannot_publish_at_once(tmp_path):
    root = tmp_path / "ingestion"
    root.mkdir()
    with FileLock(str(root / "ingestion.lock")):
        with pytest.raises(Timeout):
            build_manifest(tmp_path / "input.zip", tmp_path)


@pytest.mark.parametrize("filename", [
    "ingestion.sqlite3", "ingestion.sqlite3-journal", "ingestion.sqlite3-wal",
    "ingestion.sqlite3-shm", "ingestion.lock",
])
def test_rejects_symlink_for_registry_and_lock(tmp_path, filename):
    output = tmp_path / "ingestion"
    output.mkdir()
    external = tmp_path / "external"
    external.touch()
    (output / filename).symlink_to(external)
    archive = write_zip(tmp_path / "one.zip", [("one.pdf", pdf_bytes())])
    with pytest.raises(ValueError, match="symlink"):
        build_manifest(archive, tmp_path)
    assert external.read_bytes() == b""
    assert not (tmp_path / "raw").exists()


@pytest.mark.parametrize("failure", ["manifest.jsonl", "rejected.jsonl", "commit"])
def test_failed_publication_restores_entire_previous_batch(tmp_path, monkeypatch, failure):
    from pathlib import Path

    first = write_zip(tmp_path / "first.zip", [("one.pdf", pdf_bytes()), ("bad.pdf", b"bad")])
    build_manifest(first, tmp_path)
    previous = read_records(tmp_path)
    rejected = read_records(tmp_path, "rejected")
    second = write_zip(tmp_path / "second.zip", [("two.pdf", pdf_bytes(pages=2))])
    replace = Path.replace

    def fail_publish(path, target):
        if path.name == failure and target.name == failure:
            raise OSError("simulated publish error")
        return replace(path, target)

    if failure == "commit":
        # A concurrent reader allows INSERT but prevents the final exclusive lock.
        connect = sqlite3.connect
        with connect(tmp_path / "ingestion/ingestion.sqlite3") as reader, monkeypatch.context() as patch:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM source_files").fetchall()
            patch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0))
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                build_manifest(second, tmp_path)
    else:
        monkeypatch.setattr(Path, "replace", fail_publish)
        with pytest.raises(OSError, match="simulated publish error"):
            build_manifest(second, tmp_path)
    assert read_records(tmp_path) == previous
    assert read_records(tmp_path, "rejected") == rejected
    assert list((tmp_path / "raw/legal").glob("*.pdf")) == [tmp_path / previous[0]["storage_key"]]
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        assert db.execute("SELECT file_id FROM source_files").fetchall() == [(previous[0]["file_id"],)]


def test_hash_and_ingestion_use_the_same_zip_snapshot(tmp_path, monkeypatch):
    import backend.ingestion.manifest as ingestion

    path = write_zip(tmp_path / "first.zip", [("one.pdf", pdf_bytes())])
    expected = sha256(path.read_bytes()).hexdigest()
    replacement = write_zip(tmp_path / "second.zip", [("two.pdf", pdf_bytes(pages=2))])

    def replace_input_then_open(stream):
        path.write_bytes(replacement.read_bytes())
        return ZipFile(stream)

    monkeypatch.setattr(ingestion, "ZipFile", replace_input_then_open)
    build_manifest(path, tmp_path, expected_sha256=expected)
    row, = read_records(tmp_path)
    assert row["archive_sha256"] == expected and row["filename"] == "one.pdf"
