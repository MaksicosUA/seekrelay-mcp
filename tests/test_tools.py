"""The tools through a real MCP client connected in-process, in both protocol eras."""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import mcp_types as types
import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from seekrelay import (
    ConfigurationError,
    FailedExtraction,
    InvalidRequestError,
    ProviderUnavailableError,
    SeekRelay,
)

from seekrelay_mcp.server import build_server
from seekrelay_mcp.tools import (
    EXTRACT_INPUT_SCHEMA,
    EXTRACT_OUTPUT_SCHEMA,
    MAX_RESULT_BYTES,
    SEARCH_INPUT_SCHEMA,
    SEARCH_OUTPUT_SCHEMA,
    SeekRelayTools,
)

from .conftest import FakeProvider, make_relay, result

MODES = ["legacy", "2026-07-28"]


@pytest.fixture(params=MODES)
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@asynccontextmanager
async def connect(
    relay: SeekRelay, mode: str, *, report: Callable[[str], None] | None = None, **kw: Any
) -> AsyncIterator[Client]:
    tools = SeekRelayTools(relay, report=report or (lambda _: None), **kw)
    async with Client(build_server(tools), mode=mode) as client:
        yield client
    await relay.aclose()


def text_of(res: types.CallToolResult) -> str:
    assert len(res.content) == 1
    item = res.content[0]
    assert isinstance(item, types.TextContent)
    return item.text


def content_urls(text: str) -> list[str]:
    return [html.unescape(u) for u in re.findall(r'<result index="\d+" url="([^"]*)"', text)]


def size_of(res: types.CallToolResult) -> int:
    payload = json.dumps(res.structured_content, ensure_ascii=False, separators=(",", ":"))
    return len(text_of(res).encode()) + len(payload.encode())


# ---------------------------------------------------------------------- tools/list


async def test_list_has_both_tools_with_contract_schemas(mode: str) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True))
    async with connect(relay, mode) as client:
        listed = (await client.list_tools()).tools
    assert [t.name for t in listed] == ["web_search", "web_extract"]
    search, extract = listed
    assert search.input_schema == SEARCH_INPUT_SCHEMA
    assert search.output_schema == SEARCH_OUTPUT_SCHEMA
    assert extract.input_schema == EXTRACT_INPUT_SCHEMA
    assert extract.output_schema == EXTRACT_OUTPUT_SCHEMA
    for tool in listed:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is True
    assert search.description is not None
    assert "Never put personal data into the query" in search.description


async def test_without_an_extract_provider_only_search_is_listed(mode: str) -> None:
    relay = make_relay(FakeProvider("searxng"))
    async with connect(relay, mode) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        res = await client.call_tool("web_extract", {"urls": ["https://example.com/"]})
    assert names == ["web_search"]
    assert res.is_error
    assert text_of(res) == "invalid_arguments: unknown tool"


async def test_without_a_search_provider_only_extract_is_listed(mode: str) -> None:
    # SeekRelay's provider "local" extracts pages but cannot search.
    relay = make_relay(FakeProvider("local", extract=True, search=False))
    async with connect(relay, mode) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        res = await client.call_tool("web_search", {"query": "open source search"})
    assert names == ["web_extract"]
    assert res.is_error
    assert text_of(res) == "invalid_arguments: unknown tool"


async def test_tools_option_limits_the_list(mode: str) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True))
    async with connect(relay, mode, tools=["web_extract"]) as client:
        names = [t.name for t in (await client.list_tools()).tools]
    assert names == ["web_extract"]


def test_server_offers_tools_only() -> None:
    tools = SeekRelayTools(make_relay(FakeProvider("a")))
    caps = build_server(tools).get_capabilities()
    assert caps.tools is not None
    assert caps.resources is None
    assert caps.prompts is None
    assert caps.logging is None


# ---------------------------------------------------------------------- web_search


async def test_search_returns_text_and_matching_structured_content(mode: str) -> None:
    hits = [
        result("https://www.example.com/a/?utm_source=x", title="A", score=0.9),
        result("https://example.org/b", title="B", published_at="2026-12-01"),
    ]
    relay = make_relay(FakeProvider("a", hits))
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_search", {"query": "open source search"})
    assert not res.is_error
    data = res.structured_content
    assert isinstance(data, dict)
    Draft202012Validator(SEARCH_OUTPUT_SCHEMA).validate(data)
    assert data["provider"] == "a"
    assert data["from_cache"] is False
    assert data["fallback_used"] is False
    assert data["query"]["text"] == "open source search"
    assert [r["index"] for r in data["results"]] == [1, 2]
    assert [r["url"] for r in data["results"]] == content_urls(text_of(res))
    assert data["results"][0]["canonical_url"] == "https://example.com/a"
    assert data["results"][0]["score"] == 0.9
    assert data["results"][1]["published_at"] == "2026-12-01"
    assert "<web_search_results" in text_of(res)


async def test_search_passes_the_arguments_to_seekrelay(mode: str) -> None:
    relay = make_relay(FakeProvider("a"))
    args = {
        "query": "q",
        "max_results": 7,
        "topic": "news",
        "time_range": "week",
        "depth": "advanced",
        "language": "uk",
        "country": "ua",
        "include_domains": ["example.com"],
        "exclude_domains": ["example.org"],
    }
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_search", args)
    assert not res.is_error
    assert isinstance(res.structured_content, dict)
    query = res.structured_content["query"]
    assert query["max_results"] == 7
    assert query["topic"] == "news"
    assert query["time_range"] == "week"
    assert query["depth"] == "advanced"
    assert query["language"] == "uk"
    assert query["country"] == "ua"
    assert query["include_domains"] == ["example.com"]
    assert query["exclude_domains"] == ["example.org"]
    assert query["include_raw_content"] is False


async def test_fallback_is_reported(mode: str) -> None:
    relay = make_relay(
        FakeProvider("a", ProviderUnavailableError("a", "down")),
        FakeProvider("b", ["https://example.com/"]),
    )
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_search", {"query": "q"})
    assert isinstance(res.structured_content, dict)
    assert res.structured_content["provider"] == "b"
    assert res.structured_content["fallback_used"] is True


async def test_long_snippets_are_cut_in_both_views(mode: str) -> None:
    relay = make_relay(FakeProvider("a", [result("https://example.com/", snippet="x" * 5000)]))
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_search", {"query": "q"})
    assert isinstance(res.structured_content, dict)
    assert len(res.structured_content["results"][0]["snippet"]) == 1200
    assert "x" * 1201 not in text_of(res)


async def test_a_huge_answer_is_cut_to_64_kib_by_whole_results(mode: str) -> None:
    # Escaping makes "&" five characters long, so 20 results x 1200 "&" exceed the limit.
    hits = [
        result(f"https://example.com/{i}?" + "a=1&" * 1500, title="&" * 900, snippet="&" * 1200)
        for i in range(20)
    ]
    relay = make_relay(FakeProvider("a", hits))
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_search", {"query": "q", "max_results": 20})
    assert not res.is_error
    assert size_of(res) <= MAX_RESULT_BYTES
    assert isinstance(res.structured_content, dict)
    kept = res.structured_content["results"]
    assert 0 < len(kept) < 20
    assert [r["url"] for r in kept] == content_urls(text_of(res))


# ---------------------------------------------------------------------- web_extract


async def test_extract_returns_pages_and_failed_without_provider_text(mode: str) -> None:
    pages = {"https://example.com/a": "text " * 2000}
    relay = make_relay(FakeProvider("tavily", extract=True, pages=pages))
    async with connect(relay, mode) as client:
        res = await client.call_tool(
            "web_extract",
            {"urls": ["https://example.com/a", "https://example.com/b"], "max_chars_per_page": 600},
        )
    assert not res.is_error
    data = res.structured_content
    assert isinstance(data, dict)
    Draft202012Validator(EXTRACT_OUTPUT_SCHEMA).validate(data)
    assert data["pages"] == [
        {
            "url": "https://example.com/a",
            "canonical_url": "https://example.com/a",
            "chars": 10000,
            "truncated": True,
        }
    ]
    assert data["failed"] == [{"url": "https://example.com/b"}]
    assert data["providers"] == ["tavily"]
    assert "secret-ish" not in json.dumps(data)
    assert "text " * 200 not in text_of(res)  # cut to 600 characters


class _HandsOn(FakeProvider):
    """Hands every failed URL to the next provider that can extract, as ``local`` does."""

    def forwards(self, failure: FailedExtraction) -> bool:
        return True


async def test_extract_lists_every_provider_that_returned_pages(mode: str) -> None:
    first, second = "https://example.com/a", "https://example.com/b"
    relay = make_relay(
        _HandsOn("local", extract=True, search=False, pages={first: "from local"}),
        FakeProvider("tavily", extract=True, pages={second: "from tavily"}),
    )
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_extract", {"urls": [first, second]})
    assert not res.is_error
    data = res.structured_content
    assert isinstance(data, dict)
    Draft202012Validator(EXTRACT_OUTPUT_SCHEMA).validate(data)
    assert data["provider"] == "local"
    assert data["providers"] == ["local", "tavily"]
    assert [page["url"] for page in data["pages"]] == [first, second]
    assert data["failed"] == []


async def test_extract_with_no_page_lists_no_provider(mode: str) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True))
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_extract", {"urls": ["https://example.com/a"]})
    assert not res.is_error
    data = res.structured_content
    assert isinstance(data, dict)
    Draft202012Validator(EXTRACT_OUTPUT_SCHEMA).validate(data)
    assert data["providers"] == []
    assert data["failed"] == [{"url": "https://example.com/a"}]


async def test_a_huge_extract_is_cut_to_64_kib(mode: str) -> None:
    urls = [f"https://example.com/{i}" for i in range(5)]
    pages = dict.fromkeys(urls, "<" * 8000)  # escaped to "&lt;": 4 x 8000 x 5 = 160 KB
    relay = make_relay(FakeProvider("tavily", extract=True, pages=pages))
    async with connect(relay, mode) as client:
        res = await client.call_tool("web_extract", {"urls": urls, "max_chars_per_page": 8000})
    assert not res.is_error
    assert size_of(res) <= MAX_RESULT_BYTES
    assert isinstance(res.structured_content, dict)
    assert len(res.structured_content["pages"]) == 5  # per-page limit lowered, nothing dropped
    assert all(p["truncated"] for p in res.structured_content["pages"])


# ---------------------------------------------------------------------- errors


async def expect_error(client: Client, name: str, args: dict[str, Any], code: str) -> str:
    res = await client.call_tool(name, args)
    assert res.is_error
    text = text_of(res)
    assert text.startswith(f"{code}: "), text
    # The session goes on after every error.
    ok = await client.call_tool("web_search", {"query": "still alive"})
    assert not ok.is_error
    return text


async def test_personal_data_is_rejected_without_echo(mode: str) -> None:
    provider = FakeProvider("a")
    relay = make_relay(provider)
    async with connect(relay, mode) as client:
        text = await expect_error(
            client, "web_search", {"query": "contact jane.roe@example.net"}, "query_rejected"
        )
    assert text == "query_rejected: query contains email; remove it and retry"
    assert provider.calls == 1  # only the "still alive" call reached the provider


async def test_personal_data_in_a_url_is_rejected(mode: str) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True, pages={}))
    async with connect(relay, mode) as client:
        text = await expect_error(
            client,
            "web_extract",
            {"urls": ["https://example.com/?mail=jane.roe@example.net"]},
            "query_rejected",
        )
    assert "jane.roe" not in text
    assert text.startswith("query_rejected: url contains email")


async def test_rate_limit(mode: str) -> None:
    relay = make_relay(FakeProvider("a"), max_requests_per_minute=1)
    async with connect(relay, mode) as client:
        assert not (await client.call_tool("web_search", {"query": "one"})).is_error
        res = await client.call_tool("web_search", {"query": "two"})
    assert res.is_error
    assert re.fullmatch(r"rate_limited: retry after \d+ s", text_of(res))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"query": "q", "unknown": 1}, "unknown argument"),
        ({}, "a required argument is missing"),
        ({"query": ""}, "query fails minLength"),
        ({"query": "q" * 401}, "query fails maxLength"),
        ({"query": "q", "max_results": 21}, "max_results fails maximum"),
        ({"query": "q", "topic": "sports"}, "topic fails enum"),
        ({"query": "q", "language": "EN"}, "language fails pattern"),
        ({"query": "q", "include_domains": ["ab"]}, "include_domains.0 fails minLength"),
    ],
)
async def test_schema_errors_are_invalid_arguments(
    mode: str, args: dict[str, Any], message: str
) -> None:
    relay = make_relay(FakeProvider("a"))
    async with connect(relay, mode) as client:
        text = await expect_error(client, "web_search", args, "invalid_arguments")
    assert text == f"invalid_arguments: {message}"
    assert "sports" not in text


async def test_seekrelay_value_errors_are_invalid_arguments(mode: str) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True, pages={}))
    async with connect(relay, mode) as client:
        bad_domain = await expect_error(
            client,
            "web_search",
            {"query": "q", "include_domains": ["not a domain"]},
            "invalid_arguments",
        )
        private = await expect_error(
            client, "web_extract", {"urls": ["http://127.0.0.1/admin"]}, "invalid_arguments"
        )
    assert "not a domain" not in bad_domain
    assert private == "invalid_arguments: URL host is local, private or ambiguous"


async def test_provider_rejected(mode: str) -> None:
    relay = make_relay(FakeProvider("a", InvalidRequestError("a", "bad query"), ["https://e.com/"]))
    async with connect(relay, mode) as client:
        text = await expect_error(client, "web_search", {"query": "q"}, "provider_rejected")
    assert text == (
        "provider_rejected: the search provider rejected this request; rephrase the query"
    )


async def test_search_unavailable(mode: str) -> None:
    down = ProviderUnavailableError("a", "upstream text")
    relay = make_relay(FakeProvider("a", down, ["https://e.com/"]), cooldown_seconds=0)
    async with connect(relay, mode) as client:
        text = await expect_error(client, "web_search", {"query": "q"}, "search_unavailable")
    assert text == "search_unavailable: web search is unavailable now"


async def test_not_configured(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = make_relay(FakeProvider("tavily", extract=True, pages={}))

    async def no_extract(*args: Any, **kw: Any) -> Any:
        raise ConfigurationError("no provider supports extract")

    monkeypatch.setattr(relay, "extract", no_extract)
    async with connect(relay, mode) as client:
        text = await expect_error(
            client, "web_extract", {"urls": ["https://example.com/"]}, "not_configured"
        )
    assert text == "not_configured: no configured provider supports this operation"


async def test_internal_error_reports_the_class_name_only(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = make_relay(FakeProvider("a"))
    original = relay.search
    calls = 0

    async def broken(*args: Any, **kw: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("detail with the query text")
        return await original(*args, **kw)

    monkeypatch.setattr(relay, "search", broken)
    lines: list[str] = []
    async with connect(relay, mode, report=lines.append) as client:
        text = await expect_error(client, "web_search", {"query": "q"}, "internal_error")
    assert text == "internal_error: internal error"
    assert lines == ["internal error (RuntimeError)"]


# ---------------------------------------------------------------------- limits


async def test_calls_beyond_max_concurrent_wait(mode: str) -> None:
    provider = FakeProvider("a", delay=0.05)
    relay = make_relay(provider)
    async with connect(relay, mode, max_concurrent=1) as client:
        results = await asyncio.gather(
            *(client.call_tool("web_search", {"query": f"q{i}"}) for i in range(4))
        )
    assert not any(r.is_error for r in results)
    assert provider.max_in_flight == 1


def test_bad_settings_are_refused() -> None:
    relay = make_relay(FakeProvider("a"))
    with pytest.raises(ValueError):
        SeekRelayTools(relay, tools=["web_fetch"])
    with pytest.raises(ValueError):
        SeekRelayTools(relay, search_budget=0)
    with pytest.raises(ValueError):
        SeekRelayTools(relay, max_concurrent=0)
