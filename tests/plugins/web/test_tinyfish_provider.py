from __future__ import annotations

from typing import Any, Dict


def _ensure_plugins_loaded() -> None:
    from hermes_cli.plugins import _ensure_plugins_discovered

    _ensure_plugins_discovered()


def test_tinyfish_is_unavailable_without_connected_server(monkeypatch) -> None:
    _ensure_plugins_loaded()
    from agent.web_search_registry import get_provider
    import plugins.web.tinyfish.provider as tinyfish_provider

    provider = get_provider("tinyfish")
    assert provider is not None

    monkeypatch.setattr(tinyfish_provider, "_tinyfish_server_connected", lambda: False)
    assert provider.is_available() is False


def test_decode_mcp_payload_handles_stringified_outer_and_inner_result() -> None:
    import plugins.web.tinyfish.provider as tinyfish_provider

    raw = '{"result": "{\\n  \\\"results\\\": [{\\\"title\\\": \\\"Doc\\\", \\\"url\\\": \\\"https://example.com\\\"}]\\n}"}'

    assert tinyfish_provider._decode_mcp_payload(raw) == {
        "results": [
            {
                "title": "Doc",
                "url": "https://example.com",
            }
        ]
    }


def test_tinyfish_search_normalizes_mcp_results(monkeypatch) -> None:
    _ensure_plugins_loaded()
    from agent.web_search_registry import get_provider
    import plugins.web.tinyfish.provider as tinyfish_provider

    provider = get_provider("tinyfish")
    assert provider is not None

    def _fake_call(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        assert tool_name == "search"
        assert args["query"] == "OpenAI Codex API docs"
        assert args["location"] == "US"
        assert args["language"] == "en"
        assert args["page"] == 0
        return {
            "query": args["query"],
            "results": [
                {
                    "position": 1,
                    "title": "OpenAI API Platform Documentation",
                    "url": "https://developers.openai.com/api/docs",
                    "snippet": "Docs home",
                },
                {
                    "position": 2,
                    "title": "OpenAI Docs Overview",
                    "url": "https://platform.openai.com/docs/overview",
                    "description": "Overview page",
                },
            ],
        }

    monkeypatch.setattr(tinyfish_provider, "_call_tinyfish_tool_json", _fake_call)

    result = provider.search("OpenAI Codex API docs", limit=2)

    assert result == {
        "success": True,
        "data": {
            "web": [
                {
                    "title": "OpenAI API Platform Documentation",
                    "url": "https://developers.openai.com/api/docs",
                    "description": "Docs home",
                    "position": 1,
                },
                {
                    "title": "OpenAI Docs Overview",
                    "url": "https://platform.openai.com/docs/overview",
                    "description": "Overview page",
                    "position": 2,
                },
            ]
        },
    }


def test_tinyfish_extract_normalizes_results_and_errors(monkeypatch) -> None:
    _ensure_plugins_loaded()
    from agent.web_search_registry import get_provider
    import plugins.web.tinyfish.provider as tinyfish_provider

    provider = get_provider("tinyfish")
    assert provider is not None

    def _fake_call(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        assert tool_name == "fetch_content"
        assert args["urls"] == ["https://developers.openai.com/api/docs", "https://bad.example"]
        return {
            "results": [
                {
                    "url": "https://developers.openai.com/api/docs",
                    "final_url": "https://developers.openai.com/api/docs",
                    "title": "OpenAI API Platform Documentation",
                    "description": "Explore guides, API docs, and examples for the OpenAI API.",
                    "language": "en",
                    "text": "# API Platform",
                    "author": None,
                    "published_date": None,
                    "format": "markdown",
                }
            ],
            "errors": [
                {
                    "url": "https://bad.example",
                    "error": "empty_content",
                }
            ],
        }

    monkeypatch.setattr(tinyfish_provider, "_call_tinyfish_tool_json", _fake_call)

    result = provider.extract([
        "https://developers.openai.com/api/docs",
        "https://bad.example",
    ])

    assert result == [
        {
            "url": "https://developers.openai.com/api/docs",
            "title": "OpenAI API Platform Documentation",
            "content": "# API Platform",
            "raw_content": "# API Platform",
            "metadata": {
                "sourceURL": "https://developers.openai.com/api/docs",
                "finalURL": "https://developers.openai.com/api/docs",
                "title": "OpenAI API Platform Documentation",
                "description": "Explore guides, API docs, and examples for the OpenAI API.",
                "language": "en",
                "author": None,
                "published_date": None,
                "format": "markdown",
            },
        },
        {
            "url": "https://bad.example",
            "title": "",
            "content": "",
            "raw_content": "",
            "metadata": {"sourceURL": "https://bad.example"},
            "error": "empty_content",
        },
    ]
