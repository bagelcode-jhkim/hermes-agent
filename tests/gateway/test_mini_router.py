from gateway.mini_router import select_mini_turn_profile


def test_ineligible_provider_keeps_route():
    profile = select_mini_turn_profile(
        user_message="debug this failing test",
        provider="anthropic",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reasoning_override is None
    assert profile.reason_codes == ("ineligible_provider",)


def test_hermes_stickiness_blocks_mid_session_flip():
    profile = select_mini_turn_profile(
        user_message="traceback in gateway/run.py",
        provider="openai",
        current_api_mode="responses",
        history_len=3,
        session_sticky_route="hermes_default",
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reason_codes == ("hermes_stickiness",)


def test_session_model_override_blocks_auto_switch():
    profile = select_mini_turn_profile(
        user_message="debug this failing test",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=True,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reason_codes == ("session_model_override",)


def test_research_turn_keeps_hermes_route():
    profile = select_mini_turn_profile(
        user_message="조사해서 architecture compare 해줘",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reason_codes == ("research_signal",)


def test_blocking_signal_keeps_route():
    profile = select_mini_turn_profile(
        user_message="memory랑 session_search 먼저 보고 이어가자",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reason_codes[0] == "blocking_signal"
    assert "memory" in profile.reason_codes
    assert "session_search" in profile.reason_codes


def test_code_debug_turn_prefers_codex_runtime():
    profile = select_mini_turn_profile(
        user_message="pytest traceback shows failing test in this function",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "codex_app_server"
    assert "code_debug_signal" in profile.reason_codes


def test_trivial_turn_downshifts_reasoning_when_no_override():
    profile = select_mini_turn_profile(
        user_message="thanks",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reasoning_override == "low"
    assert profile.reason_codes == ("trivial_turn",)


def test_trivial_turn_respects_existing_reasoning_override():
    profile = select_mini_turn_profile(
        user_message="ok",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=True,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reasoning_override is None
    assert profile.reason_codes == ("trivial_turn",)


def test_default_fallback_keeps_route():
    profile = select_mini_turn_profile(
        user_message="Please continue.",
        provider="openai",
        current_api_mode="responses",
        history_len=0,
        session_sticky_route=None,
        has_session_model_override=False,
        has_session_reasoning_override=False,
    )

    assert profile.runtime_choice == "keep"
    assert profile.reasoning_override is None
    assert profile.reason_codes == ("default_fallback",)
