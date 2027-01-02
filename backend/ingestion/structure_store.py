"""Publish a self-contained structural index beside a read-only baseline."""
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from filelock import FileLock
import pymupdf

from .parser_adapter import registry_path, source_bytes
from .structure import build_document, _segments

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE documents(file_id TEXT PRIMARY KEY, sha256 TEXT UNIQUE, filename TEXT, page_count INTEGER);
CREATE TABLE nodes(node_id TEXT PRIMARY KEY, parent_id TEXT REFERENCES nodes,
    file_id TEXT REFERENCES documents, kind TEXT NOT NULL, label TEXT NOT NULL);
CREATE INDEX children ON nodes(parent_id);
CREATE TABLE node_spans(node_id TEXT REFERENCES nodes,seq INTEGER,page INTEGER,start_char INTEGER,
    end_char INTEGER, PRIMARY KEY(node_id,seq));
CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY,file_id TEXT REFERENCES documents,
    chunk_index INTEGER,text TEXT NOT NULL,context TEXT NOT NULL,article TEXT,clause TEXT,
    point TEXT,parent_id TEXT REFERENCES nodes,points TEXT,chapter TEXT,section TEXT,
    token_count INTEGER,UNIQUE(file_id,chunk_index));
CREATE INDEX chunk_parent ON chunks(parent_id);
CREATE TABLE members(chunk_id TEXT REFERENCES chunks,node_id TEXT REFERENCES nodes,
    PRIMARY KEY(chunk_id,node_id));
CREATE TABLE spans(chunk_id TEXT REFERENCES chunks, seq INTEGER, page INTEGER, start_char INTEGER,
    end_char INTEGER, text TEXT NOT NULL, PRIMARY KEY(chunk_id,seq));
CREATE TABLE omitted(file_id TEXT REFERENCES documents, page INTEGER, start_char INTEGER,
    end_char INTEGER, text TEXT, reason TEXT, PRIMARY KEY(file_id,page,start_char));
CREATE INDEX by_page ON spans(page,chunk_id);
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
"""


class LocalTokenizer:
    def __init__(self, path):
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(path))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()

    def encode(self, text, add_special_tokens=False):
        return self.tokenizer.encode(text, add_special_tokens=add_special_tokens).ids

    def encode_with_offsets(self, text):
        return self.tokenizer.encode(text, add_special_tokens=False).offsets


def verify_coverage(pages, chunks, omitted):
    intervals = defaultdict(list)
    for p, a, b, text, _ in omitted:
        intervals[p].append((a, b, text))
    for row in chunks:
        for span in row["spans"]:
            intervals[span["page"]].append((span["start_char"], span["end_char"], span["text"]))
    if intervals.keys() - pages.keys():
        raise ValueError("Unexpected source page")
    for page, text in pages.items():
        pos = 0
        for start, end, piece in sorted(intervals[page]):
            if (not pos <= start < end <= len(text) or text[start:end] != piece
                    or text[pos:start].strip()):
                raise ValueError(f"Invalid source coverage at page {page}, character {pos}")
            pos = end
        if text[pos:].strip():
            raise ValueError(f"Missing end of page {page}")


def _store(db, source, pages, tokenizer, budget):
    fid = source["file_id"]
    nodes, chunks, omitted = build_document(pages, tokenizer, budget)
    verify_coverage(pages, chunks, omitted)
    if not chunks:
        raise ValueError("No searchable text in " + source["filename"])
    db.execute("INSERT INTO documents VALUES(?,?,?,?)",
               (fid, source["sha256"], source["filename"], len(pages)))
    db.executemany("INSERT INTO omitted VALUES(?,?,?,?,?,?)", ((fid, *row) for row in omitted))
    ids = [f"{source['sha256']}:{i}" for i in range(len(nodes))]
    for i, node in enumerate(nodes):
        parent = ids[node.parent] if node.parent is not None else None
        db.execute("INSERT INTO nodes VALUES(?,?,?,?,?)", (ids[i], parent, fid, node.kind, node.label))
        db.executemany("INSERT INTO node_spans VALUES(?,?,?,?,?)",
                       ((ids[i], k, *s) for k, s in enumerate(_segments(pages, node.lines))))
    for i, row in enumerate(chunks):
        token_count = len(tokenizer.encode(row["text"], add_special_tokens=False))
        if not 0 < token_count <= budget:
            raise ValueError(f"Token budget exceeded in {source['filename']} at {i}")
        key = sha256(json.dumps([source["sha256"], row], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        db.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (key, fid, i, row["text"], row["context"], row["article"], row["clause"],
                    row["point"], ids[row["parent"]], ", ".join(row["points"]),
                    row["chapter"], row["section"], token_count))
        db.executemany("INSERT INTO members VALUES(?,?)", ((key, ids[k]) for k in row["members"]))
        db.executemany("INSERT INTO spans VALUES(?,?,?,?,?,?)",
                       ((key, j, s["page"], s["start_char"], s["end_char"], s["text"])
                        for j, s in enumerate(row["spans"])))


def build_index(data_dir, tokenizer, budget=118, revision="local"):
    root = Path(data_dir).resolve()
    original = registry_path(root)
    folder = root / "chunking"
    if folder.is_symlink():
        raise ValueError("Invalid chunking directory")
    folder.mkdir(exist_ok=True)
    target = folder / "structure.sqlite3"
    with FileLock(str(original.parent / "ingestion.lock"), timeout=0), TemporaryDirectory(dir=folder) as tmp:
        temp = Path(tmp) / "structure.sqlite3"
        with closing(sqlite3.connect(original.as_uri()+"?mode=ro", uri=True)) as baseline, \
                closing(sqlite3.connect(temp)) as db, db:
            db.executescript(SCHEMA)
            baseline.row_factory = sqlite3.Row
            baseline.execute("BEGIN")
            files = baseline.execute("SELECT * FROM source_files WHERE scope='legal' ORDER BY filename").fetchall()
            if not files or any(f["parse_status"] != "parsed" for f in files):
                raise ValueError("Complete baseline extraction before comparing")
            for source in files:
                pages = dict(baseline.execute("SELECT page,text FROM pages WHERE file_id=? ORDER BY page",
                                              (source["file_id"],)))
                if list(pages) != list(range(1, source["page_count"]+1)):
                    raise ValueError("Incomplete page set for " + source["filename"])
                with pymupdf.open(stream=source_bytes(root, source), filetype="pdf") as pdf:
                    if len(pdf) != len(pages) or any(
                        page.get_text("text", sort=True) != pages[i] for i, page in enumerate(pdf, 1)
                    ):
                        raise ValueError("PDF page text mismatch: " + source["filename"])
                _store(db, source, pages, tokenizer, budget)
            db.executemany("INSERT INTO metadata VALUES(?,?)", [
                ("model_revision", revision), ("token_budget", str(budget)),
                ("structure_sha256", sha256(Path(__file__).with_name("structure.py").read_bytes()).hexdigest())])
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid structural links")
            report = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("documents", "nodes", "chunks", "spans", "omitted")}
        temp.replace(target)
    return report
