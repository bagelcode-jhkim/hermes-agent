#!/usr/bin/env python3
"""Guarded create wrapper for RTK A/B promotion task."""
import subprocess, sys

cmd = [
    "python3", "/Users/joohyunkim/.hermes/scripts/pm_active_autonomy_guarded_create.py",
    "--board", "mina-runtime-ops",
    "--blocker-ids", "t_a117c488",
    "--create",
    "--title", "운영: RTK explicit-prefix A/B 테스트 (OpenClaw/Codex)",
    "--assignee", "ops",
]

body = """## Latent -> Runtime Promotion

**출처:** Cortex todo #3744 `Run RTK explicit-prefix A/B on OpenClaw/Codex lanes`
**우선순위:** P1
**상황:** mina-runtime-ops canonical blocker (t_a117c488) operator-remedy 소진 + same_blocker_recurrence=true로 새 recovery card 생성 억제. 독립적 latent 후보를 프로모션.

**수행 내용:**
- OpenClaw와 Codex 레인에서 RTK explicit-prefix A/B 테스트 실행
- 기존 결과와 비교하여 prefix 전략 유효성 검증

**진입 조건:** 없음 (독립 실행 가능)
**완료 기준:** A/B 결과 artifact + 비교 리포트
"""

# Write body to temp file and use stdin
result = subprocess.run(cmd, input=body, capture_output=True, text=True)
print("STDOUT:", result.stdout)
print("STDERR:", result.stderr)
print("Return code:", result.returncode)