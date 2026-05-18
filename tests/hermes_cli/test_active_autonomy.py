from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for profile in ("alice", "bob"):
        (home / "profiles" / profile).mkdir(parents=True, exist_ok=True)
    kb.init_db()
    return home


def _create_task(*, title: str, assignee: str | None = None) -> str:
    with kb.connect() as conn:
        return kb.create_task(conn, title=title, assignee=assignee)


def _claim_task(task_id: str, *, worker_pid: int | None = None) -> None:
    with kb.connect() as conn:
        claimed = kb.claim_task(conn, task_id)
        assert claimed is not None
        if worker_pid is not None:
            run = kb.latest_run(conn, task_id)
            assert run is not None
            conn.execute(
                "UPDATE task_runs SET worker_pid = ? WHERE id = ?",
                (int(worker_pid), int(run.id)),
            )


def test_board_health_empty_board_is_idle_by_design(kanban_home):
    from hermes_cli import active_autonomy as aa

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "idle_by_design"
    assert snapshot["counts"]["active"] == 0
    assert snapshot["counts"]["spawnable_ready"] == 0
    assert snapshot["stall"]["is_stalled"] is False


def test_board_health_running_task_is_healthy(kanban_home):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="active work", assignee="alice")
    _claim_task(task_id)

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "healthy"
    assert snapshot["counts"]["active"] == 1
    assert snapshot["active"]["task_ids"] == [task_id]
    assert snapshot["dispatch_context"]["pm_action_recommended"] is False


def test_board_health_spawnable_ready_without_active_is_stalled(kanban_home):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="waiting work", assignee="alice")

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "stalled"
    assert snapshot["counts"]["active"] == 0
    assert snapshot["counts"]["spawnable_ready"] == 1
    assert snapshot["spawnable_ready"]["task_ids"] == [task_id]
    assert snapshot["stall"]["is_stalled"] is True
    assert snapshot["dispatch_context"]["pm_action_recommended"] is True


def test_board_health_ignores_comment_noise_for_stall_clock(kanban_home):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="stale ready", assignee="alice")

    with kb.connect() as conn:
        old_ts = int(time.time()) - 600
        conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (old_ts, task_id))
        conn.execute(
            "UPDATE task_events SET created_at = ? WHERE task_id = ? AND kind = 'created'",
            (old_ts, task_id),
        )
        kb.add_comment(conn, task_id, author="user", body="noise")
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=300)

    assert snapshot["system_state"] == "stalled"
    assert snapshot["stall"]["age_seconds"] >= 600


def test_board_health_blocked_backlog_when_only_blocked_work_remains(kanban_home):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="blocked work", assignee="alice")
    _claim_task(task_id)
    with kb.connect() as conn:
        kb.block_task(conn, task_id, reason="need human input")
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "blocked_backlog"
    assert snapshot["counts"]["blocked"] == 1
    assert snapshot["blocked"]["task_ids"] == [task_id]
    assert snapshot["counts"]["active"] == 0
    assert snapshot["counts"]["spawnable_ready"] == 0


def test_board_health_spawnable_ready_excludes_quarantined_unassigned_and_unknown_profiles(kanban_home, monkeypatch):
    from hermes_cli import active_autonomy as aa

    good = _create_task(title="good", assignee="alice")
    _create_task(title="unassigned", assignee=None)
    _create_task(title="unknown", assignee="ghost")
    quarantined = _create_task(title="quarantined", assignee="bob")

    with kb.connect() as conn:
        assert kb.set_task_quarantine(
            conn,
            quarantined,
            run_id=None,
            reason_code="manual_hold",
            clear_policy="manual_only",
        )

    monkeypatch.setattr(aa, "_profile_exists", lambda name: name == "alice")

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["counts"]["ready"] == 4
    assert snapshot["counts"]["quarantined"] == 1
    assert snapshot["counts"]["spawnable_ready"] == 1
    assert snapshot["spawnable_ready"]["task_ids"] == [good]


def test_board_health_splits_historical_quarantine_receipts_from_live_quarantine_holds(kanban_home):
    from hermes_cli import active_autonomy as aa

    live_quarantined = _create_task(title="live quarantined", assignee="alice")
    historical_quarantined = _create_task(title="historical quarantined", assignee="alice")

    with kb.connect() as conn:
        assert kb.set_task_quarantine(
            conn,
            live_quarantined,
            run_id=None,
            reason_code="manual_hold",
            clear_policy="manual_only",
        )
        assert kb.set_task_quarantine(
            conn,
            historical_quarantined,
            run_id=None,
            reason_code="manual_hold",
            clear_policy="manual_only",
        )
        assert kb.archive_task(conn, historical_quarantined)
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["counts"]["quarantined"] == 1
    assert snapshot["counts"]["historical_quarantined"] == 1
    assert snapshot["quarantined"]["task_ids"] == [live_quarantined]
    assert snapshot["historical_quarantined"]["task_ids"] == [historical_quarantined]


def test_board_health_text_output_surfaces_historical_quarantine_count(kanban_home):
    live_quarantined = _create_task(title="live quarantined", assignee="alice")
    historical_quarantined = _create_task(title="historical quarantined", assignee="alice")

    with kb.connect() as conn:
        assert kb.set_task_quarantine(
            conn,
            live_quarantined,
            run_id=None,
            reason_code="manual_hold",
            clear_policy="manual_only",
        )
        assert kb.set_task_quarantine(
            conn,
            historical_quarantined,
            run_id=None,
            reason_code="manual_hold",
            clear_policy="manual_only",
        )
        assert kb.archive_task(conn, historical_quarantined)

    out = kc.run_slash("board-health --stall-grace-seconds 0")
    assert "quarantined=1" in out
    assert "historical_quarantined=1" in out


def test_board_health_orphaned_state_dominates_when_running_task_runtime_is_pathological(kanban_home, monkeypatch):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="wedged", assignee="alice")
    _claim_task(task_id, worker_pid=424242)

    monkeypatch.setattr(
        aa.runtime_watchdog,
        "classify_task_runtime_with_evidence",
        lambda conn, task_id: (
            SimpleNamespace(base_state="zombie_active"),
            {},
        ),
    )

    with kb.connect() as conn:
        old_started_at = int(time.time()) - (aa.ORPHAN_GRACE_SECONDS + 5)
        run = kb.latest_run(conn, task_id)
        assert run is not None
        conn.execute(
            "UPDATE task_runs SET started_at = ? WHERE id = ?",
            (old_started_at, int(run.id)),
        )
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "orphaned_state"
    assert snapshot["counts"]["orphaned"] == 1
    assert snapshot["orphaned"]["task_ids"] == [task_id]


def test_board_health_orphan_grace_prevents_false_positive_on_fresh_running_task(kanban_home, monkeypatch):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="fresh run", assignee="alice")
    _claim_task(task_id, worker_pid=424242)

    monkeypatch.setattr(
        aa.runtime_watchdog,
        "classify_task_runtime_with_evidence",
        lambda conn, task_id: (
            SimpleNamespace(base_state="stalled", reason_code="other_reason"),
            {},
        ),
    )

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "healthy"
    assert snapshot["counts"]["active"] == 1
    assert snapshot["counts"]["orphaned"] == 0


def test_board_health_stale_but_owned_running_task_is_not_orphaned_after_grace(kanban_home, monkeypatch):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="alive but quiet", assignee="alice")
    _claim_task(task_id, worker_pid=424242)

    monkeypatch.setattr(
        aa.runtime_watchdog,
        "classify_task_runtime_with_evidence",
        lambda conn, task_id: (
            SimpleNamespace(
                base_state="stalled",
                reason_code="stale_live_receipt_owner_still_valid",
            ),
            {},
        ),
    )

    with kb.connect() as conn:
        old_started_at = int(time.time()) - (aa.ORPHAN_GRACE_SECONDS + 5)
        run = kb.latest_run(conn, task_id)
        assert run is not None
        conn.execute(
            "UPDATE task_runs SET started_at = ? WHERE id = ?",
            (old_started_at, int(run.id)),
        )
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["system_state"] == "healthy"
    assert snapshot["counts"]["active"] == 1
    assert snapshot["counts"]["orphaned"] == 0


def test_board_health_emits_runtime_telemetry_state_for_active_tasks(kanban_home, monkeypatch, tmp_path):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="telemetry surface", assignee="alice")
    _claim_task(task_id, worker_pid=424242)

    telemetry_dir = tmp_path / "state" / "mina-task-telemetry"
    telemetry_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(telemetry_dir))

    monkeypatch.setattr(
        aa.runtime_watchdog,
        "classify_task_runtime_with_evidence",
        lambda conn, task_id: (
            SimpleNamespace(base_state="live", reason_code="fresh_live_receipt"),
            {
                "latest_live_receipt": {"task_id": task_id, "status": "running"},
                "probe_snapshot": {"result": "ok"},
                "owner_snapshot": {"valid": True},
                "board_snapshot": {"claims_active": True},
            },
        ),
    )

    def _write_state(*, task_id, result, evidence, now=None):
        state_path = telemetry_dir / f"{task_id}.json"
        state_path.write_text('{"schema":"pm-agent-telemetry-control-plane-v0"}', encoding="utf-8")
        return state_path

    monkeypatch.setattr(aa.runtime_watchdog, "write_task_telemetry_state", _write_state)

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    runtime = snapshot["runtime_telemetry"]
    state_path = telemetry_dir / f"{task_id}.json"
    assert runtime["state_dir"] == str(telemetry_dir)
    assert runtime["state_freshness_seconds"] == 120
    assert runtime["active_watchdog_counts"] == {"live": 1}
    assert runtime["active_truth_counts"] == {"telemetry_verified_active": 1}
    assert runtime["active_self_eval_verdict_counts"] == {"pass": 1}
    assert len(runtime["active_watchdog"]) == 1
    row = runtime["active_watchdog"][0]
    assert row["task_id"] == task_id
    assert row["base_state"] == "live"
    assert row["reason_code"] == "fresh_live_receipt"
    assert row["telemetry_truth"] == "telemetry_verified_active"
    assert row["self_eval_verdict"] == "pass"
    assert row["telemetry_state_path"] == str(state_path)
    assert row["telemetry_state_exists"] is True
    assert isinstance(row["telemetry_state_age_seconds"], int)


def test_board_health_marks_live_runtime_as_monitoring_weak_when_state_emit_fails(kanban_home, monkeypatch, tmp_path):
    from hermes_cli import active_autonomy as aa

    task_id = _create_task(title="missing state surface", assignee="alice")
    _claim_task(task_id, worker_pid=424242)

    telemetry_dir = tmp_path / "state" / "mina-task-telemetry"
    telemetry_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("HERMES_TASK_TELEMETRY_STATE_DIR", str(telemetry_dir))
    monkeypatch.setattr(
        aa.runtime_watchdog,
        "classify_task_runtime_with_evidence",
        lambda conn, task_id: (
            SimpleNamespace(base_state="live", reason_code="fresh_live_receipt"),
            {
                "latest_live_receipt": {"task_id": task_id, "status": "running"},
                "probe_snapshot": {"result": "ok"},
                "owner_snapshot": {"valid": True},
                "board_snapshot": {"claims_active": True},
            },
        ),
    )
    monkeypatch.setattr(
        aa.runtime_watchdog,
        "write_task_telemetry_state",
        lambda **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    with kb.connect() as conn:
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    runtime = snapshot["runtime_telemetry"]
    assert runtime["active_watchdog_counts"] == {"live": 1}
    assert runtime["active_truth_counts"] == {"monitoring_weak": 1}
    assert runtime["active_self_eval_verdict_counts"] == {"inconclusive": 1}
    row = runtime["active_watchdog"][0]
    assert row["task_id"] == task_id
    assert row["telemetry_truth"] == "monitoring_weak"
    assert row["self_eval_verdict"] == "inconclusive"
    assert row["telemetry_state_exists"] is False
    assert row["telemetry_state_age_seconds"] is None


def test_run_slash_board_health_json(kanban_home):
    out = kc.run_slash("create 'ship it' --assignee alice")
    assert "Created" in out

    payload = json.loads(kc.run_slash("board-health --json --stall-grace-seconds 0"))
    assert payload["board"] == "default"
    assert payload["counts"]["spawnable_ready"] == 1
    assert payload["system_state"] == "stalled"


def test_collect_board_snapshot_reports_explicit_board_connection_slug(kanban_home):
    from hermes_cli import active_autonomy as aa

    kb.create_board("alt")
    with kb.connect(board="alt") as conn:
        task_id = kb.create_task(conn, title="alt work", assignee="alice")
        snapshot = aa.collect_board_snapshot(conn, stall_grace_seconds=0)

    assert snapshot["board"] == "alt"
    assert snapshot["spawnable_ready"]["task_ids"] == [task_id]
