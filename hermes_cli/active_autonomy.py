from __future__ import annotations

import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any

from hermes_cli import kanban_db as kb
from hermes_cli import runtime_watchdog
from hermes_cli.profiles import profile_exists

ORPHANED_RUNTIME_STATES = {"stalled", "probe_blind", "zombie_active"}
ORPHAN_GRACE_SECONDS = 120
TERMINAL_TASK_STATUSES = {"done", "archived"}
STALL_RELEVANT_EVENT_KINDS = (
    "created",
    "assigned",
    "promoted",
    "claimed",
    "spawned",
    "reclaimed",
    "completed",
    "blocked",
    "unblocked",
    "archived",
    "quarantined",
    "quarantine_cleared",
)


def _profile_exists(name: str | None) -> bool:
    if not name:
        return False
    try:
        return bool(profile_exists(name))
    except Exception:
        # Degraded installs should still produce a useful truth surface.
        return True


def _task_timestamp(*values: Any) -> int | None:
    ints: list[int] = []
    for value in values:
        if value is None:
            continue
        try:
            iv = int(value)
        except Exception:
            continue
        if iv > 0:
            ints.append(iv)
    return max(ints) if ints else None


def _latest_transition_at(conn: sqlite3.Connection) -> int | None:
    placeholders = ", ".join("?" for _ in STALL_RELEVANT_EVENT_KINDS)
    row = conn.execute(
        f"SELECT COALESCE(MAX(created_at), 0) AS latest "
        f"FROM task_events WHERE kind IN ({placeholders})",
        tuple(STALL_RELEVANT_EVENT_KINDS),
    ).fetchone()
    latest = int(row["latest"] or 0) if row else 0
    return latest or None


def _latest_ready_created_at(tasks: list[kb.Task]) -> int | None:
    values = [getattr(task, "created_at", None) for task in tasks if task.status == "ready"]
    return _task_timestamp(*values)


def _runtime_watchdog_observation(
    conn: sqlite3.Connection,
    task_id: str,
) -> tuple[Any | None, Path | None]:
    try:
        result, evidence = runtime_watchdog.classify_task_runtime_with_evidence(conn, task_id)
    except Exception:
        return None, None

    state_path: Path | None = None
    try:
        state_path = runtime_watchdog.write_task_telemetry_state(
            task_id=task_id,
            result=result,
            evidence=evidence,
        )
    except Exception:
        state_path = None
    return result, state_path


def _runtime_watchdog_result(conn: sqlite3.Connection, task_id: str) -> Any | None:
    result, _ = _runtime_watchdog_observation(conn, task_id)
    return result


def _runtime_base_state(conn: sqlite3.Connection, task_id: str) -> str | None:
    result = _runtime_watchdog_result(conn, task_id)
    if result is None:
        return None
    return getattr(result, "base_state", None)


def _board_slug_from_connection(conn: sqlite3.Connection) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except Exception:
        rows = []
    db_file = None
    for row in rows:
        if len(row) < 3:
            continue
        name = row[1]
        file_path = row[2]
        if str(name) == "main" and file_path:
            db_file = str(file_path)
            break
    if db_file:
        try:
            if db_file == str(kb.kanban_db_path(board=kb.DEFAULT_BOARD)):
                return kb.DEFAULT_BOARD
            for board in kb.list_boards(include_archived=True):
                slug = str(board.get("slug") or "").strip() or kb.DEFAULT_BOARD
                if slug == kb.DEFAULT_BOARD:
                    continue
                if db_file == str(kb.kanban_db_path(board=slug)):
                    return slug
        except Exception:
            pass
    return kb.get_current_board()


def collect_board_snapshot(
    conn: sqlite3.Connection,
    *,
    stall_grace_seconds: int = 300,
    now: int | None = None,
) -> dict[str, Any]:
    now_ts = int(now if now is not None else time.time())
    tasks = list(kb.list_tasks(conn, include_archived=True))
    latest_transition_at = _latest_transition_at(conn)

    counts = Counter(task.status for task in tasks)
    grouped: dict[str, list[str]] = {
        "active": [],
        "spawnable_ready": [],
        "blocked": [],
        "quarantined": [],
        "historical_quarantined": [],
        "orphaned": [],
    }
    telemetry_active_rows: list[dict[str, Any]] = []
    telemetry_state_counts: Counter[str] = Counter()
    telemetry_truth_counts: Counter[str] = Counter()
    telemetry_self_eval_verdict_counts: Counter[str] = Counter()
    telemetry_state_dir = runtime_watchdog.task_telemetry_state_dir()
    telemetry_state_freshness_seconds = runtime_watchdog.Policy().live_receipt_freshness_seconds

    for task in tasks:
        quarantine = kb.get_task_quarantine(conn, task.id)
        if quarantine:
            target_group = "historical_quarantined" if task.status in TERMINAL_TASK_STATUSES else "quarantined"
            grouped[target_group].append(task.id)

        if task.status == "blocked":
            grouped["blocked"].append(task.id)
            continue

        if task.status == "running":
            grouped["active"].append(task.id)
            current_run = kb.latest_run(conn, task.id)
            if current_run is not None and current_run.worker_pid is not None:
                run_started_at = getattr(current_run, "started_at", None)
                run_age_seconds = (
                    max(0, now_ts - int(run_started_at)) if run_started_at is not None else None
                )
                watchdog_result, emitted_state_path = _runtime_watchdog_observation(conn, task.id)
                base_state = getattr(watchdog_result, "base_state", None) if watchdog_result is not None else None
                reason_code = getattr(watchdog_result, "reason_code", None) if watchdog_result is not None else None
                stale_but_owned = (
                    base_state == "stalled"
                    and reason_code == "stale_live_receipt_owner_still_valid"
                )
                if (
                    base_state in ORPHANED_RUNTIME_STATES
                    and not stale_but_owned
                    and (run_age_seconds is None or run_age_seconds >= ORPHAN_GRACE_SECONDS)
                ):
                    grouped["orphaned"].append(task.id)

                telemetry_state_counts[str(base_state or "unknown")] += 1
                state_path = emitted_state_path or (telemetry_state_dir / f"{task.id}.json")
                state_exists = state_path.exists()
                state_age_seconds = None
                if state_exists:
                    try:
                        state_age_seconds = max(0, now_ts - int(state_path.stat().st_mtime))
                    except Exception:
                        state_age_seconds = None
                truth_label = runtime_watchdog.runtime_truth_label(
                    watchdog_result,
                    telemetry_state_exists=state_exists,
                    telemetry_state_age_seconds=state_age_seconds,
                    state_freshness_seconds=telemetry_state_freshness_seconds,
                )
                self_eval_verdict = runtime_watchdog.runtime_self_eval_verdict(
                    base_state=base_state,
                    truth_label=truth_label,
                )
                telemetry_truth_counts[truth_label] += 1
                telemetry_self_eval_verdict_counts[self_eval_verdict] += 1
                telemetry_active_rows.append(
                    {
                        "task_id": task.id,
                        "base_state": base_state,
                        "reason_code": reason_code,
                        "telemetry_truth": truth_label,
                        "self_eval_verdict": self_eval_verdict,
                        "telemetry_state_path": str(state_path),
                        "telemetry_state_exists": state_exists,
                        "telemetry_state_age_seconds": state_age_seconds,
                    }
                )
            continue

        if task.status != "ready":
            continue
        if quarantine:
            continue
        if task.claim_lock is not None:
            continue
        if not task.assignee:
            continue
        if not _profile_exists(task.assignee):
            continue
        grouped["spawnable_ready"].append(task.id)

    active_count = len(grouped["active"])
    spawnable_ready_count = len(grouped["spawnable_ready"])
    blocked_count = len(grouped["blocked"])
    orphaned_count = len(grouped["orphaned"])
    quarantined_count = len(grouped["quarantined"])
    historical_quarantined_count = len(grouped["historical_quarantined"])

    stall_reference_at = latest_transition_at or _latest_ready_created_at(tasks)
    stall_age_seconds = (
        max(0, now_ts - int(stall_reference_at)) if stall_reference_at is not None else None
    )
    is_stalled = (
        active_count == 0
        and spawnable_ready_count > 0
        and (stall_age_seconds is None or stall_age_seconds >= int(stall_grace_seconds))
    )

    if orphaned_count > 0:
        system_state = "orphaned_state"
    elif active_count > 0:
        system_state = "healthy"
    elif is_stalled:
        system_state = "stalled"
    elif blocked_count > 0:
        system_state = "blocked_backlog"
    elif spawnable_ready_count > 0:
        system_state = "dispatching"
    else:
        system_state = "idle_by_design"

    return {
        "board": _board_slug_from_connection(conn),
        "generated_at": now_ts,
        "system_state": system_state,
        "counts": {
            "triage": int(counts.get("triage", 0)),
            "todo": int(counts.get("todo", 0)),
            "ready": int(counts.get("ready", 0)),
            "active": active_count,
            "blocked": blocked_count,
            "done": int(counts.get("done", 0)),
            "archived": int(counts.get("archived", 0)),
            "spawnable_ready": spawnable_ready_count,
            "quarantined": quarantined_count,
            "historical_quarantined": historical_quarantined_count,
            "orphaned": orphaned_count,
            "total": len(tasks),
        },
        "active": {"task_ids": grouped["active"]},
        "spawnable_ready": {"task_ids": grouped["spawnable_ready"]},
        "blocked": {"task_ids": grouped["blocked"]},
        "quarantined": {"task_ids": grouped["quarantined"]},
        "historical_quarantined": {"task_ids": grouped["historical_quarantined"]},
        "orphaned": {"task_ids": grouped["orphaned"]},
        "stall": {
            "is_stalled": is_stalled,
            "grace_seconds": int(stall_grace_seconds),
            "age_seconds": stall_age_seconds,
            "reference_at": stall_reference_at,
        },
        "dispatch_context": {
            "pm_action_recommended": bool(active_count == 0 and spawnable_ready_count > 0),
        },
        "latest_transition_at": latest_transition_at,
        "runtime_telemetry": {
            "state_dir": str(Path(telemetry_state_dir).expanduser()),
            "state_freshness_seconds": int(telemetry_state_freshness_seconds),
            "active_watchdog": telemetry_active_rows,
            "active_watchdog_counts": dict(telemetry_state_counts),
            "active_truth_counts": dict(telemetry_truth_counts),
            "active_self_eval_verdict_counts": dict(telemetry_self_eval_verdict_counts),
        },
    }
