import json
from unittest.mock import patch

from gateway.taste_runtime import (
    rerank_options_for_choice_surface,
    select_taste_runtime_enrichment,
    write_taste_shadow_log,
)


def _choice_options():
    return [
        {"key": "A", "label": "Baseline"},
        {"key": "B", "label": "Fast path"},
        {"key": "__other__", "label": "Other / 직접 입력"},
        {"key": "D", "label": "defer"},
    ]


def test_select_taste_runtime_enrichment_for_choice_surface():
    enrichment = select_taste_runtime_enrichment(
        surface="decision_card",
        task_text="운영 모드 결정을 도와줘",
        explicit_taste_signal="judgment replication first",
        lane_hint="",
    )

    assert enrichment is not None
    assert enrichment["lane"] == "choice_surface"
    assert "selection-over-ritual" in enrichment["active_taste_axes"]
    assert "wildcard-retention" in enrichment["policy_capsules"]
    assert enrichment["option_policy"]["preserve_wildcard"] is True


def test_rerank_options_preserves_wildcard_and_promotes_recommendation_in_shadow():
    result = rerank_options_for_choice_surface(
        options=_choice_options(),
        recommendation="B",
        taste_signal="새로운 lane도 남겨두기",
        task_text="결정 카드",
        surface="decision_card",
        mode="shadow",
    )

    assert [opt["key"] for opt in result["options_before"]] == ["A", "B", "__other__", "D"]
    assert result["options_after"][0]["key"] == "B"
    assert any(opt["key"] == "__other__" for opt in result["options_after"])
    assert result["wildcard_present"] is True
    assert result["applied"] is False
    assert result["recommendation"] == "B"
    assert result["recommendation_reason"]


def test_write_taste_shadow_log_persists_jsonl(tmp_path):
    record = {
        "surface": "decision_card",
        "decision_id": "dq-test-1",
        "lane": "choice_surface",
        "options_before": ["A", "B"],
        "options_after": ["B", "A"],
        "recommendation": "B",
        "recommendation_reason": "Preference-aligned default kept while preserving wildcard.",
        "wildcard_present": True,
        "confidence": "medium",
        "mode": "shadow",
        "applied": False,
    }

    with patch("gateway.taste_runtime.get_hermes_home", return_value=tmp_path):
        write_taste_shadow_log(record)

    log_path = tmp_path / "logs" / "taste_shadow.jsonl"
    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["decision_id"] == "dq-test-1"
    assert rows[0]["mode"] == "shadow"
    assert rows[0]["applied"] is False
    assert rows[0]["timestamp"]
