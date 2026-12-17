from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from seekrelay import (
    ExtractedPage,
    ExtractResponse,
    FailedExtraction,
    RetryPolicy,
    SearchProvider,
    SearchQuery,
    SearchResponse,
    SearchResult,
    SeekRelay,
)

Outcome = Exception | Sequence[SearchResult | str]


def result(url: str, *, title: str = "Title", snippet: str = "snippet", **kw: Any) -> SearchResult:
    return SearchResult(
        title=title, url=url, snippet=snippet, provider=kw.pop("provider", "a"), **kw
    )


class FakeProvider(SearchProvider):
    """A scripted provider: each outcome is an exception or the results to return."""

    def __init__(
        self,
        name: str,
        *outcomes: Outcome,
        extract: bool = False,
        search: bool = True,
        pages: dict[str, str] | None = None,
        delay: float = 0.0,
    ) -> None:
        super().__init__(client=httpx.AsyncClient(transport=httpx.MockTransport(_refuse)))
        self.name = name  # type: ignore[misc]
        self.supports_extract = extract  # type: ignore[misc]
        self.supports_search = search  # type: ignore[misc]
        self._outcomes: list[Outcome] = list(outcomes) or [["https://example.com/"]]
        self._pages = pages or {}
        self._delay = delay
        self.calls = 0
        self.in_flight = 0
        self.max_in_flight = 0

    def _next(self) -> Outcome:
        self.calls += 1
        return self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]

    async def search(self, query: SearchQuery) -> SearchResponse:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
            outcome = self._next()
        finally:
            self.in_flight -= 1
        if isinstance(outcome, Exception):
            raise outcome
        results = [
            item if isinstance(item, SearchResult) else result(item, provider=self.name)
            for item in outcome
        ]
        return SearchResponse(query=query, provider=self.name, results=results)

    async def extract(
        self, urls: Sequence[str], *, advanced: bool = False, format: str = "markdown"
    ) -> ExtractResponse:
        if not self.supports_extract:
            return await super().extract(urls, advanced=advanced, format=format)
        outcome = self._next()
        if isinstance(outcome, Exception):
            raise outcome
        pages = [
            ExtractedPage(url=u, content=self._pages[u], provider=self.name)
            for u in urls
            if u in self._pages
        ]
        failed = [
            FailedExtraction(url=u, error="upstream said: secret-ish provider words")
            for u in urls
            if u not in self._pages
        ]
        return ExtractResponse(provider=self.name, pages=pages, failed=failed)


def _refuse(request: httpx.Request) -> httpx.Response:  # pragma: no cover - safety net
    raise AssertionError(f"FakeProvider must not do HTTP: {request.url}")


async def _no_sleep(_: float) -> None:
    return None


def make_relay(*providers: SearchProvider, **kw: Any) -> SeekRelay:
    kw.setdefault("cache_ttl", None)
    kw.setdefault("retry", RetryPolicy(max_attempts=1))
    kw.setdefault("sleep", _no_sleep)
    return SeekRelay(list(providers), **kw)


# ---------------------------------------------------------------------- fake SearXNG


class FakeSearXNG:
    """A local SearXNG stand-in for the stdio tests: answers /search with fixed JSON."""

    def __init__(self) -> None:
        self.queries: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                owner.queries.append(self.path)
                body = json.dumps(
                    {
                        "results": [
                            {
                                "title": "Example One",
                                "url": "https://example.com/one",
                                "content": "first snippet",
                                "engines": ["duckduckgo"],
                            },
                            {
                                "title": "Example Two",
                                "url": "https://example.org/two",
                                "content": "second snippet",
                                "engines": ["brave"],
                            },
                        ],
                        "unresponsive_engines": [],
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FakeSearXNG:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def searxng() -> Iterator[FakeSearXNG]:
    with FakeSearXNG() as server:
        yield server
