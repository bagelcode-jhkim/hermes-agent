"""TinyFish web search + fetch plugin via the configured MCP server.

This provider lets the built-in ``web_search`` / ``web_extract`` tools route
through the already-configured TinyFish MCP lane instead of only the legacy
REST-style backends.
"""

from __future__ import annotations

from plugins.web.tinyfish.provider import TinyFishWebSearchProvider


def register(ctx) -> None:
    """Register the TinyFish provider with the plugin context."""
    ctx.register_web_search_provider(TinyFishWebSearchProvider())
