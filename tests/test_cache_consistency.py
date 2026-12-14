"""Regression tests for derived data shared by multiple stdio sessions."""

import json
import multiprocessing

import pytest
from conftest import FIXTURES, FakeClient

from fitwiki_mcp import service as workflows
from fitwiki_mcp.cache import atomic_json
from fitwiki_mcp.client import Response
from fitwiki_mcp.config import Config
from fitwiki_mcp.errors import WikiError
from fitwiki_mcp.urls import page_url

COURSE = "škola:předměty:bi-test"
PAGE = COURSE + ":2024:test"


def revoke_access(root, code):
    client = FakeClient()
    other = workflows.Service(Config(username="test-account", data_dir=root), client)
    try:
        assert other.get_page(PAGE)["metadata"]["cache_status"] == "hit"
        client.error = WikiError(code, "revoked")
        with pytest.raises(WikiError, match=code):
            other.get_comments(PAGE, refresh=True)
    finally:
        other.close()


@pytest.mark.parametrize("code", ["ACCESS_DENIED", "NOT_FOUND"])
def test_other_process_revokes_cached_snippets_until_page_is_read_again(service, code):
    service.get_page(PAGE)
    for query in ("SQL", "Exam"):
        assert service.search(query)["items"][0]["page_id"] == PAGE
    process = multiprocessing.get_context("spawn").Process(
        target=revoke_access, args=(service.config.data_dir, code)
    )
    process.start()
    process.join(timeout=15)
    if process.is_alive():
        process.terminate()
        process.join()
    assert process.exitcode == 0
    service.client.error = WikiError("UPSTREAM_UNAVAILABLE", "offline")
    assert service.search("SQL")["items"] == []
    stale = service.search("Exam", refresh=True)
    assert stale["metadata"]["stale"] and not stale["items"]
    with pytest.raises(WikiError, match="UPSTREAM_UNAVAILABLE"):
        service.get_page(PAGE)
    service.client.error = None
    assert not service.search("SQL", refresh=True)["items"]
    service.get_page(PAGE)
    assert service.search("SQL")["total"] == 1


def test_stale_catalog_propagates_to_dependent_results(service):
    service.get_course_index(COURSE)
    service.search("SQL", COURSE)
    catalog = service.cache.get("courses")
    atomic_json(service.cache.path("courses"), {**catalog, "stored_at": 0})
    service.client.error = WikiError("UPSTREAM_UNAVAILABLE", "offline")
    for result in (
        service.get_course_index(COURSE),
        service.list_pages(COURSE),
        service.search("SQL", COURSE),
    ):
        meta = result["metadata"]
        assert meta["stale"] and meta["warnings"] and meta["fetched_at"].startswith("1970-")


def test_refreshed_refs_preserve_other_sources_and_ignore_filters(service, monkeypatch):
    aid = "škola:předměty:shared.png"
    other = "škola:předměty:bie-test"
    original = service.client.get
    monkeypatch.setattr(
        service.client, "get", lambda url, **kw: Response(b"shared text", "text/plain", url)
    )
    service.attachments.read(aid)

    def respond(name):
        html = (FIXTURES / name).read_text().replace("bi-test/scan.png", "shared.png")
        monkeypatch.setattr(
            service.client, "get", lambda url: Response(html.encode(), "text/html", url)
        )

    def sources():
        results, _ = service.attachments.search_transcriptions("shared", "škola")
        return set(results[0]["source_pages"])

    respond("comments.html")
    assert not service.get_comments(COURSE, author="unknown")["items"]
    assert sources() == {page_url(COURSE)}
    respond("page.html")
    service.get_page(COURSE)
    service.get_page(other)
    service.get_comments(COURSE, refresh=True)
    assert sources() == {page_url(COURSE), page_url(other)}
    monkeypatch.setattr(service.client, "get", original)
    service.get_page(COURSE, refresh=True)
    assert sources() == {page_url(other)}
    assert not service.attachments.search_transcriptions("shared", COURSE)[0]


def test_comment_fingerprint_grows_linearly_with_links(service, monkeypatch):
    original = workflows.fingerprint
    sizes = []

    def measure(data):
        if isinstance(data, list) and data and isinstance(data[0], dict):
            sizes.append(len(json.dumps(data)))
        return original(data)

    monkeypatch.setattr(workflows, "fingerprint", measure)
    for count in (40, 80):
        links = "".join(f'<a href="/škola/test/{i}">{"x" * 250}</a>' for i in range(count))
        html = (FIXTURES / "comments.html").read_text().replace("My solution:", links)
        encoded = html.encode()
        monkeypatch.setattr(
            service.client, "get", lambda url, body=encoded: Response(body, "text/html", url)
        )
        page = service.get_comments(PAGE, max_chars=100, limit=1, refresh=True)
        assert page["total_parts"] > count and len(page["items"]) == 1
        assert sizes[-1] < 5 * len(html.encode())
    assert len(sizes) == 2 and sizes[1] < 2.2 * sizes[0]


@pytest.mark.parametrize("ident", [PAGE, "škola:státnice:archive"])
def test_mcp_resource_and_tool_page_all_links_independently_of_text(service, monkeypatch, ident):
    import anyio
    from mcp import Client

    from fitwiki_mcp.server import create_server

    links = "".join(f'<a href="/škola/test/{i}">Link {i}</a>' for i in range(105))
    body = f'<div class="page"><h1>Archive</h1>{links}</div>'.encode()
    monkeypatch.setattr(service.client, "get", lambda url: Response(body, "text/html", url))

    async def scenario():
        async with Client(create_server(service=service)) as client:
            resource = await client.read_resource("fitwiki://pages/" + ident.replace(":", "%3A"))
            data = json.loads(resource.contents[0].text)
            assert data["links_total"] == 105 and len(data["links"]) == 50
            items = data["links"]
            for _ in range(2):
                result = await client.call_tool(
                    "get_page",
                    {"page_id": ident, "max_chars": 100, "links_cursor": data["next_links_cursor"]},
                )
                assert not result.is_error
                data = result.structured_content
                assert data["next_cursor"]
                items.extend(data["links"])
            assert data["next_links_cursor"] is None
            assert [item["id"] for item in items] == [f"škola:test:{i}" for i in range(105)]

    anyio.run(scenario)


def test_corrupt_revocation_marker_still_hides_cached_search_until_success(service):
    assert service.search("SQL")["items"]
    service.client.error = WikiError("ACCESS_DENIED", "revoked")
    with pytest.raises(WikiError, match="ACCESS_DENIED"):
        service.get_page(PAGE)
    service.cache.path("blocked:" + PAGE).write_bytes(b"corrupt")
    assert not service.search("SQL")["items"]
    service.client.error = None
    service.get_page(PAGE)
    assert service.search("SQL")["items"]
