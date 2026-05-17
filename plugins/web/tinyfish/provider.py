from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from agent.web_search_provider import WebSearchProvider

logger = logging.getLogger(__name__)

_SERVER_NAME = "tinyfish"
_SEARCH_TOOL = "search"
_EXTRACT_TOOL = "fetch_content"
_DEFAULT_TIMEOUT_SEC = 120


def _tinyfish_server_connected() -> bool:
    try:
        from tools.mcp_tool import _servers

        server = _servers.get(_SERVER_NAME)
        return bool(server is not None and getattr(server, "session", None) is not None)
    except Exception:
        return False



def _decode_mcp_payload(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        if isinstance(raw.get("structuredContent"), dict):
            return raw["structuredContent"]
        if isinstance(raw.get("result"), dict):
            return raw["result"]
        if isinstance(raw.get("result"), str):
            try:
                decoded_result = json.loads(raw["result"])
            except json.JSONDecodeError:
                return {"raw_result": raw["result"]}
            if isinstance(decoded_result, dict):
                return decoded_result
            return {"result": decoded_result}
        return raw
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            return {"raw_result": raw}
        return _decode_mcp_payload(decoded)
    return {"result": raw}



def _call_tinyfish_tool_json(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    from tools.mcp_tool import _make_tool_handler, discover_mcp_tools

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            if attempt == 0:
                if not _tinyfish_server_connected():
                    discover_mcp_tools()
            else:
                discover_mcp_tools()

            handler = _make_tool_handler(_SERVER_NAME, tool_name, _DEFAULT_TIMEOUT_SEC)
            raw = handler(args)
            payload = _decode_mcp_payload(raw)
            if isinstance(payload, dict) and payload.get("error") and attempt == 0:
                raise RuntimeError(str(payload["error"]))
            if isinstance(payload, dict):
                return payload
            return {"result": payload}
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == 1:
                raise

    raise RuntimeError(str(last_exc) if last_exc else "TinyFish MCP call failed")


class TinyFishWebSearchProvider(WebSearchProvider):
    @property
    def name(self) -> str:
        return _SERVER_NAME

    @property
    def display_name(self) -> str:
        return "TinyFish (MCP)"

    def supports_extract(self) -> bool:
        return True

    def is_available(self) -> bool:
        return _tinyfish_server_connected()

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "free",
            "tag": "Configured MCP lane for TinyFish search + fetch.",
            "env_vars": [],
        }

    def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        try:
            payload = _call_tinyfish_tool_json(
                _SEARCH_TOOL,
                {
                    "query": query,
                    "location": "US",
                    "language": "en",
                    "page": 0,
                },
            )
            if payload.get("error"):
                return {"success": False, "error": f"TinyFish search failed: {payload['error']}"}

            web_results: List[Dict[str, Any]] = []
            for item in payload.get("results", [])[:limit]:
                if not isinstance(item, dict):
                    continue
                url = item.get("url") or ""
                if not url:
                    continue
                web_results.append(
                    {
                        "title": item.get("title") or item.get("site_name") or url,
                        "url": url,
                        "description": item.get("snippet") or item.get("description") or "",
                        "position": item.get("position"),
                    }
                )

            return {"success": True, "data": {"web": web_results}}
        except Exception as exc:  # noqa: BLE001
            logger.warning("TinyFish search error: %s", exc)
            return {"success": False, "error": f"TinyFish search failed: {exc}"}

    def extract(self, urls: List[str], **kwargs: Any) -> List[Dict[str, Any]]:
        try:
            payload = _call_tinyfish_tool_json(
                _EXTRACT_TOOL,
                {
                    "urls": urls,
                    "format": kwargs.get("format", "markdown"),
                    "links": bool(kwargs.get("links", False)),
                    "image_links": bool(kwargs.get("image_links", False)),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("TinyFish extract error: %s", exc)
            return [
                {
                    "url": url,
                    "title": "",
                    "content": "",
                    "raw_content": "",
                    "metadata": {"sourceURL": url},
                    "error": f"TinyFish fetch failed: {exc}",
                }
                for url in urls
            ]

        if payload.get("error"):
            err = f"TinyFish fetch failed: {payload['error']}"
            return [
                {
                    "url": url,
                    "title": "",
                    "content": "",
                    "raw_content": "",
                    "metadata": {"sourceURL": url},
                    "error": err,
                }
                for url in urls
            ]

        results: List[Dict[str, Any]] = []
        for item in payload.get("results", []):
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("final_url") or ""
            if not url:
                continue
            title = item.get("title") or ""
            text = item.get("text") or item.get("content") or ""
            final_url = item.get("final_url") or url
            results.append(
                {
                    "url": url,
                    "title": title,
                    "content": text,
                    "raw_content": text,
                    "metadata": {
                        "sourceURL": url,
                        "finalURL": final_url,
                        "title": title,
                        "description": item.get("description") or "",
                        "language": item.get("language"),
                        "author": item.get("author"),
                        "published_date": item.get("published_date"),
                        "format": item.get("format"),
                    },
                }
            )

        for item in payload.get("errors", []):
            if not isinstance(item, dict):
                continue
            url = item.get("url") or ""
            if not url:
                continue
            results.append(
                {
                    "url": url,
                    "title": "",
                    "content": "",
                    "raw_content": "",
                    "metadata": {"sourceURL": url},
                    "error": item.get("error") or "TinyFish fetch failed",
                }
            )

        return results
