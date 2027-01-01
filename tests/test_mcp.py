import sys

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("mcp")
from mcp import Client

from library.app import create_app
from library.mcp_server import create_mcp
from library.store import Store

HEADERS = {"Accept": "application/json, text/event-stream"}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
REVIEW = dict(summary="Достаточно длинный обзор книги.", confidence="medium", author="test", sources=["https://example.org/a"])


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    for number in range(3):
        book = dict(title=f"Книга {number}", authors=["Автор"], language="ru", publisher="", year=2020, pages=100, description="Long text")
        store.create(book, dict(owner="Ann", shelf="A1", note="private"))
    return store


@pytest.fixture
def server(store):
    return create_mcp(store)


async def refused(client, tool, **arguments):
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return result.content[0].text


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_search_returns_short_pages(server, mode):
    async with Client(server, mode=mode) as client:
        page = (await client.call_tool("search_books", {"query": "книги", "limit": 2})).structured_content
        assert (page["total"], page["next_offset"], len(page["books"])) == (3, 2, 2)
        assert page["books"][0]["shelves"] == ["A1"]
        assert not {"description", "copies", "provenance"} & set(page["books"][0])
        rest = (await client.call_tool("search_books", {"query": "книги", "limit": 2, "offset": 2})).structured_content
        assert rest["next_offset"] is None and len(rest["books"]) == 1
        full = (await client.call_tool("get_book", {"book_id": 1})).structured_content
        assert full["description"] == "Long text" and "provenance" not in full
        assert "search_books" in await refused(client, "get_book", book_id=99)
        await refused(client, "search_books", limit=1000)


@pytest.mark.anyio
async def test_reading_keeps_omitted_fields(server, store):
    async with Client(server) as client:
        assert "status is required" in await refused(client, "set_reading", book_id=1, person="Ann", revision=0, rating=4)
        await client.call_tool("set_reading", {"book_id": 1, "person": "Ann", "revision": 0, "status": "read", "note": "mine", "rating": 4})
        await client.call_tool("set_reading", {"book_id": 1, "person": " Ann ", "revision": 1, "vault_note": "Books/One"})
        [record] = store.get(1)["reading"]
        assert (record["status"], record["note"], record["rating"], record["vault_note"]) == ("read", "mine", 4, "Books/One")
        assert "changed since" in await refused(client, "set_reading", book_id=1, person="Ann", revision=1, rating=1)
        assert store.get(1)["reading"][0]["rating"] == 4
        await client.call_tool("set_reading", {"book_id": 1, "person": "Ann", "revision": 2, "note": ""})
        assert store.get(1)["reading"][0]["note"] == ""


@pytest.mark.anyio
async def test_review_needs_a_source_and_is_never_replaced(server, store):
    async with Client(server) as client:
        assert "low" in await refused(client, "save_review", book_id=1, **{**REVIEW, "sources": []})
        assert not (await client.call_tool("save_review", {"book_id": 1, **REVIEW})).is_error
        assert "already" in await refused(client, "save_review", book_id=1, **{**REVIEW, "author": "other"})
        assert store.get(1)["review"]["author"] == "test"


@pytest.mark.anyio
async def test_book_deleted_during_a_write(server, store, monkeypatch):
    book = store.get(1)
    store.delete(1)
    monkeypatch.setattr(store, "get", lambda book_id: dict(book))
    async with Client(server) as client:
        assert "deleted" in await refused(client, "save_review", book_id=1, **REVIEW)
        assert "deleted" in await refused(client, "set_reading", book_id=1, person="Ann", revision=0, status="read")


@pytest.mark.anyio
async def test_hints_resource_and_prompts(server):
    async with Client(server) as client:
        tools = {t.name: t.annotations for t in (await client.list_tools()).tools}
        assert {n for n, a in tools.items() if not a.read_only_hint} == {"set_reading", "save_review"}
        assert "Long text" in (await client.read_resource("library://books/1")).contents[0].text
        prompt = await client.get_prompt("sync_reading_notes", {"person": "Ann", "notes_folder": "Books"})
        assert "Wait for my agreement" in prompt.messages[0].content.text


def test_http_endpoint_is_guarded(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        answer = client.post("/mcp", json=LIST, headers=HEADERS)
        assert answer.status_code == 200 and len(answer.json()["result"]["tools"]) == 5
        assert client.post("/mcp", json=LIST, headers={**HEADERS, "Origin": "https://evil.example"}).status_code == 403
        assert client.post("/mcp", json=LIST, headers={**HEADERS, "Host": "evil.example"}).status_code == 403
        assert client.post("/mcp", content="{}", headers={**HEADERS, "Content-Type": "text/plain"}).status_code >= 400
        assert client.post("/api/unresolved", json={}).status_code == 403
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("203.0.113.5", 1)) as client:
        assert client.post("/mcp", json=LIST, headers=HEADERS).status_code == 403


def test_http_endpoint_behind_a_local_https_proxy(tmp_path):
    name = "books.example.org"  # the proxy connects from the same machine and keeps the original name
    app = create_app(tmp_path, hosts=[name])
    with TestClient(app, base_url=f"https://{name}", client=("127.0.0.1", 1)) as client:
        assert client.post("/mcp", json=LIST, headers={**HEADERS, "X-Forwarded-For": "203.0.113.5"}).status_code == 200


def test_catalogue_starts_without_the_sdk(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "library.mcp_server")
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        assert client.get("/api/facets").status_code == 200
        assert client.post("/mcp", json=LIST, headers=HEADERS).status_code == 404
