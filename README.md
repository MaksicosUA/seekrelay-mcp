# seekrelay-mcp

An [MCP](https://modelcontextprotocol.io) server that gives an AI agent web search and page
extraction through [SeekRelay](https://github.com/MaksicosUA/SeekRelay): Tavily, Brave Search,
Exa, self-hosted SearXNG and SeekRelay's own page extractor (`local`) behind one tool, with
fallback, caching, monthly quotas, a PII guard for queries and masking of personal data in the
returned text.

- Transport: **stdio only**. Capabilities: **tools only** (no resources, prompts, sampling,
  elicitation or logging).
- Two tools: `web_search` and `web_extract`. Every result comes in two views: text for the
  model (`content`) and data for a program (`structuredContent`, checked against
  `outputSchema`).
- Errors come back as tool results with a fixed code; the session goes on.

## Install and run

```bash
pip install seekrelay-mcp
seekrelay-mcp --env-file .env
```

`pip install "seekrelay-mcp[extract]"` adds SeekRelay's provider `local`, which extracts pages
itself, without a key (see [Which tools are offered](#which-tools-are-offered)).

The server is configured with SeekRelay's own variables (`SEARXNG_BASE_URL`,
`TAVILY_API_KEY`, `SEEKRELAY_PROVIDERS`, `SEEKRELAY_CACHE_PATH`, `SEEKRELAY_QUOTA_<NAME>` and
the rest; see SeekRelay's `docs/CONFIGURATION.md`). It adds no variables of its own.

A client entry, for example:

```json
{
  "mcpServers": {
    "seekrelay": {
      "command": "seekrelay-mcp",
      "args": ["--env-file", "/path/to/.env"]
    }
  }
}
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--env-file PATH` | none | A `.env` file to read; environment variables win |
| `--tools LIST` | `web_search,web_extract` | The tools to offer |
| `--search-budget SEC` | `30` | Time limit of one `web_search` call |
| `--extract-budget SEC` | `30` | Time limit of one `web_extract` call |
| `--max-concurrent N` | `2` | Tool calls that run at once; the others wait |
| `--allow-no-pii-guard` | off | Without it, `SEEKRELAY_PII_GUARD=false` stops the start |
| `--allow-pii` | off | Without it, `SEEKRELAY_ALLOW_PII=true` stops the start |

Keep `--search-budget` above `SEEKRELAY_TIMEOUT` (20 s by default): with an equal budget, a
first provider that times out leaves no time for the fallback.

Exit codes, each with one line on stderr:

| Code | When | Last stderr line |
| --- | --- | --- |
| `0` | end of input | `seekrelay-mcp: stopped (end of input)` |
| `0` | SIGINT or SIGTERM | `seekrelay-mcp: stopped (SIGINT)` or `seekrelay-mcp: stopped (SIGTERM)` |
| `0` | the client closed the server's stdout | `seekrelay-mcp: stopped (connection lost)` |
| `1` | an unexpected error | `seekrelay-mcp: stopped (internal error: <class name>)` |
| `2` | a usage or configuration error, including no configured provider, or no provider for any tool in `--tools` | `seekrelay-mcp: ` and the reason, for example `seekrelay-mcp: configuration error: SEEKRELAY_TIMEOUT must be a number` |

A signal stops the server at once, even while the client keeps stdin open: SeekRelay gets up to
3 s to close (a cache write may be finishing), then the process exits. A signal in the first
~15 ms of start-up, before Python has loaded the package, gets Python's default handling
instead: SIGTERM ends the process with no output, SIGINT may print Python's own traceback.

## Which tools are offered

The server offers a tool only when a configured provider can do it. In SeekRelay 0.5 all
providers search except `local`; Tavily and `local` extract pages.

| Configured providers | Tools offered |
| --- | --- |
| Tavily, alone or with others | `web_search`, `web_extract` |
| Brave, Exa or SearXNG, and `local` | `web_search`, `web_extract` |
| Brave, Exa or SearXNG, without Tavily or `local` | `web_search` |
| `local` alone | `web_extract` |
| none | none: exit code `2`, `seekrelay-mcp: configuration error: …` |

`local` needs no setting: SeekRelay enables it whenever `seekrelay[extract]` is installed
(`seekrelay-mcp[extract]` installs it), and it comes first in SeekRelay's default order. So
with that extra and no other provider configured, the server starts with one tool and says so:

```text
seekrelay-mcp: serving web_extract over stdio with 1 provider(s)
```

`tools/list` then holds `web_extract` only, and a call to `web_search` returns
`invalid_arguments: unknown tool`. `web_search` is offered once a search provider is configured
(`SEARXNG_BASE_URL`, `TAVILY_API_KEY`, `BRAVE_API_KEY` or `EXA_API_KEY`). A
`SEEKRELAY_PROVIDERS` list without `local` leaves `local` out.

`--tools` narrows the list further. When no configured provider supports any of the tools it
names, the server does not start: exit code `2`, for example
`seekrelay-mcp: no tool to offer: no configured provider supports web_search`.

## `web_search`

Offered only when a configured provider can search (in SeekRelay 0.5: all but `local`).
Searches the public web. Arguments: `query` (1–400 characters, required), `max_results`
(1–20, default 5), `topic` (`general`, `news`), `time_range` (`day`, `week`, `month`,
`year`; none means no filter), `depth` (`basic`, `advanced`), `language` and `country` (two
lower-case letters), `include_domains` and `exclude_domains` (up to 20 each). Unknown
arguments are rejected.

`content` is `SearchResponse.to_llm_context(max_chars_per_result=1200)`: the web text inside
an "untrusted data" block. `structuredContent` holds the normalised query, the provider,
`from_cache`, `fallback_used` and, per result, `index` (the same number as in `content`),
`title`, `url`, `canonical_url`, `snippet` (up to 1200 characters), `published_at`, `score`,
`provider` and `source_engines`. Tavily's `answer` is in `content` only.

Personal data in the returned text is masked (see [Personal data](#personal-data)). In
`content`, markdown images and links are rewritten: an image becomes `[image: alt]`, without
its address, and a link becomes `text (url)`. SeekRelay's `SEEKRELAY_LLM_IMAGES` and
`SEEKRELAY_LLM_LINKS` (`rewrite`, `text`, `keep`) change that, for both tools.

`fallback_used` is `true` when an earlier provider failed. A cached answer does not keep that
history, so it always reports `false`.

## `web_extract`

Offered only when a configured provider can extract pages (in SeekRelay 0.5: Tavily and
`local`).
Arguments: `urls` (1–5 public `http(s)` URLs, required) and `max_chars_per_page` (500–8000,
default 4000).

`content` is `ExtractResponse.to_llm_context(...)`, with personal data masked and images and
links rewritten as for `web_search`. `structuredContent` holds `provider` (the first provider
that returned pages), `providers` (every provider that returned pages, in order; empty when
none did), the `pages` (`url`, `canonical_url`, `chars` before cutting, `truncated`) and the
`failed` URLs.

A failed URL carries its reason in `content` only: `<failed url="…" error="…"/>`. From `local`
the reason is a short code (`robots_disallowed`, `http_403`, `timeout` and others, listed in
SeekRelay's `docs/EXTRACTION.md`); from Tavily it is Tavily's own text; for a page left out to
keep the result in size it is empty. `structuredContent` lists the URL alone.

With `local`, SeekRelay reads each site's robots.txt first (`SEEKRELAY_RESPECT_ROBOTS`, on by
default) and fails a URL the file refuses with `robots_disallowed`. When `TAVILY_API_KEY` is
also set, a URL that `local` could not fetch goes on to Tavily for the codes in
`SEEKRELAY_EXTRACT_FALLBACK`; `robots_*` and `blocked_*` failures never do. The answer is then
one result with `providers` `["local", "tavily"]`.

## Size of a result

`content` plus `structuredContent` stay under 64 KiB. Escaping can make the text longer than
the character limits, so the server checks the real size: a search drops trailing results; an
extract first halves the characters per page (down to 500), then leaves trailing pages out and
lists them in `failed`. `content` and `structuredContent` always describe the same results.

## Errors

A failed call returns `isError: true` and one text item `<code>: <message>`. Messages are
fixed and never carry web text, the query or a URL.

| SeekRelay error | `code` | `message` |
| --- | --- | --- |
| `QueryRejectedError` | `query_rejected` | `query contains <kinds>; remove it and retry` (`url contains …` for `web_extract`) |
| `LimitExceededError` | `rate_limited` | `retry after <seconds> s` |
| `InvalidQueryError`, `QueryTypeError`, a URL `ValueError`, a schema mismatch | `invalid_arguments` | The rule that failed, up to 200 characters |
| `InvalidRequestError` | `provider_rejected` | `the search provider rejected this request; rephrase the query` |
| `AllProvidersFailedError` | `search_unavailable` | `web search is unavailable now` (`page extraction …` for `web_extract`) |
| `ConfigurationError` during a call | `not_configured` | `no configured provider supports this operation` |
| anything else | `internal_error` | `internal error` |

The server checks the arguments against `inputSchema` itself (the low-level MCP server does
not), so a schema mismatch is `invalid_arguments` too.

## Personal data

Two SeekRelay protections, both on by default. Each one is turned off by its variable, and the
server starts with it off only when its flag is given as well:

| Protection | Turned off by | Flag |
| --- | --- | --- |
| A query, domain filter or URL with personal data is refused before it is sent (`query_rejected`) | `SEEKRELAY_PII_GUARD=false` | `--allow-no-pii-guard` |
| Personal data in the returned text becomes `[EMAIL]`, `[CARD]`, `[IBAN]`, `[SECRET]`, `[TAX_ID]` or `[PHONE]` | `SEEKRELAY_ALLOW_PII=true` | `--allow-pii` |

Without the flag the server stops with exit code `2` and one line, for example
`seekrelay-mcp: SEEKRELAY_ALLOW_PII=true needs --allow-pii`.

Masking covers the search results (`title`, `snippet`, Tavily's `answer`) and the pages (text,
title, description, table of contents), in `content` and in `structuredContent`. Addresses
(`url`, `canonical_url`) are returned as they are (an e-mail address inside a URL stays).
Numbers that only look like a phone or a card number stay too; SeekRelay's
`docs/EXTRACTION.md` lists them.

## Security

- stdout carries the protocol only. stderr gets fixed lines: start, number of providers, why
  the server stopped, and for `internal_error` only the exception's class name. No query, URL,
  domain, key or traceback.
- A configuration error names the setting, not its value. The value of any variable whose name
  contains `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `AUTH` or `HEADER` is cut out of the message,
  even if a later SeekRelay quotes it.
- The PII guard and the masking stay on unless their flags are given, see
  [Personal data](#personal-data).
- The server reads no files but the `--env-file` and SeekRelay's `SEEKRELAY_CACHE_PATH`, and
  starts no shell or subprocess.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check . && mypy
```

The tests need no network and no API key: providers are faked, and the stdio tests talk to a
local fake SearXNG.

## License

MIT
