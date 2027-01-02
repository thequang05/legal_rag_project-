"""Local page comparison. Both indexes are opened read-only; reviews have their own file."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
import pymupdf
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .parser_adapter import registry_path, source_bytes
from .review import ASSETS, PDF_LOCK, _rectangles


class PageReview(BaseModel):
    verdict: Literal["v1", "v2", "equal", "neither", "pending"]
    revision: int = Field(ge=0)
    note: str = Field(default="", max_length=2000)
    snapshot: str


def _read(path):
    db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return closing(db)


def _review_db(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(path) + suffix)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or info.st_nlink > 1:
            raise ValueError("Unsafe review storage path")
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return closing(db)


def page_chunks(original, structure, fid, page):
    with _read(original) as base, _read(structure) as version:
        raw = [dict(r) for r in base.execute("""
            SELECT raw_id AS id,chunk_index,article,clause,point,context,text,page,start_char,end_char
            FROM raw_chunks WHERE file_id=? AND page=? ORDER BY chunk_index""", (fid,page))]
        for row in raw:
            row["spans"] = [{k:row[k] for k in ("page","start_char","end_char","text")}]
            row["parts"] = base.execute("SELECT count(*) FROM token_chunks WHERE raw_id=?", (row["id"],)).fetchone()[0]
        chunks = [dict(r) for r in version.execute("""
            SELECT chunk_id AS id,chunk_index,chapter,section,article,clause,points AS point,
                   text,context,token_count FROM chunks c WHERE file_id=? AND EXISTS
              (SELECT 1 FROM spans s WHERE s.chunk_id=c.chunk_id AND s.page=?) ORDER BY chunk_index""", (fid,page))]
        for row in chunks:
            row["spans"] = [dict(r) for r in version.execute("""
                SELECT page,start_char,end_char,text FROM spans WHERE chunk_id=? ORDER BY seq""", (row["id"],))]
        removed = [dict(r) for r in version.execute("""
            SELECT text,reason,start_char,end_char FROM omitted WHERE file_id=? AND page=?
            ORDER BY start_char""", (fid,page))]
        return raw, chunks, removed


def create_comparison_app(data_dir):
    root = Path(data_dir).resolve()
    baseline = registry_path(root)
    structure = root / "chunking/structure.sqlite3"
    if not structure.is_file() or structure.resolve() != structure:
        raise ValueError("Build the structural index first")
    reviews = structure.with_name("comparisons.sqlite3")
    with _read(baseline) as db, _read(structure) as v2:
        files = {s["file_id"]:dict(s) for s in db.execute(
            "SELECT * FROM source_files WHERE scope='legal' AND parse_status='parsed' ORDER BY filename")}
        indexed = {s["file_id"]:s["sha256"] for s in v2.execute("SELECT * FROM documents")}
        if {k:f["sha256"] for k,f in files.items()} != indexed:
            raise ValueError("Different document sets. Rebuild the structural index.")
        sample, seen = [], set()
        for r in db.execute("""SELECT file_id,page,raw_id,substr(text,1,100) AS excerpt
             FROM raw_chunks JOIN source_files USING(file_id)
             WHERE scope='legal' AND parse_status='parsed' ORDER BY raw_id"""):
            pair = r["file_id"],r["page"]
            if pair not in seen:
                sample.append(dict(r))
                seen.add(pair)
            if len(sample) == 50:
                break
        digest = sha256()
        for connection, sql in ((db,"SELECT raw_id FROM raw_chunks ORDER BY raw_id"),
                                (v2,"SELECT chunk_id FROM chunks ORDER BY chunk_id")):
            for row in connection.execute(sql):
                digest.update(row[0].encode())
        snapshot = digest.hexdigest()
    with _review_db(reviews) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS comparisons(
            snapshot TEXT, file_id TEXT, page INTEGER, verdict TEXT, note TEXT, revision INTEGER,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(snapshot,file_id,page))""")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1","localhost","testserver"])
    def fingerprint():
        return tuple((s.st_ino, s.st_mtime_ns) for s in (structure.stat(), baseline.stat()))

    stamp = fingerprint()

    @app.middleware("http")
    async def protect(request, call_next):
        try:
            changed = stamp != fingerprint()
        except OSError:
            changed = True
        if changed:
            return Response('{"detail":"Dữ liệu đã đổi. Hãy khởi động lại máy chủ so sánh."}',
                            status_code=409, media_type="application/json")
        response = await call_next(request)
        response.headers.update({"Cache-Control":"no-store", "X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"})
        return response

    @app.get("/")
    def home():
        return FileResponse(ASSETS / "comparison.html")

    @app.get("/assets/{name}")
    def assets(name: Literal["comparison.css","review.css","comparison.js"]):
        return FileResponse(ASSETS / "assets" / name)

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    def get_pdf(fid, page):
        source = files.get(fid)
        if not source or not 1 <= page <= source["page_count"]:
            raise HTTPException(404, "Không tìm thấy trang PDF.")
        try:
            return source_bytes(root, source)
        except (OSError,ValueError):
            raise HTTPException(409, "Bản PDF đã thay đổi hoặc không còn trong kho.") from None

    def decisions():
        with _review_db(reviews) as db:
            return [dict(r) for r in db.execute("""SELECT * FROM comparisons
                WHERE snapshot=? AND (verdict!='pending' OR note!='') ORDER BY updated_at,file_id,page""", (snapshot,))]

    @app.get("/api/library")
    def library():
        docs = [{k:f[k] for k in ("file_id","filename","page_count")} for f in files.values()]
        return dict(files=docs,sample=sample,reviews=decisions(),snapshot=snapshot)

    @app.get("/api/export")
    def export():
        rows = [dict(d, filename=files[d["file_id"]]["filename"], sha256=files[d["file_id"]]["sha256"])
                for d in decisions() if d["file_id"] in files]
        return Response(json.dumps(rows,ensure_ascii=False,indent=2),media_type="application/json",
                        headers={"Content-Disposition":'attachment; filename="chunk-comparison.json"'})

    @app.get("/api/pages/{fid}/{page}/image")
    def image(fid:str,page:int):
        with PDF_LOCK, pymupdf.open(stream=get_pdf(fid,page), filetype="pdf") as pdf:
            src = pdf[page-1]
            scale = min(2.5, 2400/max(src.rect.width,src.rect.height))
            return Response(src.get_pixmap(matrix=pymupdf.Matrix(scale,scale),alpha=False).tobytes("png"),
                            media_type="image/png")

    def verified_page(fid, page, render):
        with PDF_LOCK, pymupdf.open(stream=get_pdf(fid,page), filetype="pdf") as pdf:
            raw, chunks, removed = page_chunks(baseline, structure, fid, page)
            src = pdf[page-1]
            texts = {page:src.get_text("text",sort=True)}
            for line in removed:
                a,b = line["start_char"],line["end_char"]
                if not 0 <= a < b <= len(texts[page]) or texts[page][a:b] != line["text"]:
                    raise HTTPException(409,"Phần đã lọc không khớp với PDF.")
            for r in raw+chunks:
                r["boxes"] = []
                for span in r["spans"]:
                    p,a,b = (span[k] for k in ("page","start_char","end_char"))
                    if not 1 <= p <= len(pdf):
                        raise HTTPException(409,"Trang nguồn không hợp lệ.")
                    if p not in texts:
                        texts[p] = pdf[p-1].get_text("text",sort=True)
                    if not 0 <= a < b <= len(texts[p]) or span["text"] != texts[p][a:b]:
                        raise HTTPException(409,"Vị trí đoạn không khớp PDF.")
                    if render and p == page:
                        r["boxes"].extend(_rectangles(src,texts[p],a,b))
                if r["text"] != "\n".join(s["text"] for s in r["spans"]):
                    raise HTTPException(409,"Nội dung không khớp vị trí nguồn.")
            return raw, chunks, removed

    @app.get("/api/pages/{fid}/{page}")
    def detail(fid:str,page:int):
        raw, chunks, removed = verified_page(fid,page,True)
        with _review_db(reviews) as db:
            review = db.execute("SELECT * FROM comparisons WHERE snapshot=? AND file_id=? AND page=?",
                                (snapshot,fid,page)).fetchone()
        return dict(v1=raw,v2=chunks,omitted=removed,snapshot=snapshot,
                    review=dict(review) if review else dict(verdict="pending",note="",revision=0))

    @app.put("/api/pages/{fid}/{page}")
    def save(fid:str,page:int,body:PageReview,x_review:str=Header("")):
        if x_review != "local":
            raise HTTPException(403,"Thiếu thông tin phiên duyệt.")
        if snapshot != body.snapshot:
            raise HTTPException(409,"Phiên bản đã đổi. Hãy tải lại trang.")
        verified_page(fid,page,False)
        with _review_db(reviews) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT revision FROM comparisons WHERE snapshot=? AND file_id=? AND page=?",
                             (snapshot,fid,page)).fetchone()
            if body.revision != (old[0] if old else 0):
                raise HTTPException(409,"Trang vừa được sửa ở tab khác. Hãy tải lại.")
            body.revision += 1
            db.execute("""INSERT OR REPLACE INTO comparisons(snapshot,file_id,page,verdict,note,revision)
                        VALUES(?,?,?,?,?,?)""",(snapshot,fid,page,body.verdict,body.note,body.revision))
        return body

    return app
