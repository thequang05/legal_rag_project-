"""Validate a legal ZIP and register immutable draft PDF sources for parsing."""
from contextlib import ExitStack, closing
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from pathlib import Path
from shutil import copyfile
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unicodedata
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

import pymupdf
from filelock import FileLock

from backend.config import Settings
from backend.parsing import validate_pdf


@dataclass(frozen=True)
class Limits:
    max_archive_bytes: int = 256 * 1024 * 1024
    max_members: int = 2000
    max_total_bytes: int = 512 * 1024 * 1024
    max_pdf_bytes: int = Settings.max_upload_bytes
    max_pages: int = Settings.max_pages


class InvalidArchive(ValueError):
    """The entire archive must be excluded from the legal corpus."""


def _preflight(archive, limits):
    entries = archive.infolist()
    if len(entries) > limits.max_members:
        raise InvalidArchive("ZIP exceeds member limit")
    total = 0
    seen = set()
    pdfs = []
    for entry in entries:
        name = entry.orig_filename
        parts = name.removesuffix("/").split("/")
        if (name != entry.filename or "\\" in name or ":" in name
                or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts)
                or not name.isprintable()):
            raise InvalidArchive(f"Unsafe ZIP member name: {name!r}")
        key = unicodedata.normalize("NFC", name.rstrip("/")).casefold()
        if key in seen:
            raise InvalidArchive(f"Duplicate ZIP member name: {name!r}")
        seen.add(key)
        if entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise InvalidArchive(f"Encrypted or unsupported ZIP member: {name!r}")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if entry.is_dir():
            if kind not in (0, stat.S_IFDIR) or entry.file_size:
                raise InvalidArchive(f"Invalid directory entry: {name!r}")
            continue
        if kind not in (0, stat.S_IFREG) or not name.lower().endswith(".pdf"):
            raise InvalidArchive(f"Expected a regular PDF file: {name!r}")
        if entry.file_size > limits.max_pdf_bytes:
            raise InvalidArchive(f"PDF exceeds size limit: {name!r}")
        total += entry.file_size
        if total > limits.max_total_bytes:
            raise InvalidArchive("ZIP exceeds uncompressed size limit")
        pdfs.append(entry)
    if not pdfs:
        raise InvalidArchive("ZIP contains no PDFs")
    return sorted(pdfs, key=lambda entry: entry.filename)


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _snapshot_zip(source, snapshot, limit):
    # Hash and read the same bytes even if another process updates the input ZIP.
    digest = sha256()
    with source.open("rb") as stream, snapshot.open("xb") as target:
        while block := stream.read(1024 * 1024):
            if target.tell() + len(block) > limit:
                raise InvalidArchive("ZIP exceeds compressed size limit")
            target.write(block)
            digest.update(block)
    return digest.hexdigest()


def _validate_source(path, limit):
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError("Missing PDF header")
        stream.seek(max(0, path.stat().st_size - 1024))
        if not stream.read().rstrip().endswith(b"%%EOF"):
            raise ValueError("Missing PDF end marker")
    pages = validate_pdf(path, limit)
    # A tolerant reader can open a damaged cross-reference table by rebuilding it.
    with pymupdf.open(path) as doc:
        if doc.is_repaired:
            raise ValueError("PDF structure required automatic repair")
    return pages


def _stage(archive, entries, staging, limits):
    """Stream into controlled names. Do not publish any member until CRC checks finish."""
    accepted, rejected = [], []
    for position, entry in enumerate(entries):
        temporary = staging / f"{position}.pdf"
        digest = sha256()
        size = 0
        with archive.open(entry) as source, temporary.open("xb") as target:
            while block := source.read(1024 * 1024):
                size += len(block)
                if size > limits.max_pdf_bytes or size > entry.file_size:
                    raise InvalidArchive(f"Size limit exceeded: {entry.filename!r}")
                digest.update(block)
                target.write(block)
        if size != entry.file_size:
            raise InvalidArchive(f"Truncated ZIP member: {entry.filename!r}")

        record = {"filename": entry.filename, "sha256": digest.hexdigest(), "size_bytes": size}
        try:
            pages = _validate_source(temporary, limits.max_pages)
        except ValueError as exc:
            rejected.append({**record, "reason": str(exc)})
            continue
        accepted.append((temporary, {**record, "page_count": pages}))
    return accepted, rejected


def _register(db, raw, accepted, rollback):
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_files (
            file_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            filename TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            page_count INTEGER NOT NULL,
            storage_key TEXT NOT NULL,
            parse_status TEXT NOT NULL DEFAULT 'pending',
            review_status TEXT NOT NULL DEFAULT 'draft',
            UNIQUE(scope, sha256)
        )
    """)
    rows = []
    for temporary, record in accepted:
        digest = record["sha256"]
        destination = raw / f"{digest}.pdf"
        if destination.is_symlink():
            raise ValueError(f"Invalid PDF storage path for {digest}")
        if destination.exists():
            if _hash(destination) != digest:
                raise ValueError(f"Stored PDF checksum mismatch for {digest}")
        else:
            if _hash(temporary) != digest:
                raise ValueError(f"Staged PDF checksum mismatch for {digest}")
            temporary.replace(destination)
            rollback.callback(destination.unlink, missing_ok=True)
        db.execute("""
            INSERT INTO source_files(file_id, scope, sha256, filename, size_bytes, page_count, storage_key)
            VALUES (?, 'legal', ?, ?, ?, ?, ?) ON CONFLICT(scope, sha256) DO NOTHING
        """, (uuid4().hex, digest, record["filename"], record["size_bytes"], record["page_count"],
              f"raw/legal/{destination.name}"))
        source = db.execute(
            "SELECT * FROM source_files WHERE scope='legal' AND sha256=?", (digest,)
        ).fetchone()
        # Multiple original paths can identify the same immutable source.
        rows.append({**dict(source), "filename": record["filename"]})
    return rows


def _write_jsonl(staging, path, records, rollback=None):
    temporary = staging / path.name
    with temporary.open("w", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    previous = staging / f"previous-{path.name}"
    if rollback is not None and path.exists():
        copyfile(path, previous)
    temporary.replace(path)
    if rollback is not None:
        if previous.exists():
            rollback.callback(previous.replace, path)
        else:
            rollback.callback(path.unlink, missing_ok=True)


def build_manifest(zip_path, data_dir, *, expected_sha256=None, limits=Limits()):
    """Register one ZIP. A quarantined ZIP leaves the last valid manifest intact."""
    zip_path, data_dir = Path(zip_path), Path(data_dir)
    output = data_dir / "ingestion"
    raw = data_dir / "raw" / "legal"
    database = output / "ingestion.sqlite3"
    lock = output / "ingestion.lock"
    manifest = output / "manifest.jsonl"
    errors = output / "rejected.jsonl"
    sidecars = [output / (database.name + suffix) for suffix in ("-journal", "-wal", "-shm")]
    paths = [output, raw.parent, raw, database, lock, manifest, errors, *sidecars]
    if any(path.is_symlink() for path in paths):
        raise ValueError("Refusing to follow a symlink in the ingestion output path")
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock), timeout=0), TemporaryDirectory(dir=output) as tmp:
        staging = Path(tmp)
        archive_info = {"archive": zip_path.name}
        try:
            snapshot = staging / "input.zip"
            archive_hash = _snapshot_zip(zip_path, snapshot, limits.max_archive_bytes)
            archive_info["archive_sha256"] = archive_hash
            if expected_sha256 is not None and expected_sha256.lower() != archive_hash:
                raise InvalidArchive("ZIP SHA-256 mismatch")
            with ZipFile(snapshot) as archive:
                entries = _preflight(archive, limits)
                accepted, rejected = _stage(archive, entries, staging, limits)
        except (ValueError, BadZipFile, NotImplementedError, zlib.error, EOFError) as exc:
            error = {**archive_info, "status": "quarantined", "reason": str(exc)}
            _write_jsonl(staging, errors, [error])
            raise InvalidArchive(str(exc)) from exc

        failures = [{**archive_info, **row} for row in rejected]
        rows = []
        if accepted:
            raw.mkdir(parents=True, exist_ok=True)
            # Revert files on a publish error or a failed SQLite commit.
            with ExitStack() as rollback:
                with closing(sqlite3.connect(database)) as db, db:
                    db.row_factory = sqlite3.Row
                    rows = _register(db, raw, accepted, rollback)
                    _write_jsonl(staging, errors, failures, rollback)
                    _write_jsonl(staging, manifest, ({**archive_info, **row} for row in rows), rollback)
                rollback.pop_all()
        else:
            _write_jsonl(staging, errors, failures)
        unique = {row["sha256"]: row for row in rows}
        return {
            **archive_info,
            "pdf_entries": len(entries),
            "unique_pdfs": len(unique),
            "duplicates": len(rows) - len(unique),
            "rejected": len(rejected),
            "pages": sum(row["page_count"] for row in unique.values()),
            "bytes": sum(row["size_bytes"] for row in unique.values()),
        }
