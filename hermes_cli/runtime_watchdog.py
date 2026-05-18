from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_default_hermes_root
from hermes_cli import kanban_db as kb
from hermes_cli.task_telemetry import find_receipt_for_kanban_task, load_heartbeat
from prototype.classify_runtime_state import ClassificationResult, Policy, classify_watchdog

AUTO_QUARANTINE_REASON_BY_STATE = {
    "probe_blind": "repeated_blind_probe",
    "zombie_active": "repeated_zombie_active",
}
AUTO_QUARANTINE_REASON_LABELS = {
    "repeated_blind_probe": "repeated blind probe",
    "repeated_zombie_active": "repeated zombie-active runtime",
    "reclaimed_then_probe_blind": "reclaim recurrence after blind probe",
    "reclaimed_then_zombie_active": "reclaim recurrence after zombie-active runtime",
}
AUTO_QUARANTINE_STREAK_THRESHOLD = 2
TASK_TELEMETRY_STATE_DIR = "mina-task-telemetry"
TELEMETRY_VERIFIED_ACTIVE = "telemetry_verified_active"
MONITORING_WEAK = "monitoring_weak"

SELF_EVAL_PASS = "pass"
SELF_EVAL_FAIL = "fail"
SELF_EVAL_INCONCLUSIVE = "inconclusive"
SELF_EVAL_NOT_APPLICABLE = "not_applicable"

SELF_EVAL_VERDICT_BY_TRUTH_LABEL = {
    TELEMETRY_VERIFIED_ACTIVE: SELF_EVAL_PASS,
    "zombie_active": SELF_EVAL_FAIL,
    "probe_blind": SELF_EVAL_INCONCLUSIVE,
    MONITORING_WEAK: SELF_EVAL_INCONCLUSIVE,
}

SELF_EVAL_ACTIVE_BASE_STATES = {"live", "stalled", "probe_blind", "zombie_active"}


def humanize_auto_quarantine_reason(reason_code: str | None) -> str | None:
    if not reason_code:
        return None
    code = str(reason_code).strip()
    if not code:
        return None
    return AUTO_QUARANTINE_REASON_LABELS.get(code) or code.replace("_", " ")


def summarize_auto_quarantine_reason_counts(reason_counts: dict[str, int] | None) -> tuple[str | None, str | None]:
    items = list((reason_counts or {}).items())
    if not items:
        return None, None
    items.sort(key=lambda kv: (-int(kv[1] or 0), str(kv[0])))
    top_code = str(items[0][0])
    return top_code, humanize_auto_quarantine_reason(top_code)


def _ts_to_iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _latest_heartbeat_event(events: list[kb.Event], current_run_id: int | None) -> kb.Event | None:
    candidates = [
        ev for ev in events
        if ev.kind == "heartbeat" and (current_run_id is None or ev.run_id == current_run_id)
    ]
    return candidates[-1] if candidates else None


def _probe_owner(current_run: kb.Run | None) -> dict[str, Any]:
    if current_run is None:
        return {"valid": False, "detail": "no active run"}
    pid = current_run.worker_pid
    if pid is None:
        return {"valid": None, "detail": "worker pid missing"}
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return {"valid": False, "detail": "worker pid not alive"}
    except PermissionError:
        return {"valid": None, "detail": "pid exists but permission denied"}
    except OSError as exc:
        return {"valid": False, "detail": f"pid probe error: {exc}"}
    return {"valid": True, "detail": "pid alive"}


def _probe_snapshot(current_run: kb.Run | None, owner_snapshot: dict[str, Any]) -> dict[str, Any]:
    valid = owner_snapshot.get("valid")
    detail = owner_snapshot.get("detail")
    result = "blind"
    if valid is True:
        result = "ok"
    elif valid is False:
        result = "failed"
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "result": result,
        "detail": detail,
        "pid": current_run.worker_pid if current_run else None,
    }


def task_telemetry_state_dir() -> Path:
    configured = os.environ.get("HERMES_TASK_TELEMETRY_STATE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return get_default_hermes_root() / "state" / TASK_TELEMETRY_STATE_DIR


def write_task_telemetry_state(
    *,
    task_id: str,
    result: ClassificationResult,
    evidence: dict[str, Any],
    now: datetime | None = None,
) -> Path:
    out_dir = task_telemetry_state_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    evaluated_at = (now or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z")
    payload = {
        "schema": "pm-agent-telemetry-control-plane-v0",
        "task_id": task_id,
        "evaluated_at": evaluated_at,
        "classification": result.to_dict(),
        "latest_live_receipt": evidence.get("latest_live_receipt"),
        "probe_snapshot": evidence.get("probe_snapshot"),
        "owner_snapshot": evidence.get("owner_snapshot"),
        "board_snapshot": evidence.get("board_snapshot"),
    }
    out_path = out_dir / f"{task_id}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def runtime_truth_label(
    result: ClassificationResult | Any | None,
    *,
    telemetry_state_exists: bool,
    telemetry_state_age_seconds: int | None,
    state_freshness_seconds: int | None = None,
) -> str:
    base_state = getattr(result, "base_state", None)
    if base_state == "zombie_active":
        return "zombie_active"
    if base_state == "probe_blind":
        return "probe_blind"
    if base_state in {"live", "stalled"}:
        freshness_budget = int(state_freshness_seconds or Policy().live_receipt_freshness_seconds)
        if telemetry_state_exists and telemetry_state_age_seconds is not None and telemetry_state_age_seconds <= freshness_budget:
            return TELEMETRY_VERIFIED_ACTIVE
        return MONITORING_WEAK
    return str(base_state or "unknown")


def runtime_self_eval_verdict(*, base_state: str | None, truth_label: str | None) -> str:
    if base_state not in SELF_EVAL_ACTIVE_BASE_STATES:
        return SELF_EVAL_NOT_APPLICABLE
    return SELF_EVAL_VERDICT_BY_TRUTH_LABEL.get(str(truth_label or ""), SELF_EVAL_NOT_APPLICABLE)


def collect_watchdog_evidence(conn, task_id: str) -> dict[str, Any]:
    task = kb.get_task(conn, task_id)
    if task is None:
        raise ValueError(f"unknown task id: {task_id}")
    current_run = kb.latest_run(conn, task_id)
    events = kb.list_events(conn, task_id)
    heartbeat_event = _latest_heartbeat_event(events, task.current_run_id)
    owner_snapshot = _probe_owner(current_run if task.current_run_id else None)
    probe_snapshot = _probe_snapshot(current_run if task.current_run_id else None, owner_snapshot)
    quarantine_overlay = kb.get_task_quarantine(conn, task_id)
    receipt, receipt_path = find_receipt_for_kanban_task(task_id)
    heartbeat, heartbeat_path = load_heartbeat(
        task_id,
        str(current_run.id) if current_run is not None else None,
    )

    active_run = None
    if task.current_run_id and current_run is not None:
        active_run = {
            "run_id": str(current_run.id),
            "task_id": task.id,
            "status": task.status,
            "owner": {
                "pid": current_run.worker_pid,
                "process_start_time": current_run.started_at,
                "profile": current_run.profile,
            },
            "probe": {
                "last_probe_result": probe_snapshot.get("result"),
                "last_probe_detail": probe_snapshot.get("detail"),
                "last_probe_at": probe_snapshot.get("checked_at"),
            },
            "quarantine": {
                "is_quarantined": bool(quarantine_overlay),
                "reason_code": quarantine_overlay.get("reason_code") if quarantine_overlay else None,
                "since": _ts_to_iso(quarantine_overlay.get("entered_at")) if quarantine_overlay else None,
                "clear_policy": quarantine_overlay.get("clear_policy") if quarantine_overlay else None,
            },
        }

    latest_live_receipt = None
    if receipt is not None:
        emitted_at = (
            heartbeat.get("last_heartbeat_at") if isinstance(heartbeat, dict) else None
        ) or receipt.get("last_heartbeat_at") or receipt.get("timestamp")
        latest_live_receipt = {
            "kind": str(receipt.get("event_type") or receipt.get("receipt_type") or "receipt"),
            "runtime_state": str(receipt.get("state") or receipt.get("status") or "unknown"),
            "emitted_at": emitted_at,
            "run_id": str(receipt.get("run_id") or task.current_run_id or "") or None,
            "task_id": str(receipt.get("task_id") or task.id),
            "status": receipt.get("status"),
            "next_action": receipt.get("next_action"),
            "receipt_path": str(receipt_path) if receipt_path else None,
            "heartbeat_path": str(heartbeat_path) if heartbeat_path else None,
        }
    elif heartbeat_event is not None:
        latest_live_receipt = {
            "kind": "heartbeat",
            "runtime_state": "live",
            "emitted_at": _ts_to_iso(heartbeat_event.created_at),
            "run_id": str(heartbeat_event.run_id) if heartbeat_event.run_id is not None else None,
            "task_id": task.id,
        }

    board_snapshot = {"claims_active": task.status == "running"}
    return {
        "task": task,
        "run": current_run,
        "active_run": active_run,
        "latest_live_receipt": latest_live_receipt,
        "probe_snapshot": probe_snapshot,
        "owner_snapshot": owner_snapshot,
        "board_snapshot": board_snapshot,
        "mirror_snapshot": None,
    }


def classify_task_runtime_with_evidence(
    conn,
    task_id: str,
    *,
    now: Optional[datetime] = None,
    policy: Optional[Policy] = None,
) -> tuple[ClassificationResult, dict[str, Any]]:
    evidence = collect_watchdog_evidence(conn, task_id)
    evaluated_at = now or datetime.now(timezone.utc)
    result = classify_watchdog(
        active_run=evidence["active_run"],
        latest_live_receipt=evidence["latest_live_receipt"],
        probe_snapshot=evidence["probe_snapshot"],
        owner_snapshot=evidence["owner_snapshot"],
        board_snapshot=evidence["board_snapshot"],
        mirror_snapshot=evidence["mirror_snapshot"],
        policy=policy or Policy(),
        now=evaluated_at,
    )
    return result, evidence


def classify_task_runtime(
    conn,
    task_id: str,
    *,
    now: Optional[datetime] = None,
    policy: Optional[Policy] = None,
) -> ClassificationResult:
    result, _ = classify_task_runtime_with_evidence(conn, task_id, now=now, policy=policy)
    return result


def _watchdog_state_streak(events: list[kb.Event], *, base_state: str) -> int:
    streak = 0
    for ev in reversed(events):
        if ev.kind != "watchdog_observed":
            continue
        observed_state = (ev.payload or {}).get("base_state")
        if observed_state == base_state:
            streak += 1
            continue
        break
    return streak


def _reclaimed_since_last_watchdog_observation(events: list[kb.Event]) -> bool:
    for ev in reversed(events):
        if ev.kind == "reclaimed":
            return True
        if ev.kind == "watchdog_observed":
            return False
    return False


def maybe_auto_quarantine_task_runtime(
    conn,
    task_id: str,
    result: ClassificationResult,
    *,
    threshold: int = AUTO_QUARANTINE_STREAK_THRESHOLD,
) -> bool:
    reason_code = AUTO_QUARANTINE_REASON_BY_STATE.get(result.base_state)
    if reason_code is None or result.is_quarantined:
        return False

    events = kb.list_events(conn, task_id)
    prior_streak = _watchdog_state_streak(events, base_state=result.base_state)
    reclaimed_recurrence = prior_streak > 0 and _reclaimed_since_last_watchdog_observation(events)
    should_quarantine = prior_streak + 1 >= max(1, int(threshold))
    effective_reason_code = reason_code
    if should_quarantine and reclaimed_recurrence:
        effective_reason_code = f"reclaimed_then_{result.base_state}"
    run_id = int(result.run_id) if result.run_id is not None else None

    with kb.write_txn(conn):
        kb._append_event(
            conn,
            task_id,
            "watchdog_observed",
            {
                "base_state": result.base_state,
                "reason_code": result.reason_code,
                "suggested_action_class": result.suggested_action_class,
                "prior_streak": prior_streak,
                "reclaimed_recurrence": reclaimed_recurrence,
                "auto_quarantine_triggered": should_quarantine,
                "auto_quarantine_reason_code": effective_reason_code if should_quarantine else None,
            },
            run_id=run_id,
        )

    if not should_quarantine:
        return False
    return kb.set_task_quarantine(
        conn,
        task_id,
        run_id=run_id,
        reason_code=effective_reason_code,
        clear_policy="manual_only",
    )


def format_watchdog_summary(result: ClassificationResult) -> str:
    quarantined = "yes" if result.is_quarantined else "no"
    lines = [
        f"task: {result.task_id or '-'}",
        f"run: {result.run_id or '-'}",
        f"base_state: {result.base_state}",
        f"quarantined: {quarantined}",
        f"reason: {result.reason_code}",
        f"suggested_action: {result.suggested_action_class}",
        f"projection_mismatch: {'yes' if result.projection_mismatch else 'no'}",
    ]
    if result.quarantine_reason_code:
        lines.insert(4, f"quarantine_reason: {result.quarantine_reason_code}")
    return "\n".join(lines)


def result_to_json(result: ClassificationResult) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False)
