"""SQLite storage. One connection per call; the service is the only writer."""
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS editions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, revision INTEGER NOT NULL DEFAULT 1, isbn TEXT UNIQUE, title TEXT NOT NULL, authors TEXT NOT NULL DEFAULT '[]',
  language TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '', year INTEGER, pages INTEGER,
  description TEXT NOT NULL DEFAULT '',
  provenance TEXT NOT NULL DEFAULT '{}', search TEXT NOT NULL DEFAULT '', created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS copies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, edition_id INTEGER NOT NULL REFERENCES editions ON DELETE CASCADE,
  owner TEXT NOT NULL DEFAULT '', shelf TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS copies_edition ON copies(edition_id);
CREATE TABLE IF NOT EXISTS reading(
  edition_id INTEGER NOT NULL REFERENCES editions ON DELETE CASCADE, person TEXT NOT NULL,
  status TEXT NOT NULL, rating INTEGER, recall INTEGER, note TEXT NOT NULL DEFAULT '',
  vault_note TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(edition_id, person));
CREATE TABLE IF NOT EXISTS reviews(
  edition_id INTEGER PRIMARY KEY REFERENCES editions ON DELETE CASCADE, summary TEXT NOT NULL,
  themes TEXT NOT NULL, sources TEXT NOT NULL, confidence TEXT NOT NULL, author TEXT NOT NULL,
  created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS covers(
  edition_id INTEGER PRIMARY KEY REFERENCES editions ON DELETE CASCADE, jpeg BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS unresolved(
  isbn TEXT PRIMARY KEY, owner TEXT NOT NULL, shelf TEXT NOT NULL, note TEXT NOT NULL, created TEXT NOT NULL);
"""
EDITION = ("title", "authors", "language", "publisher", "year", "pages", "description")


class Duplicate(Exception):
    def __init__(self, book_id):
        super().__init__(book_id)
        self.book_id = book_id


class Stale(Exception):
    """The caller edited an older version than the one stored."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fold(text):
    text = unicodedata.normalize("NFD", text.casefold().replace("й", "\0"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\w\0]+", " ", text).replace("\0", "й")


def stems(query):
    """Shorten long words so that common Russian and German endings still match."""
    cut = lambda w: 0 if w.isdecimal() or len(w) < 5 else 1 if len(w) < 6 else 2 if len(w) < 8 else 3
    return [w[:len(w) - cut(w)] for w in fold(query).split()]


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "library.sqlite3"
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _index(self, db, book_id):
        row = db.execute("SELECT * FROM editions WHERE id=?", (book_id,)).fetchone()
        review = db.execute("SELECT themes FROM reviews WHERE edition_id=?", (book_id,)).fetchone()
        parts = [row["title"], *json.loads(row["authors"]), row["publisher"], row["description"],
                 row["isbn"] or "", *(json.loads(review["themes"]) if review else [])]
        db.execute("UPDATE editions SET search=? WHERE id=?", (fold(" ".join(parts)), book_id))

    def _books(self, db, where="", args=()):
        books = {}
        covers = {r[0] for r in db.execute("SELECT edition_id FROM covers")}
        for r in db.execute(f"SELECT * FROM editions {where} ORDER BY id DESC", args):
            b = dict(r)
            b.pop("search")
            b.update(authors=json.loads(b["authors"]), provenance=json.loads(b["provenance"]),
                     has_cover=b["id"] in covers, copies=[], reading=[], review=None)
            books[b["id"]] = b
        for table in ("copies", "reading", "reviews"):
            for r in db.execute(f"SELECT * FROM {table}"):
                row = dict(r)
                book = books.get(row.pop("edition_id"))
                if not book:
                    continue
                if table == "reviews":
                    row.update(themes=json.loads(row["themes"]), sources=json.loads(row["sources"]))
                    book["review"] = row
                else:
                    book[table].append(row)
        return list(books.values())

    def search(self, q="", language="", owner="", shelf="", status="", reviewed=None):
        words = stems(q)
        where = "WHERE " + " AND ".join(["instr(search, ?) > 0"] * len(words)) if words else ""
        with self.db() as db:
            books = self._books(db, where, words)

        def keep(b):
            return ((not language or b["language"] == language)
                    and any((not owner or c["owner"] == owner) and (not shelf or c["shelf"] == shelf)
                            for c in b["copies"])
                    and (not status or any(r["status"] == status for r in b["reading"])
                         or (status == "unread" and not b["reading"]))
                    and (reviewed is None or bool(b["review"]) == reviewed))
        return [b for b in books if keep(b)]

    def get(self, book_id):
        with self.db() as db:
            return next(iter(self._books(db, "WHERE id=?", (book_id,))), None)

    def by_isbn(self, isbn):
        with self.db() as db:
            return next(iter(self._books(db, "WHERE isbn=?", (isbn,))), None)

    def create(self, book, copy, isbn=None, provenance=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = isbn and db.execute("SELECT id FROM editions WHERE isbn=?", (isbn,)).fetchone()
            if old:
                raise Duplicate(old["id"])
            values = [json.dumps(book[k], ensure_ascii=False) if k == "authors" else book[k] for k in EDITION]
            book_id = db.execute(
                f"INSERT INTO editions(isbn,provenance,created,{','.join(EDITION)}) VALUES(?,?,?{',?' * len(EDITION)})",
                (isbn, json.dumps(provenance or {}), now(), *values)).lastrowid
            self._copy(db, book_id, copy)
            self._index(db, book_id)
            db.execute("DELETE FROM unresolved WHERE isbn=?", (isbn,))
        return book_id

    def add_unresolved(self, isbn, copy, replace=False):
        """Remember a scanned ISBN that no source knows. It leaves the list when its book is created."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT id FROM editions WHERE isbn=?", (isbn,)).fetchone()
            if old:
                raise Duplicate(old["id"])
            db.execute("INSERT INTO unresolved VALUES(?,?,?,?,?) ON CONFLICT(isbn) DO "
                       + ("UPDATE SET owner=excluded.owner,shelf=excluded.shelf,note=excluded.note" if replace else "NOTHING"),
                       (isbn, copy["owner"], copy["shelf"], copy["note"], now()))
            return dict(db.execute("SELECT * FROM unresolved WHERE isbn=?", (isbn,)).fetchone())

    def unresolved(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM unresolved ORDER BY created, isbn")]

    def delete_unresolved(self, isbn):
        with self.db() as db:
            return db.execute("DELETE FROM unresolved WHERE isbn=?", (isbn,)).rowcount > 0

    def update(self, book_id, book, revision):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM editions WHERE id=?", (book_id,)).fetchone()
            if not row:
                return False
            if row["revision"] != revision:
                raise Stale
            provenance = json.loads(row["provenance"])
            for k in EDITION:
                value = json.dumps(book[k], ensure_ascii=False) if k == "authors" else book[k]
                if value != row[k]:
                    provenance[k] = "manual"
                    db.execute(f"UPDATE editions SET {k}=? WHERE id=?", (value, book_id))
            db.execute("UPDATE editions SET provenance=?,revision=revision+1 WHERE id=?",
                       (json.dumps(provenance), book_id))
            self._index(db, book_id)
        return True

    @staticmethod
    def _copy(db, book_id, copy):
        db.execute("INSERT INTO copies(edition_id,owner,shelf,note,created) VALUES(?,?,?,?,?)",
                   (book_id, copy["owner"], copy["shelf"], copy["note"], now()))

    def add_copy(self, book_id, copy):
        with self.db() as db:
            self._copy(db, book_id, copy)

    def update_copy(self, copy_id, copy):
        with self.db() as db:
            return db.execute("UPDATE copies SET owner=?,shelf=?,note=? WHERE id=?",
                              (copy["owner"], copy["shelf"], copy["note"], copy_id)).rowcount > 0

    def delete_copy(self, copy_id):
        """Remove one physical copy. The last copy stays: delete the book instead."""
        with self.db() as db:
            return db.execute("DELETE FROM copies WHERE id=? AND (SELECT count(*) FROM copies c "
                              "WHERE c.edition_id=copies.edition_id) > 1", (copy_id,)).rowcount > 0

    def delete(self, book_id):
        with self.db() as db:
            return db.execute("DELETE FROM editions WHERE id=?", (book_id,)).rowcount > 0

    def set_reading(self, book_id, r):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT revision FROM reading WHERE edition_id=? AND person=?",
                             (book_id, r["person"])).fetchone()
            if (old["revision"] if old else 0) != r["revision"]:
                raise Stale
            db.execute("INSERT OR REPLACE INTO reading VALUES(?,?,?,?,?,?,?,?,?)",
                       (book_id, r["person"], r["status"], r["rating"], r["recall"], r["note"],
                        r["vault_note"], now(), r["revision"] + 1))

    def set_review(self, book_id, r):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not r["replace"] and db.execute("SELECT 1 FROM reviews WHERE edition_id=?", (book_id,)).fetchone():
                raise Stale
            db.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?)",
                       (book_id, r["summary"], json.dumps(r["themes"], ensure_ascii=False),
                        json.dumps(r["sources"], ensure_ascii=False), r["confidence"], r["author"], now()))
            self._index(db, book_id)

    def set_cover(self, book_id, jpeg, source, *, revision=None, replace=False):
        """Automatic covers only fill an empty slot. Manual uploads use the edition revision."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT revision, provenance, EXISTS(SELECT 1 FROM covers WHERE edition_id=editions.id) AS has_cover "
                "FROM editions WHERE id=?", (book_id,)).fetchone()
            if row is None:
                return None
            if revision is None:
                if row["has_cover"]:
                    return None
            elif row["revision"] != revision or (row["has_cover"] and not replace):
                raise Stale
            db.execute("INSERT OR REPLACE INTO covers VALUES(?,?)", (book_id, jpeg))
            provenance = {**json.loads(row["provenance"]), "cover": source}
            db.execute("UPDATE editions SET provenance=?,revision=revision+? WHERE id=?",
                       (json.dumps(provenance), int(revision is not None), book_id))
            if revision is not None:
                return self._books(db, "WHERE id=?", (book_id,))[0]

    def cover(self, book_id):
        with self.db() as db:
            row = db.execute("SELECT jpeg FROM covers WHERE edition_id=?", (book_id,)).fetchone()
        return row and row["jpeg"]

    def facets(self):
        with self.db() as db:
            def values(sql):
                return [r[0] for r in db.execute(sql) if r[0]]
            return dict(
                total=db.execute("SELECT count(*) FROM editions").fetchone()[0],
                unreviewed=db.execute("SELECT count(*) FROM editions WHERE id NOT IN "
                                      "(SELECT edition_id FROM reviews)").fetchone()[0],
                unresolved=db.execute("SELECT count(*) FROM unresolved").fetchone()[0],
                languages=values("SELECT DISTINCT language FROM editions ORDER BY 1"),
                owners=values("SELECT DISTINCT owner FROM copies ORDER BY 1"),
                shelves=values("SELECT DISTINCT shelf FROM copies ORDER BY 1"),
                people=values("SELECT DISTINCT person FROM reading ORDER BY 1"))

    def backup(self, keep=14):
        folder = self.folder / "backups"
        folder.mkdir(exist_ok=True)
        target = folder / f"library-{date.today().isoformat()}.sqlite3"
        if not target.exists():
            partial = target.with_suffix(".partial")
            source, copy = sqlite3.connect(self.path), sqlite3.connect(partial)
            try:
                source.backup(copy)
            finally:
                copy.close()
                source.close()
            partial.replace(target)
        for old in sorted(folder.glob("library-*.sqlite3"))[:-keep]:
            old.unlink()
        return target
