from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import argparse
import json


BASE_STATES = {
    "live",
    "stalled",
    "probe_blind",
    "zombie_active",
    "completed",
    "cleared",
}

ACTION_CLASSES = {
    "continue",
    "reprobe",
    "clear_active",
    "quarantine_hold",
    "reclaim_candidate",
    "reopen_candidate",
    "mirror_resync_only",
}


@dataclass(slots=True)
class Policy:
    live_receipt_freshness_seconds: int = 120
    probe_timeout_seconds: int = 30
    max_consecutive_blind_probes: int = 3
    stale_active_grace_seconds: int = 300


@dataclass(slots=True)
class ClassificationResult:
    run_id: str | None
    task_id: str | None
    base_state: str
    is_quarantined: bool
    quarantine_reason_code: str | None
    reason_code: str
    suggested_action_class: str
    projection_mismatch: bool
    evaluated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def maybe_load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    return load_json(path)


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def get_in(obj: dict[str, Any] | None, *path: str, default: Any = None) -> Any:
    cur: Any = obj
    for key in path:
        if not isinstance(cur, dict):
            return default
        if key not in cur:
            return default
        cur = cur[key]
    return cur


def has_active_claim(active_run: dict[str, Any] | None) -> bool:
    return bool(get_in(active_run, "run_id") and get_in(active_run, "task_id"))


def is_completed(
    active_run: dict[str, Any] | None,
    latest_live_receipt: dict[str, Any] | None,
) -> bool:
    return bool(
        get_in(active_run, "status") == "completed"
        or get_in(latest_live_receipt, "kind") == "completion"
        or get_in(latest_live_receipt, "runtime_state") == "completed"
    )


def receipt_is_fresh(
    latest_live_receipt: dict[str, Any] | None,
    now: datetime,
    policy: Policy,
) -> bool:
    receipt_kind = get_in(latest_live_receipt, "kind")
    if receipt_kind not in {"heartbeat", "live", "receipt"}:
        return False
    emitted_at = parse_dt(get_in(latest_live_receipt, "emitted_at"))
    if emitted_at is None:
        return False
    age = (now - emitted_at).total_seconds()
    return age <= policy.live_receipt_freshness_seconds


def probe_result(
    probe_snapshot: dict[str, Any] | None,
    active_run: dict[str, Any] | None,
) -> str | None:
    explicit = get_in(probe_snapshot, "result")
    if explicit is not None:
        return explicit
    return get_in(active_run, "probe", "last_probe_result")


def probe_is_ok(probe_snapshot: dict[str, Any] | None, active_run: dict[str, Any] | None) -> bool:
    return probe_result(probe_snapshot, active_run) == "ok"


def probe_is_inconclusive(
    probe_snapshot: dict[str, Any] | None,
    active_run: dict[str, Any] | None,
) -> bool:
    return probe_result(probe_snapshot, active_run) in {None, "blind", "timeout"}


def probe_is_failed(
    probe_snapshot: dict[str, Any] | None,
    active_run: dict[str, Any] | None,
) -> bool:
    return probe_result(probe_snapshot, active_run) == "failed"


def owner_is_valid(
    owner_snapshot: dict[str, Any] | None,
    active_run: dict[str, Any] | None,
) -> bool:
    explicit = get_in(owner_snapshot, "valid")
    if explicit is True:
        return True
    if explicit is False:
        return False
    return bool(get_in(active_run, "owner", "pid") and get_in(active_run, "owner", "process_start_time") is not None)


def is_quarantined(
    active_run: dict[str, Any] | None,
    latest_live_receipt: dict[str, Any] | None,
) -> bool:
    return bool(
        get_in(active_run, "quarantine", "is_quarantined") is True
        or (
            get_in(latest_live_receipt, "kind") == "quarantine"
            and get_in(latest_live_receipt, "quarantine", "entered") is True
        )
    )


def quarantine_reason(
    active_run: dict[str, Any] | None,
    latest_live_receipt: dict[str, Any] | None,
) -> str | None:
    return get_in(active_run, "quarantine", "reason_code") or get_in(
        latest_live_receipt, "quarantine", "reason_code"
    )


def projection_still_claims_active(
    board_snapshot: dict[str, Any] | None,
    mirror_snapshot: dict[str, Any] | None,
) -> bool:
    return bool(get_in(board_snapshot, "claims_active") or get_in(mirror_snapshot, "claims_active"))


def projection_mismatch(
    board_snapshot: dict[str, Any] | None,
    mirror_snapshot: dict[str, Any] | None,
    base_state: str,
) -> bool:
    if board_snapshot is None and mirror_snapshot is None:
        return False
    active_truth = base_state in {"live", "stalled", "probe_blind", "zombie_active"}
    return active_truth != projection_still_claims_active(board_snapshot, mirror_snapshot)


def resolve_action_class(
    *,
    base_state: str,
    is_quarantined_flag: bool,
    projection_mismatch_flag: bool,
    valid_owner: bool,
    probe_ok_flag: bool,
    probe_inconclusive_flag: bool,
    probe_failed_flag: bool,
) -> str:
    del valid_owner, probe_ok_flag, probe_inconclusive_flag, probe_failed_flag
    if base_state in {"live", "completed"}:
        return "mirror_resync_only" if projection_mismatch_flag else "continue"
    if base_state in {"stalled", "probe_blind"}:
        return "quarantine_hold" if is_quarantined_flag else "reprobe"
    if base_state == "zombie_active":
        return "clear_active"
    if base_state == "cleared":
        return "mirror_resync_only" if projection_mismatch_flag else "continue"
    return "reprobe"


def classify_watchdog(
    *,
    active_run: dict[str, Any] | None,
    latest_live_receipt: dict[str, Any] | None,
    probe_snapshot: dict[str, Any] | None,
    owner_snapshot: dict[str, Any] | None,
    board_snapshot: dict[str, Any] | None,
    mirror_snapshot: dict[str, Any] | None,
    policy: Policy,
    now: datetime,
) -> ClassificationResult:
    run_id = get_in(active_run, "run_id")
    task_id = get_in(active_run, "task_id")

    if not has_active_claim(active_run):
        proj = projection_still_claims_active(board_snapshot, mirror_snapshot)
        return ClassificationResult(
            run_id=run_id,
            task_id=task_id,
            base_state="cleared",
            is_quarantined=False,
            quarantine_reason_code=None,
            reason_code="no_active_claim",
            suggested_action_class="mirror_resync_only" if proj else "continue",
            projection_mismatch=proj,
            evaluated_at=now.isoformat(),
        )

    if is_completed(active_run, latest_live_receipt):
        proj = projection_mismatch(board_snapshot, mirror_snapshot, "completed")
        return ClassificationResult(
            run_id=run_id,
            task_id=task_id,
            base_state="completed",
            is_quarantined=is_quarantined(active_run, latest_live_receipt),
            quarantine_reason_code=quarantine_reason(active_run, latest_live_receipt),
            reason_code="explicit_completion_evidence",
            suggested_action_class="mirror_resync_only" if proj else "continue",
            projection_mismatch=proj,
            evaluated_at=now.isoformat(),
        )

    fresh_receipt = receipt_is_fresh(latest_live_receipt, now, policy)
    valid_owner = owner_is_valid(owner_snapshot, active_run)
    probe_value = probe_result(probe_snapshot, active_run)
    probe_ok_flag = probe_is_ok(probe_snapshot, active_run)
    probe_inconclusive_flag = probe_is_inconclusive(probe_snapshot, active_run)
    probe_failed_flag = probe_is_failed(probe_snapshot, active_run)

    if fresh_receipt:
        base_state = "live"
        reason_code = "fresh_live_receipt"
    elif probe_value in {"blind", "timeout"}:
        base_state = "probe_blind"
        reason_code = "probe_inconclusive_live_evidence_insufficient"
    elif valid_owner and not probe_failed_flag:
        base_state = "stalled"
        reason_code = "stale_live_receipt_owner_still_valid"
    elif probe_inconclusive_flag:
        base_state = "probe_blind"
        reason_code = "probe_inconclusive_live_evidence_insufficient"
    elif (not valid_owner) and (not fresh_receipt):
        base_state = "zombie_active"
        reason_code = "active_claim_without_live_runtime_evidence"
    else:
        base_state = "probe_blind"
        reason_code = "insufficient_runtime_evidence"

    quarantined = is_quarantined(active_run, latest_live_receipt)
    quarantine_reason_code = quarantine_reason(active_run, latest_live_receipt)
    proj = projection_mismatch(board_snapshot, mirror_snapshot, base_state)
    action = resolve_action_class(
        base_state=base_state,
        is_quarantined_flag=quarantined,
        projection_mismatch_flag=proj,
        valid_owner=valid_owner,
        probe_ok_flag=probe_ok_flag,
        probe_inconclusive_flag=probe_inconclusive_flag,
        probe_failed_flag=probe_failed_flag,
    )
    return ClassificationResult(
        run_id=run_id,
        task_id=task_id,
        base_state=base_state,
        is_quarantined=quarantined,
        quarantine_reason_code=quarantine_reason_code,
        reason_code=reason_code,
        suggested_action_class=action,
        projection_mismatch=proj,
        evaluated_at=now.isoformat(),
    )


def maybe_load_latest_receipt(path: Path) -> dict[str, Any] | None:
    explicit = path / "latest_live_receipt.json"
    if explicit.exists():
        return load_json(explicit)
    candidates = sorted(path.glob("receipt_*.json"))
    if not candidates:
        return None
    return load_json(candidates[-1])


def load_fixture_dir(path: Path) -> dict[str, dict[str, Any] | None]:
    return {
        "active_run": maybe_load_json(path / "active_run.json"),
        "latest_live_receipt": maybe_load_latest_receipt(path),
        "probe_snapshot": maybe_load_json(path / "probe_snapshot.json"),
        "owner_snapshot": maybe_load_json(path / "owner_snapshot.json"),
        "board_snapshot": maybe_load_json(path / "board_snapshot.json"),
        "mirror_snapshot": maybe_load_json(path / "mirror_snapshot.json"),
        "expected": maybe_load_json(path / "expected.json"),
    }


def compare_with_expected(result: ClassificationResult, expected: dict[str, Any] | None) -> list[str]:
    if expected is None:
        return ["expected.json missing"]
    actual = result.to_dict()
    mismatches: list[str] = []
    for key in ("base_state", "is_quarantined", "reason_code"):
        if key in expected and actual.get(key) != expected.get(key):
            mismatches.append(f"{key}: expected={expected.get(key)!r} actual={actual.get(key)!r}")

    expected_action = expected.get("suggested_action_class")
    actual_action = actual.get("suggested_action_class")
    allowed = expected.get("allowed_action_classes") or []
    forbidden = expected.get("forbidden_action_classes") or []

    if expected_action is not None and not allowed and actual_action != expected_action:
        mismatches.append(
            f"suggested_action_class: expected={expected_action!r} actual={actual_action!r}"
        )
    if allowed and actual_action not in allowed:
        mismatches.append(
            f"suggested_action_class {actual_action!r} not in allowed_action_classes={allowed!r}"
        )
    if forbidden and actual_action in forbidden:
        mismatches.append(
            f"suggested_action_class {actual_action!r} is forbidden by forbidden_action_classes={forbidden!r}"
        )
    if "projection_mismatch" in expected and actual.get("projection_mismatch") != expected.get("projection_mismatch"):
        mismatches.append(
            f"projection_mismatch: expected={expected.get('projection_mismatch')!r} actual={actual.get('projection_mismatch')!r}"
        )
    if expected.get("quarantine_reason_code") is not None and actual.get("quarantine_reason_code") != expected.get("quarantine_reason_code"):
        mismatches.append(
            f"quarantine_reason_code: expected={expected.get('quarantine_reason_code')!r} actual={actual.get('quarantine_reason_code')!r}"
        )
    return mismatches


def validate_result_shape(result: ClassificationResult) -> None:
    if result.base_state not in BASE_STATES:
        raise ValueError(f"unexpected base_state: {result.base_state}")
    if result.suggested_action_class not in ACTION_CLASSES:
        raise ValueError(
            f"unexpected suggested_action_class: {result.suggested_action_class}"
        )
    if result.is_quarantined and not result.quarantine_reason_code:
        raise ValueError("quarantine_reason_code required when is_quarantined=true")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prototype Hermes runtime watchdog classifier")
    parser.add_argument("--fixture", type=Path, required=True, help="Fixture directory to classify")
    parser.add_argument("--check", action="store_true", help="Compare against expected.json")
    parser.add_argument("--now", type=str, default=None, help="ISO timestamp override")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    bundle = load_fixture_dir(args.fixture)
    now = parse_dt(args.now) if args.now else datetime.now().astimezone()
    if now is None:
        raise ValueError("invalid --now timestamp")
    result = classify_watchdog(
        active_run=bundle["active_run"],
        latest_live_receipt=bundle["latest_live_receipt"],
        probe_snapshot=bundle["probe_snapshot"],
        owner_snapshot=bundle["owner_snapshot"],
        board_snapshot=bundle["board_snapshot"],
        mirror_snapshot=bundle["mirror_snapshot"],
        policy=Policy(),
        now=now,
    )
    validate_result_shape(result)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    if args.check:
        mismatches = compare_with_expected(result, bundle["expected"])
        if mismatches:
            for mismatch in mismatches:
                print(mismatch)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
