from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from prototype.classify_runtime_state import (
    Policy,
    classify_watchdog,
    compare_with_expected,
    load_fixture_dir,
)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def test_classifies_healthy_live_fixture(tmp_path: Path) -> None:
    fixture = tmp_path / "healthy_live"
    _write_json(
        fixture / "active_run.json",
        {
            "run_id": "run_healthy_001",
            "task_id": "task_123",
            "status": "live",
            "owner": {
                "pid": 4242,
                "hostname": "local-devbox",
                "session_kind": "worker",
                "process_start_time": 11111111,
            },
            "telemetry": {
                "live_receipt_dir": "receipts/live/run_healthy_001",
                "last_receipt_at": "2026-05-13T16:00:20Z",
                "last_receipt_seq": 7,
            },
            "probe": {"last_probe_result": "ok"},
            "quarantine": {"is_quarantined": False},
        },
    )
    _write_json(
        fixture / "receipt_0007.json",
        {
            "run_id": "run_healthy_001",
            "task_id": "task_123",
            "seq": 7,
            "kind": "heartbeat",
            "runtime_state": "live",
            "emitted_at": "2026-05-13T16:00:20Z",
        },
    )
    _write_json(
        fixture / "expected.json",
        {
            "base_state": "live",
            "is_quarantined": False,
            "reason_code": "fresh_live_receipt",
            "suggested_action_class": "continue",
            "projection_mismatch": False,
        },
    )

    bundle = load_fixture_dir(fixture)
    result = classify_watchdog(
        active_run=bundle["active_run"],
        latest_live_receipt=bundle["latest_live_receipt"],
        probe_snapshot=bundle["probe_snapshot"],
        owner_snapshot=bundle["owner_snapshot"],
        board_snapshot=bundle["board_snapshot"],
        mirror_snapshot=bundle["mirror_snapshot"],
        policy=Policy(live_receipt_freshness_seconds=120),
        now=datetime(2026, 5, 13, 16, 1, 0, tzinfo=timezone.utc),
    )

    assert compare_with_expected(result, bundle["expected"]) == []


def test_classifies_probe_blind_quarantined_fixture(tmp_path: Path) -> None:
    fixture = tmp_path / "probe_blind_quarantined"
    _write_json(
        fixture / "active_run.json",
        {
            "run_id": "run_blind_q_001",
            "task_id": "task_127",
            "status": "probe_blind",
            "owner": {
                "pid": 8282,
                "hostname": "local-devbox",
                "session_kind": "worker",
                "process_start_time": 55555555,
            },
            "telemetry": {
                "live_receipt_dir": "receipts/live/run_blind_q_001",
                "last_receipt_at": "2026-05-13T15:48:00Z",
                "last_receipt_seq": 5,
            },
            "probe": {
                "last_probe_at": "2026-05-13T16:01:00Z",
                "last_probe_result": "blind",
                "last_probe_detail": "three consecutive inconclusive probes",
            },
            "quarantine": {
                "is_quarantined": True,
                "reason_code": "repeated_blind_probe",
                "since": "2026-05-13T16:01:10Z",
                "clear_policy": "manual_only",
            },
        },
    )
    _write_json(
        fixture / "receipt_0005.json",
        {
            "run_id": "run_blind_q_001",
            "task_id": "task_127",
            "seq": 5,
            "kind": "quarantine",
            "runtime_state": "probe_blind",
            "emitted_at": "2026-05-13T16:01:10Z",
            "quarantine": {
                "entered": True,
                "reason_code": "repeated_blind_probe",
            },
        },
    )
    _write_json(
        fixture / "expected.json",
        {
            "base_state": "probe_blind",
            "is_quarantined": True,
            "quarantine_reason_code": "repeated_blind_probe",
            "reason_code": "probe_inconclusive_live_evidence_insufficient",
            "suggested_action_class": "quarantine_hold",
            "projection_mismatch": False,
            "forbidden_action_classes": ["continue"],
        },
    )

    bundle = load_fixture_dir(fixture)
    result = classify_watchdog(
        active_run=bundle["active_run"],
        latest_live_receipt=bundle["latest_live_receipt"],
        probe_snapshot=bundle["probe_snapshot"],
        owner_snapshot=bundle["owner_snapshot"],
        board_snapshot=bundle["board_snapshot"],
        mirror_snapshot=bundle["mirror_snapshot"],
        policy=Policy(live_receipt_freshness_seconds=60),
        now=datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    )

    assert compare_with_expected(result, bundle["expected"]) == []


def test_classifies_zombie_when_owner_invalid_and_receipt_missing(tmp_path: Path) -> None:
    fixture = tmp_path / "zombie_active"
    _write_json(
        fixture / "active_run.json",
        {
            "run_id": "run_zombie_001",
            "task_id": "task_126",
            "status": "live",
            "owner": {
                "pid": 7272,
                "hostname": "local-devbox",
                "session_kind": "worker",
                "process_start_time": 44444444,
            },
            "telemetry": {
                "live_receipt_dir": "receipts/live/run_zombie_001",
                "last_receipt_at": "2026-05-13T15:30:00Z",
                "last_receipt_seq": 2,
            },
            "probe": {
                "last_probe_at": "2026-05-13T16:00:00Z",
                "last_probe_result": "failed",
                "last_probe_detail": "owner process missing",
            },
            "quarantine": {"is_quarantined": False},
        },
    )
    _write_json(fixture / "owner_snapshot.json", {"valid": False})
    _write_json(
        fixture / "expected.json",
        {
            "base_state": "zombie_active",
            "is_quarantined": False,
            "reason_code": "active_claim_without_live_runtime_evidence",
            "suggested_action_class": "clear_active",
            "allowed_action_classes": [
                "clear_active",
                "reclaim_candidate",
                "reopen_candidate",
            ],
            "forbidden_action_classes": ["continue", "reprobe"],
        },
    )

    bundle = load_fixture_dir(fixture)
    result = classify_watchdog(
        active_run=bundle["active_run"],
        latest_live_receipt=bundle["latest_live_receipt"],
        probe_snapshot=bundle["probe_snapshot"],
        owner_snapshot=bundle["owner_snapshot"],
        board_snapshot=bundle["board_snapshot"],
        mirror_snapshot=bundle["mirror_snapshot"],
        policy=Policy(live_receipt_freshness_seconds=60),
        now=datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    )

    assert compare_with_expected(result, bundle["expected"]) == []


def test_returns_cleared_without_active_claim_and_projection_mismatch(tmp_path: Path) -> None:
    fixture = tmp_path / "cleared_projection_mismatch"
    _write_json(fixture / "board_snapshot.json", {"claims_active": True})
    _write_json(
        fixture / "expected.json",
        {
            "base_state": "cleared",
            "is_quarantined": False,
            "reason_code": "no_active_claim",
            "suggested_action_class": "mirror_resync_only",
            "projection_mismatch": True,
        },
    )

    bundle = load_fixture_dir(fixture)
    result = classify_watchdog(
        active_run=bundle["active_run"],
        latest_live_receipt=bundle["latest_live_receipt"],
        probe_snapshot=bundle["probe_snapshot"],
        owner_snapshot=bundle["owner_snapshot"],
        board_snapshot=bundle["board_snapshot"],
        mirror_snapshot=bundle["mirror_snapshot"],
        policy=Policy(),
        now=datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    )

    assert compare_with_expected(result, bundle["expected"]) == []


def test_repository_fixture_bundle_passes() -> None:
    fixture_root = Path("prototype/fixtures")
    fixture_names = {
        "healthy_live",
        "stalled_valid_owner",
        "probe_blind",
        "zombie_active",
        "probe_blind_quarantined",
    }

    assert fixture_root.exists()
    assert fixture_names.issubset({path.name for path in fixture_root.iterdir() if path.is_dir()})

    now_map = {
        "healthy_live": datetime(2026, 5, 13, 16, 1, 0, tzinfo=timezone.utc),
        "stalled_valid_owner": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
        "probe_blind": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
        "zombie_active": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
        "probe_blind_quarantined": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    }

    for fixture_name, now in now_map.items():
        bundle = load_fixture_dir(fixture_root / fixture_name)
        result = classify_watchdog(
            active_run=bundle["active_run"],
            latest_live_receipt=bundle["latest_live_receipt"],
            probe_snapshot=bundle["probe_snapshot"],
            owner_snapshot=bundle["owner_snapshot"],
            board_snapshot=bundle["board_snapshot"],
            mirror_snapshot=bundle["mirror_snapshot"],
            policy=Policy(live_receipt_freshness_seconds=60),
            now=now,
        )
        assert compare_with_expected(result, bundle["expected"]) == [], fixture_name


def test_cli_check_passes_for_repository_fixture() -> None:
    fixture = Path("prototype/fixtures/probe_blind_quarantined")
    completed = subprocess.run(
        [
            sys.executable,
            "prototype/classify_runtime_state.py",
            "--fixture",
            str(fixture),
            "--now",
            "2026-05-13T16:02:00+00:00",
            "--check",
        ],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert '"base_state": "probe_blind"' in completed.stdout


def test_simulate_watchdog_tick_reports_all_repository_fixtures() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "prototype/simulate_watchdog_tick.py",
            "--fixture-root",
            "prototype/fixtures",
        ],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert 'healthy_live: PASS' in completed.stdout
    assert 'probe_blind_quarantined: PASS' in completed.stdout
    assert 'SUMMARY pass=5 fail=0' in completed.stdout
