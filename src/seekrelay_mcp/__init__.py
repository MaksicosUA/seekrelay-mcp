"""MCP server (stdio) that gives an AI agent web search and page extraction through SeekRelay.

Run it as ``seekrelay-mcp``; see the README for the tools, their schemas and error codes.
"""

from ._version import __version__
from .tools import EXTRACT_TOOL, SEARCH_TOOL, SeekRelayTools

__all__ = ["EXTRACT_TOOL", "SEARCH_TOOL", "SeekRelayTools", "__version__"]
