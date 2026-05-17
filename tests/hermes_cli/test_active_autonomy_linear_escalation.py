from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def _load_module():
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root.parent / "profiles" / "pm" / "scripts" / "active_autonomy_linear_escalation.py"
    spec = importlib.util.spec_from_file_location("active_autonomy_linear_escalation_testmod", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _meta(module):
    team = {"id": "team-1", "key": module.TEAM_KEY, "name": module.TEAM_KEY}
    projects = [{"id": "project-1", "name": module.EXEC_PROJECT_NAME}]
    states = [
        {"id": "review-1", "name": "In Review", "type": "started", "team": {"key": module.TEAM_KEY}},
        {"id": "done-1", "name": "Done", "type": "completed", "team": {"key": module.TEAM_KEY}},
        {"id": "backlog-1", "name": "Backlog", "type": "unstarted", "team": {"key": module.TEAM_KEY}},
        {"id": "canceled-1", "name": "Canceled", "type": "canceled", "team": {"key": module.TEAM_KEY}},
    ]
    users = [{"id": "user-1", "name": "Joohyun Kim", "email": "scimitar82@gmail.com", "active": True}]
    return team, [projects, states, users]


def test_sync_linear_escalation_closes_stale_open_decision_issues_when_no_decision_needed(monkeypatch):
    module = _load_module()

    monkeypatch.setattr(module, "_load_state", lambda: {})
    monkeypatch.setattr(module, "_viewer", lambda: {"id": "viewer-1", "name": "Mina"})
    monkeypatch.setattr(module, "_team_and_projects", lambda: _meta(module))
    monkeypatch.setattr(module, "_decision_assignee", lambda viewer, users: {"id": "user-1", "name": "Joohyun Kim"})
    monkeypatch.setattr(module, "_issue_with_comments", lambda identifier: None)
    monkeypatch.setattr(
        module,
        "_list_open_decision_issues",
        lambda: [
            {
                "id": "issue-1",
                "identifier": "JKI-100",
                "title": "Mina 결정 필요 — stale",
                "state": {"name": "In Review", "type": "started"},
                "project": {"name": module.EXEC_PROJECT_NAME},
            },
            {
                "id": "issue-2",
                "identifier": "JKI-101",
                "title": "Mina 결정 필요 — already done",
                "state": {"name": "Done", "type": "completed"},
                "project": {"name": module.EXEC_PROJECT_NAME},
            },
        ],
    )

    updated = []
    commented = []
    monkeypatch.setattr(module, "_update_issue", lambda identifier, input_obj, *, dry_run: updated.append(identifier) or {"identifier": identifier})
    monkeypatch.setattr(module, "_add_comment", lambda issue_id, body, *, dry_run: commented.append(issue_id) or {"issue_id": issue_id})

    result = module.sync_linear_escalation({"state": "healthy-global"}, {"summary": {}}, dry_run=True)

    assert result["action"] == "noop-no-decision-needed"
    assert result["stale_cleanup"]["closed_identifiers"] == ["JKI-100"]
    assert updated == ["JKI-100"]
    assert commented == ["issue-1"]


def test_sync_linear_escalation_keeps_current_issue_and_closes_other_open_duplicates(monkeypatch):
    module = _load_module()

    decision_route = {
        "route": "user-input-required",
        "owner": "joohyun",
        "board": "mina-runtime-ops",
        "canonical_task_id": "t_blocker",
        "canonical_task_title": "Need approval",
        "ask": "승인/거절을 명시해줘",
        "decision_surface_kind": "review-decision",
        "reason": "review-required",
    }
    current_issue = {
        "id": "issue-current",
        "identifier": "JKI-200",
        "title": module._issue_title(decision_route),
        "state": {"name": "In Review", "type": "started"},
        "project": {"name": module.EXEC_PROJECT_NAME},
    }
    previous_signature = json.dumps(
        {"decision_route": module._decision_signature_payload(decision_route)},
        ensure_ascii=False,
        sort_keys=True,
    )
    monkeypatch.setattr(
        module,
        "_load_state",
        lambda: {
            "identifier": current_issue["identifier"],
            "source_key": module._source_key(decision_route),
            "issue_title": current_issue["title"],
            "last_signature": previous_signature,
        },
    )
    monkeypatch.setattr(module, "_viewer", lambda: {"id": "viewer-1", "name": "Mina"})
    monkeypatch.setattr(module, "_team_and_projects", lambda: _meta(module))
    monkeypatch.setattr(module, "_decision_assignee", lambda viewer, users: {"id": "user-1", "name": "Joohyun Kim"})
    monkeypatch.setattr(module, "_issue_with_comments", lambda identifier: dict(current_issue) if identifier == current_issue["identifier"] else None)
    monkeypatch.setattr(module, "_find_existing_issue", lambda identifier, title: dict(current_issue))
    monkeypatch.setattr(
        module,
        "_list_open_decision_issues",
        lambda: [
            dict(current_issue),
            {
                "id": "issue-stale",
                "identifier": "JKI-201",
                "title": "Mina 결정 필요 — stale duplicate",
                "state": {"name": "In Review", "type": "started"},
                "project": {"name": module.EXEC_PROJECT_NAME},
            },
        ],
    )

    updated = []
    commented = []
    monkeypatch.setattr(module, "_update_issue", lambda identifier, input_obj, *, dry_run: updated.append(identifier) or {"identifier": identifier})
    monkeypatch.setattr(module, "_add_comment", lambda issue_id, body, *, dry_run: commented.append(issue_id) or {"issue_id": issue_id})

    overview = {"summary": {"recommended_next_action": {"owner_route": decision_route}}}
    result = module.sync_linear_escalation({"state": "refill-required"}, overview, dry_run=True)

    assert result["action"] == "noop-decision-surface-stable"
    assert result["issue"]["identifier"] == "JKI-200"
    assert result["stale_cleanup"]["closed_identifiers"] == ["JKI-201"]
    assert updated == ["JKI-201"]
    assert commented == ["issue-stale"]
