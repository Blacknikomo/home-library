import hashlib
import io
import json
import sys
import urllib.parse
import zipfile

import pytest

from tools import catalogue


BOOK = {"id": 8, "title": "Title", "isbn": "9780141439518", "revision": 3, "has_cover": False}
SOURCE = "https://example.org/books?a=1&b=2"
IMAGE = b"\xff\xd8\xffsample"


def test_cover_file(tmp_path, monkeypatch):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(IMAGE)
    requests = []

    def respond(request, timeout):
        requests.append(request)
        return io.BytesIO(json.dumps(dict(BOOK, has_cover=True)).encode())

    monkeypatch.setattr(catalogue, "BASES", ["http://localhost"])
    monkeypatch.setattr(catalogue.urllib.request, "urlopen", respond)
    monkeypatch.setattr(sys, "argv", ["catalogue.py", "cover", "8", str(photo), "--source", SOURCE])
    with pytest.raises(SystemExit, match="--replace"):
        catalogue.main()
    assert len(requests) == 1
    sys.argv.append("--replace")
    catalogue.main()
    upload = requests[-1]
    assert upload.get_method() == "PUT" and upload.data == IMAGE
    assert upload.get_header("X-library") == "1"
    assert upload.get_header("Content-type") == "application/octet-stream"
    url = urllib.parse.urlsplit(upload.full_url)
    assert url.path == "/api/books/8/cover"
    assert urllib.parse.parse_qs(url.query) == {"revision": ["3"], "source": [SOURCE], "replace": ["true"]}


def make_archive(path, rows):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(rows))
        archive.writestr("covers/9780141439518.jpg", IMAGE)


ROW = dict(BOOK, file="covers/9780141439518.jpg", source=SOURCE, status="new",
           sha256=hashlib.sha256(IMAGE).hexdigest())


def test_import_filters_and_dry_run(tmp_path, monkeypatch):
    path = tmp_path / "covers.zip"
    make_archive(path, [ROW, dict(ROW, id=9, status="candidate"), dict(ROW, id=10),
                        dict(ROW, id=11, isbn=None), dict(ROW, id=12, title="Other"),
                        dict(ROW, id=13, status="replacement"), dict(ROW, id=14, isbn="9783150000014")])
    books = [dict(BOOK, id=i, has_cover=i == 10) for i in range(8, 15)]
    monkeypatch.setattr(catalogue, "call", lambda path: books)
    uploads = []
    monkeypatch.setattr(catalogue, "upload_cover", lambda *args: uploads.append(args))
    catalogue.import_covers(path, False)
    assert not uploads
    catalogue.import_covers(path, True)
    assert uploads == [(BOOK, IMAGE, SOURCE)]


@pytest.mark.parametrize("change", [{"sha256": "bad"}, {"file": "../elsewhere.jpg"}])
def test_bad_archive_never_uploads(tmp_path, monkeypatch, change):
    path = tmp_path / "covers.zip"
    make_archive(path, [dict(ROW, **change)])
    monkeypatch.setattr(catalogue, "call", lambda path: [BOOK])
    with pytest.raises(ValueError):
        catalogue.import_covers(path, True)


def test_import_continues_after_rejection(tmp_path, monkeypatch, capsys):
    path = tmp_path / "covers.zip"
    code = "9783150000014"
    other = dict(ROW, id=9, isbn=code, file=f"covers/{code}.jpg")
    make_archive(path, [ROW, other])
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(other["file"], IMAGE)
    monkeypatch.setattr(catalogue, "call", lambda path: [BOOK, dict(BOOK, id=9, isbn=code)])
    attempted = []

    def upload(book, data, source):
        attempted.append(book["id"])
        if book["id"] == 8:
            raise catalogue.urllib.error.HTTPError("", 409, "conflict", {}, None)

    monkeypatch.setattr(catalogue, "upload_cover", upload)
    with pytest.raises(SystemExit, match="Failed covers: 1"):
        catalogue.import_covers(path, True)
    assert attempted == [8, 9]
    assert "Book 8: HTTP 409" in capsys.readouterr().err


@pytest.mark.parametrize("source", ["", "file:///cover", "https://e.test/a b", "https://user:pw@e.test"])
def test_import_invalid_source(tmp_path, monkeypatch, source):
    path = tmp_path / "covers.zip"
    make_archive(path, [dict(ROW, source=source)])
    monkeypatch.setattr(catalogue, "call", lambda path: [BOOK])
    with pytest.raises(SystemExit, match="Failed covers: 1"):
        catalogue.import_covers(path, False)
