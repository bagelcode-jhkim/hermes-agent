from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from hermes_cli.config import cfg_get
from hermes_constants import get_hermes_home

_VALID_TASTE_RUNTIME_MODES = {"off", "shadow", "limited_auto", "broad_auto"}
_WILDCARD_MARKERS = (
    "__other__",
    "other",
    "defer",
    "wildcard",
    "custom",
    "direct input",
    "직접 입력",
    "기타",
)


def load_taste_runtime_mode(cfg: Optional[Dict[str, Any]] = None) -> str:
    env_val = os.getenv("HERMES_TASTE_RUNTIME_MODE", "").strip().lower()
    if env_val in _VALID_TASTE_RUNTIME_MODES:
        return env_val

    cfg_val = str(cfg_get(cfg or {}, "agent", "taste_runtime", "mode", default="") or "").strip().lower()
    if cfg_val in _VALID_TASTE_RUNTIME_MODES:
        return cfg_val
    return "off"



def _looks_like_wildcard_option(option: Dict[str, Any]) -> bool:
    key = str(option.get("key") or "").strip().lower()
    label = str(option.get("label") or "").strip().lower()
    combined = f"{key} {label}"
    return any(marker in combined for marker in _WILDCARD_MARKERS)



def _detect_lane(*, surface: str, lane_hint: str, task_text: str) -> str:
    hint = str(lane_hint or "").strip().lower()
    if hint in {"choice_surface", "research_triage", "artifact_routing", "general_reply"}:
        return hint

    surface_value = str(surface or "").strip().lower()
    if surface_value in {"decision_card", "quick_action", "choice_surface"}:
        return "choice_surface"

    lowered = str(task_text or "").strip().lower()
    if any(token in lowered for token in ("triage", "digest", "read / experiment / drop", "요약", "정리")):
        return "research_triage"
    if any(token in lowered for token in ("memory", "ontology", "wiki", "artifact routing")):
        return "artifact_routing"
    return "general_reply"



def select_taste_runtime_enrichment(
    *,
    surface: str,
    task_text: str,
    explicit_taste_signal: str = "",
    lane_hint: str = "",
) -> Optional[Dict[str, Any]]:
    if not str(surface or "").strip() and not str(task_text or "").strip() and not str(explicit_taste_signal or "").strip():
        return None

    lane = _detect_lane(surface=surface, lane_hint=lane_hint, task_text=task_text)

    active_taste_axes: List[str] = ["selection-over-ritual", "compact-context"]
    policy_capsules: List[str] = []
    option_policy: Dict[str, Any] | None = None

    if lane == "choice_surface":
        active_taste_axes.append("wildcard-novelty-budget")
        policy_capsules.extend(["decision-forcing", "wildcard-retention"])
        option_policy = {
            "rerank_before_filter": True,
            "preserve_wildcard": True,
        }
    elif lane == "research_triage":
        active_taste_axes.append("trust-boundary-first")
        policy_capsules.append("poc-first")
    elif lane == "artifact_routing":
        active_taste_axes.append("explicit-handoff")
        policy_capsules.append("execution-gate")
    else:
        policy_capsules.append("ambiguity-surfacing")

    if str(explicit_taste_signal or "").strip() and "explicit-handoff" not in active_taste_axes:
        active_taste_axes.append("explicit-handoff")

    return {
        "lane": lane,
        "active_taste_axes": active_taste_axes[:5],
        "policy_capsules": policy_capsules[:3],
        "response_shaping": {
            "style": "compact",
            "recommendation_rationale": "one_line",
        },
        "option_policy": option_policy,
        "shadow_metadata": {
            "source": "taste_runtime_v0",
            "surface": str(surface or "").strip() or lane,
        },
    }



def rerank_options_for_choice_surface(
    *,
    options: List[Dict[str, Any]],
    recommendation: str,
    taste_signal: str,
    task_text: str,
    surface: str,
    mode: str,
) -> Dict[str, Any]:
    sanitized: List[Dict[str, Any]] = [dict(opt) for opt in options if isinstance(opt, dict)]
    recommendation_key = str(recommendation or "").strip()
    wildcard_present = any(_looks_like_wildcard_option(opt) for opt in sanitized)

    selected: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    if recommendation_key:
        for opt in sanitized:
            if str(opt.get("key") or "").strip() == recommendation_key:
                selected.append(dict(opt))
                seen_keys.add(recommendation_key)
                break

    non_wildcards = [dict(opt) for opt in sanitized if str(opt.get("key") or "").strip() not in seen_keys and not _looks_like_wildcard_option(opt)]
    wildcards = [dict(opt) for opt in sanitized if str(opt.get("key") or "").strip() not in seen_keys and _looks_like_wildcard_option(opt)]
    options_after = [*selected, *non_wildcards, *wildcards]
    if not options_after:
        options_after = [dict(opt) for opt in sanitized]

    effective_recommendation = recommendation_key or str(options_after[0].get("key") or "").strip()
    recommendation_reason = (
        "Preference-aligned default kept while preserving one wildcard path."
        if wildcard_present
        else "Preference-aligned default promoted to the front."
    )

    return {
        "surface": str(surface or "").strip() or "choice_surface",
        "task_text": str(task_text or "").strip(),
        "taste_signal": str(taste_signal or "").strip(),
        "options_before": [dict(opt) for opt in sanitized],
        "options_after": options_after,
        "recommendation": effective_recommendation,
        "recommendation_reason": recommendation_reason,
        "wildcard_present": wildcard_present,
        "confidence": "medium" if effective_recommendation else "low",
        "applied": str(mode or "").strip().lower() in {"limited_auto", "broad_auto"},
    }



def write_taste_shadow_log(record: Dict[str, Any]) -> None:
    out_dir = get_hermes_home() / "logs"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "taste_shadow.jsonl"

    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **(record or {}),
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
