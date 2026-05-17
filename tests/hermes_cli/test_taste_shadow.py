from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from hermes_cli.taste_shadow import cli_main, format_summary, read_taste_shadow_rows, summarize_taste_shadow


def _write_shadow_rows(tmp_path, rows):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    path = logs_dir / "taste_shadow.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def test_summarize_taste_shadow_reports_follow_override_and_coverage(tmp_path):
    _write_shadow_rows(
        tmp_path,
        [
            {
                "timestamp": "2026-05-15T12:00:00+00:00",
                "surface": "decision_card",
                "decision_id": "dq-1",
                "lane": "choice_surface",
                "recommendation": "A",
                "options_before": ["A", "B", "__other__"],
                "options_after": ["A", "B", "__other__"],
                "mode": "shadow",
                "applied": False,
            },
            {
                "timestamp": "2026-05-15T12:01:00+00:00",
                "surface": "decision_card",
                "event": "callback",
                "decision_id": "dq-1",
                "recommendation": "A",
                "user_choice": "A",
                "selected_label": "Ship it",
                "override_against_recommendation": False,
                "mode": "shadow",
                "applied": False,
            },
            {
                "timestamp": "2026-05-15T12:02:00+00:00",
                "surface": "decision_card",
                "decision_id": "dq-2",
                "lane": "choice_surface",
                "recommendation": "B",
                "options_before": ["A", "B", "__other__"],
                "options_after": ["B", "A", "__other__"],
                "mode": "shadow",
                "applied": False,
            },
            {
                "timestamp": "2026-05-15T12:03:00+00:00",
                "surface": "decision_card",
                "event": "callback",
                "decision_id": "dq-2",
                "recommendation": "B",
                "user_choice": "__other__",
                "selected_label": "Other / 직접 입력",
                "override_against_recommendation": True,
                "free_text_reason": "별도 운영 큐로 분리",
                "mode": "shadow",
                "applied": False,
            },
        ],
    )

    rows = read_taste_shadow_rows(home=tmp_path)
    summary = summarize_taste_shadow(rows, path=tmp_path / "logs" / "taste_shadow.jsonl", recent_limit=5)

    assert summary["total_rows"] == 4
    assert summary["surface_counts"] == {"decision_card": 4}
    assert summary["event_counts"] == {"send": 2, "callback": 2}
    assert summary["decision_card"]["sent"] == 2
    assert summary["decision_card"]["callbacks"] == 2
    assert summary["decision_card"]["callback_coverage_pct"] == 100.0
    assert summary["decision_card"]["follows_recommendation"] == 1
    assert summary["decision_card"]["overrides_recommendation"] == 1
    assert summary["decision_card"]["free_text_callbacks"] == 1
    assert summary["decision_card"]["wildcard_send_rows"] == 2
    assert summary["recent_decisions"][0]["decision_id"] == "dq-2"
    assert summary["recent_decisions"][0]["outcome"] == "override"
    assert summary["recent_decisions"][0]["free_text_reason"] == "별도 운영 큐로 분리"
    assert summary["recent_decisions"][1]["decision_id"] == "dq-1"
    assert summary["recent_decisions"][1]["outcome"] == "follow"


def test_cli_main_summary_prints_human_digest(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_shadow_rows(
        tmp_path,
        [
            {
                "timestamp": "2026-05-15T12:00:00+00:00",
                "surface": "decision_card",
                "decision_id": "dq-1",
                "recommendation": "A",
                "options_before": ["A", "B", "__other__"],
                "options_after": ["A", "B", "__other__"],
                "mode": "shadow",
                "applied": False,
            },
            {
                "timestamp": "2026-05-15T12:01:00+00:00",
                "surface": "decision_card",
                "event": "callback",
                "decision_id": "dq-1",
                "recommendation": "A",
                "user_choice": "A",
                "selected_label": "Ship it",
                "override_against_recommendation": False,
                "mode": "shadow",
                "applied": False,
            },
        ],
    )

    rc = cli_main(["summary", "--recent", "3"])

    assert rc == 0
    output = capsys.readouterr().out
    assert "Taste shadow summary" in output
    assert "callback coverage: 1/1 (100.0%)" in output
    assert "recommendation outcomes: follow 1 · override 0 · free-text 0" in output
    assert "dq-1 · follow · reco A -> A" in output


def test_format_summary_handles_missing_log(tmp_path):
    summary = summarize_taste_shadow([], path=tmp_path / "logs" / "taste_shadow.jsonl", recent_limit=5)

    output = format_summary(summary)

    assert "Taste shadow summary" in output
    assert "rows: 0" in output
    assert "No callback activity recorded yet." in output


def test_cmd_taste_shadow_routes_args(monkeypatch):
    import hermes_cli.main as main

    captured = {}

    def fake_cli_main(argv=None):
        captured["argv"] = list(argv or [])
        return 0

    monkeypatch.setitem(sys.modules, "hermes_cli.taste_shadow", SimpleNamespace(cli_main=fake_cli_main))

    with pytest.raises(SystemExit) as exc:
        main.cmd_taste_shadow(
            SimpleNamespace(taste_shadow_action="summary", taste_shadow_args=["--json", "--recent", "7"])
        )

    assert exc.value.code == 0
    assert captured["argv"] == ["summary", "--json", "--recent", "7"]
    assert "taste-shadow" in main._BUILTIN_SUBCOMMANDS
