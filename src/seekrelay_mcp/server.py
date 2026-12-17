"""``seekrelay-mcp``: serve the SeekRelay tools over MCP stdio.

stdout carries the protocol only. Diagnostics go to stderr as fixed lines: never a query, a
URL, a domain, an API key, a provider's message or a traceback.

Exit codes: ``0`` after end of input, a lost connection, SIGINT or SIGTERM; ``1`` after an
unexpected error (one line with its class name); ``2`` for a usage or configuration error.
A signal ends the process within a few seconds even while the client keeps stdin open.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import signal
import sys
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, NoReturn

import anyio
import mcp_types as types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.stdio import stdio_server
from seekrelay import ConfigurationError, SeekRelay
from seekrelay.config import read_env_file

from ._entry import exit_on_signals
from ._version import __version__
from .tools import TOOL_NAMES, SeekRelayTools

__all__ = ["build_server", "load_env", "main", "pii_allowed", "pii_guard_disabled"]

SERVER_NAME = "seekrelay"
DEFAULT_SEARCH_BUDGET = 30.0
DEFAULT_EXTRACT_BUDGET = 30.0
DEFAULT_MAX_CONCURRENT = 2
# How long a signal waits for the relay to close (a cache write to finish) before the exit.
STOP_GRACE = 3.0

# The values SeekRelay reads as "true" and "false" (seekrelay.config, 0.5).
_TRUE = {"1", "true", "yes", "on"}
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


_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|AUTH|HEADER", re.IGNORECASE)


def _config_message(exc: Exception, env: Mapping[str, str]) -> str:
    """SeekRelay's message without a configured value in it.

    SeekRelay 0.5 names the setting, except for an unknown provider, where it quotes the
    ``SEEKRELAY_PROVIDERS`` entry: that message is replaced. Any secret value that still turns
    up (case ignored) is cut out, so a later SeekRelay cannot leak one through this line.
    """
    message = str(exc)
    if message.startswith("Unknown provider(s)"):
        known = message.partition("Known:")[2].strip()
        message = "SEEKRELAY_PROVIDERS names an unknown provider" + (
            f"; known: {known}" if known else ""
        )
    for name, value in env.items():
        if _SECRET_NAME.search(name) and len(value.strip()) >= 4:
            message = re.sub(re.escape(value.strip()), "<hidden>", message, flags=re.IGNORECASE)
    return message


def pii_guard_disabled(env: Mapping[str, str]) -> bool:
    """True when ``SEEKRELAY_PII_GUARD`` turns SeekRelay's PII guard off."""
    return env.get("SEEKRELAY_PII_GUARD", "").strip().lower() in _FALSE


def pii_allowed(env: Mapping[str, str]) -> bool:
    """True when ``SEEKRELAY_ALLOW_PII`` turns SeekRelay's masking of returned text off."""
    return env.get("SEEKRELAY_ALLOW_PII", "").strip().lower() in _TRUE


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
    parser.add_argument(
        "--allow-pii",
        action="store_true",
        help="start even when SEEKRELAY_ALLOW_PII=true",
    )
    return parser


def _quiet_logging() -> None:
    """No library log line may reach stderr: they can quote queries and URLs."""
    logging.getLogger().addHandler(logging.NullHandler())


async def _close(relay: SeekRelay) -> None:
    """Close the relay, waiting at most ``STOP_GRACE`` (a cache write may be finishing)."""
    with anyio.move_on_after(STOP_GRACE, shield=True), contextlib.suppress(Exception):
        await relay.aclose()


def _leaves(exc: BaseException) -> Iterator[BaseException]:
    """The exceptions inside (nested) exception groups, or ``exc`` itself."""
    inner = getattr(exc, "exceptions", None)
    if isinstance(inner, tuple):
        for item in inner:
            yield from _leaves(item)
    else:
        yield exc


def _stop_now(reason: str, code: int) -> NoReturn:
    _say(f"stopped ({reason})")
    os._exit(code)


async def _stop_on_signal(relay: SeekRelay) -> None:
    """Wait for SIGINT or SIGTERM, close the relay, then end the process at once.

    The SDK reads stdin in a worker thread that cannot be interrupted, and the event loop
    waits for that thread before it returns. A normal shutdown would therefore hang until the
    client closes stdin, and ``systemctl stop`` would wait for its kill timeout. The server
    keeps no state, so ``os._exit`` loses nothing.
    """
    try:
        with anyio.open_signal_receiver(signal.SIGINT, signal.SIGTERM) as signals:
            async for signum in signals:
                await _close(relay)
                _stop_now(signal.Signals(signum).name, 0)
    finally:
        exit_on_signals()  # the receiver put the default handlers back


async def _serve(server: Server[Any], relay: SeekRelay) -> None:
    """Serve until end of input.

    Every other way out ends the process at once with one fixed line: a signal (from
    ``_stop_on_signal``), a lost connection, an unexpected error. Never a traceback, whose text
    could carry paths, and never a wait for the stdin reader thread, which leaves only when the
    client sends a line or closes stdin.
    """
    try:
        async with anyio.create_task_group() as group:
            if sys.platform != "win32":
                group.start_soon(_stop_on_signal, relay)
            async with stdio_server() as (read_stream, write_stream):
                try:
                    await server.run(
                        read_stream, write_stream, server.create_initialization_options()
                    )
                except anyio.get_cancelled_exc_class():
                    # Nothing here cancels the server: the SDK's stdio tasks failed, most often
                    # a write to a stdout the client has closed.
                    await _close(relay)
                    _stop_now("connection lost", 0)
                except Exception as exc:
                    await _close(relay)
                    _stop_now(f"internal error: {type(next(_leaves(exc))).__name__}", 1)
            group.cancel_scope.cancel()
    except Exception as exc:  # before the transport ran, or while it shut down
        await _close(relay)
        _stop_now(f"internal error: {type(next(_leaves(exc))).__name__}", 1)
    finally:
        with anyio.CancelScope(shield=True):
            await relay.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    exit_on_signals()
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
    if pii_allowed(env) and not args.allow_pii:
        _say("SEEKRELAY_ALLOW_PII=true needs --allow-pii")
        return 2
    try:
        relay = SeekRelay.from_env(env)
    except (ConfigurationError, ValueError) as exc:
        _say(f"configuration error: {_config_message(exc, env)}")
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
        _say(f"no tool to offer: no configured provider supports {' or '.join(args.tools)}")
        return 2
    _say(f"serving {', '.join(tools.names)} over stdio with {len(relay.providers)} provider(s)")
    anyio.run(_serve, build_server(tools), relay)
    _say("stopped (end of input)")
    return 0
