from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermes_cli.task_telemetry import (
    MONITORING_WEAK,
    PROBE_BLIND,
    TELEMETRY_VERIFIED_ACTIVE,
    ZOMBIE_ACTIVE,
    classify_kanban_task_runtime,
    classify_linear_issue_runtime,
    emit_worker_task_receipt,
    find_receipt_for_kanban_task,
    find_receipt_for_linear_issue,
    heartbeat_age_seconds,
    history_receipts_dir,
    load_heartbeat,
)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_emit_worker_task_receipt_writes_history_current_heartbeat_and_indexes(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    stamped = datetime(2026, 5, 16, 4, 5, tzinfo=timezone.utc)

    paths = emit_worker_task_receipt(
        task_id="t_emit_1",
        kanban_task_id="t_emit_1",
        linear_issue_id="JKI-501",
        run_id="17",
        status="running",
        event_type="heartbeat",
        state="running",
        timestamp=stamped,
        claim_lock="worker-lease",
        pid=4242,
        message="still moving",
        next_action="ship verifier",
    )

    current_path = Path(paths["current"])
    history_path = Path(paths["history"])
    heartbeat_path = Path(paths["heartbeat"])
    kanban_index_path = Path(paths["kanban_index"])
    linear_index_path = state_dir / "indexes" / "linear" / "JKI-501.json"

    assert current_path == state_dir / "receipts" / "current" / "t_emit_1.json"
    assert history_path == history_receipts_dir(state_dir=state_dir) / "2026" / "05" / "t_emit_1" / "17.json"
    assert heartbeat_path == state_dir / "heartbeats" / "t_emit_1.json"
    assert kanban_index_path == state_dir / "indexes" / "kanban" / "t_emit_1.json"
    assert linear_index_path.exists()

    current = json.loads(current_path.read_text(encoding="utf-8"))
    history = json.loads(history_path.read_text(encoding="utf-8"))
    heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    kanban_index = json.loads(kanban_index_path.read_text(encoding="utf-8"))

    assert current["task_id"] == "t_emit_1"
    assert current["kanban_task_id"] == "t_emit_1"
    assert current["linear_issue_id"] == "JKI-501"
    assert current["run_id"] == "17"
    assert current["status"] == "running"
    assert current["next_action"] == "ship verifier"
    assert current["message"] == "still moving"
    assert current["pid"] == 4242
    assert history == current
    assert heartbeat["last_heartbeat_at"] == current["last_heartbeat_at"]
    assert kanban_index["current_receipt_path"] == str(current_path)


def test_emit_worker_task_receipt_preserves_first_history_receipt_for_same_run(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    first = datetime(2026, 5, 16, 4, 5, tzinfo=timezone.utc)
    second = datetime(2026, 5, 16, 4, 9, tzinfo=timezone.utc)
    emit_worker_task_receipt(
        task_id="t_emit_2",
        run_id="run-2",
        status="running",
        event_type="claim",
        state="claimed",
        timestamp=first,
        next_action="worker booting",
    )
    emit_worker_task_receipt(
        task_id="t_emit_2",
        run_id="run-2",
        status="running",
        event_type="heartbeat",
        state="running",
        timestamp=second,
        next_action="keep going",
    )

    history_path = history_receipts_dir(state_dir=state_dir) / "2026" / "05" / "t_emit_2" / "run-2.json"
    current_path = state_dir / "receipts" / "current" / "t_emit_2.json"
    history = json.loads(history_path.read_text(encoding="utf-8"))
    current = json.loads(current_path.read_text(encoding="utf-8"))

    assert history["event_type"] == "claim"
    assert history["next_action"] == "worker booting"
    assert current["event_type"] == "heartbeat"
    assert current["next_action"] == "keep going"



def test_emit_worker_task_receipt_start_event_does_not_write_heartbeat_file(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    paths = emit_worker_task_receipt(
        task_id="t_emit_start",
        run_id="run-start",
        status="running",
        event_type="start",
        state="starting",
        next_action="worker booting",
    )

    current = json.loads(Path(paths["current"]).read_text(encoding="utf-8"))

    assert current["last_heartbeat_at"] is None
    assert not Path(paths["heartbeat"]).exists()



def test_find_receipt_for_linear_issue_prefers_indexed_current_receipt_path(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-11.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-11",
            "task_id": "t_11",
            "run_id": "run_11",
            "status": "running",
            "next_action": "continue",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-11.json",
        {"current_receipt_path": str(receipt_path)},
    )

    receipt, path = find_receipt_for_linear_issue("JKI-11")

    assert receipt is not None
    assert receipt["task_id"] == "t_11"
    assert path == receipt_path



def test_find_receipt_for_kanban_task_prefers_indexed_current_receipt_path(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    receipt_path = state_dir / "receipts" / "current" / "receipt-t_kanban_11.json"
    _write_json(
        receipt_path,
        {
            "kanban_task_id": "t_kanban_11",
            "task_id": "t_kanban_11",
            "run_id": "run_kanban_11",
            "status": "running",
            "next_action": "continue",
        },
    )
    _write_json(
        state_dir / "indexes" / "kanban" / "t_kanban_11.json",
        {"current_receipt_path": str(receipt_path)},
    )

    receipt, path = find_receipt_for_kanban_task("t_kanban_11")

    assert receipt is not None
    assert receipt["run_id"] == "run_kanban_11"
    assert path == receipt_path



def test_classify_linear_issue_runtime_reports_verified_active_for_fresh_heartbeat(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-25.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-25",
            "task_id": "t_25",
            "run_id": "run_25",
            "status": "running",
            "next_action": "ship helper",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-25.json",
        {"current_receipt_path": str(receipt_path)},
    )
    _write_json(
        state_dir / "heartbeats" / "t_25.json",
        {"last_heartbeat_at": (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")},
    )

    result = classify_linear_issue_runtime("JKI-25", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == TELEMETRY_VERIFIED_ACTIVE
    assert result["heartbeat_fresh"] is True
    assert result["task_id"] == "t_25"
    assert result["receipt_path"] == str(receipt_path)



def test_classify_kanban_task_runtime_reports_zombie_when_heartbeat_is_stale(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-t_kanban_42.json"
    _write_json(
        receipt_path,
        {
            "kanban_task_id": "t_kanban_42",
            "task_id": "t_kanban_42",
            "run_id": "run_kanban_42",
            "status": "review_pending",
            "next_action": "needs review",
        },
    )
    _write_json(
        state_dir / "indexes" / "kanban" / "t_kanban_42.json",
        {"current_receipt_path": str(receipt_path)},
    )
    _write_json(
        state_dir / "heartbeats" / "t_kanban_42.json",
        {"last_heartbeat_at": (now - timedelta(hours=7)).isoformat().replace("+00:00", "Z")},
    )

    result = classify_kanban_task_runtime("t_kanban_42", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == ZOMBIE_ACTIVE
    assert result["heartbeat_fresh"] is False
    assert result["heartbeat_age_seconds"] == 7 * 3600
    assert result["receipt_path"] == str(receipt_path)



def test_classify_linear_issue_runtime_reports_zombie_when_heartbeat_is_stale(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-42.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-42",
            "task_id": "t_42",
            "run_id": "run_42",
            "status": "review_pending",
            "next_action": "needs review",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-42.json",
        {"current_receipt_path": str(receipt_path)},
    )
    _write_json(
        state_dir / "heartbeats" / "t_42.json",
        {"last_heartbeat_at": (now - timedelta(hours=9)).isoformat().replace("+00:00", "Z")},
    )

    result = classify_linear_issue_runtime("JKI-42", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == ZOMBIE_ACTIVE
    assert result["heartbeat_fresh"] is False
    assert result["heartbeat_age_seconds"] == 9 * 3600



def test_heartbeat_age_seconds_prefers_fresher_receipt_timestamp_over_stale_heartbeat():
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    age_seconds = heartbeat_age_seconds(
        heartbeat={"last_heartbeat_at": (now - timedelta(hours=9)).isoformat().replace("+00:00", "Z")},
        receipt={"last_heartbeat_at": (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")},
        now=now,
    )

    assert age_seconds == 5 * 60



def test_classify_linear_issue_runtime_prefers_receipt_timestamp_when_heartbeat_file_is_stale(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-43.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-43",
            "task_id": "t_43",
            "run_id": "run_43",
            "status": "running",
            "next_action": "keep going",
            "last_heartbeat_at": (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-43.json",
        {"current_receipt_path": str(receipt_path)},
    )
    _write_json(
        state_dir / "heartbeats" / "t_43.json",
        {"last_heartbeat_at": (now - timedelta(hours=9)).isoformat().replace("+00:00", "Z")},
    )

    result = classify_linear_issue_runtime("JKI-43", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == TELEMETRY_VERIFIED_ACTIVE
    assert result["heartbeat_fresh"] is True
    assert result["heartbeat_age_seconds"] == 5 * 60



def test_classify_linear_issue_runtime_falls_back_to_receipt_timestamp_without_heartbeat_file(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-44.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-44",
            "task_id": "t_44",
            "run_id": "run_44",
            "status": "running",
            "next_action": "keep going",
            "last_heartbeat_at": (now - timedelta(minutes=7)).isoformat().replace("+00:00", "Z"),
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-44.json",
        {"current_receipt_path": str(receipt_path)},
    )

    result = classify_linear_issue_runtime("JKI-44", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == TELEMETRY_VERIFIED_ACTIVE
    assert result["heartbeat_fresh"] is True
    assert result["heartbeat_age_seconds"] == 7 * 60



def test_classify_linear_issue_runtime_reports_probe_blind_without_receipt(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    result = classify_linear_issue_runtime("JKI-404")

    assert result["classification"] == PROBE_BLIND
    assert result["receipt_path"] is None
    assert result["heartbeat_path"] is None



def test_classify_linear_issue_runtime_reports_monitoring_weak_for_non_live_receipt(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-77.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-77",
            "task_id": "t_77",
            "run_id": "run_77",
            "status": "done",
            "next_action": "",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-77.json",
        {"current_receipt_path": str(receipt_path)},
    )

    result = classify_linear_issue_runtime("JKI-77")

    assert result["classification"] == MONITORING_WEAK
    assert result["receipt_status"] == "done"



def test_classify_linear_issue_runtime_reports_monitoring_weak_for_fresh_live_receipt_without_next_action(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))
    now = datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc)

    receipt_path = state_dir / "receipts" / "current" / "receipt-JKI-88.json"
    _write_json(
        receipt_path,
        {
            "linear_issue_id": "JKI-88",
            "task_id": "t_88",
            "run_id": "run_88",
            "status": "running",
            "next_action": "",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-88.json",
        {"current_receipt_path": str(receipt_path)},
    )
    _write_json(
        state_dir / "heartbeats" / "t_88.json",
        {"last_heartbeat_at": (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")},
    )

    result = classify_linear_issue_runtime("JKI-88", now=now, stale_seconds=6 * 3600)

    assert result["classification"] == MONITORING_WEAK
    assert result["heartbeat_fresh"] is True
    assert result["next_action"] is None



def test_find_receipt_for_linear_issue_rejects_path_traversal_identifier(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    receipt, path = find_receipt_for_linear_issue("../secrets")

    assert receipt is None
    assert path is None



def test_find_receipt_for_linear_issue_ignores_index_path_outside_receipts_root(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    outside_path = tmp_path / "outside.json"
    _write_json(
        outside_path,
        {
            "linear_issue_id": "JKI-99",
            "task_id": "t_99",
            "run_id": "run_99",
            "status": "running",
            "next_action": "should not read",
        },
    )
    _write_json(
        state_dir / "indexes" / "linear" / "JKI-99.json",
        {"current_receipt_path": str(outside_path)},
    )

    receipt, path = find_receipt_for_linear_issue("JKI-99")

    assert receipt is None
    assert path is None



def test_load_heartbeat_rejects_path_traversal_identifiers(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    heartbeat, path = load_heartbeat("../escape", "../../run")

    assert heartbeat is None
    assert path is None



def test_find_receipt_for_linear_issue_rejects_symlink_outside_receipts_root(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    outside_path = tmp_path / "outside-receipt.json"
    _write_json(
        outside_path,
        {
            "linear_issue_id": "JKI-100",
            "task_id": "t_100",
            "run_id": "run_100",
            "status": "running",
            "next_action": "should not read",
        },
    )
    receipt_link = state_dir / "receipts" / "current" / "JKI-100.json"
    receipt_link.parent.mkdir(parents=True, exist_ok=True)
    receipt_link.symlink_to(outside_path)

    receipt, path = find_receipt_for_linear_issue("JKI-100")

    assert receipt is None
    assert path is None



def test_load_heartbeat_rejects_symlink_outside_heartbeats_root(monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    outside_path = tmp_path / "outside-heartbeat.json"
    _write_json(outside_path, {"last_heartbeat_at": "2026-05-15T02:55:00Z"})
    heartbeat_link = state_dir / "heartbeats" / "t_101.json"
    heartbeat_link.parent.mkdir(parents=True, exist_ok=True)
    heartbeat_link.symlink_to(outside_path)

    heartbeat, path = load_heartbeat("t_101", None)

    assert heartbeat is None
    assert path is None
