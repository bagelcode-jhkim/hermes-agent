from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace


def _load_module():
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root.parent / "profiles" / "pm" / "scripts" / "active_autonomy_overview.py"
    spec = importlib.util.spec_from_file_location("active_autonomy_overview_testmod", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_with_priority_fields_treats_quarantined_only_board_as_no_visible_pending():
    module = _load_module()

    enriched = module._with_priority_fields(
        {
            "slug": "tailscale-network-cleanup",
            "name": "Tailscale Network Cleanup",
            "is_current": False,
            "system_state": "idle_by_design",
            "counts": {
                "triage": 0,
                "todo": 0,
                "ready": 0,
                "active": 0,
                "blocked": 0,
                "spawnable_ready": 0,
                "quarantined": 3,
            },
            "dispatch_context": {},
        }
    )

    assert enriched["priority"]["pending_visible"] == 0
    assert enriched["priority"]["refill_score"] == 0
    assert enriched["recommended_action"] == "refill-latent-sources"


def test_main_prefers_latent_candidate_when_only_quarantined_board_remains(monkeypatch, capsys):
    module = _load_module()

    boards = [{"slug": "tailscale-network-cleanup", "name": "Tailscale Network Cleanup", "is_current": True}]
    board_health = {
        "system_state": "idle_by_design",
        "counts": {
            "triage": 0,
            "todo": 0,
            "ready": 0,
            "active": 0,
            "blocked": 0,
            "spawnable_ready": 0,
            "quarantined": 3,
        },
        "active": {"task_ids": []},
        "spawnable_ready": {"task_ids": []},
        "blocked": {"task_ids": []},
        "quarantined": {"task_ids": ["t1", "t2", "t3"]},
        "orphaned": {"task_ids": []},
        "dispatch_context": {"pm_action_recommended": False},
    }

    def fake_run(args, *, extra_env=None):
        if args == ["kanban", "boards", "list", "--json"]:
            return boards
        if args == ["kanban", "board-health", "--json", "--stall-grace-seconds", str(module.STALL_GRACE_SECONDS)]:
            return board_health
        raise AssertionError(args)

    monkeypatch.setattr(module, "_run", fake_run)
    monkeypatch.setattr(
        module,
        "_load_latent_intake",
        lambda: {
            "todo_count": 1,
            "top_todos": [
                {
                    "title": "북극성 결정을 runtime task scorecard로 번역",
                    "project": "mina-runtime-ops",
                    "priority": "P2",
                    "source_ref": "todos:test",
                }
            ],
            "top_contexts": [],
        },
    )
    monkeypatch.setattr(module, "_detect_blocker_recurrence", lambda now_ts, board_slug, blocked_ids: None)
    monkeypatch.setattr(module, "_infer_blocker_owner_route", lambda board_slug, blocked_ids: None)

    assert module.main() == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["summary"]["refill_candidates"] == []
    assert payload["summary"]["recommended_next_action"]["action"] == "promote-latent-candidate"
    assert payload["summary"]["recommended_next_action"]["board"] == "mina-runtime-ops"


def test_main_clears_db_pin_and_uses_board_slug_for_each_snapshot(monkeypatch, capsys):
    module = _load_module()

    boards = [
        {"slug": "board-a", "name": "Board A", "is_current": False},
        {"slug": "board-b", "name": "Board B", "is_current": True},
    ]
    snapshots = {
        "board-a": {
            "system_state": "idle_by_design",
            "counts": {"active": 0, "spawnable_ready": 0, "ready": 0, "todo": 0, "blocked": 0, "triage": 0, "quarantined": 0},
            "active": {"task_ids": []},
            "spawnable_ready": {"task_ids": []},
            "blocked": {"task_ids": []},
            "quarantined": {"task_ids": []},
            "orphaned": {"task_ids": []},
            "dispatch_context": {},
        },
        "board-b": {
            "system_state": "healthy",
            "counts": {"active": 1, "spawnable_ready": 0, "ready": 0, "todo": 0, "blocked": 0, "triage": 0, "quarantined": 0},
            "active": {"task_ids": ["t_live"]},
            "spawnable_ready": {"task_ids": []},
            "blocked": {"task_ids": []},
            "quarantined": {"task_ids": []},
            "orphaned": {"task_ids": []},
            "dispatch_context": {},
        },
    }
    calls: list[dict[str, str] | None] = []

    def fake_run(args, *, extra_env=None):
        if args == ["kanban", "boards", "list", "--json"]:
            return boards
        if args == ["kanban", "board-health", "--json", "--stall-grace-seconds", str(module.STALL_GRACE_SECONDS)]:
            calls.append(extra_env)
            assert isinstance(extra_env, dict)
            assert extra_env.get("HERMES_KANBAN_DB") == ""
            slug = extra_env.get("HERMES_KANBAN_BOARD")
            assert isinstance(slug, str)
            return snapshots[slug]
        raise AssertionError(args)

    monkeypatch.setattr(module, "_run", fake_run)
    monkeypatch.setattr(module, "_load_latent_intake", lambda: {"todo_count": 0, "top_todos": [], "top_contexts": []})
    monkeypatch.setattr(module, "_detect_blocker_recurrence", lambda now_ts, board_slug, blocked_ids: None)
    monkeypatch.setattr(module, "_infer_blocker_owner_route", lambda board_slug, blocked_ids: None)

    assert module.main() == 0
    payload = json.loads(capsys.readouterr().out)

    assert len(calls) == 2
    assert payload["summary"]["active_count"] == 1
    by_slug = {b["slug"]: b for b in payload["boards"]}
    assert by_slug["board-a"]["active"]["task_ids"] == []
    assert by_slug["board-b"]["active"]["task_ids"] == ["t_live"]


def test_run_retries_spawn_exhaustion_before_succeeding(monkeypatch):
    module = _load_module()

    attempts: list[list[str]] = []

    def fake_run(command, **kwargs):
        attempts.append(command)
        if len(attempts) < 3:
            raise BlockingIOError(35, "Resource temporarily unavailable")
        return SimpleNamespace(stdout='{"ok": true}\n')

    sleeps: list[float] = []
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: sleeps.append(seconds))

    payload = module._run(["kanban", "boards", "list", "--json"])

    assert payload == {"ok": True}
    assert len(attempts) == 3
    assert sleeps == [module.SPAWN_RETRY_BASE_DELAY_SECONDS, module.SPAWN_RETRY_BASE_DELAY_SECONDS * 2]
