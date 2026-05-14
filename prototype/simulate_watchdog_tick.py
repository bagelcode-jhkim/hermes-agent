from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import argparse
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prototype.classify_runtime_state import Policy, classify_watchdog, compare_with_expected, load_fixture_dir


DEFAULT_NOW_MAP = {
    "healthy_live": datetime(2026, 5, 13, 16, 1, 0, tzinfo=timezone.utc),
    "stalled_valid_owner": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    "probe_blind": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    "zombie_active": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
    "probe_blind_quarantined": datetime(2026, 5, 13, 16, 2, 0, tzinfo=timezone.utc),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run prototype watchdog classification across a fixture bundle")
    parser.add_argument("--fixture-root", type=Path, default=Path("prototype/fixtures"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fixture_root: Path = args.fixture_root
    names = [name for name in DEFAULT_NOW_MAP if (fixture_root / name).is_dir()]
    passed = 0
    failed = 0

    for name in names:
        bundle = load_fixture_dir(fixture_root / name)
        result = classify_watchdog(
            active_run=bundle["active_run"],
            latest_live_receipt=bundle["latest_live_receipt"],
            probe_snapshot=bundle["probe_snapshot"],
            owner_snapshot=bundle["owner_snapshot"],
            board_snapshot=bundle["board_snapshot"],
            mirror_snapshot=bundle["mirror_snapshot"],
            policy=Policy(live_receipt_freshness_seconds=60),
            now=DEFAULT_NOW_MAP[name],
        )
        mismatches = compare_with_expected(result, bundle["expected"])
        if mismatches:
            failed += 1
            print(f"{name}: FAIL")
            for mismatch in mismatches:
                print(f"  - {mismatch}")
        else:
            passed += 1
            print(f"{name}: PASS")

    print(f"SUMMARY pass={passed} fail={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
