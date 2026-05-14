# Runtime Watchdog Thin Integration Patch Plan

> **For Hermes:** Use test-driven-development for implementation. Keep this patch thin: adapt live Hermes evidence into the prototype classifier; do not redesign Kanban state, scheduler ownership, or dashboard diagnostics in the same change.

**Goal:** Connect the validated prototype runtime classifier to Hermes's live Kanban/runtime surfaces with the smallest plausible production patch, so operators can compute runtime truth from real evidence before taking reclaim/clear/quarantine actions.

**Architecture:** Keep `prototype/classify_runtime_state.py` as the canonical classification core for the first live patch. Add thin adapters that read real run/task evidence from Kanban and process state, project it into the classifier's input shape, and surface a read-only classification result through CLI/diagnostics first. Do **not** let the first patch mutate board state automatically; quarantine/clear/reprobe remain operator-mediated follow-up actions.

**Tech Stack:** Python, Hermes Kanban DB/CLI, process inspection, pytest, existing diagnostics surface.

---

## 1. What is already true in the repo

### Existing live seams

- `tools/kanban_tools.py`
  - worker lifecycle mutations already exist:
    - `kanban_complete`
    - `kanban_block`
    - `kanban_heartbeat`
  - `kanban_heartbeat` already extends claim TTL via `heartbeat_claim()` and records a worker heartbeat via `heartbeat_worker()`.
- `hermes_cli/kanban.py`
  - `heartbeat` CLI exists and routes to `kb.heartbeat_worker(...)`.
  - `diagnostics` CLI exists and already computes board/task distress signals.
- `hermes_cli/kanban_diagnostics.py`
  - diagnostics are explicitly read-only and operator-facing.
  - `compute_task_diagnostics(task, events, runs, ...)` is already the board-health aggregation seam.
- `hermes_cli/kanban_db.py`
  - `tasks.current_run_id` exists.
  - `task_runs` carries run history and claim/runtime fields.
  - `heartbeat_worker`, `latest_run`, `list_events`, `release_stale_claims` already exist.
  - worker env already carries `HERMES_KANBAN_RUN_ID` when a task has a current run.
- `gateway/platforms/api_server.py`
  - run registry already exists in memory:
    - `_active_run_agents`
    - `_active_run_tasks`
  - run lifecycle events already pass through `_set_run_status(...)`.

### New prototype surfaces already built

- `prototype/classify_runtime_state.py`
- `prototype/simulate_watchdog_tick.py`
- `prototype/fixtures/*`
- `prototype/artifacts/expected_classification.schema.json`
- `tests/prototype/test_runtime_classifier.py`

### Consequence

The best next step is **not** inventing another state machine. The leverage seam is: **adapt live evidence into the existing classifier and surface the result read-only**.

---

## 2. Patch shape

### Module

Introduce one new deepened module:

- `hermes_cli/runtime_watchdog.py`

This module owns:
- evidence collection from live Hermes/Kanban surfaces
- projection into classifier input shape
- invocation of `prototype.classify_runtime_state.classify_watchdog`
- formatting of a compact operator-facing result

### Why this seam is the right depth

Without this module, the evidence-massaging logic would leak into:
- `hermes_cli/kanban.py`
- `hermes_cli/kanban_diagnostics.py`
- maybe dashboard/API endpoints later

That would be shallow and duplicate the mapping rules in multiple callers. A dedicated module gives:
- **locality** — all runtime truth assembly lives in one place
- **leverage** — every UI/CLI caller gets the same truth calculation
- **testability** — adapters can be unit-tested separately from the dashboard and CLI

---

## 3. Non-goals for the first live patch

Do **not** do these in the same change:

- automatic `clear_active` mutation
- automatic quarantine writes
- scheduler-triggered reclaim/clear
- dashboard action rewiring
- replacing existing diagnostics rules wholesale
- forcing API-server run memory and Kanban DB into one unified runtime registry
- rewriting prototype classifier into a new production implementation

The first live patch is **classification visibility**, not autonomous recovery.

---

## 4. Target user-visible outcome

After the thin patch, operators can run a command like:

```bash
hermes kanban watchdog <task_id>
```

and get a compact answer like:

```text
task: kb_123
run: 77
base_state: probe_blind
quarantined: yes (repeated_blind_probe)
reason: probe_inconclusive_live_evidence_insufficient
suggested_action: quarantine_hold
projection_mismatch: no
```

Then `hermes kanban diagnostics` and later the dashboard can consume the same module.

---

## 5. Files to touch

### Create

- `hermes_cli/runtime_watchdog.py`
- `tests/kanban/test_runtime_watchdog.py`

### Modify

- `hermes_cli/kanban.py`
  - add `watchdog` subcommand
  - route to new runtime-watchdog module
- `hermes_cli/kanban_diagnostics.py`
  - optionally add one new read-only diagnostic rule that wraps watchdog output for the highest-value states (`zombie_active`, `probe_blind`, maybe `stalled`)
- `prototype/classify_runtime_state.py`
  - minimal stabilization only if live adapter reveals missing input hooks; otherwise leave it alone

### Do not modify in first patch unless adapter proof forces it

- `tools/kanban_tools.py`
- `cron/scheduler.py`
- `gateway/platforms/api_server.py`

Those are tempting, but they cross the trust boundary from read-only visibility into live mutation/ownership semantics.

---

## 6. Live evidence mapping

The live adapter should assemble exactly these classifier inputs.

### 6.1 `active_run`

Source primarily from:
- `hermes_cli.kanban_db.get_task(conn, task_id)`
- `hermes_cli.kanban_db.latest_run(conn, task_id)`

Expected mapping:

```python
active_run = {
    "run_id": str(run.id) if run else None,
    "task_id": task.id,
    "status": task.status,
    "owner": {
        "pid": run.pid,
        "hostname": run.hostname,
        "session_kind": run.session_kind,
        "process_start_time": run.process_started_at,
    },
    "probe": {
        "last_probe_result": ...,   # set by adapter
        "last_probe_detail": ...,   # set by adapter
        "last_probe_at": ...,       # set by adapter
    },
    "quarantine": {
        "is_quarantined": False,    # first live patch: overlay inferred, not persisted
        "reason_code": None,
    },
}
```

If exact field names differ in `Run`, adapt them in one place inside `runtime_watchdog.py`. Do not spread these mappings through callers.

### 6.2 `latest_live_receipt`

First live patch should **not** invent a new receipt file format yet.

Instead, define the temporary live receipt source as:
- latest `heartbeat` event from `kb.list_events(conn, task_id)` for the current run

Map to:

```python
latest_live_receipt = {
    "kind": "heartbeat",
    "runtime_state": "live",
    "emitted_at": <heartbeat event timestamp converted to ISO8601>,
}
```

Important: this is a thin compatibility mapping, not the final receipt architecture. It is enough to make the prototype classifier useful against live board state.

### 6.3 `probe_snapshot`

First live patch should use process and run evidence only.

Probe rules:
- if current run exists and the PID/process identity verifies: `result="ok"`
- if current run exists but PID is missing/dead/mismatched: `result="failed"`
- if current run evidence is incomplete or cannot be inspected safely: `result="blind"`

This gives the classifier a real runtime probe without requiring a new daemon.

### 6.4 `owner_snapshot`

Set from the same process inspection:

```python
owner_snapshot = {
    "valid": <bool>,
    "detail": <short reason>,
}
```

### 6.5 `board_snapshot`

Derived from task projection:

```python
board_snapshot = {
    "claims_active": task.status == "running",
}
```

### 6.6 `mirror_snapshot`

For the first patch, omit it unless an existing second projection already exists. `None` is better than inventing fake mirror truth.

---

## 7. Implementation tasks

### Task 1: Add a runtime-watchdog adapter module

**Objective:** Create one place that loads live task/run/event evidence and returns `ClassificationResult`.

**Files:**
- Create: `hermes_cli/runtime_watchdog.py`
- Read: `hermes_cli/kanban_db.py`
- Reuse: `prototype/classify_runtime_state.py`

**Implementation shape:**

- `collect_watchdog_evidence(conn, task_id) -> dict`
- `classify_task_runtime(conn, task_id, *, now=None, policy=None) -> ClassificationResult`
- `format_watchdog_summary(result, *, task_id, run_id) -> str`

**Notes:**
- keep all evidence-shape translation here
- callers should never know prototype JSON field names
- if the adapter needs timestamp conversion helpers, define them here, not in the CLI command handler

### Task 2: Add a read-only CLI command

**Objective:** Expose runtime truth to operators without changing task state.

**Files:**
- Modify: `hermes_cli/kanban.py`
- Create/Use: `hermes_cli/runtime_watchdog.py`
- Test: `tests/kanban/test_runtime_watchdog.py`

**Command target:**

```bash
hermes kanban watchdog <task_id>
```

Optional flags later, not required for first patch:
- `--json`
- `--now <iso>` for testing/repro

### Task 3: Add unit tests for live-evidence adaptation

**Objective:** Prove the adapter maps Kanban evidence into the same classification truth as the prototype fixtures.

**Files:**
- Create: `tests/kanban/test_runtime_watchdog.py`

**Minimum cases:**
- running task + fresh heartbeat -> `live`
- running task + stale heartbeat + valid owner -> `stalled`
- running task + no valid owner + failed probe -> `zombie_active`
- running task + blind probe -> `probe_blind`
- no running claim but board says active -> `cleared` + projection mismatch

**Testing approach:**
- keep tests read-only and synthetic
- do not require a real worker process for all cases
- monkeypatch process inspection helper in `runtime_watchdog.py`

### Task 4: Optionally surface watchdog states as diagnostics

**Objective:** Reuse the existing diagnostics seam without replacing it.

**Files:**
- Modify: `hermes_cli/kanban_diagnostics.py`

**Rule shape:**
- one new rule that calls watchdog classification and emits a diagnostic only when:
  - `base_state == zombie_active`
  - `base_state == probe_blind`
  - `base_state == stalled` and age crosses threshold

**Why optional:**
- CLI visibility is the higher-leverage first move
- diagnostics integration is good, but not required to prove the seam

---

## 8. Exact read-only patch map

### `hermes_cli/runtime_watchdog.py`

Should contain:
- DB reads only
- event inspection only
- process inspection only
- no writes

Recommended helpers:

```python
def _latest_heartbeat_event(events, current_run_id): ...
def _probe_owner(run) -> dict: ...
def _probe_snapshot(run, owner_snapshot) -> dict: ...
def _board_snapshot(task) -> dict: ...
def classify_task_runtime(conn, task_id, *, now=None, policy=None): ...
```

### `hermes_cli/kanban.py`

Add a command handler near the existing diagnostics/heartbeat commands:

```python
def _cmd_watchdog(args: argparse.Namespace) -> int: ...
```

Behavior:
- open DB connection
- call `classify_task_runtime(conn, args.task_id)`
- print either compact text or JSON
- return nonzero only on lookup/probe errors, not on distressed states

### `hermes_cli/kanban_diagnostics.py`

Do not move the existing rules.
Add at most one rule wrapper that translates watchdog output into a `Diagnostic`.

This preserves locality:
- classifier decides runtime truth
- diagnostics decide operator presentation

---

## 9. Process inspection policy

This is the only truly sensitive part of the first live patch.

### Minimum acceptable probe

Use the following order:
1. PID exists?
2. process still alive?
3. process start time matches the run's recorded start time closely enough?
4. optional: command line contains a Hermes worker marker

### Do not do yet

- shell out to `ps` in multiple callers
- scan unrelated processes broadly
- infer truth from task status alone
- auto-kill or auto-reclaim from probe failure

The probe's job is **classification evidence**, not recovery side effects.

---

## 10. Why not wire this into `cron/scheduler.py` first

`cron/scheduler.py` is a tempting host for a watchdog tick, but it is the wrong first seam.

Problem:
- scheduler is a broad execution kernel
- watchdog truth is specifically about Kanban runtime state
- wiring the classifier there first would mix board truth with generic cron orchestration too early

Better sequence:
1. CLI read-only truth via Kanban seam
2. diagnostics/dashboard reuse the same module
3. only then consider autonomous scheduler-based polling if operators want it

This preserves locality and keeps the trust boundary narrow.

---

## 11. Verification plan

### Must pass before any write-capable follow-up

#### CLI truth checks

```bash
pytest -n 0 tests/prototype/test_runtime_classifier.py -q
pytest -n 0 tests/kanban/test_runtime_watchdog.py -q
```

#### Manual smoke

```bash
hermes kanban watchdog <task_id>
hermes kanban diagnostics --task <task_id>
```

#### Acceptance criteria

- same task/run evidence yields the same classification across repeated reads
- `watchdog` command never mutates task state
- `zombie_active` requires real missing/invalid owner evidence, not just stale status
- `probe_blind` remains distinguishable from `zombie_active`
- diagnostics wrapper, if added, auto-clears when underlying evidence clears

---

## 12. Follow-up after this thin patch

Only after the read-only seam is stable should Hermes consider:

1. persisted live receipt artifacts
2. quarantine overlay persistence
3. operator buttons for `clear_active` / `reprobe`
4. scheduler-driven background watchdog ticks
5. dashboard badges and filters

That is the correct layering:
- **classify first**
- **surface second**
- **mutate third**

---

## 13. Recommended next execution step

If implementing this plan now, the single best first code change is:

- create `hermes_cli/runtime_watchdog.py`
- expose `hermes kanban watchdog <task_id>`
- stop there

That one patch gives real operator leverage with minimal blast radius.