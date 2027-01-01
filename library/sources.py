"""Bibliographic lookups. Only the ISBN leaves the house."""
import asyncio
import re
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import httpx

from . import isbn as isbns

FIELDS = ("title", "authors", "language", "publisher", "year", "pages", "description", "cover_url")
LANGUAGES = {"rus": "ru", "ger": "de", "deu": "de", "eng": "en", "fre": "fr", "fra": "fr", "ita": "it",
             "spa": "es", "lat": "la", "pol": "pl", "ukr": "uk", "tur": "tr", "swe": "sv"}
COVER_HOSTS = ("openlibrary.org", "archive.org", "fantlab.ru")
MAX_COVER = 5_000_000
CYRILLIC = re.compile("[\u0400-\u04ff]")


def clean(text):
    text = re.sub("[\x80-\x9f]", "", text or "")  # MARC non-sorting marks
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text)).strip(" /:;,=")


def year(text):
    match = re.search(r"\b(1[4-9]\d\d|20\d\d)\b", text or "")
    return int(match[1]) if match else None


def number(text):
    match = re.search(r"\d+", str(text or ""))
    return int(match[0]) if match else None


def person(name):
    last, comma, first = clean(name).partition(",")
    return f"{first.strip()} {last}".strip() if comma else last


def parse_marc(xml, isbn13):
    """Pick the richest record that really carries this ISBN."""
    best = {}
    for record in ET.fromstring(xml).iter("{http://www.loc.gov/MARC21/slim}record"):
        fields = []
        for node in record:
            subs = {}
            for sub in node:
                subs.setdefault(sub.get("code"), []).append(sub.text or "")
            fields.append((node.get("tag"), node.text or "", subs))
        numbers = {isbns.normalize(v.split(" ")[0]) for t, _, s in fields if t == "020"
                   for v in s.get("a", [])}  # $z holds cancelled numbers
        if isbn13 not in numbers:
            continue

        def rows(tag):
            # Field 880 holds the original script of a transliterated field.
            original = [s for t, _, s in fields if t == "880" and s.get("6", [""])[0].startswith(tag)]
            return original or [s for t, _, s in fields if t == tag]

        def first(tag, code):
            return next((clean(s[code][0]) for s in rows(tag) if s.get(code)), "")

        title = ""
        for sub in rows("245")[:1]:
            title = ". ".join(clean(v).rstrip(".") for c in "abnp" for v in sub.get(c, [])
                               if clean(v) and not re.fullmatch(r"\[.*\]\.?", clean(v)))
        authors = []
        for tag in ("100", "700"):
            for sub in rows(tag):
                # The role is a code, a link ending with the code, or a word.
                author = (any(v.rsplit("/", 1)[-1] == "aut" for v in sub.get("4", []))
                          or any(clean(v).rstrip(".").lower() == "author" for v in sub.get("e", [])))
                name = person(sub.get("a", [""])[0])
                if name and name not in authors and (tag == "100" or author):
                    authors.append(name)
        control = next((v for t, v, _ in fields if t == "008"), "")
        code = first("041", "a") or control[35:38]
        out = dict(title=title, authors=authors, language=LANGUAGES.get(code, ""),
                   publisher=(first("264", "b") or first("260", "b")).strip("[]"),
                   year=year(first("264", "c") or first("260", "c")),
                   pages=number(first("300", "a")), description=first("520", "a"))
        out = {k: v for k, v in out.items() if v}
        if out.get("title") and len(out) > len(best):
            best = out
    return best


def parse_openlibrary(data, isbn13):
    book = data.get(f"ISBN:{isbn13}")
    if not book:
        return {}
    title = clean(book.get("title"))
    if book.get("subtitle"):
        title += ". " + clean(book["subtitle"])
    out = dict(title=title, authors=[clean(a["name"]) for a in book.get("authors", []) if a.get("name")],
               publisher=clean((book.get("publishers") or [{}])[0].get("name")),
               year=year(book.get("publish_date")), pages=book.get("number_of_pages"),
               cover_url=(book.get("cover") or {}).get("large"))
    return {k: v for k, v in out.items() if v}


def parse_fantlab(data, isbn13):
    def plain(text):
        return clean(re.sub(r"\[/?[^\]]*\]", "", text or ""))
    for item in data.get("matches") or []:
        if any(isbns.normalize(part) == isbn13 for part in re.split(r"[,;]", item.get("isbn") or "")):
            authors = re.findall(r"\[autor=\d+\](.*?)\[/autor\]", item.get("autors") or "")
            out = dict(title=plain(item.get("name")), authors=[clean(a) for a in authors] or
                       [clean(a) for a in plain(item.get("autors")).split(",") if clean(a)],
                       publisher=plain(item.get("publisher")), year=year(str(item.get("year"))))
            if str(item.get("edition_id") or "").isdecimal():
                out["cover_url"] = f"https://fantlab.ru/images/editions/big/{item['edition_id']}"
            return {k: v for k, v in out.items() if v}
    return {}


async def dnb(client, code):
    r = await client.get("https://services.dnb.de/sru/dnb", params=dict(
        version="1.1", operation="searchRetrieve", query=f"ISBN={code}",
        recordSchema="MARC21-xml", maximumRecords=5))
    return parse_marc(r.raise_for_status().content, code)


async def k10plus(client, code):
    r = await client.get("https://sru.k10plus.de/opac-de-627", params=dict(
        version="1.1", operation="searchRetrieve", query=f"pica.isb={code}",
        recordSchema="marcxml", maximumRecords=5))
    return parse_marc(r.raise_for_status().content, code)


async def loc(client, code):
    # The Library of Congress serves this interface over plain HTTP only.
    r = await client.get("http://lx2.loc.gov:210/lcdb", params=dict(
        version="1.1", operation="searchRetrieve", query=f"bath.isbn={code}",
        recordSchema="marcxml", maximumRecords=5))
    return parse_marc(r.raise_for_status().content, code)


async def libris(client, code):
    """Swedish union catalogue: book trade records cover recent gift editions that other libraries skip."""
    r = await client.get("https://libris.kb.se/xsearch", params=dict(query=f"isbn:{code}", format="marcxml", n=5))
    book = parse_marc(r.raise_for_status().content, code)
    if "description" in book:  # trade blurbs are cut mid-word and end with the supplier's name
        text, mark, _ = book["description"].partition("[Bokinfo]")
        if mark and not text.endswith((".", "!", "?")):
            text = text.rpartition(" ")[0] + "…"
        book["description"] = text
    return book


async def openlibrary(client, code):
    r = await client.get("https://openlibrary.org/api/books",
                         params=dict(bibkeys=f"ISBN:{code}", format="json", jscmd="data"))
    return parse_openlibrary(r.raise_for_status().json(), code)


async def fantlab(client, code):
    r = await client.get("https://api.fantlab.ru/search-editions", params=dict(q=code, page=1))
    return parse_fantlab(r.raise_for_status().json(), code)


def route(isbn13):
    if isbn13.startswith("9785"):
        return (("fantlab", fantlab), ("openlibrary", openlibrary), ("k10plus", k10plus))
    if isbn13.startswith("9783"):
        return (("dnb", dnb), ("k10plus", k10plus), ("openlibrary", openlibrary))
    # German libraries describe foreign books less precisely, sometimes with the wrong language.
    return (("openlibrary", openlibrary), ("loc", loc), ("libris", libris),
            ("k10plus", k10plus), ("dnb", dnb))


def merge(isbn13, results):
    """First non-empty value wins; original script beats transliteration for Russian books."""
    book, provenance = {}, {}
    for field in FIELDS:
        options = [(name, data[field]) for name, data in results if data.get(field)]
        if field in ("title", "authors", "publisher") and isbn13.startswith("9785"):
            options.sort(key=lambda o: not CYRILLIC.search(str(o[1])))
        if options:
            provenance[field], book[field] = options[0]
    if book and not book.get("language"):
        book["language"] = isbns.guess_language(isbn13)
        provenance["language"] = "isbn prefix"
    return book, provenance


def make_client():
    return httpx.AsyncClient(timeout=7, follow_redirects=True, headers={"User-Agent": "home-library/0.1"})


async def lookup(client, isbn13):
    """Query all sources at once. A failed source is reported, never fatal."""
    async def one(name, call):
        try:
            return name, await asyncio.wait_for(call(client, isbn13), 8), None
        except Exception as error:  # third-party data: any malformed reply counts as unavailable
            return name, {}, type(error).__name__
    rows = await asyncio.gather(*(one(n, c) for n, c in route(isbn13)))
    book, provenance = merge(isbn13, [(n, d) for n, d, _ in rows])
    status = {n: "error" if e else ("found" if d else "missing") for n, d, e in rows}
    return dict(isbn=isbn13, book=book, provenance=provenance, sources=status)


def cover_allowed(url):
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
    except ValueError:
        return False
    return parts.scheme in ("https", "http") and any(host == h or host.endswith("." + h) for h in COVER_HOSTS)


async def fetch_cover(client, url):
    """Follow redirects by hand so each hop stays on a known host."""
    try:
        for _ in range(5):
            if not cover_allowed(url):
                return None
            async with client.stream("GET", url, follow_redirects=False) as r:
                if r.is_redirect:
                    url = str(r.url.join(r.headers["location"]))
                    continue
                if r.status_code != 200:
                    return None
                data = b""
                async for chunk in r.aiter_bytes():
                    data += chunk
                    if len(data) > MAX_COVER:
                        return None
                return data
    except (httpx.HTTPError, httpx.InvalidURL, KeyError):
        pass
    return None
