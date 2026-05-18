from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban
from hermes_cli import kanban_db as kb
from hermes_cli.task_telemetry import find_receipt_for_kanban_task, load_heartbeat


@pytest.fixture
def conn(tmp_path):
    db_path = tmp_path / "kanban.db"
    connection = kb.connect(db_path)
    try:
        yield connection
    finally:
        connection.close()


def _create_running_task(conn, *, title: str = "watchdog task") -> tuple[str, kb.Run]:
    task_id = kb.create_task(conn, title=title, assignee="mina")
    claimed = kb.claim_task(conn, task_id)
    assert claimed is not None
    run = kb.latest_run(conn, task_id)
    assert run is not None
    return task_id, run


def test_worker_lane_emits_task_telemetry_receipt_and_heartbeat(conn, monkeypatch, tmp_path):
    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    task_id, run = _create_running_task(conn, title="telemetry writer")
    kb._set_worker_pid(conn, task_id, 4242)
    ok = kb.heartbeat_worker(conn, task_id, note="index refreshed", expected_run_id=run.id)
    assert ok is True

    receipt, receipt_path = find_receipt_for_kanban_task(task_id, state_dir=state_dir)
    heartbeat, heartbeat_path = load_heartbeat(task_id, str(run.id), state_dir=state_dir)

    assert receipt_path is not None
    assert heartbeat_path is not None
    assert receipt is not None
    assert heartbeat is not None
    assert receipt["event_type"] == "heartbeat"
    assert receipt["state"] == "running"
    assert receipt["status"] == "running"
    assert receipt["task_id"] == task_id
    assert receipt["run_id"] == str(run.id)
    assert receipt["next_action"] == "index refreshed"
    assert heartbeat["task_id"] == task_id
    assert heartbeat["run_id"] == str(run.id)
    assert heartbeat["next_action"] == "index refreshed"


def test_classify_task_runtime_live_from_heartbeat(conn, monkeypatch):
    from hermes_cli.runtime_watchdog import classify_task_runtime

    task_id, run = _create_running_task(conn)
    conn.execute("UPDATE task_runs SET worker_pid = ? WHERE id = ?", (4242, run.id))
    conn.execute("UPDATE tasks SET worker_pid = ? WHERE id = ?", (4242, task_id))
    conn.commit()
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.task_id == task_id
    assert result.run_id == str(run.id)
    assert result.base_state == "live"
    assert result.reason_code == "fresh_live_receipt"
    assert result.suggested_action_class == "continue"


def test_classify_task_runtime_prefers_receipt_evidence_without_heartbeat_event(conn, monkeypatch, tmp_path):
    from hermes_cli.runtime_watchdog import classify_task_runtime
    from hermes_cli.task_telemetry import emit_worker_task_receipt

    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    task_id, run = _create_running_task(conn, title="receipt evidence")
    conn.execute("UPDATE task_runs SET worker_pid = ? WHERE id = ?", (4242, run.id))
    conn.execute("UPDATE tasks SET worker_pid = ? WHERE id = ?", (4242, task_id))
    conn.commit()
    emit_worker_task_receipt(
        task_id=task_id,
        kanban_task_id=task_id,
        run_id=str(run.id),
        status="running",
        event_type="heartbeat",
        state="running",
        next_action="index refreshed",
    )

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.base_state == "live"
    assert result.reason_code == "fresh_live_receipt"
    assert result.suggested_action_class == "continue"


def test_classify_task_runtime_first_run_probe_blind_from_start_receipt(conn, monkeypatch, tmp_path):
    from hermes_cli.runtime_watchdog import classify_task_runtime

    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    task_id, run = _create_running_task(conn, title="first run blind")
    kb._set_worker_pid(conn, task_id, 5252)

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": None, "detail": "permission denied"},
    )

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.run_id == str(run.id)
    assert result.base_state == "probe_blind"
    assert result.reason_code == "probe_inconclusive_live_evidence_insufficient"
    assert result.suggested_action_class == "reprobe"


def test_classify_task_runtime_first_run_zombie_active_from_start_receipt(conn, monkeypatch, tmp_path):
    from hermes_cli.runtime_watchdog import classify_task_runtime

    state_dir = tmp_path / "state" / "mina-task-telemetry"
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(state_dir))

    task_id, run = _create_running_task(conn, title="first run zombie")
    kb._set_worker_pid(conn, task_id, 9999)

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": False, "detail": "pid missing"},
    )

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.run_id == str(run.id)
    assert result.base_state == "zombie_active"
    assert result.reason_code == "active_claim_without_live_runtime_evidence"
    assert result.suggested_action_class == "clear_active"


def test_classify_task_runtime_zombie_when_probe_fails(conn, monkeypatch):
    from hermes_cli.runtime_watchdog import classify_task_runtime

    task_id, run = _create_running_task(conn, title="zombie")
    conn.execute("UPDATE task_runs SET worker_pid = ? WHERE id = ?", (9999, run.id))
    conn.execute("UPDATE tasks SET worker_pid = ? WHERE id = ?", (9999, task_id))
    conn.commit()

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": False, "detail": "pid missing"},
    )

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.base_state == "zombie_active"
    assert result.reason_code == "active_claim_without_live_runtime_evidence"
    assert result.suggested_action_class == "clear_active"


def test_classify_task_runtime_uses_persisted_quarantine_overlay(conn, monkeypatch):
    from hermes_cli.runtime_watchdog import classify_task_runtime

    task_id, run = _create_running_task(conn, title="quarantined blind")
    conn.execute("UPDATE task_runs SET worker_pid = ? WHERE id = ?", (5252, run.id))
    conn.execute("UPDATE tasks SET worker_pid = ? WHERE id = ?", (5252, task_id))
    conn.commit()

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": None, "detail": "permission denied"},
    )

    ok = kb.set_task_quarantine(
        conn,
        task_id,
        run_id=run.id,
        reason_code="repeated_blind_probe",
        clear_policy="manual_only",
    )
    assert ok is True

    result = classify_task_runtime(
        conn,
        task_id,
        now=datetime.now(timezone.utc),
    )

    assert result.base_state == "probe_blind"
    assert result.is_quarantined is True
    assert result.quarantine_reason_code == "repeated_blind_probe"
    assert result.suggested_action_class == "quarantine_hold"


def test_kanban_watchdog_cli_json(conn, monkeypatch, capsys):
    from hermes_cli.runtime_watchdog import classify_task_runtime  # noqa: F401

    task_id, run = _create_running_task(conn, title="cli")
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", "/tmp/hermes-watchdog-state")
    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)
    args = parser.parse_args(["kanban", "watchdog", task_id, "--json"])

    exit_code = kanban.kanban_command(args)
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["task_id"] == task_id
    assert payload["base_state"] == "live"
    assert payload["telemetry_state_path"].endswith(f"/{task_id}.json")


def test_kanban_watchdog_cli_json_no_emit_state_omits_state_path(conn, monkeypatch, capsys):
    task_id, run = _create_running_task(conn, title="cli no emit")
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", "/tmp/hermes-watchdog-state-no-emit")
    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)
    args = parser.parse_args(["kanban", "watchdog", task_id, "--json", "--no-emit-state"])

    exit_code = kanban.kanban_command(args)
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["task_id"] == task_id
    assert payload["base_state"] == "live"
    assert "telemetry_state_path" not in payload



def test_kanban_watchdog_cli_json_downgrades_state_emit_failure_to_warning(conn, monkeypatch, capsys):
    task_id, run = _create_running_task(conn, title="cli emit failure")
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", "/dev/null/blocked")
    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)
    args = parser.parse_args(["kanban", "watchdog", task_id, "--json"])

    exit_code = kanban.kanban_command(args)
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["task_id"] == task_id
    assert payload["base_state"] == "live"
    assert "telemetry_state_path" not in payload
    assert "telemetry_state_warning" in payload
    assert "Not a directory" in payload["telemetry_state_warning"]



def test_kanban_quarantine_cli_round_trip(conn, monkeypatch, capsys):
    task_id, run = _create_running_task(conn, title="quarantine cli")

    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)

    args = parser.parse_args([
        "kanban", "quarantine", task_id,
        "--run-id", str(run.id),
        "--reason-code", "repeated_blind_probe",
        "--json",
    ])
    exit_code = kanban.kanban_command(args)
    captured = capsys.readouterr()
    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["task_id"] == task_id
    assert kb.get_task_quarantine(conn, task_id)["reason_code"] == "repeated_blind_probe"

    args2 = parser.parse_args([
        "kanban", "quarantine-release", task_id,
        "--reason", "operator release",
        "--json",
    ])
    exit_code2 = kanban.kanban_command(args2)
    captured2 = capsys.readouterr()
    assert exit_code2 == 0
    payload2 = json.loads(captured2.out)
    assert payload2["ok"] is True
    assert kb.get_task_quarantine(conn, task_id) is None


def test_kanban_watchdog_writes_telemetry_state_file(conn, monkeypatch, capsys, tmp_path):
    task_id, run = _create_running_task(conn, title="telemetry")
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)
    args = parser.parse_args(["kanban", "watchdog", task_id, "--json"])

    exit_code = kanban.kanban_command(args)
    _ = capsys.readouterr()

    assert exit_code == 0
    out_path = tmp_path / "state" / f"{task_id}.json"
    assert out_path.exists()
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["schema"] == "pm-agent-telemetry-control-plane-v0"
    assert payload["task_id"] == task_id
    assert payload["classification"]["base_state"] == "live"


def test_task_telemetry_state_dir_defaults_to_shared_root(monkeypatch, tmp_path):
    from hermes_cli.runtime_watchdog import task_telemetry_state_dir

    monkeypatch.delenv("HERMES_TASK_TELEMETRY_STATE_DIR", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "backend-eng"))

    assert task_telemetry_state_dir() == tmp_path / "state" / "mina-task-telemetry"


def test_runtime_truth_label_reports_verified_active_when_state_file_is_fresh():
    from hermes_cli.runtime_watchdog import runtime_truth_label

    result = SimpleNamespace(base_state="live")

    assert runtime_truth_label(
        result,
        telemetry_state_exists=True,
        telemetry_state_age_seconds=5,
        state_freshness_seconds=120,
    ) == "telemetry_verified_active"


def test_runtime_truth_label_reports_monitoring_weak_without_fresh_state_file():
    from hermes_cli.runtime_watchdog import runtime_truth_label

    result = SimpleNamespace(base_state="stalled")

    assert runtime_truth_label(
        result,
        telemetry_state_exists=False,
        telemetry_state_age_seconds=None,
        state_freshness_seconds=120,
    ) == "monitoring_weak"


def test_runtime_self_eval_verdict_maps_truth_labels_and_base_states():
    from hermes_cli.runtime_watchdog import runtime_self_eval_verdict

    assert runtime_self_eval_verdict(base_state="live", truth_label="telemetry_verified_active") == "pass"
    assert runtime_self_eval_verdict(base_state="zombie_active", truth_label="zombie_active") == "fail"
    assert runtime_self_eval_verdict(base_state="probe_blind", truth_label="probe_blind") == "inconclusive"
    assert runtime_self_eval_verdict(base_state="stalled", truth_label="monitoring_weak") == "inconclusive"


def test_runtime_self_eval_verdict_excludes_non_active_states_as_not_applicable():
    from hermes_cli.runtime_watchdog import runtime_self_eval_verdict

    assert runtime_self_eval_verdict(base_state="completed", truth_label="completed") == "not_applicable"
    assert runtime_self_eval_verdict(base_state="cleared", truth_label="cleared") == "not_applicable"
    assert runtime_self_eval_verdict(base_state="unknown", truth_label="unknown") == "not_applicable"


def test_watchdog_writer_reader_cross_profile_shared_path(conn, monkeypatch, capsys, tmp_path):
    task_id, run = _create_running_task(conn, title="cross profile telemetry")
    ok = kb.heartbeat_worker(conn, task_id, expected_run_id=run.id)
    assert ok is True

    monkeypatch.setattr(
        "hermes_cli.runtime_watchdog._probe_owner",
        lambda current_run: {"valid": True, "detail": "pid matches"},
    )
    monkeypatch.setattr(kanban.kb, "init_db", lambda *args, **kwargs: None)
    monkeypatch.setattr(kanban.kb, "connect", lambda *args, **kwargs: conn)

    producer_home = tmp_path / "profiles" / "backend-eng"
    consumer_home = tmp_path / "profiles" / "pm"
    producer_home.mkdir(parents=True, exist_ok=True)
    consumer_home.mkdir(parents=True, exist_ok=True)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="root")
    kanban.build_parser(sub)

    monkeypatch.setenv("HERMES_HOME", str(producer_home))
    args = parser.parse_args(["kanban", "watchdog", task_id, "--json"])
    exit_code = kanban.kanban_command(args)
    captured = capsys.readouterr()
    assert exit_code == 0
    payload = json.loads(captured.out)

    emitted_path = Path(payload["telemetry_state_path"])
    assert emitted_path == tmp_path / "state" / "mina-task-telemetry" / f"{task_id}.json"
    assert emitted_path.exists()

    monkeypatch.setenv("HERMES_HOME", str(consumer_home))
    from hermes_cli.runtime_watchdog import task_telemetry_state_dir

    assert task_telemetry_state_dir() == emitted_path.parent
