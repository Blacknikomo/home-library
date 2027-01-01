#!/usr/bin/env python3
"""Command-line client for agents. Standard library only; see AGENTS.md."""
import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

BASES = [os.environ["LIBRARY_URL"]] if os.environ.get("LIBRARY_URL") else [
    "http://127.0.0.1:3001", "http://host.docker.internal:3001"]
MAX_PHOTO = 25_000_000


def call(path, method="GET", body=None):
    data = body
    if body is not None and not isinstance(body, bytes):
        data = json.dumps(body).encode()
    content_type = "application/octet-stream" if isinstance(body, bytes) else "application/json"
    for base in BASES:
        request = urllib.request.Request(base + "/api/" + path, data, method=method,
                                         headers={"X-Library": "1", "Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                # All later requests in this invocation must use the same catalogue.
                BASES[:] = [base]
                return json.load(response)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as error:
            last = error
    sys.exit(f"Catalogue unreachable at {', '.join(BASES)}: {last}")


def upload_cover(book, data, source=None, replace=False):
    params = {"revision": book["revision"]}
    if replace:
        params["replace"] = "true"
    if source:
        params["source"] = source
    return call(f"books/{book['id']}/cover?" + urllib.parse.urlencode(params), "PUT", data)


def read_image(stream):
    data = stream.read(MAX_PHOTO + 1)
    if not data or len(data) > MAX_PHOTO:
        raise ValueError("Expected a non-empty image up to 25 MB")
    return data


def valid_source(value):
    if not isinstance(value, str) or len(value) > 1000:
        return False
    try:
        url = urllib.parse.urlsplit(value)
        return (url.scheme in ("http", "https") and bool(url.hostname) and url.username is None
                and (url.port is None or url.port > 0)
                and not any(c.isspace() or not c.isprintable() or c == "\\" for c in value))
    except ValueError:
        return False


def import_covers(path, apply):
    """Only add verified, missing covers. Never extract archive paths to disk."""
    books = {b["id"]: b for b in call("books")}
    with zipfile.ZipFile(path) as archive:
        if archive.getinfo("manifest.json").file_size > 5_000_000:
            raise ValueError("Cover manifest too large")
        rows = json.loads(archive.read("manifest.json"))
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid cover manifest")
        pending = {}
        failed = 0
        for row in rows:
            if row["status"] != "new":
                continue
            book = books.get(row["id"])
            if not book or book["has_cover"] or not book["isbn"]:
                continue
            if book["isbn"] != row["isbn"] or book["title"] != row["title"]:
                continue
            name = f"covers/{book['isbn']}.jpg"
            if row["file"] != name or name in pending:
                raise ValueError(f"Unexpected or duplicate cover for book {book['id']}")
            with archive.open(name) as stream:
                data = read_image(stream)
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError(f"Checksum mismatch for book {book['id']}")
            if not valid_source(row.get("source")) or not data.startswith(b"\xff\xd8\xff"):
                print(f"Book {book['id']}: invalid source or JPEG header", file=sys.stderr)
                failed += 1
                continue
            pending[name] = (book, row["source"])
        print(f"Matched: {len(pending)}, skipped: {len(rows) - len(pending) - failed}")
        if not apply:
            print("Dry run. Images are decoded by the server only with --apply.")
        else:
            for name, (book, source) in pending.items():
                try:
                    upload_cover(book, archive.read(name), source)
                    print("saved:", book["id"], flush=True)
                except urllib.error.HTTPError as error:
                    if error.code not in (404, 409, 413, 422):
                        raise
                    print(f"Book {book['id']}: HTTP {error.code}", file=sys.stderr)
                    failed += 1
        if failed:
            sys.exit(f"Failed covers: {failed}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="books as JSON lines, optionally filtered")
    listing.add_argument("query", nargs="?", default="")
    for name in ("language", "owner", "shelf", "status"):
        listing.add_argument("--" + name, default="")
    sub.add_parser("pending", help="books without a review")
    sub.add_parser("show", help="one full record").add_argument("id", type=int)
    sub.add_parser("unresolved", help="scanned ISBNs that no source knows")
    resolve = sub.add_parser("resolve", help="create the book for an unresolved ISBN from JSON on stdin")
    resolve.add_argument("isbn")
    review = sub.add_parser("review", help="save a review from JSON on stdin")
    review.add_argument("id", type=int)
    cover = sub.add_parser("cover", help="upload a cover image for an existing book")
    cover.add_argument("id", type=int)
    cover.add_argument("file")
    cover.add_argument("--source", help="source URL for attribution only")
    cover.add_argument("--replace", action="store_true", help="replace an existing cover")
    batch = sub.add_parser("import-covers", help="check a cover ZIP with manifest.json")
    batch.add_argument("archive")
    batch.add_argument("--apply", action="store_true", help="upload verified new covers")
    args = parser.parse_args()
    if args.command == "show":
        print(json.dumps(call(f"books/{args.id}"), ensure_ascii=False, indent=1))
    elif args.command in ("cover", "import-covers"):
        try:
            if args.command == "import-covers":
                import_covers(args.archive, args.apply)
            else:
                book = call(f"books/{args.id}")
                if book["has_cover"] and not args.replace:
                    sys.exit("Cover already present. Use --replace to change it.")
                with open(args.file, "rb") as stream:
                    saved = upload_cover(book, read_image(stream), args.source, args.replace)
                print("saved:", saved["id"])
        except urllib.error.HTTPError:
            raise
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, zlib.error, zipfile.BadZipFile) as error:
            parser.error(str(error))
    elif args.command == "unresolved":
        for row in call("unresolved"):
            print(json.dumps(row, ensure_ascii=False))
    elif args.command == "resolve":
        row = next((r for r in call("unresolved") if r["isbn"] == args.isbn), None)
        if not row:
            sys.exit("This ISBN is not in the unresolved list")
        copy = {k: row[k] for k in ("owner", "shelf", "note")}
        saved = call("books", "POST", {"isbn": args.isbn, "book": json.load(sys.stdin), "copy": copy})
        print("saved:", saved["id"], saved["title"])
    elif args.command == "review":
        saved = call(f"books/{args.id}/review", "PUT", json.load(sys.stdin))
        print("saved:", saved["title"])
    else:
        query = {"reviewed": "false"} if args.command == "pending" else {
            "q": args.query, "language": args.language, "owner": args.owner,
            "shelf": args.shelf, "status": args.status}
        for book in call("books?" + urllib.parse.urlencode(query)):
            book.pop("provenance")
            print(json.dumps(book, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as error:
        sys.exit(f"HTTP {error.code}: {error.read().decode(errors='replace')}")
