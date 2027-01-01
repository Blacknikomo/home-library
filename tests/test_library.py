import asyncio
import io
import struct
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import zxingcpp
from fastapi.testclient import TestClient
from PIL import Image, ImageFilter

from library import isbn, scan, sources
from library.app import create_app
from library.store import Store

RU, EN, DE = "9785170878857", "9780141439518", "9783150000014"
H = {"X-Library": "1"}
MARC = """<r xmlns="http://www.loc.gov/MARC21/slim"><record>
<controlfield tag="008">230321s2016    ru |||||      00| ||rus c</controlfield>
<datafield tag="020"><subfield code="a">{isbn}</subfield></datafield>
<datafield tag="100"><subfield code="a">Goethe, Johann Wolfgang \x98von\x9c</subfield></datafield>
<datafield tag="245"><subfield code="a">Idiot</subfield></datafield>
<datafield tag="264"><subfield code="b">AST</subfield><subfield code="c">[2016]</subfield></datafield>
<datafield tag="300"><subfield code="a">636 Seiten</subfield></datafield>{more}</record></r>"""


def barcode(text=EN):
    image = Image.fromarray(zxingcpp.write_barcode(zxingcpp.BarcodeFormat.EAN13, text, width=500, height=250))
    page = Image.new("L", (1400, 1000), 200)
    page.paste(image.convert("L"), (300, 300))
    return page


def data(image, kind="JPEG"):
    out = io.BytesIO()
    image.save(out, kind)
    return out.getvalue()


@pytest.mark.parametrize("text,expected", [
    ("978-0-14-143951-8", EN), ("0141439513", EN), ("ISBN 0-8044-2957-X", "9780804429573"),
    ("ISBN-13: 978 0141439518", EN), ("9780141439519", None), ("4006381333931", None), ("", None),
    ("٩٧٨٠١٤١٤٣٩٥١٨", None)])
def test_isbn(text, expected):
    assert isbn.normalize(text) == expected


@pytest.mark.parametrize("change", [
    lambda i: i, lambda i: i.rotate(8, expand=True, fillcolor=200), lambda i: i.rotate(90, expand=True),
    lambda i: i.filter(ImageFilter.GaussianBlur(1.2)), lambda i: i.point(lambda p: 90 + p // 5)])
def test_scan(change):
    assert scan.read_isbns(data(change(barcode()))) == [EN]


def test_scan_formats_and_failures():
    assert scan.read_isbns(data(barcode(), "HEIF")) == [EN]
    assert scan.read_isbns(data(Image.new("L", (800, 600), 255))) == []
    two = Image.new("L", (1400, 2000), 200)
    two.paste(barcode(EN), (0, 0))
    two.paste(barcode(DE), (0, 1000))
    assert set(scan.read_isbns(data(two))) == {EN, DE}
    with pytest.raises(scan.BadImage):
        scan.read_isbns(b"not a photo")
    with pytest.raises(scan.BadImage):
        scan.read_isbns(data(barcode())[:3000])


def test_marc():
    book = sources.parse_marc(MARC.format(isbn=RU, more=""), RU)
    assert book == dict(title="Idiot", authors=["Johann Wolfgang von Goethe"], language="ru",
                        publisher="AST", year=2016, pages=636)
    original = '<datafield tag="880"><subfield code="6">245-01</subfield><subfield code="a">Идиот</subfield></datafield>'
    assert sources.parse_marc(MARC.format(isbn=RU, more=original), RU)["title"] == "Идиот"
    assert sources.parse_marc(MARC.format(isbn=EN, more=""), RU) == {}
    cancelled = f'<datafield tag="020"><subfield code="z">{RU}</subfield></datafield>'
    assert sources.parse_marc(MARC.format(isbn=EN, more=cancelled), RU) == {}


@pytest.mark.parametrize("role,kept", [
    ('<subfield code="e">author.</subfield>', True), ('<subfield code="4">aut</subfield>', True),
    ('<subfield code="4">http://id.loc.gov/vocabulary/relators/aut</subfield>', True),
    ('<subfield code="e">translator.</subfield>', False), ("", False)])
def test_marc_second_author(role, kept):
    more = f'<datafield tag="700"><subfield code="a">Werner, Jana,</subfield>{role}</datafield>'
    authors = sources.parse_marc(MARC.format(isbn=EN, more=more), EN)["authors"]
    assert authors[1:] == (["Jana Werner"] if kept else [])


@pytest.mark.parametrize("text,expected", [
    ("Old tales. With stories on the c[Bokinfo]", "Old tales. With stories on the…"),
    ("Two classic tales.[Bokinfo]", "Two classic tales."), ("Plain text", "Plain text")])
def test_libris_description(text, expected):
    xml = MARC.format(isbn=EN, more=f'<datafield tag="520"><subfield code="a">{text}</subfield></datafield>')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=xml))) as c:
            return await sources.libris(c, EN)
    assert asyncio.run(run())["description"] == expected


def test_merge_prefers_cyrillic():
    book, origin = sources.merge(RU, [("openlibrary", {"title": "Idiot", "pages": 5}), ("k10plus", {"title": "Идиот"})])
    assert (book["title"], origin["title"], book["pages"], book["language"]) == ("Идиот", "k10plus", 5, "ru")


def test_source_order():
    assert [[n for n, _ in sources.route(i)][0] for i in (RU, DE, EN)] == ["fantlab", "dnb", "openlibrary"]
    assert [[n for n, _ in sources.route(i)].count("loc") for i in (RU, DE, EN, "9798893732740")] == [0, 0, 1, 1]


def test_cover_hosts():
    assert sources.cover_allowed("https://ia800.us.archive.org/x.jpg")
    for url in ("http://127.0.0.1/", "https://evilfantlab.ru/", "https://fantlab.ru@localhost/", "file:///etc/passwd"):
        assert not sources.cover_allowed(url)


def remote(request):
    host = request.url.host
    if host == "openlibrary.org":
        code = request.url.params["bibkeys"][5:]
        return httpx.Response(200, json={} if code == DE else {f"ISBN:{code}": {
            "title": "Pride and Prejudice", "authors": [{"name": "Jane Austen"}], "publish_date": "2003",
            "cover": {"large": "https://covers.openlibrary.org/b/1.jpg"}}})
    if host == "covers.openlibrary.org":
        return httpx.Response(302, headers={"location": "https://ia1.archive.org/c.jpg"})
    if host == "ia1.archive.org":
        return httpx.Response(200, content=data(Image.new("RGB", (300, 450), "red")))
    if host == "services.dnb.de":
        return httpx.Response(500)
    return httpx.Response(200, content=b"<empty/>")


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, "192.168.7.0/24", ["my-mac.local"],
                     lambda: httpx.AsyncClient(transport=httpx.MockTransport(remote)))
    with TestClient(app, base_url="http://my-mac.local:3001", client=("192.168.7.5", 5), headers=H) as c:
        yield c


def add(client, title="Книга", code=None, copy=None, **book):
    return client.post("/api/books", json={"isbn": code, "book": {"title": title, **book}, "copy": copy or {}})


def test_scan_to_catalogue(client):
    assert client.post("/api/scan", content=data(barcode())).json() == {"isbns": [EN]}
    found = client.get(f"/api/lookup/{EN}").json()
    assert found["sources"] == {"loc": "missing", "libris": "missing", "dnb": "error", "k10plus": "missing", "openlibrary": "found"}
    assert found["book"]["title"] == "Pride and Prejudice"


def test_cover_and_provenance(client):
    # FantLab replies with garbage here: a failed source must not lose the cover.
    found = client.get(f"/api/lookup/{RU}").json()["book"]
    saved = add(client, found["title"], RU, authors=found["authors"], year=1999).json()
    assert saved["provenance"] == {"title": "openlibrary", "authors": "openlibrary", "year": "manual", "cover": "openlibrary"}
    assert saved["has_cover"] and client.get(f"/api/books/{saved['id']}/cover").content[:2] == b"\xff\xd8"


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP", "HEIF"])
def test_upload_cover_formats(client, kind):
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover"
    image = Image.new("RGB", (800, 1200), "blue")
    response = client.put(url, params={"revision": book["revision"]}, content=data(image, kind),
                          headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 200
    assert response.json() == {**book, "has_cover": True, "revision": book["revision"] + 1,
                               "provenance": {**book["provenance"], "cover": "manual"}}
    response = client.get(url)
    assert response.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(response.content)) as cover:
        assert (cover.format, cover.size) == ("JPEG", (600, 900))


def test_upload_cover_orientation_and_source(client, monkeypatch):
    async def unexpected_request(*args, **kwargs):
        pytest.fail("A cover source URL must never be fetched")

    monkeypatch.setattr(client.app.state.client, "send", unexpected_request)
    monkeypatch.setattr(sources, "fetch_cover", unexpected_request)
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover"
    image = Image.new("RGB", (80, 60), "red")
    image.paste("blue", (40, 0, 80, 60))
    exif = Image.Exif()
    exif[274] = 6  # rotate clockwise
    exif[270] = "metadata"
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif, comment=b"metadata")
    source = "https://example.test/cover?a=1&b=2#front"
    response = client.put(url, params={"revision": book["revision"], "source": source},
                          content=out.getvalue())
    assert response.status_code == 200
    assert response.json()["provenance"] == {**book["provenance"], "cover": source}
    with Image.open(io.BytesIO(client.get(url).content)) as cover:
        assert cover.size == (60, 80)
        assert not cover.getexif()
        assert "comment" not in cover.info
        assert cover.getpixel((30, 20))[0] > 240 and cover.getpixel((30, 60))[2] > 240


@pytest.mark.parametrize("tag", [282, 296])  # XResolution, ResolutionUnit
def test_upload_cover_rotates_with_malformed_exif(client, tag):
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover"
    # Build EXIF directly so Pillow cannot normalize the invalid ASCII field at save time.
    exif = (b"Exif\0\0II" + struct.pack("<HIH", 42, 8, 2)
            + struct.pack("<HHIH2x", 274, 3, 1, 6)
            + struct.pack("<HHI4sI", tag, 2, 3, b"in\0\0", 0))
    image = Image.new("RGB", (80, 60), "red")
    image.paste("blue", (40, 0, 80, 60))
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif)

    assert client.put(url, params={"revision": book["revision"]}, content=out.getvalue()).status_code == 200
    with Image.open(io.BytesIO(client.get(url).content)) as cover:
        assert cover.size == (60, 80)
        assert not cover.getexif()
        assert cover.getpixel((30, 20))[0] > 240 and cover.getpixel((30, 60))[2] > 240


def test_upload_cover_scales_16_bit_grayscale_png(client):
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover"
    row = [level for level in (0, 16384, 32768, 65535) for _ in range(24)]
    image = Image.frombytes("I;16", (96, 64), struct.pack("<96H", *row) * 64)

    assert client.put(url, params={"revision": book["revision"]}, content=data(image, "PNG")).status_code == 200
    with Image.open(io.BytesIO(client.get(url).content)) as cover:
        assert cover.mode == "L"
        for x, expected in enumerate((0, 64, 128, 255)):
            assert cover.getpixel((x * 24 + 12, 32)) == pytest.approx(expected, abs=2)


def test_upload_cover_revision_and_automatic_save(client):
    found = client.get(f"/api/lookup/{RU}").json()["book"]
    book = add(client, found["title"], RU).json()
    book_url = f"/api/books/{book['id']}"
    url = book_url + "/cover"
    original = client.get(url).content
    jpeg = data(Image.new("RGB", (80, 120), "blue"))
    assert client.put(url, params={"revision": book["revision"]}, content=jpeg).status_code == 409
    assert client.get(url).content == original

    params = {"revision": book["revision"], "replace": "true"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.put(url, params=params, content=jpeg), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    saved = next(response.json() for response in responses if response.status_code == 200)
    assert saved["revision"] == book["revision"] + 1
    assert saved["provenance"] == {**book["provenance"], "cover": "manual"}
    replacement = client.get(url).content
    assert replacement != original
    assert client.put(book_url, json={"title": "Изменение", "revision": book["revision"]}).status_code == 409
    client.app.state.store.set_cover(book["id"], original, "late")
    assert client.get(url).content == replacement
    assert client.get(book_url).json() == saved


def test_upload_cover_rejects_bad_requests(client, monkeypatch):
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover"
    params = {"revision": book["revision"]}
    image = Image.new("RGB", (80, 120), "red")
    jpeg = data(image)

    assert client.put(url, params=params, content=jpeg, headers={"X-Library": ""}).status_code == 403
    assert client.put("/api/books/0/cover", params=params, content=jpeg).status_code == 404
    assert client.put(url, content=jpeg).status_code == 422
    for invalid in (b"", b"not an image", jpeg[:-40], data(image, "PNG")[:50],
                    data(image, "WEBP")[:-20], data(image, "HEIF")[:-20], data(image, "GIF")):
        response = client.put(url, params=params, content=invalid, headers={"Content-Type": "image/jpeg"})
        assert response.status_code == 422
    for source in ("", "file:///cover.jpg", "https:///cover.jpg", "https://[bad", "https://example.test:bad",
                   "https://user:pass@example.test/cover.jpg", "https://@example.test/",
                   "https://example.test/" + "a" * 1000):
        assert client.put(url, params={**params, "source": source}, content=jpeg).status_code == 422
    monkeypatch.setattr(scan, "MAX_PIXELS", 9599)
    assert client.put(url, params=params, content=jpeg).status_code == 422
    assert client.get(url).status_code == 404
    assert client.get(f"/api/books/{book['id']}").json() == book


def test_upload_cover_body_limit(client):
    book = add(client).json()
    url = f"/api/books/{book['id']}/cover?revision={book['revision']}"
    jpeg = data(Image.new("RGB", (80, 120), "red"))
    assert client.put(url, content=jpeg, headers={"Content-Length": "00025000001"}).status_code == 413
    assert client.put(url, content=iter([b"x" * 25_000_001])).status_code == 413
    response = client.put(url, content=iter([jpeg, bytes(25_000_000 - len(jpeg))]))
    assert response.status_code == 200


def test_no_duplicates(client):
    first = add(client, code=EN).json()
    again = add(client, code="0141439513")
    assert again.status_code == 409 and again.json()["detail"]["id"] == first["id"]
    assert client.get("/api/lookup/0141439513").json()["existing"]["id"] == first["id"]
    book = client.post(f"/api/books/{first['id']}/copies", json={"owner": "A", "shelf": "1"}).json()
    one, two = (c["id"] for c in book["copies"])
    assert client.delete(f"/api/copies/{one}").status_code == 204
    assert client.delete(f"/api/copies/{two}").status_code == 409


def test_search_and_filters(client):
    add(client, "Ёлка и старые книги", language="ru", copy={"owner": "A", "shelf": "зал"})
    add(client, "Über die Bücher", language="de", copy={"owner": "B"})
    add(client, "Чайка", authors=["Фёдор Достоевский"])
    for q, n in (("книга", 1), ("елка", 1), ("bucher", 1), ("СТАРАЯ", 1), ("чайки", 1), ("достоевского", 1), ("100%", 0), ("", 3)):
        assert len(client.get("/api/books", params={"q": q}).json()) == n, q
    assert [b["language"] for b in client.get("/api/books?owner=B").json()] == ["de"]
    assert len(client.get("/api/books?status=unread").json()) == 3


def test_reading_and_review(client):
    book = add(client).json()
    url = f"/api/books/{book['id']}"
    assert client.put(url + "/reading", json={"person": "A", "status": "read", "rating": 6}).status_code == 422
    client.put(url + "/reading", json={"person": "A", "status": "read", "rating": 4, "recall": 1})
    client.put(url + "/reading", json={"person": "A", "status": "reading", "rating": 5, "revision": 1})
    review = {"summary": "Достаточно длинный обзор.", "themes": ["космос"], "sources": [], "confidence": "high", "author": "m"}
    assert client.put(url + "/review", json=review).status_code == 422
    assert client.put(url + "/review", json={**review, "confidence": "low"}).status_code == 200
    saved = client.get(url).json()
    assert [r["rating"] for r in saved["reading"]] == [5] and saved["review"]["confidence"] == "low"
    assert len(client.get("/api/books?q=космоса").json()) == 1
    assert client.get("/api/books?reviewed=false").json() == []
    edited = client.put(url, json={"title": "Новая", "revision": 1}).json()
    assert edited["provenance"]["title"] == "manual" and edited["review"]
    assert client.delete(url).status_code == 204 and client.get(url).status_code == 404


def test_stale_edits_are_refused(client):
    book = add(client).json()
    url = f"/api/books/{book['id']}"
    assert client.put(url, json={"title": "Один", "revision": 1}).json()["revision"] == 2
    assert client.put(url, json={"title": "Два", "revision": 1}).status_code == 409
    reading = {"person": "A", "status": "read"}
    assert client.put(url + "/reading", json=reading).status_code == 200
    assert client.put(url + "/reading", json=reading).status_code == 409
    review = {"summary": "Достаточно длинный обзор.", "sources": ["https://a.example/1"], "confidence": "high", "author": "m"}
    assert client.put(url + "/review", json={**review, "sources": [" "]}).status_code == 422
    assert [client.put(url + "/review", json=r).status_code for r in
            (review, review, {**review, "replace": True})] == [200, 409, 200]
    assert client.get(url).json()["title"] == "Один"


def test_ids_are_never_reused(client):
    old = add(client, "Старая").json()
    client.delete(f"/api/books/{old['id']}")
    new = add(client, "Новая").json()
    assert new["id"] != old["id"] and new["copies"][0]["id"] != old["copies"][0]["id"]
    client.app.state.store.set_cover(old["id"], b"x", "late")
    assert client.delete(f"/api/books/{old['id']}").status_code == 404
    assert not client.get(f"/api/books/{new['id']}").json()["has_cover"]


def test_filters_match_one_copy(client):
    book = add(client, copy={"owner": "A", "shelf": "1"}).json()
    client.post(f"/api/books/{book['id']}/copies", json={"owner": "B", "shelf": "2"})
    assert client.get("/api/books?owner=A&shelf=2").json() == []
    assert len(client.get("/api/books?owner=B&shelf=2").json()) == 1


def test_bad_cover_does_not_fail_saving(client, monkeypatch):
    real = sources.merge
    def merge(*args):
        book, origin = real(*args)
        return {**book, "cover_url": "https://[bad"}, {**origin, "cover_url": "x"}
    monkeypatch.setattr(sources, "merge", merge)
    client.get(f"/api/lookup/{RU}")
    saved = add(client, code=RU)
    assert saved.status_code == 201 and not saved.json()["has_cover"]


def test_access(client, tmp_path):
    assert client.get("/").status_code == 200
    assert client.get("/api/books", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/books", json={}, headers={"X-Library": ""}).status_code == 403
    assert client.post("/api/books", content=b"x" * 100_001).status_code == 413
    outside = TestClient(client.app, base_url="http://my-mac.local", client=("8.8.8.8", 5))
    assert outside.get("/api/books").status_code == 403
    with pytest.raises(ValueError):
        create_app(tmp_path, "8.8.8.0/24")


def test_scanner_files(client):
    page = client.get("/")
    assert "script-src 'self' 'wasm-unsafe-eval';" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    wasm = client.get("/static/vendor/zxing-wasm-3.1.9/reader/zxing_reader.wasm")
    assert wasm.headers["content-type"] == "application/wasm" and "immutable" in wasm.headers["cache-control"]
    for name in ("worker.min.js", "tesseract-core-simd-lstm.wasm.js", "eng.traineddata.gz"):
        assert client.get("/static/vendor/tesseract-7.0.0/" + name).status_code == 200
    assert client.get("/static/vendor/missing.js").headers["cache-control"] == "no-store"


def test_unresolved(client):
    def keep(shelf, **more):
        return client.post("/api/unresolved", json={"isbn": "978-3-15-000001-4", "copy": {"owner": "A", "shelf": shelf}, **more})
    assert keep("1").json()["shelf"] == "1"
    assert keep("2").json()["shelf"] == "1"  # a repeated scan keeps what was stored
    assert keep("3", replace=True).json()["shelf"] == "3"
    assert [r["isbn"] for r in client.get("/api/unresolved").json()] == [DE]
    assert client.get("/api/facets").json()["unresolved"] == 1 and client.get("/api/books").json() == []
    book = add(client, "Faust", DE).json()
    assert client.get("/api/unresolved").json() == []
    assert keep("1").json()["detail"]["id"] == book["id"]
    assert client.post("/api/unresolved", json={"isbn": "123"}).status_code == 422
    client.post("/api/unresolved", json={"isbn": RU})
    assert [client.delete(f"/api/unresolved/{RU}").status_code for _ in range(2)] == [204, 404]


def test_backup_restores(tmp_path):
    store = Store(tmp_path / "a")
    empty = dict(authors=["Я"], language="", publisher="", year=None, pages=None, description="")
    store.create(dict(title="Книга", **empty), dict(owner="", shelf="", note=""), EN)
    store.set_cover(1, b"jpeg", "test")
    folder = tmp_path / "a/backups"
    folder.mkdir()
    for n in range(10, 30):
        (folder / f"library-2020-01-{n}.sqlite3").touch()
    copy = store.backup()
    assert len(list(folder.iterdir())) == 14
    (tmp_path / "b").mkdir()
    (tmp_path / "b/library.sqlite3").write_bytes(copy.read_bytes())
    assert Store(tmp_path / "b").by_isbn(EN)["authors"] == ["Я"]
    assert Store(tmp_path / "b").cover(1) == b"jpeg"
