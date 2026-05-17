"""Taste runtime shadow-log inspection helpers.

This is a lightweight local inspector for ``~/.hermes/logs/taste_shadow.jsonl``.
It keeps the v0 surface intentionally small: summarize send/callback activity,
show recommendation-follow vs override counts, and print recent decision traces.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from hermes_constants import get_hermes_home


TASTE_SHADOW_LOG = "taste_shadow.jsonl"


def _shadow_log_path(home: Path | None = None) -> Path:
    root = home or get_hermes_home()
    return root / "logs" / TASTE_SHADOW_LOG


def read_taste_shadow_rows(*, home: Path | None = None, path: Path | None = None) -> list[dict[str, Any]]:
    target = path or _shadow_log_path(home)
    if not target.exists():
        return []

    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            item = {"_invalid": True, "_line_no": line_no, "raw": raw}
        if isinstance(item, dict):
            item.setdefault("_line_no", line_no)
            rows.append(item)
    return rows


def _row_event(row: dict[str, Any]) -> str:
    event = str(row.get("event") or "send").strip().lower()
    return event or "send"


def _row_surface(row: dict[str, Any]) -> str:
    surface = str(row.get("surface") or "unknown").strip()
    return surface or "unknown"


def _row_timestamp_value(row: dict[str, Any]) -> str:
    for key in ("recorded_at", "timestamp"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def _parse_timestamp(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _sort_timestamp(row: dict[str, Any]) -> tuple[int, float]:
    dt = _parse_timestamp(_row_timestamp_value(row))
    if dt is None:
        return (0, 0.0)
    return (1, dt.timestamp())


def _has_wildcard(row: dict[str, Any]) -> bool:
    if bool(row.get("wildcard_present")):
        return True
    values: list[str] = []
    for key in ("options_before", "options_after"):
        raw = row.get(key)
        if isinstance(raw, list):
            values.extend(str(item or "").strip().lower() for item in raw)
    combined = " ".join(values)
    return "__other__" in combined or "직접 입력" in combined or "other" in combined


def summarize_taste_shadow(
    rows: Iterable[dict[str, Any]],
    *,
    path: Path,
    recent_limit: int = 5,
) -> dict[str, Any]:
    normalized_rows = [dict(row) for row in rows if isinstance(row, dict)]
    surface_counts: Counter[str] = Counter()
    event_counts: Counter[str] = Counter()
    invalid_rows = 0
    decision_groups: dict[str, dict[str, Any]] = {}

    decision_send_rows = 0
    decision_callback_rows = 0
    follows_recommendation = 0
    overrides_recommendation = 0
    free_text_callbacks = 0
    wildcard_send_rows = 0

    for row in normalized_rows:
        if row.get("_invalid"):
            invalid_rows += 1
        surface = _row_surface(row)
        event = _row_event(row)
        surface_counts[surface] += 1
        event_counts[event] += 1

        if surface != "decision_card":
            continue

        decision_id = str(row.get("decision_id") or "").strip()
        if event == "callback":
            decision_callback_rows += 1
            if bool(row.get("override_against_recommendation")):
                overrides_recommendation += 1
            elif str(row.get("recommendation") or "").strip() and str(row.get("user_choice") or "").strip():
                follows_recommendation += 1
            if str(row.get("free_text_reason") or "").strip():
                free_text_callbacks += 1
        else:
            decision_send_rows += 1
            if _has_wildcard(row):
                wildcard_send_rows += 1

        if decision_id:
            group = decision_groups.setdefault(decision_id, {"decision_id": decision_id, "send": None, "callback": None})
            if event == "callback":
                group["callback"] = dict(row)
            else:
                group["send"] = dict(row)

    recent_decisions: list[dict[str, Any]] = []
    sorted_groups = sorted(
        decision_groups.values(),
        key=lambda item: max(
            _sort_timestamp(item.get("callback") or {}),
            _sort_timestamp(item.get("send") or {}),
        ),
        reverse=True,
    )
    for group in sorted_groups[: max(0, recent_limit)]:
        send = group.get("send") or {}
        callback = group.get("callback") or {}
        recommendation = str((callback.get("recommendation") or send.get("recommendation") or "")).strip()
        user_choice = str(callback.get("user_choice") or "").strip()
        override = bool(callback.get("override_against_recommendation"))
        if callback:
            outcome = "override" if override else "follow"
        else:
            outcome = "pending"
        recent_decisions.append(
            {
                "decision_id": group["decision_id"],
                "outcome": outcome,
                "recommendation": recommendation,
                "user_choice": user_choice,
                "selected_label": str(callback.get("selected_label") or "").strip(),
                "free_text_reason": str(callback.get("free_text_reason") or "").strip(),
                "sent_at": _row_timestamp_value(send),
                "callback_at": _row_timestamp_value(callback),
                "mode": str((callback.get("mode") or send.get("mode") or "")).strip(),
            }
        )

    callback_coverage_pct = round((decision_callback_rows / decision_send_rows) * 100, 1) if decision_send_rows else 0.0

    return {
        "path": str(path),
        "total_rows": len(normalized_rows),
        "invalid_rows": invalid_rows,
        "surface_counts": dict(surface_counts),
        "event_counts": dict(event_counts),
        "decision_card": {
            "sent": decision_send_rows,
            "callbacks": decision_callback_rows,
            "callback_coverage_pct": callback_coverage_pct,
            "follows_recommendation": follows_recommendation,
            "overrides_recommendation": overrides_recommendation,
            "free_text_callbacks": free_text_callbacks,
            "wildcard_send_rows": wildcard_send_rows,
        },
        "recent_decisions": recent_decisions,
    }


def format_summary(summary: dict[str, Any]) -> str:
    total_rows = int(summary.get("total_rows") or 0)
    path = str(summary.get("path") or "")
    surface_counts = summary.get("surface_counts") or {}
    event_counts = summary.get("event_counts") or {}
    decision: dict[str, Any] = dict(summary.get("decision_card") or {}) if isinstance(summary.get("decision_card"), dict) else {}
    recent = summary.get("recent_decisions") if isinstance(summary.get("recent_decisions"), list) else []

    lines = [
        "Taste shadow summary",
        f"- path: {path}",
        f"- rows: {total_rows}",
    ]
    if surface_counts:
        surface_text = ", ".join(f"{key} {value}" for key, value in sorted(surface_counts.items()))
        lines.append(f"- surfaces: {surface_text}")
    if event_counts:
        event_text = ", ".join(f"{key} {value}" for key, value in sorted(event_counts.items()))
        lines.append(f"- events: {event_text}")

    sent = int(decision.get("sent") or 0)
    callbacks = int(decision.get("callbacks") or 0)
    coverage_pct = float(decision.get("callback_coverage_pct") or 0.0)
    lines.append(f"- callback coverage: {callbacks}/{sent} ({coverage_pct:.1f}%)")
    lines.append(
        "- recommendation outcomes: "
        f"follow {int(decision.get('follows_recommendation') or 0)} · "
        f"override {int(decision.get('overrides_recommendation') or 0)} · "
        f"free-text {int(decision.get('free_text_callbacks') or 0)}"
    )
    if int(decision.get("wildcard_send_rows") or 0):
        lines.append(f"- wildcard-preserved sends: {int(decision.get('wildcard_send_rows') or 0)}")

    if not recent:
        lines.append("- No callback activity recorded yet.")
        return "\n".join(lines)

    lines.extend(["", "Recent decisions"])
    for item in recent:
        decision_id = str(item.get("decision_id") or "?")
        outcome = str(item.get("outcome") or "pending")
        recommendation = str(item.get("recommendation") or "").strip()
        user_choice = str(item.get("user_choice") or "").strip()
        base = f"- {decision_id} · {outcome}"
        if recommendation or user_choice:
            base += f" · reco {recommendation or '?'} -> {user_choice or '?'}"
        free_text_reason = str(item.get("free_text_reason") or "").strip()
        if free_text_reason:
            base += f" · free-text: {free_text_reason}"
        lines.append(base)
    return "\n".join(lines)


def cli_main(argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    if not argv:
        argv = ["summary"]

    parser = argparse.ArgumentParser(
        prog="hermes taste-shadow",
        description="Inspect taste runtime shadow-log behavior",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    p_summary = sub.add_parser("summary", help="Summarize taste shadow activity")
    p_summary.add_argument("--recent", type=int, default=5, help="How many recent decisions to include")
    p_summary.add_argument("--json", action="store_true", help="Emit structured JSON instead of chat-friendly text")

    args = parser.parse_args(argv)
    path = _shadow_log_path()
    rows = read_taste_shadow_rows(path=path)
    summary = summarize_taste_shadow(rows, path=path, recent_limit=max(0, int(getattr(args, "recent", 5) or 0)))

    if getattr(args, "json", False):
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_summary(summary))
    return 0


def register_cli(parent: argparse.ArgumentParser) -> None:
    parent.set_defaults(func=lambda a: cli_main([a.taste_shadow_action] + getattr(a, "taste_shadow_args", [])))
    parent.add_argument("taste_shadow_action", nargs="?", default="summary", help="summary")
    parent.add_argument("taste_shadow_args", nargs=argparse.REMAINDER)


if __name__ == "__main__":
    raise SystemExit(cli_main())
