"""Independent integrity checks against the ZIP, manifest, raw files and registry."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

import pymupdf
import pytest

from backend.ingestion.manifest import build_manifest


def make_pdf(text):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 70), text)
        return pdf.tobytes(use_objstms=0)


def records(root, name):
    return [json.loads(line) for line in (root / "ingestion" / name).read_text("utf-8").splitlines()]


def test_recognizes_all_five_extra_copies_without_merging_distinct_pdfs(tmp_path):
    originals = [make_pdf(f"Source {i}") for i in range(3)]
    members = {
        f"copy-{copy}/source-{i}.pdf": originals[i]
        for i, copies in enumerate([4, 3, 1])
        for copy in range(copies)
    }
    path = tmp_path / "copies.zip"
    with ZipFile(path, "w") as archive:
        for name, content in reversed(members.items()):
            archive.writestr(name, content)

    stats = build_manifest(path, tmp_path)
    assert stats["duplicates"] == 5
    assert stats["unique_pdfs"] == stats["pages"] == 3
    assert stats["rejected"] == 0
    rows = records(tmp_path, "manifest.jsonl")
    assert Counter(row["filename"] for row in rows) == Counter(members.keys())
    hashes = {sha256(content).hexdigest() for content in originals}
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        sources = db.execute("SELECT sha256, file_id, storage_key FROM source_files").fetchall()
    assert len(sources) == len({row[1] for row in sources}) == 3
    assert {row[0] for row in sources} == hashes
    assert len(list((tmp_path / "raw/legal").glob("*.pdf"))) == 3
    for row in rows:
        expected = members[row["filename"]]
        assert row["sha256"] == sha256(expected).hexdigest()
        assert (row["sha256"], row["file_id"], row["storage_key"]) in sources
        assert (tmp_path / row["storage_key"]).read_bytes() == expected


@pytest.mark.parametrize("damage", [
    "empty", "header-only", "missing-eof", "missing-trailer", "missing-xref", "bad-startxref",
])
def test_rejects_damaged_pdf_even_if_reader_can_repair_it(tmp_path, damage):
    valid = make_pdf("Check full PDF structure")
    broken = {
        "empty": b"",
        "header-only": b"%PDF-1.7\n",
        "missing-eof": valid[:valid.rindex(b"%%EOF")],
        "missing-trailer": valid[:valid.rindex(b"trailer")],
        "missing-xref": valid[:valid.index(b"\nxref")],
        "bad-startxref": valid[:valid.rindex(b"startxref")] + b"startxref\n1\n%%EOF\n",
    }[damage]
    path = tmp_path / "mixed.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("broken.pdf", broken)
        archive.writestr("healthy.pdf", valid)

    stats = build_manifest(path, tmp_path)
    assert stats["rejected"] == 1
    assert stats["unique_pdfs"] == 1
    rejected, = records(tmp_path, "rejected.jsonl")
    assert rejected["filename"] == "broken.pdf" and rejected["reason"]
    assert rejected["sha256"] == sha256(broken).hexdigest()
    accepted, = records(tmp_path, "manifest.jsonl")
    assert accepted["filename"] == "healthy.pdf"
    assert (tmp_path / accepted["storage_key"]).read_bytes() == valid
    assert len(list((tmp_path / "raw/legal").glob("*.pdf"))) == 1
    with sqlite3.connect(tmp_path / "ingestion/ingestion.sqlite3") as db:
        assert db.execute("SELECT sha256 FROM source_files").fetchall() == [(sha256(valid).hexdigest(),)]


def test_cli_never_opens_csv_reference_even_if_present(tmp_path):
    # Audit from before import, in a child process so the hook cannot affect other tests.
    reference = tmp_path / "evals/reference/VietLegal-Parser-Results.csv"
    reference.parent.mkdir(parents=True)
    reference.write_text("filename,title\nDOC_001.pdf,CSV_SENTINEL\n", encoding="utf-8")
    content = make_pdf("Independent source")
    with ZipFile(tmp_path / "laws.zip", "w") as archive:
        archive.writestr("DOC_001.pdf", content)

    script = Path(__file__).resolve().parents[1] / "scripts/ingest_corpus.py"
    probe = """
import runpy
import sys

def forbid_csv(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        path = args[0] if isinstance(args[0], str) else args[0].decode(errors="replace")
        if path.lower().endswith(".csv"):
            raise SystemExit("CSV access during ingestion: " + path)

sys.addaudithook(forbid_csv)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", probe, str(script), "laws.zip", "--data-dir", "data"],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, run.stderr
    row, = records(tmp_path / "data", "manifest.jsonl")
    assert row["sha256"] == sha256(content).hexdigest()
    assert row["scope"] == "legal"
    assert row["parse_status"] == "pending" and row["review_status"] == "draft"
    assert "CSV_SENTINEL" not in json.dumps(row)
