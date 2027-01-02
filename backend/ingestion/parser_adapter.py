"""Build an auditable projection of the legal PDF registry without indexing it."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from filelock import FileLock
import pymupdf

from backend.parsing import extract_chunks, build_contexts

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    file_id TEXT REFERENCES source_files(file_id), page INTEGER NOT NULL, text TEXT NOT NULL,
    PRIMARY KEY(file_id, page)
);
CREATE TABLE IF NOT EXISTS raw_chunks (
    raw_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, chunk_index INTEGER NOT NULL,
    page INTEGER NOT NULL, start_char INTEGER NOT NULL, end_char INTEGER NOT NULL,
    text TEXT NOT NULL, article TEXT NOT NULL, clause TEXT NOT NULL, point TEXT NOT NULL,
    paragraph_id TEXT NOT NULL, context TEXT NOT NULL,
    FOREIGN KEY(file_id,page) REFERENCES pages(file_id,page) ON DELETE CASCADE,
    UNIQUE(file_id,chunk_index)
);
CREATE INDEX IF NOT EXISTS chunks_by_page ON raw_chunks(file_id,page,start_char);
CREATE TABLE IF NOT EXISTS token_chunks (
    raw_id TEXT REFERENCES raw_chunks(raw_id) ON DELETE CASCADE,
    part_index INTEGER NOT NULL, start_char INTEGER NOT NULL, end_char INTEGER NOT NULL,
    text TEXT NOT NULL, PRIMARY KEY(raw_id,part_index)
);
CREATE TABLE IF NOT EXISTS page_errors (
    file_id TEXT REFERENCES source_files(file_id), page INTEGER NOT NULL,
    reason TEXT NOT NULL, PRIMARY KEY(file_id,page)
);
"""


class InvalidPages(ValueError):
    def __init__(self, issues):
        self.issues = issues
        super().__init__(str(issues))


def registry_path(data_dir):
    folder = data_dir / "ingestion"
    db = folder / "ingestion.sqlite3"
    paths = [folder / "ingestion.lock", *(folder / (db.name + ext)
                                          for ext in ("", "-wal", "-shm", "-journal"))]
    if (not db.is_file() or folder.resolve() != data_dir.resolve() / "ingestion"
            or any(p.is_symlink() for p in paths)):
        raise ValueError("Missing or invalid ingestion database or symlink")
    return db


def source_bytes(data_dir, source):
    """Use only the registry's immutable storage key, never a display filename."""
    key = f"raw/legal/{source['sha256']}.pdf"
    path = data_dir / key
    if (len(source["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in source["sha256"])
            or source["storage_key"] != key or path.resolve() != data_dir.resolve() / key):
        raise ValueError("Invalid PDF storage path")
    with path.open("rb") as f:
        data = f.read(source["size_bytes"] + 1)
        if len(data) != source["size_bytes"] or sha256(data).hexdigest() != source["sha256"]:
            raise ValueError("PDF SHA-256 mismatch")
    return data


def _read_pages(path, expected):
    # Inspect every page even if extract_chunks would stop at the first empty page.
    texts, errors = {}, {}
    with pymupdf.open(path) as pdf:
        if pdf.page_count != expected:
            raise ValueError("Page count differs from registry")
        for page in range(1, expected + 1):
            try:
                text = pdf[page - 1].get_text("text", sort=True)
                if not text.strip():
                    raise ValueError("Trang không có lớp chữ đọc được, cần kiểm tra OCR.")
                texts[page] = text
            except Exception as exc:
                errors[page] = str(exc) or type(exc).__name__
    if errors:
        raise InvalidPages(errors)
    return texts


def _validate_span(chunk, texts):
    page = chunk["page"]
    start, end = chunk["start_char"], chunk["end_char"]
    if (page not in texts or not 0 <= start < end <= len(texts[page])
            or texts[page][start:end] != chunk["text"]):
        raise InvalidPages({page: f"Offset mismatch [{start}, {end})"})


def _parse_file(db, source, data_dir, index):
    file_id = source["file_id"]
    with TemporaryDirectory(dir=data_dir / "ingestion") as tmp:
        path = Path(tmp) / "snapshot.pdf"
        path.write_bytes(source_bytes(data_dir, source))
        texts = _read_pages(path, source["page_count"])
        count, chunks = extract_chunks(path)
    if count != len(texts):
        raise ValueError("Parser page count mismatch")
    for chunk in chunks:
        _validate_span(chunk, texts)
    missing = texts.keys() - {chunk["page"] for chunk in chunks}
    if missing:
        raise InvalidPages({p: "Trang không tạo được đoạn văn bản." for p in missing})
    db.executemany("INSERT INTO pages VALUES(?,?,?)",
                   ((file_id, p, text) for p, text in texts.items()))
    parents = {}
    for i, (chunk, context) in enumerate(zip(chunks, build_contexts(chunks), strict=True)):
        # Bind reviews to the exact source, text, metadata and context across reruns.
        key = json.dumps([source["sha256"], i, chunk, context], sort_keys=True, ensure_ascii=False)
        raw_id = sha256(key.encode()).hexdigest()
        chunk["raw_id"] = raw_id
        parents[raw_id] = chunk
        db.execute("INSERT INTO raw_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            raw_id, file_id, i, chunk["page"], chunk["start_char"], chunk["end_char"],
            chunk["text"], chunk["article"], chunk["clause"], chunk["point"],
            chunk["paragraph_id"], context))

    parts = Counter()
    covered = {key: parent["start_char"] for key, parent in parents.items()}
    for child in index.prepare_chunks([dict(chunk) for chunk in chunks]):
        _validate_span(child, texts)
        raw_id = child.get("raw_id")
        parent = parents.get(raw_id)
        start, end = child["start_char"], child["end_char"]
        if (not parent or child["page"] != parent["page"]
                or not parent["start_char"] <= start < end <= parent["end_char"]):
            raise InvalidPages({child["page"]: "Token chunk outside parent span"})
        # Overlap is expected. A tokenizer may trim spaces, but never skip content.
        if texts[parent["page"]][covered[raw_id]:start].strip() or end <= covered[raw_id]:
            raise InvalidPages({parent["page"]: "Discontinuous or unordered token spans"})
        covered[raw_id] = end
        db.execute("INSERT INTO token_chunks VALUES(?,?,?,?,?)",
                   (raw_id, parts[raw_id], start, end, child["text"]))
        parts[raw_id] += 1
    for key, parent in parents.items():
        if not parts[key] or texts[parent["page"]][covered[key]:parent["end_char"]].strip():
            raise InvalidPages({parent["page"]: "Missing token chunk"})
    source_bytes(data_dir, source)  # Refuse publication if the backing file changed.


def parse_corpus(data_dir, index):
    """Rebuild derived data for all registered legal sources. Page 0 denotes a file error."""
    root = Path(data_dir)
    folder = root / "ingestion"
    database = registry_path(root)
    with FileLock(str(folder / "ingestion.lock"), timeout=0), closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        sources = db.execute("SELECT * FROM source_files WHERE scope='legal' ORDER BY filename").fetchall()
        if not sources:
            raise ValueError("No registered legal PDFs")
        for source in sources:
            file_id = source["file_id"]
            with db:
                db.execute("DELETE FROM pages WHERE file_id=?", (file_id,))
                db.execute("DELETE FROM page_errors WHERE file_id=?", (file_id,))
                db.execute("SAVEPOINT document")
                try:
                    _parse_file(db, source, root, index)
                except (ValueError, OSError, RuntimeError) as exc:
                    db.execute("ROLLBACK TO document")
                    issues = exc.issues if isinstance(exc, InvalidPages) else {0: str(exc)}
                    db.executemany("INSERT INTO page_errors VALUES (?,?,?)",
                                   ((file_id, p, reason) for p, reason in issues.items()))
                    status = "error"
                else:
                    status = "parsed"
                db.execute("RELEASE document")
                db.execute("UPDATE source_files SET parse_status=? WHERE file_id=?", (status, file_id))
        counts = {name: db.execute(f"""SELECT COUNT(*) FROM {name}
                   JOIN source_files USING(file_id) WHERE scope='legal'""").fetchone()[0]
                  for name in ("pages", "raw_chunks", "page_errors")}
        counts["token_chunks"] = db.execute("""SELECT COUNT(*) FROM token_chunks
            JOIN raw_chunks USING(raw_id) JOIN source_files USING(file_id) WHERE scope='legal'""").fetchone()[0]
        counts["files"] = len(sources)
        counts["parsed"] = db.execute(
            "SELECT COUNT(*) FROM source_files WHERE scope='legal' AND parse_status='parsed'").fetchone()[0]
        return counts
