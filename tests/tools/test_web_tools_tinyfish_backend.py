from __future__ import annotations

from types import SimpleNamespace


def test_get_search_backend_preserves_explicit_registered_backend_name(monkeypatch) -> None:
    import tools.web_tools as web_tools

    monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"search_backend": "tinyfish"})

    assert web_tools._get_search_backend() == "tinyfish"



def test_get_search_backend_uses_registry_resolution_when_no_explicit_backend(monkeypatch) -> None:
    import tools.web_tools as web_tools
    import agent.web_search_registry as registry

    monkeypatch.setattr(web_tools, "_load_web_config", lambda: {})
    monkeypatch.setattr(registry, "get_active_search_provider", lambda: SimpleNamespace(name="tinyfish"))

    assert web_tools._get_search_backend() == "tinyfish"



def test_get_extract_backend_preserves_explicit_registered_backend_name(monkeypatch) -> None:
    import tools.web_tools as web_tools

    monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"extract_backend": "tinyfish"})

    assert web_tools._get_extract_backend() == "tinyfish"



def test_get_extract_backend_uses_registry_resolution_when_no_explicit_backend(monkeypatch) -> None:
    import tools.web_tools as web_tools
    import agent.web_search_registry as registry

    monkeypatch.setattr(web_tools, "_load_web_config", lambda: {})
    monkeypatch.setattr(registry, "get_active_extract_provider", lambda: SimpleNamespace(name="tinyfish"))

    assert web_tools._get_extract_backend() == "tinyfish"
