# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-17

For SeekRelay 0.5.

### Changed

- Requires SeekRelay 0.5 (`seekrelay>=0.5,<0.6`).
- `web_search` is offered only when a configured provider can search, as `web_extract`
  already was for extraction. SeekRelay 0.5 adds the provider `local`, which extracts pages
  and cannot search; SeekRelay enables it by default when `seekrelay[extract]` is installed.
  With `local` as the only provider, the server now starts with `web_extract` alone. Before,
  it also listed `web_search`, and every call to it failed with `not_configured`.
- Personal data in the returned text is masked, as SeekRelay 0.5 does by default: in both
  tools, in `content` and in `structuredContent`. In `content`, markdown images become
  `[image: alt]` and links `text (url)` (SeekRelay's `SEEKRELAY_LLM_IMAGES` and
  `SEEKRELAY_LLM_LINKS`).
- When no configured provider supports any tool in `--tools`, the stderr line names those
  tools: `no tool to offer: no configured provider supports <tools>`.

### Added

- `--allow-pii`: with `SEEKRELAY_ALLOW_PII=true` (SeekRelay 0.5 returns text unmasked), the
  server starts only with this flag; without it, it exits 2 with
  `SEEKRELAY_ALLOW_PII=true needs --allow-pii`. The same rule as `--allow-no-pii-guard`.
- `web_extract`: `structuredContent.providers`, every provider that returned pages, in order
  (empty when none did). With `local` and Tavily, one answer can hold pages from both.
- Extra `extract`: `pip install "seekrelay-mcp[extract]"` installs `seekrelay[extract]`.
- CI runs the tests with that extra too.

### Documentation

- README: a section "Which tools are offered", with the provider setups and the tools each
  one gives; a section "Personal data"; `web_extract` describes the reasons of failed URLs,
  robots.txt and the hand-over from `local` to Tavily.
- The exit-code table in the README shows the stderr lines in full, with the
  `seekrelay-mcp: ` prefix.

## [0.1.1] - 2026-12-06

### Fixed

- SIGINT and SIGTERM now stop the server while the client keeps stdin open. Before, the
  server waited for stdin to close, so `systemctl stop` hung until its kill timeout. After a
  signal the server closes SeekRelay (3 s at most), prints the `stopped` line and exits 0.
- A signal during start-up, while `mcp`, `jsonschema` and `seekrelay` load, no longer prints
  a traceback with installation paths or exits with a negative code. The command now enters
  through `seekrelay_mcp._entry`, which sets the signal handlers first, and the package
  `__init__` loads `SeekRelayTools` and the tool names only on first use. A signal in the
  first ~15 ms, before Python has loaded the package, still gets Python's default handling.
- A client that closes the server's stdout no longer causes a traceback with installation
  paths and exit code 1, nor a hang until stdin closes. The server prints
  `stopped (connection lost)` and exits 0. Any other unexpected error prints
  `stopped (internal error: <class name>)` and exits 1.
- An unknown name in `SEEKRELAY_PROVIDERS` is no longer quoted on stderr. Configuration
  messages also hide the value of any variable whose name contains `KEY`, `TOKEN`, `SECRET`,
  `PASSWORD`, `AUTH` or `HEADER`.

## [0.1.0] - 2026-12-06

First version, following the seekrelay-mcp contract v1.

- `web_search` and `web_extract` over MCP stdio, with `inputSchema`, `outputSchema` and
  both a text and a structured view of every result.
- Fixed error codes: `query_rejected`, `rate_limited`, `invalid_arguments`,
  `provider_rejected`, `search_unavailable`, `not_configured`, `internal_error`.
- Results kept under 64 KiB; stderr gets fixed lines only.
- Works with SeekRelay 0.4.1 and later 0.4 releases; MCP SDK 2.3.0.
