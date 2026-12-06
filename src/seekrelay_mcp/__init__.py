"""MCP server (stdio) that gives an AI agent web search and page extraction through SeekRelay.

Run it as ``seekrelay-mcp``; see the README for the tools, their schemas and error codes.

The tool names and ``SeekRelayTools`` load on first use: the command must not pay for
importing ``mcp``, ``jsonschema`` and ``seekrelay`` before its signal handlers are set.
"""

from __future__ import annotations

from ._version import __version__

# Not ``typing.TYPE_CHECKING``: importing ``typing`` costs ~3 ms before the signal handlers are
# set. Type checkers treat any name ``TYPE_CHECKING`` as true.
TYPE_CHECKING = False

if TYPE_CHECKING:
    from .tools import EXTRACT_TOOL, SEARCH_TOOL, SeekRelayTools

__all__ = ["EXTRACT_TOOL", "SEARCH_TOOL", "SeekRelayTools", "__version__"]

_LAZY = frozenset({"EXTRACT_TOOL", "SEARCH_TOOL", "SeekRelayTools"})


def __getattr__(name: str) -> object:
    if name in _LAZY:
        from . import tools

        return getattr(tools, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
