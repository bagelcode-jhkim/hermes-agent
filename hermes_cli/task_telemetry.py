from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

from hermes_constants import get_default_hermes_root

TASK_TELEMETRY_STATE_DIR = "mina-task-telemetry"
TELEMETRY_VERIFIED_ACTIVE = "telemetry_verified_active"
ZOMBIE_ACTIVE = "zombie_active"
PROBE_BLIND = "probe_blind"
MONITORING_WEAK = "monitoring_weak"
LIVE_RECEIPT_STATUSES = frozenset({"queued", "running", "review_pending"})
SAFE_TELEMETRY_IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]+$")


def _validated_identifier(identifier: str) -> str | None:
    raw = str(identifier or "").strip()
    if not raw or not SAFE_TELEMETRY_IDENTIFIER.fullmatch(raw):
        return None
    if Path(raw).name != raw or raw in {".", ".."}:
        return None
    return raw


def _resolve_if_within(path: Path, root: Path) -> Path | None:
    try:
        resolved_root = root.expanduser().resolve(strict=False)
        resolved_path = path.expanduser().resolve(strict=False)
        resolved_path.relative_to(resolved_root)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved_path


def task_telemetry_state_dir() -> Path:
    configured = os.environ.get("HERMES_TASK_TELEMETRY_STATE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return get_default_hermes_root() / "state" / TASK_TELEMETRY_STATE_DIR


def current_receipts_dir(*, state_dir: Path | None = None) -> Path:
    return (state_dir or task_telemetry_state_dir()) / "receipts" / "current"


def history_receipts_dir(*, state_dir: Path | None = None) -> Path:
    return (state_dir or task_telemetry_state_dir()) / "receipts" / "history"


def heartbeats_dir(*, state_dir: Path | None = None) -> Path:
    return (state_dir or task_telemetry_state_dir()) / "heartbeats"


def linear_index_dir(*, state_dir: Path | None = None) -> Path:
    return (state_dir or task_telemetry_state_dir()) / "indexes" / "linear"


def kanban_index_dir(*, state_dir: Path | None = None) -> Path:
    return (state_dir or task_telemetry_state_dir()) / "indexes" / "kanban"


def load_json_file(path: Path, *, allowed_root: Path | None = None) -> dict[str, Any] | None:
    resolved_path = path
    if allowed_root is not None:
        resolved_path = _resolve_if_within(path, allowed_root)
        if resolved_path is None:
            return None
    if not resolved_path.exists():
        return None
    try:
        data = json.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def parse_telemetry_ts(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        return None


def _isoformat_utc(value: datetime | None = None) -> str:
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_json_file(path: Path, payload: dict[str, Any], *, overwrite: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and path.exists():
        return path
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _receipt_paths_for_task(
    task_id: str,
    run_id: str,
    *,
    timestamp: datetime,
    state_dir: Path | None,
) -> dict[str, Path]:
    safe_task_id = _validated_identifier(task_id)
    safe_run_id = _validated_identifier(run_id)
    if safe_task_id is None or safe_run_id is None:
        raise ValueError("unsafe task_id or run_id for telemetry receipt path")
    root = state_dir or task_telemetry_state_dir()
    return {
        "current": current_receipts_dir(state_dir=root) / f"{safe_task_id}.json",
        "history": history_receipts_dir(state_dir=root) / f"{timestamp:%Y}" / f"{timestamp:%m}" / safe_task_id / f"{safe_run_id}.json",
        "heartbeat": heartbeats_dir(state_dir=root) / f"{safe_task_id}.json",
        "kanban_index": kanban_index_dir(state_dir=root) / f"{safe_task_id}.json",
    }


def emit_worker_task_receipt(
    *,
    task_id: str,
    run_id: str | int,
    status: str,
    event_type: str,
    state: str,
    state_dir: Path | None = None,
    timestamp: datetime | None = None,
    claim_lock: str | None = None,
    kanban_task_id: str | None = None,
    linear_issue_id: str | None = None,
    pid: int | None = None,
    heartbeat_path: str | None = None,
    log_path: str | None = None,
    message: str | None = None,
    next_action: str | None = None,
    artifacts: list[str] | None = None,
    quarantine_reason: str | None = None,
) -> dict[str, str]:
    task_identifier = _validated_identifier(task_id)
    run_identifier = _validated_identifier(str(run_id))
    kanban_identifier = _validated_identifier(kanban_task_id or task_id)
    linear_identifier = _validated_identifier(linear_issue_id or "") if linear_issue_id else None
    if task_identifier is None or run_identifier is None:
        raise ValueError("task_id and run_id must be safe telemetry identifiers")

    emitted_at = timestamp or datetime.now(timezone.utc)
    emitted_at_iso = _isoformat_utc(emitted_at)
    paths = _receipt_paths_for_task(task_identifier, run_identifier, timestamp=emitted_at, state_dir=state_dir)
    heartbeat_path_value = heartbeat_path or str(paths["heartbeat"])

    existing_heartbeat = load_json_file(paths["heartbeat"], allowed_root=heartbeats_dir(state_dir=state_dir))
    heartbeat_timestamp = emitted_at_iso if event_type == "heartbeat" else None
    if heartbeat_timestamp is None and isinstance(existing_heartbeat, dict):
        heartbeat_timestamp = str(existing_heartbeat.get("last_heartbeat_at") or "").strip() or None
    write_heartbeat = event_type == "heartbeat" or status not in LIVE_RECEIPT_STATUSES

    receipt_payload: dict[str, Any] = {
        "schema_version": "v0",
        "receipt_type": "live",
        "event_type": event_type,
        "run_id": run_identifier,
        "lease_id": claim_lock,
        "task_id": task_identifier,
        "kanban_task_id": kanban_identifier,
        "linear_issue_id": linear_identifier,
        "timestamp": emitted_at_iso,
        "state": state,
        "pid": int(pid) if pid is not None else None,
        "heartbeat_path": heartbeat_path_value,
        "log_path": log_path,
        "message": message,
        "artifacts": list(artifacts or []),
        "approval_ref": None,
        "quarantine_reason": quarantine_reason,
        "status": status,
        "last_heartbeat_at": heartbeat_timestamp,
        "next_action": (str(next_action).strip() if next_action else None),
    }
    heartbeat_payload = {
        "task_id": task_identifier,
        "run_id": run_identifier,
        "status": status,
        "last_heartbeat_at": heartbeat_timestamp,
        "next_action": (str(next_action).strip() if next_action else None),
    }
    kanban_index_payload = {
        "kanban_task_id": kanban_identifier,
        "task_id": task_identifier,
        "run_id": run_identifier,
        "current_receipt_path": str(paths["current"]),
        "last_seen_at": emitted_at_iso,
    }

    _write_json_file(paths["history"], receipt_payload, overwrite=False)
    _write_json_file(paths["current"], receipt_payload)
    if write_heartbeat:
        _write_json_file(paths["heartbeat"], heartbeat_payload)
    _write_json_file(paths["kanban_index"], kanban_index_payload)
    if linear_identifier:
        _write_json_file(
            linear_index_dir(state_dir=state_dir) / f"{linear_identifier}.json",
            {
                "linear_issue_id": linear_identifier,
                "task_id": task_identifier,
                "run_id": run_identifier,
                "current_receipt_path": str(paths["current"]),
                "last_seen_at": emitted_at_iso,
            },
        )
    return {key: str(value) for key, value in paths.items()}


def heartbeat_age_seconds(*, heartbeat: dict[str, Any] | None, receipt: dict[str, Any] | None, now: datetime | None = None) -> int | None:
    heartbeat_candidates: list[datetime] = []
    if receipt:
        receipt_dt = parse_telemetry_ts(receipt.get("last_heartbeat_at"))
        if receipt_dt is not None:
            heartbeat_candidates.append(receipt_dt)
    if heartbeat:
        heartbeat_dt = parse_telemetry_ts(heartbeat.get("last_heartbeat_at"))
        if heartbeat_dt is not None:
            heartbeat_candidates.append(heartbeat_dt)
    if not heartbeat_candidates:
        return None
    freshest_heartbeat_dt = max(heartbeat_candidates)
    evaluated_at = now or datetime.now(timezone.utc)
    return max(0, int((evaluated_at - freshest_heartbeat_dt).total_seconds()))


def _receipt_matches_identifier(receipt: dict[str, Any], identifier: str) -> bool:
    return any(
        receipt.get(key) == identifier
        for key in ("linear_issue_id", "issue_identifier", "identifier")
    )


def _find_receipt_for_identifier(
    identifier: str,
    *,
    state_dir: Path | None,
    index_root: Path,
    receipt_matcher,
) -> tuple[dict[str, Any] | None, Path | None]:
    safe_identifier = _validated_identifier(identifier)
    if safe_identifier is None:
        return None, None

    receipts_root = current_receipts_dir(state_dir=state_dir)
    candidate_paths: list[Path] = []
    index_data = load_json_file(index_root / f"{safe_identifier}.json", allowed_root=index_root)
    if index_data:
        current_receipt_path = index_data.get("current_receipt_path")
        if isinstance(current_receipt_path, str) and current_receipt_path.strip():
            resolved = _resolve_if_within(Path(current_receipt_path), receipts_root)
            if resolved is not None:
                candidate_paths.append(resolved)

    direct_path = receipts_root / f"{safe_identifier}.json"
    if direct_path not in candidate_paths:
        candidate_paths.append(direct_path)

    for path in candidate_paths:
        receipt = load_json_file(path, allowed_root=receipts_root)
        if receipt and receipt_matcher(receipt, safe_identifier):
            return receipt, path

    if receipts_root.exists():
        for path in sorted(receipts_root.glob("*.json")):
            receipt = load_json_file(path, allowed_root=receipts_root)
            if receipt and receipt_matcher(receipt, safe_identifier):
                return receipt, path
    return None, None


def find_receipt_for_linear_issue(
    identifier: str,
    *,
    state_dir: Path | None = None,
) -> tuple[dict[str, Any] | None, Path | None]:
    return _find_receipt_for_identifier(
        identifier,
        state_dir=state_dir,
        index_root=linear_index_dir(state_dir=state_dir),
        receipt_matcher=_receipt_matches_identifier,
    )


def _kanban_receipt_matches_task(receipt: dict[str, Any], identifier: str) -> bool:
    return any(
        receipt.get(key) == identifier
        for key in ("kanban_task_id", "task_id", "identifier")
    )


def find_receipt_for_kanban_task(
    task_id: str,
    *,
    state_dir: Path | None = None,
) -> tuple[dict[str, Any] | None, Path | None]:
    return _find_receipt_for_identifier(
        task_id,
        state_dir=state_dir,
        index_root=kanban_index_dir(state_dir=state_dir),
        receipt_matcher=_kanban_receipt_matches_task,
    )


def load_heartbeat(
    task_id: str | None,
    run_id: str | None,
    *,
    state_dir: Path | None = None,
) -> tuple[dict[str, Any] | None, Path | None]:
    candidates: list[Path] = []
    root = heartbeats_dir(state_dir=state_dir)
    safe_task_id = _validated_identifier(task_id or "")
    safe_run_id = _validated_identifier(run_id or "")
    if safe_task_id:
        candidates.append(root / f"{safe_task_id}.json")
    if safe_run_id:
        candidates.append(root / f"{safe_run_id}.json")
    for path in candidates:
        heartbeat = load_json_file(path, allowed_root=root)
        if heartbeat:
            return heartbeat, path
    return None, None


def classify_receipt_runtime(
    receipt: dict[str, Any] | None,
    *,
    heartbeat: dict[str, Any] | None = None,
    stale_seconds: int = 6 * 3600,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not receipt:
        return {
            "classification": PROBE_BLIND,
            "heartbeat_age_seconds": None,
            "heartbeat_fresh": None,
            "receipt_status": None,
            "task_id": None,
            "run_id": None,
            "next_action": None,
            "reason": "linked telemetry receipt missing",
        }

    status = str(receipt.get("status") or receipt.get("state") or "").strip() or None
    next_action = str(receipt.get("next_action") or "").strip() or None
    age_seconds = heartbeat_age_seconds(heartbeat=heartbeat, receipt=receipt, now=now)
    heartbeat_fresh = age_seconds is not None and age_seconds <= int(stale_seconds)
    is_live = status in LIVE_RECEIPT_STATUSES

    if is_live and heartbeat_fresh and next_action:
        classification = TELEMETRY_VERIFIED_ACTIVE
        reason = f"live receipt + heartbeat fresh within {int(stale_seconds)}s"
    elif is_live and age_seconds is not None and not heartbeat_fresh:
        classification = ZOMBIE_ACTIVE
        reason = f"live receipt but heartbeat stale beyond {int(stale_seconds)}s"
    elif is_live and age_seconds is not None:
        classification = MONITORING_WEAK
        reason = "live receipt has a fresh heartbeat but is missing next_action"
    elif is_live:
        classification = PROBE_BLIND
        reason = "live receipt but heartbeat freshness unavailable"
    else:
        classification = MONITORING_WEAK
        reason = f"receipt status={status or 'unknown'} is not an active state"

    return {
        "classification": classification,
        "heartbeat_age_seconds": age_seconds,
        "heartbeat_fresh": heartbeat_fresh if age_seconds is not None else None,
        "receipt_status": status,
        "task_id": receipt.get("task_id"),
        "run_id": receipt.get("run_id"),
        "next_action": next_action,
        "reason": reason,
    }


def classify_linear_issue_runtime(
    identifier: str,
    *,
    state_dir: Path | None = None,
    stale_seconds: int = 6 * 3600,
    now: datetime | None = None,
) -> dict[str, Any]:
    receipt, receipt_path = find_receipt_for_linear_issue(identifier, state_dir=state_dir)
    if not receipt:
        return {
            **classify_receipt_runtime(None, stale_seconds=stale_seconds, now=now),
            "issue_identifier": identifier,
            "receipt_path": None,
            "heartbeat_path": None,
        }

    heartbeat, heartbeat_path = load_heartbeat(
        str(receipt.get("task_id") or "").strip() or None,
        str(receipt.get("run_id") or "").strip() or None,
        state_dir=state_dir,
    )
    return {
        **classify_receipt_runtime(receipt, heartbeat=heartbeat, stale_seconds=stale_seconds, now=now),
        "issue_identifier": identifier,
        "receipt_path": str(receipt_path) if receipt_path else None,
        "heartbeat_path": str(heartbeat_path) if heartbeat_path else None,
    }


def classify_kanban_task_runtime(
    task_id: str,
    *,
    run_id: str | None = None,
    state_dir: Path | None = None,
    stale_seconds: int = 6 * 3600,
    now: datetime | None = None,
) -> dict[str, Any]:
    receipt, receipt_path = find_receipt_for_kanban_task(task_id, state_dir=state_dir)
    if not receipt:
        return {
            **classify_receipt_runtime(None, stale_seconds=stale_seconds, now=now),
            "kanban_task_id": task_id,
            "receipt_path": None,
            "heartbeat_path": None,
        }

    heartbeat, heartbeat_path = load_heartbeat(
        str(receipt.get("task_id") or task_id).strip() or task_id,
        str(receipt.get("run_id") or run_id or "").strip() or run_id,
        state_dir=state_dir,
    )
    return {
        **classify_receipt_runtime(receipt, heartbeat=heartbeat, stale_seconds=stale_seconds, now=now),
        "kanban_task_id": task_id,
        "receipt_path": str(receipt_path) if receipt_path else None,
        "heartbeat_path": str(heartbeat_path) if heartbeat_path else None,
    }
