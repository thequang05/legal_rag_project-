"""Loopback-only review of extracted text, independent from source approval."""
from contextlib import closing
import json
from pathlib import Path
from threading import Lock
from typing import Literal

import pymupdf
import sqlite3
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .parser_adapter import source_bytes, registry_path

ASSETS = Path(__file__).resolve().parents[2] / "frontend"
PDF_LOCK = Lock()  # PyMuPDF documents must not be accessed concurrently.
FIELDS = """r.raw_id, r.page, r.article, r.clause, r.point, r.chunk_index, s.filename,
            coalesce(v.revision,0) AS revision,
            coalesce(v.verdict,'pending') AS verdict, coalesce(v.note,'') AS note"""
TABLES = """FROM raw_chunks r JOIN source_files s USING(file_id)
            LEFT JOIN chunk_reviews v USING(raw_id)
            WHERE s.scope='legal' AND s.parse_status='parsed'"""


class Decision(BaseModel):
    verdict: Literal["pass", "fail", "pending"]
    note: str = Field(default="", max_length=2000)
    revision: int = Field(default=0, ge=0)


def _page(pdf, row):
    if not 1 <= row["page"] <= len(pdf):
        raise HTTPException(409, "Số trang nằm ngoài tài liệu.")
    return pdf[row["page"] - 1]


def _matches(text, row):
    start, end = row["start_char"], row["end_char"]
    return 0 <= start < end <= len(text) and text[start:end] == row["text"]


def _rectangles(page, text, start, end):
    """Follow the sorted text word by word to disambiguate repeated passages."""
    words = page.get_text("words", sort=True, flags=pymupdf.TEXTFLAGS_TEXT)
    # Match the line construction in get_text("text", sort=True) before aligning offsets.
    lines = []
    for word in words:
        rect = pymupdf.Rect(word[:4])
        if not lines or (abs(lines[-1][0].y0 - rect.y0) > 3 and abs(lines[-1][0].y1 - rect.y1) > 3):
            lines.append((pymupdf.Rect(rect), []))
        lines[-1][0].include_rect(rect)
        lines[-1][1].append((rect, word[4]))

    pos, boxes = 0, []
    for _, line in sorted(lines, key=lambda pair: pair[0].y1):
        span = None
        for rect, word in sorted(line, key=lambda pair: pair[0].x0):
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if not text.startswith(word, pos):
                return []
            right = pos + len(word)
            if start < right and end > pos:
                x0 = rect.x0 + rect.width * max(0, start - pos) / len(word)
                x1 = rect.x1 - rect.width * max(0, right - end) / len(word)
                hit = pymupdf.Rect(x0, rect.y0, x1, rect.y1)
                if span is None or x0 - span.x1 > rect.height:
                    span = hit
                    boxes.append(span)
                else:
                    span.include_rect(hit)
            pos = right
    if text[pos:].strip():
        return []
    result = []
    for box in boxes:
        hit = (box * page.rotation_matrix) & page.rect
        if not hit.is_empty:
            result.append([round(x, 6) for x in (hit.x0/page.rect.width, hit.y0/page.rect.height,
                                                 hit.width/page.rect.width, hit.height/page.rect.height)])
    return result


def create_review_app(data_dir):
    root = Path(data_dir).resolve()
    db_path = registry_path(root)

    def connect():
        db = sqlite3.connect(db_path.as_uri() + "?mode=rw", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db:
        db.execute("SELECT raw_id FROM raw_chunks LIMIT 1")
        # Reviews are intentionally independent of derived tables rebuilt by the CLI.
        db.execute("""CREATE TABLE IF NOT EXISTS chunk_reviews (
            raw_id TEXT PRIMARY KEY, verdict TEXT NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        if "revision" not in {row["name"] for row in db.execute("PRAGMA table_info(chunk_reviews)")}:
            db.execute("ALTER TABLE chunk_reviews ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.middleware("http")
    async def local_headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        return response

    @app.get("/")
    def home():
        return FileResponse(ASSETS / "review.html")

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/assets/{filename}")
    def assets(filename: Literal["review.css", "review.js"]):
        return FileResponse(ASSETS / "assets" / filename)

    def fetch(db, key):
        row = db.execute(f"""SELECT {FIELDS}, r.file_id, r.text, r.start_char, r.end_char,
            r.paragraph_id, r.context, s.sha256, s.size_bytes, s.storage_key, s.page_count
            {TABLES} AND r.raw_id=?""", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Đoạn trích không tồn tại.")
        return dict(row)

    def pdf_bytes(row):
        try:
            return source_bytes(root, row)
        except (OSError, ValueError):
            raise HTTPException(409, "PDF gốc bị thiếu hoặc đã thay đổi.") from None

    @app.get("/api/chunks")
    def listing(scope: Literal["sample", "all"] = "sample", q: str = Query("", max_length=150),
                status: Literal["any", "pending", "pass", "fail"] = "any",
                offset: int = Query(0, ge=0, le=2**63-1)):
        # Ordering a content hash yields a reproducible, uniformly sampled inspection set.
        with closing(connect()) as db:
            db.execute("BEGIN")
            where = TABLES
            if scope == "sample":
                where += f" AND r.raw_id IN (SELECT r.raw_id {TABLES} ORDER BY r.raw_id LIMIT 50)"
            counts = {record[0]: record[1] for record in db.execute(
                f"SELECT coalesce(v.verdict,'pending'), count(*) {where} GROUP BY 1")}
            args = []
            if status != "any":
                where += " AND coalesce(v.verdict,'pending')=?"
                args.append(status)
            if q.strip():
                db.create_function("fold", 1, str.casefold, deterministic=True)
                where += " AND (instr(fold(s.filename),?) OR instr(fold(r.text),?) OR instr(fold(r.article),?))"
                args.extend([q.strip().casefold()] * 3)
            total = db.execute(f"SELECT COUNT(*) {where}", args).fetchone()[0]
            order = "r.raw_id" if scope == "sample" else "s.filename, r.chunk_index, r.raw_id"
            rows = db.execute(f"""SELECT {FIELDS}, substr(r.text,1,95) AS excerpt
                    {where} ORDER BY {order} LIMIT 50 OFFSET ?""", [*args, offset])
            return {"items": [dict(r) for r in rows], "total": total, "counts": counts,
                    "errors": db.execute("""SELECT count(*) FROM page_errors
                        JOIN source_files USING(file_id) WHERE scope='legal'""").fetchone()[0]}

    @app.get("/api/errors")
    def errors():
        with closing(connect()) as db:
            return [dict(r) for r in db.execute("""SELECT filename,page,reason
                FROM page_errors JOIN source_files USING(file_id) WHERE scope='legal' ORDER BY filename,page""")]

    @app.get("/api/export")
    def export():
        with closing(connect()) as db:
            rows = db.execute(f"""SELECT {FIELDS}, s.sha256, r.start_char, r.end_char,
                r.text, v.updated_at {TABLES} AND (v.verdict!='pending' OR v.note!='')
                ORDER BY v.updated_at, r.raw_id""")
            data = json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2)
        return Response(data, media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="chunk-reviews.json"'})

    @app.get("/api/chunks/{key}")
    def detail(key: str):
        with closing(connect()) as db:
            db.execute("BEGIN")
            row = fetch(db, key)
            row["parts"] = [dict(r) for r in db.execute("""SELECT part_index,start_char,end_char,text
                FROM token_chunks WHERE raw_id=? ORDER BY part_index""", (key,))]
        with PDF_LOCK, pymupdf.open(stream=pdf_bytes(row), filetype="pdf") as pdf:
            page = _page(pdf, row)
            text = page.get_text("text", sort=True)
            start, end = row["start_char"], row["end_char"]
            row["match"] = _matches(text, row)
            row["boxes"] = _rectangles(page, text, start, end) if row["match"] else []
        return row

    @app.get("/api/chunks/{key}/page")
    def preview(key: str):
        with closing(connect()) as db:
            row = fetch(db, key)
        with PDF_LOCK, pymupdf.open(stream=pdf_bytes(row), filetype="pdf") as pdf:
            page = _page(pdf, row)
            scale = min(2.5, 2400 / max(page.rect.width, page.rect.height))
            return Response(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png"),
                            media_type="image/png")

    @app.put("/api/chunks/{key}")
    def decide(key: str, body: Decision, x_review: str = Header("")):
        if x_review != "local":
            raise HTTPException(403, "Thiếu thông tin phiên duyệt.")
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = fetch(db, key)
            if row["revision"] != body.revision:
                raise HTTPException(409, "Đã có đánh giá mới. Tải lại trang để kiểm tra.")
            with PDF_LOCK, pymupdf.open(stream=pdf_bytes(row), filetype="pdf") as pdf:
                page = _page(pdf, row)
                if body.verdict == "pass" and not _matches(page.get_text("text", sort=True), row):
                    raise HTTPException(409, "Nội dung không khớp với trang gốc.")
            body.revision += 1
            db.execute("""INSERT INTO chunk_reviews(raw_id,verdict,note,revision) VALUES (?,?,?,?)
                ON CONFLICT(raw_id) DO UPDATE SET verdict=excluded.verdict, note=excluded.note,
                revision=excluded.revision, updated_at=CURRENT_TIMESTAMP""",
                (key, body.verdict, body.note, body.revision))
        return body

    return app
