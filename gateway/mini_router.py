"""Mini-router — pure selector for gateway foreground turn profiles.

This module is intentionally narrow: it reads signals from the incoming user
message and returns a conservative ``MiniTurnProfile``.  It does **not**
mutate provider, model, base_url, or api_key — the only runtime field it
cares about is ``api_mode`` (e.g. ``"codex_app_server"``), and even that is
only a *recommendation*; the caller decides whether to apply it.

v0 scope
--------
- ``shadow`` mode: log only, never actually change the runtime.
- ``limited_auto`` / ``broad_auto``: reserved for future rollout.
- ``clarify_lite_on`` is always ``False`` in v0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence


@dataclass(frozen=True)
class MiniTurnProfile:
    """Result of a single-turn routing decision."""

    runtime_choice: str            # "keep" | "codex_app_server"
    reasoning_override: Optional[str]  # None | "low" | "medium"
    clarify_lite_on: bool          # v0: always False
    reason_codes: tuple[str, ...]
    confidence: str                # "high" | "medium" | "low"


# ---------------------------------------------------------------------------
# Signal helpers
# ---------------------------------------------------------------------------

_RESEARCH_KEYWORDS = frozenset({
    "research", "investigate", "survey", "compare", "benchmark",
    "architecture", "system design", "design doc", "whitepaper",
    "多源", "조사", "調査", "综述", "요약", "synthesis", "synthesize",
    "summarize multiple", "cross-reference", "文献",
})

_CODE_DEBUG_KEYWORDS = frozenset({
    "traceback", "exception", "error", "debug", "breakpoint",
    "pytest", "unittest", "test failure", "failing test",
    "stack trace", "stacktrace", "tb:", "file \"", "line ",
    "codex", "app server", "_apply", "_resolve", "_handle",
    "implementation", "refactor", "rewrite this function",
})

_BLOCKING_SIGNALS = frozenset({
    "delegate_task", "memory", "session_search", "todo",
    "remember", "recall", "search history", "kanban",
    "/model", "/reasoning", "/skill", "/memory",
})

_TRIVIAL_PATTERNS = frozenset({
    "hi", "hello", "hey", "ok", "okay", "thanks", "thank you",
    "yes", "no", "yep", "nope", "got it", " understood",
})


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _provider_supports_codex_runtime(provider: str) -> bool:
    """Return True if the provider is known to support codex_app_server api_mode."""
    return provider.lower() in {"openai", "openai-codex"}


def _contains_blocking_signals(text: str) -> tuple[bool, tuple[str, ...]]:
    """Check whether the message contains signals that should block routing."""
    lowered = text.lower()
    hits = [kw for kw in _BLOCKING_SIGNALS if kw in lowered]
    return bool(hits), tuple(hits)


def _looks_like_code_debug_turn(text: str) -> bool:
    """Heuristic: does this turn look like a code/debug/repair request?"""
    lowered = text.lower()
    # Strong signals
    if any(k in lowered for k in {
        "traceback", "stack trace", "stacktrace", "test failure",
        "failing test", "pytest", "unittest", "debug this", "fix this bug",
    }):
        return True
    # Moderate signals — require at least two
    moderate = [k for k in {
        "error", "exception", "bug", "refactor", "implement", "rewrite",
        "function", "class ", "module ", "method ", "code ",
    } if k in lowered]
    return len(moderate) >= 2


def _looks_like_research_or_synthesis_turn(text: str) -> bool:
    """Heuristic: does this turn look like research, survey, or broad synthesis?"""
    lowered = text.lower()
    return any(kw in lowered for kw in _RESEARCH_KEYWORDS)


def _looks_like_trivial_turn(text: str) -> bool:
    """Heuristic: is this a trivial social/acknowledgement turn?"""
    stripped = text.strip().lower()
    # Very short (< 25 chars) and matches a trivial pattern
    if len(stripped) <= 25 and stripped in _TRIVIAL_PATTERNS:
        return True
    # Single-word punctuation-only
    if len(stripped.split()) == 1 and stripped.rstrip(".!?") in _TRIVIAL_PATTERNS:
        return True
    return False


# ---------------------------------------------------------------------------
# Public selector
# ---------------------------------------------------------------------------

def select_mini_turn_profile(
    *,
    user_message: str,
    provider: str,
    current_api_mode: str,
    history_len: int,
    session_sticky_route: Optional[str],
    has_session_model_override: bool,
    has_session_reasoning_override: bool,
    enabled_toolsets: Sequence[str] | None = None,
) -> MiniTurnProfile:
    """Conservatively select a turn profile.

    Rules (applied in order; first match wins):
    1. Provider does not support codex → keep
    2. Session already sticky to ``hermes_default`` and not first turn → keep
    3. Session has a ``/model`` override → keep
    4. Research / broad codebase / architecture signals → keep
    5. Blocking signals (delegate, memory, todo, etc.) → keep
    6. Strong code/debug/test-failure signals → codex_app_server
    7. Trivial turn → keep, but suggest ``reasoning_override="low"``
    8. Default fallback → keep
    """

    codes: list[str] = []

    # 1. Provider eligibility
    if not _provider_supports_codex_runtime(provider):
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=("ineligible_provider",),
            confidence="high",
        )
    codes.append("eligible_provider")

    # 2. Hermes stickiness
    if session_sticky_route == "hermes_default" and history_len > 0:
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=("hermes_stickiness",),
            confidence="high",
        )

    # 3. Session model override blocks auto-switch
    if has_session_model_override:
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=("session_model_override",),
            confidence="high",
        )

    # 4. Research / synthesis signals
    if _looks_like_research_or_synthesis_turn(user_message):
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=("research_signal",),
            confidence="medium",
        )

    # 5. Blocking signals (delegate, memory, todo, etc.)
    has_blocking, blockers = _contains_blocking_signals(user_message)
    if has_blocking:
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=("blocking_signal",) + blockers,
            confidence="high",
        )

    # 6. Code / debug / test-failure signals → codex
    if _looks_like_code_debug_turn(user_message):
        codes.append("code_debug_signal")
        return MiniTurnProfile(
            runtime_choice="codex_app_server",
            reasoning_override=None,
            clarify_lite_on=False,
            reason_codes=tuple(codes),
            confidence="medium",
        )

    # 7. Trivial turn → keep, but downshift reasoning
    if _looks_like_trivial_turn(user_message):
        return MiniTurnProfile(
            runtime_choice="keep",
            reasoning_override="low" if not has_session_reasoning_override else None,
            clarify_lite_on=False,
            reason_codes=("trivial_turn",),
            confidence="high",
        )

    # 8. Default fallback
    return MiniTurnProfile(
        runtime_choice="keep",
        reasoning_override=None,
        clarify_lite_on=False,
        reason_codes=("default_fallback",),
        confidence="high",
    )
