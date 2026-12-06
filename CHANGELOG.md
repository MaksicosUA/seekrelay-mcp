# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-06

First version, following the seekrelay-mcp contract v1.

- `web_search` and `web_extract` over MCP stdio, with `inputSchema`, `outputSchema` and
  both a text and a structured view of every result.
- Fixed error codes: `query_rejected`, `rate_limited`, `invalid_arguments`,
  `provider_rejected`, `search_unavailable`, `not_configured`, `internal_error`.
- Results kept under 64 KiB; stderr gets fixed lines only.
- Works with SeekRelay 0.4.1 and later 0.4 releases; MCP SDK 2.3.0.
