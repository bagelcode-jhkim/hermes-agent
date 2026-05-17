from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace


def _load_module():
    repo_root = Path(__file__).resolve().parents[2]
    script_dir = repo_root.parent / "profiles" / "pm" / "scripts"
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    script_path = script_dir / "active_autonomy_watchdog.py"
    spec = importlib.util.spec_from_file_location("active_autonomy_watchdog_testmod", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_refill_overview(refill_slugs: list[str], extra_score: int = 0) -> dict:
    """Build a minimal overview with the given refill candidate slugs."""
    return {
        'summary': {
            'active_count': 0,
            'active_boards': [],
            'dispatch_candidates': [],
            'refill_candidates': [
                {
                    'slug': slug,
                    'score': 100 + extra_score,
                    'pending_visible': 3,
                    'ready': 0,
                    'todo': 2,
                    'blocked': 1,
                    'quarantined': 99,  # fluctuates; should NOT affect signature
                    'recommended_action': 'refill-visible-backlog',
                    'structurally_nonspawnable': False,
                }
                for slug in refill_slugs
            ],
            'closure_candidates': [],
            'latent_intake': {'top_todos': [], 'top_contexts': []},
        }
    }


def _make_classification(state: str = 'refill-required', boards: list | None = None) -> dict:
    return {
        'state': state,
        'reason': 'no active work',
        'active_boards': boards or [],
        'recommended': {'action': 'refill-visible-backlog', 'board': 'mina-runtime-ops'},
    }


def _make_healthy_overview(active_boards: list[str] | None = None) -> dict:
    boards = active_boards or ['hermes']
    return {
        'summary': {
            'active_count': len(boards),
            'active_boards': boards,
            'dispatch_candidates': [],
            'refill_candidates': [],
            'closure_candidates': [],
            'latent_intake': {'top_todos': [], 'top_contexts': []},
            'recommended_next_action': {
                'action': 'healthy-noop',
                'board': boards[0],
                'reason': 'at least one board already has active work',
            },
        }
    }


def test_signature_stable_when_quarantine_count_fluctuates():
    """Quarantine count changes must NOT reset the debounce streak."""
    module = _load_module()

    classification = _make_classification()
    overview_low = _make_refill_overview(['mina-runtime-ops'])
    overview_high = _make_refill_overview(['mina-runtime-ops'])
    # bump quarantined — used to be included in the full list; should be ignored now
    overview_high['summary']['refill_candidates'][0]['quarantined'] = 999

    sig_low = module._signature(classification, overview_low)
    sig_high = module._signature(classification, overview_high)
    assert sig_low == sig_high, (
        '_signature changed when only quarantine count differed — this breaks debounce'
    )


def test_signature_stable_when_score_fluctuates():
    """Score changes on the same board must NOT reset the debounce streak."""
    module = _load_module()

    classification = _make_classification()
    overview_a = _make_refill_overview(['board-a'], extra_score=0)
    overview_b = _make_refill_overview(['board-a'], extra_score=50)

    assert module._signature(classification, overview_a) == module._signature(classification, overview_b)


def test_signature_changes_when_board_set_changes():
    """Adding/removing a board slug must change the signature."""
    module = _load_module()

    classification = _make_classification()
    overview_one = _make_refill_overview(['board-a'])
    overview_two = _make_refill_overview(['board-a', 'board-b'])

    assert module._signature(classification, overview_one) != module._signature(classification, overview_two)


def test_signature_stable_when_recommended_dynamic_fields_drift():
    """Dynamic recommended fields like latest_summary must NOT change the signature."""
    module = _load_module()

    overview = _make_refill_overview(['mina-runtime-ops'])
    classification_a = {
        'state': 'refill-required',
        'reason': 'no active work',
        'active_boards': [],
        'recommended': {
            'action': 'refill-visible-backlog',
            'board': 'mina-runtime-ops',
            'blocked_task_ids': [],
            'owner_route': {'route': 'operator-remedy-required'},
            'latest_summary': 'version 1 of the summary',
        },
    }
    classification_b = {
        **classification_a,
        'recommended': {
            **classification_a['recommended'],
            'latest_summary': 'version 2 of the summary (different)',
        },
    }

    assert module._signature(classification_a, overview) == module._signature(classification_b, overview)


def test_run_overview_retries_spawn_exhaustion_before_succeeding(monkeypatch):
    module = _load_module()

    attempts: list[list[str]] = []

    def fake_run(command, **kwargs):
        attempts.append(command)
        if len(attempts) < 3:
            raise BlockingIOError(35, "Resource temporarily unavailable")
        return SimpleNamespace(stdout='{"summary": {"active_count": 1}}\n')

    sleeps: list[float] = []
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: sleeps.append(seconds))

    payload = module._run_overview()

    assert payload == {"summary": {"active_count": 1}}
    assert len(attempts) == 3
    assert sleeps == [module.SPAWN_RETRY_BASE_DELAY_SECONDS, module.SPAWN_RETRY_BASE_DELAY_SECONDS * 2]


def test_main_emits_precise_spawn_exhaustion_message_without_raising(monkeypatch, tmp_path, capsys):
    module = _load_module()

    monkeypatch.setattr(module, "LOCK_PATH", tmp_path / "active_autonomy_watchdog.lock")
    monkeypatch.setattr(module, "STATE_PATH", tmp_path / "active_autonomy_watchdog_state.json")
    monkeypatch.setattr(module, "UNHEALTHY_DEBOUNCE_TICKS", 1)

    def raise_spawn_exhaustion():
        raise BlockingIOError(35, "Resource temporarily unavailable")

    sync_calls: list[tuple[object, object]] = []
    monkeypatch.setattr(module, "_run_overview", raise_spawn_exhaustion)
    monkeypatch.setattr(module, "sync_linear_escalation", lambda classification, overview: sync_calls.append((classification, overview)))

    assert module.main() == 0

    out = capsys.readouterr().out
    assert "active-autonomy degraded: spawn exhaustion (global)" in out
    assert "do not label this SQLite" in out
    assert sync_calls == []

    state = json.loads((tmp_path / "active_autonomy_watchdog_state.json").read_text())
    assert state["last_state"] == module.SPAWN_EXHAUSTED_STATE
    assert state["last_emitted_state"] == module.SPAWN_EXHAUSTED_STATE


def test_main_keeps_recovered_silent_by_default(monkeypatch, tmp_path, capsys):
    module = _load_module()

    monkeypatch.setattr(module, "LOCK_PATH", tmp_path / "active_autonomy_watchdog.lock")
    monkeypatch.setattr(module, "STATE_PATH", tmp_path / "active_autonomy_watchdog_state.json")
    monkeypatch.setattr(module, "UNHEALTHY_DEBOUNCE_TICKS", 1)
    monkeypatch.setattr(module, "HEALTHY_STABLE_TICKS", 2)
    monkeypatch.setattr(module, "EMIT_RECOVERED", False)
    monkeypatch.setattr(module, "sync_linear_escalation", lambda classification, overview: None)

    overviews = iter([
        _make_refill_overview(['mina-runtime-ops']),
        _make_healthy_overview(['hermes']),
        _make_healthy_overview(['hermes']),
    ])
    monkeypatch.setattr(module, "_run_overview", lambda: next(overviews))

    assert module.main() == 0
    first_out = capsys.readouterr().out
    assert "active-autonomy alert (global)" in first_out
    assert "refill-required" in first_out

    assert module.main() == 0
    second_out = capsys.readouterr().out
    assert second_out == ""

    assert module.main() == 0
    third_out = capsys.readouterr().out
    assert third_out == ""

    state = json.loads((tmp_path / "active_autonomy_watchdog_state.json").read_text())
    assert state["last_state"] == "healthy-global"
    assert state["last_emitted_state"] == "refill-required"


def test_main_emits_recovered_only_after_healthy_stability_when_enabled(monkeypatch, tmp_path, capsys):
    module = _load_module()

    monkeypatch.setattr(module, "LOCK_PATH", tmp_path / "active_autonomy_watchdog.lock")
    monkeypatch.setattr(module, "STATE_PATH", tmp_path / "active_autonomy_watchdog_state.json")
    monkeypatch.setattr(module, "UNHEALTHY_DEBOUNCE_TICKS", 1)
    monkeypatch.setattr(module, "HEALTHY_STABLE_TICKS", 2)
    monkeypatch.setattr(module, "EMIT_RECOVERED", True)
    monkeypatch.setattr(module, "sync_linear_escalation", lambda classification, overview: None)

    overviews = iter([
        _make_refill_overview(['mina-runtime-ops']),
        _make_healthy_overview(['hermes']),
        _make_healthy_overview(['hermes']),
    ])
    monkeypatch.setattr(module, "_run_overview", lambda: next(overviews))

    assert module.main() == 0
    first_out = capsys.readouterr().out
    assert "active-autonomy alert (global)" in first_out
    assert "refill-required" in first_out

    assert module.main() == 0
    second_out = capsys.readouterr().out
    assert second_out == ""

    assert module.main() == 0
    third_out = capsys.readouterr().out
    assert "active-autonomy recovered globally" in third_out
    assert "active_boards: hermes" in third_out

    state = json.loads((tmp_path / "active_autonomy_watchdog_state.json").read_text())
    assert state["last_state"] == "healthy-global"
    assert state["last_emitted_state"] == "healthy-global"
