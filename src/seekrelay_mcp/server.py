"""``seekrelay-mcp``: serve the SeekRelay tools over MCP stdio.

stdout carries the protocol only. Diagnostics go to stderr as fixed lines: never a query, a
URL, a domain, an API key, a provider's message or a traceback.

Exit codes: ``0`` after end of input, SIGINT or SIGTERM; ``2`` for a usage or configuration
error.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
import mcp_types as types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.stdio import stdio_server
from seekrelay import ConfigurationError, SeekRelay
from seekrelay.config import read_env_file

from ._version import __version__
from .tools import TOOL_NAMES, SeekRelayTools

__all__ = ["build_server", "load_env", "main", "pii_guard_disabled"]

SERVER_NAME = "seekrelay"
DEFAULT_SEARCH_BUDGET = 30.0
DEFAULT_EXTRACT_BUDGET = 30.0
DEFAULT_MAX_CONCURRENT = 2

# The values SeekRelay reads as "false" (seekrelay.config, 0.4.1).
_FALSE = {"0", "false", "no", "off"}
_BRAVE_KEY_NAMES = ("BRAVE_SEARCH_API_KEY", "BRAVE_API_KEY")


def _say(message: str) -> None:
    print(f"seekrelay-mcp: {message}", file=sys.stderr, flush=True)


def build_server(tools: SeekRelayTools) -> Server[Any]:
    """A low-level MCP server with ``tools`` only: no resources, prompts or logging."""

    async def list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools.definitions())

    async def call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        return await tools.call(params.name, params.arguments)

    return Server(
        SERVER_NAME,
        version=__version__,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def load_env(env_file: str | None, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment with ``env_file`` under it, read once (it may be a pipe).

    Real environment variables win, as in ``SeekRelay.from_env(env_file=...)``.
    """
    env = dict(os.environ if environ is None else environ)
    if env_file is None:
        return env
    values = read_env_file(env_file)
    if any(name in env for name in _BRAVE_KEY_NAMES):  # either Brave name hides both
        for name in _BRAVE_KEY_NAMES:
            values.pop(name, None)
    return {**values, **env}


def pii_guard_disabled(env: Mapping[str, str]) -> bool:
    """True when ``SEEKRELAY_PII_GUARD`` turns SeekRelay's PII guard off."""
    return env.get("SEEKRELAY_PII_GUARD", "").strip().lower() in _FALSE


def _tool_list(value: str) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    if not names or any(name not in TOOL_NAMES for name in names):
        raise argparse.ArgumentTypeError(f"expected a comma-separated subset of {TOOL_NAMES}")
    return names


def _seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = float("nan")
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("expected a positive number of seconds")
    return number


def _count(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("expected a whole number of at least 1")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seekrelay-mcp",
        description="Serve SeekRelay web search to an AI agent over MCP stdio.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--env-file", metavar="PATH", help="a .env file to read; environment variables win"
    )
    parser.add_argument(
        "--tools",
        type=_tool_list,
        default=TOOL_NAMES,
        metavar="LIST",
        help="tools to offer (default: web_search,web_extract)",
    )
    parser.add_argument(
        "--search-budget",
        type=_seconds,
        default=DEFAULT_SEARCH_BUDGET,
        metavar="SEC",
        help=f"time limit of one web_search call (default: {DEFAULT_SEARCH_BUDGET:g})",
    )
    parser.add_argument(
        "--extract-budget",
        type=_seconds,
        default=DEFAULT_EXTRACT_BUDGET,
        metavar="SEC",
        help=f"time limit of one web_extract call (default: {DEFAULT_EXTRACT_BUDGET:g})",
    )
    parser.add_argument(
        "--max-concurrent",
        type=_count,
        default=DEFAULT_MAX_CONCURRENT,
        metavar="N",
        help=f"tool calls that run at once (default: {DEFAULT_MAX_CONCURRENT})",
    )
    parser.add_argument(
        "--allow-no-pii-guard",
        action="store_true",
        help="start even when SEEKRELAY_PII_GUARD=false",
    )
    return parser


def _quiet_logging() -> None:
    """No library log line may reach stderr: they can quote queries and URLs."""
    logging.getLogger().addHandler(logging.NullHandler())


async def _serve(server: Server[Any], relay: SeekRelay) -> str:
    """Serve until end of input or a signal; return why it stopped."""
    reason = "end of input"
    try:
        async with anyio.create_task_group() as group:

            async def watch_signals() -> None:
                nonlocal reason
                with anyio.open_signal_receiver(signal.SIGINT, signal.SIGTERM) as signals:
                    async for signum in signals:
                        reason = signal.Signals(signum).name
                        group.cancel_scope.cancel()
                        return

            if sys.platform != "win32":
                group.start_soon(watch_signals)
            async with stdio_server() as (read_stream, write_stream):
                await server.run(read_stream, write_stream, server.create_initialization_options())
            group.cancel_scope.cancel()
    finally:
        with anyio.CancelScope(shield=True):
            await relay.aclose()
    return reason


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    _quiet_logging()
    try:
        env = load_env(args.env_file)
    except OSError:
        _say("cannot read the env file")
        return 2
    except ConfigurationError as exc:
        _say(f"configuration error: {exc}")
        return 2
    if pii_guard_disabled(env) and not args.allow_no_pii_guard:
        _say("SEEKRELAY_PII_GUARD=false needs --allow-no-pii-guard")
        return 2
    try:
        # SeekRelay's configuration errors name the setting, never its value (0.4.1).
        relay = SeekRelay.from_env(env)
    except (ConfigurationError, ValueError) as exc:
        _say(f"configuration error: {exc}")
        return 2
    tools = SeekRelayTools(
        relay,
        tools=args.tools,
        search_budget=args.search_budget,
        extract_budget=args.extract_budget,
        max_concurrent=args.max_concurrent,
        report=_say,
    )
    if not tools.names:
        anyio.run(relay.aclose)
        _say("no tool to offer: no configured provider supports web_extract")
        return 2
    _say(f"serving {', '.join(tools.names)} over stdio with {len(relay.providers)} provider(s)")
    try:
        reason = anyio.run(_serve, build_server(tools), relay)
    except KeyboardInterrupt:  # a signal before the watcher started
        reason = "SIGINT"
    _say(f"stopped ({reason})")
    return 0
