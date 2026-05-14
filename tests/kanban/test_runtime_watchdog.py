from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import pytest

from hermes_cli import kanban
from hermes_cli import kanban_db as kb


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
