"""HTTP API and static pages, for the home network only."""
import asyncio
import io
import ipaddress
import os
import re
import struct
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, List, Literal, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import ExifTags, Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import isbn as isbns
from . import scan, sources
from .store import Duplicate, Stale, Store

STATIC = Path(__file__).parent / "static"
MAX_PHOTO = 25_000_000
MAX_JSON = 100_000
COVER_FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")
COVER_TRANSPOSE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
COVER_PATH = re.compile(r"/api/books/[^/]+/cover/?")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Book(Model):
    title: str = Field(min_length=1, max_length=500)
    authors: List[str] = Field(default_factory=list, max_length=30)
    language: str = Field("", max_length=10)
    publisher: str = Field("", max_length=300)
    year: Optional[int] = Field(None, ge=1400, le=2100)
    pages: Optional[int] = Field(None, ge=1, le=20000)
    description: str = Field("", max_length=10000)


class BookEdit(Book):
    revision: int  # the version the form was opened with


class Copy(Model):
    owner: str = Field("", max_length=60)
    shelf: str = Field("", max_length=60)
    note: str = Field("", max_length=1000)


class NewBook(Model):
    isbn: Optional[str] = None
    book: Book
    copy_: Copy = Field(default_factory=Copy, alias="copy")


class Unresolved(Model):
    isbn: str
    copy_: Copy = Field(default_factory=Copy, alias="copy")
    replace: bool = False  # otherwise the owner and shelf stored first are kept


class Reading(Model):
    person: str = Field(min_length=1, max_length=60)
    status: Literal["want", "reading", "read", "abandoned"]
    rating: Optional[int] = Field(None, ge=1, le=5)
    recall: Optional[int] = Field(None, ge=1, le=5)
    note: str = Field("", max_length=5000)
    vault_note: str = Field("", max_length=300)
    revision: int = 0  # 0 means there was no record for this person yet


class Review(Model):
    summary: str = Field(min_length=20, max_length=5000)
    themes: List[str] = Field(default_factory=list, max_length=12)
    sources: List[Annotated[str, StringConstraints(pattern=r"^https?://[^\s/]+\S*$", max_length=1000)]] = Field(default_factory=list, max_length=12)
    confidence: Literal["high", "medium", "low"]
    author: str = Field(min_length=1, max_length=80)
    replace: bool = False


def cover_jpeg(data, *, automatic=False):
    try:
        formats = None if automatic else COVER_FORMATS
        with Image.open(io.BytesIO(data), formats=formats) as image:
            if image.width * image.height > scan.MAX_PIXELS:
                return None
            if automatic and image.width < 40:
                return None  # catalogues return a tiny placeholder for a missing cover
            image.load()
            # Read only the orientation. Recover usable pixels even if EXIF is malformed.
            try:
                transpose = COVER_TRANSPOSE.get(image.getexif().get(ExifTags.Base.Orientation))
            except (OSError, ValueError, TypeError, SyntaxError, struct.error):
                transpose = None
            if image.format == "PNG" and (image.mode == "I" or image.mode.startswith("I;16")):
                cover = image.convert("I").point(lambda value: value * (1 / 257) + 0.5).convert("L")
            else:
                cover = image.convert("RGB")
            if transpose is not None:
                cover = cover.transpose(transpose)
            cover.thumbnail((600, 900))
            cover.info.clear()
            out = io.BytesIO()
            cover.save(out, "JPEG", quality=85)
            return out.getvalue()
    except (EOFError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def valid_cover_source(source):
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in source):
        return False
    try:
        url = urlsplit(source)
        port = url.port
        return (url.scheme in ("http", "https") and bool(url.hostname)
                and url.username is None and (port is None or 0 <= port <= 65535))
    except ValueError:
        return False


def create_app(folder, subnet=None, hosts=(), client_factory=sources.make_client):
    store = Store(folder)
    network = ipaddress.ip_network(subnet) if subnet else None
    if network and (not network.is_private or network.prefixlen < 8):
        raise ValueError("Configure a private home subnet")
    names = {"localhost", "127.0.0.1", "host.docker.internal", *(h.lower() for h in hosts)}
    lookups = {}  # ISBN -> last result, so that only lookup results supply download addresses

    @asynccontextmanager
    async def lifespan(app):
        async def backups():
            while True:
                try:
                    await asyncio.to_thread(store.backup)
                except Exception as error:
                    print("backup failed:", error, flush=True)
                await asyncio.sleep(3600)
        task = asyncio.create_task(backups())
        app.state.client = client_factory()
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await app.state.client.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    @app.exception_handler(Stale)
    async def stale(request, error):
        return JSONResponse({"detail": "Запись уже изменили в другом окне. Закройте форму и обновите страницу."}, 409)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        ip = ipaddress.ip_address(request.client.host)
        name = request.headers.get("host", "").lower().rsplit(":", 1)[0]
        if not (ip.is_loopback or (network and ip in network)) or name not in names:
            return Response(status_code=403)
        if request.method not in ("GET", "HEAD"):
            # Another site cannot send this header without CORS permission, which is never given.
            if request.headers.get("x-library") != "1":
                return Response(status_code=403)
            length = request.headers.get("content-length", "")
            cover_upload = request.method == "PUT" and COVER_PATH.fullmatch(request.url.path)
            if length or (request.method != "DELETE" and not cover_upload):
                limit = MAX_PHOTO if request.url.path == "/api/scan" or cover_upload else MAX_JSON
                if not length.isascii() or not length.isdecimal():
                    return Response(status_code=413)
                digits = length.lstrip("0") or "0"
                if len(digits) > len(str(limit)) or int(digits) > limit:
                    return Response(status_code=413)
        response = await call_next(request)
        vendored = request.url.path.startswith("/static/vendor/") and response.status_code == 200
        response.headers.setdefault(  # vendored paths carry a version, and the scanner is about 1 MB
            "Cache-Control", "public, max-age=31536000, immutable" if vendored else "no-store")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def require(book_id):
        book = store.get(book_id)
        if not book:
            raise HTTPException(404, "Книга не найдена")
        return book

    def parse_isbn(text):
        code = isbns.normalize(text)
        if not code:
            raise HTTPException(422, "Это не похоже на ISBN: контрольная цифра не сходится")
        return code

    async def find(code):
        known = lookups.get(code)
        if known and "error" not in known["sources"].values():
            return known
        result = await sources.lookup(app.state.client, code)
        if len(lookups) > 500:
            lookups.clear()
        lookups[code] = result  # kept even after a partial failure: saving needs the cover and origins
        return result

    @app.post("/api/scan")
    async def scan_photo(request: Request):
        # A raw body stays in memory; a multipart upload would be spooled to disk.
        try:
            return dict(isbns=await asyncio.to_thread(scan.read_isbns, await request.body()))
        except scan.BadImage:
            raise HTTPException(422, "Не удалось открыть фото")

    @app.get("/api/lookup/{text}")
    async def lookup(text: str):
        code = parse_isbn(text)
        existing = await asyncio.to_thread(store.by_isbn, code)
        if existing:
            return dict(isbn=code, existing=existing)
        return await find(code)

    @app.get("/api/books")
    def books(q: str = "", language: str = "", owner: str = "", shelf: str = "", status: str = "",
              reviewed: Optional[bool] = None):
        return store.search(q, language, owner, shelf, status, reviewed)

    @app.get("/api/facets")
    def facets():
        return store.facets()

    @app.post("/api/books", status_code=201)
    async def add(body: NewBook):
        code = parse_isbn(body.isbn) if body.isbn else None
        found = lookups.get(code) or dict(book={}, provenance={})
        book = body.book.model_dump()
        provenance = {k: found["provenance"][k] if v == found["book"].get(k) else "manual"
                      for k, v in book.items() if v}
        try:
            book_id = await asyncio.to_thread(store.create, book, body.copy_.model_dump(), code, provenance)
        except Duplicate as error:
            raise HTTPException(409, dict(message="Эта книга уже есть в каталоге", id=error.book_id))
        url = found["book"].get("cover_url")
        if url:
            try:
                data = await sources.fetch_cover(app.state.client, url)
                if data:
                    jpeg = await asyncio.to_thread(cover_jpeg, data, automatic=True)
                    if jpeg is not None:
                        await asyncio.to_thread(store.set_cover, book_id, jpeg, found["provenance"]["cover_url"])
            except Exception as error:  # the book is already saved; a cover is optional
                print("cover failed:", type(error).__name__, flush=True)
        return await asyncio.to_thread(store.get, book_id)

    @app.get("/api/unresolved")
    def unresolved():
        return store.unresolved()

    @app.post("/api/unresolved", status_code=201)
    def add_unresolved(body: Unresolved):
        try:
            return store.add_unresolved(parse_isbn(body.isbn), body.copy_.model_dump(), body.replace)
        except Duplicate as error:
            raise HTTPException(409, dict(message="Эта книга уже есть в каталоге", id=error.book_id))

    @app.delete("/api/unresolved/{text}", status_code=204)
    def delete_unresolved(text: str):
        if not store.delete_unresolved(parse_isbn(text)):
            raise HTTPException(404, "Этого ISBN нет в списке")

    @app.get("/api/books/{book_id}")
    def book(book_id: int):
        return require(book_id)

    @app.put("/api/books/{book_id}")
    def edit(book_id: int, body: BookEdit):
        require(book_id)
        store.update(book_id, body.model_dump(), body.revision)
        return store.get(book_id)

    @app.delete("/api/books/{book_id}", status_code=204)
    def delete(book_id: int):
        require(book_id)
        store.delete(book_id)

    @app.get("/api/books/{book_id}/cover")
    def cover(book_id: int):
        jpeg = store.cover(book_id)
        if not jpeg:
            raise HTTPException(404)
        return Response(jpeg, media_type="image/jpeg")

    @app.put("/api/books/{book_id}/cover")
    async def upload_cover(book_id: int, request: Request, revision: int, replace: bool = False,
                           source: Annotated[Optional[str], Query(max_length=1000)] = None):
        if source is not None and not valid_cover_source(source):
            raise HTTPException(422, "Источник должен быть ссылкой HTTP или HTTPS")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_PHOTO:
                raise HTTPException(413)
            data.extend(chunk)
        jpeg = await asyncio.to_thread(cover_jpeg, data)
        if jpeg is None:
            raise HTTPException(422, "Не удалось открыть обложку")
        book = await asyncio.to_thread(store.set_cover, book_id, jpeg, source or "manual",
                                       revision=revision, replace=replace)
        if book is None:
            raise HTTPException(404, "Книга не найдена")
        return book

    @app.post("/api/books/{book_id}/copies", status_code=201)
    def add_copy(book_id: int, body: Copy):
        require(book_id)
        store.add_copy(book_id, body.model_dump())
        return store.get(book_id)

    @app.put("/api/copies/{copy_id}", status_code=204)
    def edit_copy(copy_id: int, body: Copy):
        if not store.update_copy(copy_id, body.model_dump()):
            raise HTTPException(404, "Экземпляр не найден")

    @app.delete("/api/copies/{copy_id}", status_code=204)
    def delete_copy(copy_id: int):
        if not store.delete_copy(copy_id):
            raise HTTPException(409, "Последний экземпляр удаляется вместе с книгой")

    @app.put("/api/books/{book_id}/reading")
    def reading(book_id: int, body: Reading):
        require(book_id)
        store.set_reading(book_id, body.model_dump())
        return store.get(book_id)

    @app.put("/api/books/{book_id}/review")
    def review(book_id: int, body: Review):
        require(book_id)
        if not body.sources and body.confidence != "low":
            raise HTTPException(422, "Без источников допустима только уверенность low")
        store.set_review(book_id, body.model_dump())
        return store.get(book_id)

    app.mount("/static", StaticFiles(directory=STATIC))

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html")

    return app


def main():
    import socket
    import uvicorn
    port = int(os.environ.get("LIBRARY_PORT", "3001"))
    address = os.environ.get("LIBRARY_LAN_IP")
    hosts = [h for h in os.environ.get("LIBRARY_HOSTS", "").split(",") if h]
    app = create_app(os.environ.get("LIBRARY_DATA", "data"), os.environ.get("LIBRARY_SUBNET"),
                     [*hosts, *([address] if address else [])])
    listeners = []
    for host in ["127.0.0.1", *([address] if address else [])]:
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        listeners.append(s)
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False))
    server.run(sockets=listeners)


if __name__ == "__main__":
    main()
