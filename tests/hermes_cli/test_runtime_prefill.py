from hermes_cli.runtime_prefill import _pack_to_prefill_messages


def test_pack_to_prefill_messages_includes_runtime_enrichment_block():
    payload = {
        "generated_digest": {
            "thesis": "Keep the runtime compact and inspectable.",
            "mode": "dynamic",
        }
    }
    runtime_enrichment = {
        "lane": "choice_surface",
        "active_taste_axes": ["selection-over-ritual", "compact-context"],
        "policy_capsules": ["decision-forcing", "wildcard-retention"],
        "response_shaping": {"style": "compact", "recommendation_rationale": "one_line"},
        "option_policy": {"preserve_wildcard": True, "rerank_before_filter": True},
    }

    messages = _pack_to_prefill_messages(
        payload,
        task_text="결정 카드 runtime slice",
        runtime_enrichment=runtime_enrichment,
    )

    assert len(messages) == 2
    text = messages[0]["content"]
    assert "## Runtime enrichment" in text
    assert "- Lane: choice_surface" in text
    assert "- Taste axes: selection-over-ritual, compact-context" in text
    assert "- Policy capsules: decision-forcing, wildcard-retention" in text
    assert "- Option policy: rerank_before_filter=True, preserve_wildcard=True" in text
