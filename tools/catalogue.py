#!/usr/bin/env python3
"""Command-line client for agents. Standard library only; see AGENTS.md."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASES = [os.environ["LIBRARY_URL"]] if os.environ.get("LIBRARY_URL") else [
    "http://127.0.0.1:3001", "http://host.docker.internal:3001"]


def call(path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    for base in BASES:
        request = urllib.request.Request(base + "/api/" + path, data, method=method,
                                         headers={"X-Library": "1", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            sys.exit(f"HTTP {error.code}: {error.read().decode()}")
        except (urllib.error.URLError, OSError) as error:
            last = error
    sys.exit(f"Catalogue unreachable at {', '.join(BASES)}: {last}")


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
    args = parser.parse_args()
    if args.command == "show":
        print(json.dumps(call(f"books/{args.id}"), ensure_ascii=False, indent=1))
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
    main()
