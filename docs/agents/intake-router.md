# Intake Router

## Scope
Routing contract for Matt-style triage output in the `hermes-agent` repo under Mina/Joohyunkim's multi-surface operating system.

## Why this exists
Matt's `triage` is useful as a front-door classifier.
But `hermes-agent` work does not live in one tracker:
- GitHub = durable repo artifact
- Linear = human-facing control plane
- Hermes Kanban = live execution queue
- Cortex = latent recall

This router tells Mina which surface should become primary after triage.

## v0 seam
Use the safest local seam first:
- helper: `~/.hermes/scripts/mina_triage_router.py`
- no remote mutation
- no Hermes core changes
- emit route verdict + artifact text only

This is deliberate. We want contract stability before broad automation.
Do **not** auto-create GitHub / Linear / Kanban items by default in v0.
The only exception is explicit guarded handoff via `linear_followup_queue.py handoff-source`, where mutation is still router-first and provenance-gated.

## State -> surface defaults

### `ready-for-agent`
Use when objective, DoD, verification path, and safety boundary all exist.

Default route:
- executor = `mina|pm-agent|eng-subagent|research-subagent` -> **Hermes Kanban** primary
- executor = `joohyun` -> **Linear** or **DecisionCard** primary

For repo-facing durable code work:
- GitHub becomes a **secondary durable publish target**
- Kanban stays the **live execution queue**

### `ready-for-human`
Human judgment blocks progress.

Default route:
- durable review / approval / checkpoint -> **Linear**
- narrow judgment packet -> **DecisionCard-style ask**

Do not treat this as agent-ready just because the work is well-specified.
Do not promote into Kanban until the blocking human judgment has been made.

### `needs-info`
Default route:
- **Cortex** blocked/latent capture
- system-side recon first
- ask Joohyunkim only when the missing fact cannot be recovered

### `needs-triage`
Default route:
- **Cortex** or local shaping artifact only
- no execution card yet
- produce a tighter packet first

### `wontfix`
Default route:
- no active queue
- preserve only durable doctrine if the rejection matters later

## Packet fields
Core:
- `title`
- `category`
- `state`
- `executor`

Helpful fields:
- `summary`
- `scope[]`
- `why[]`
- `outcome`
- `dod[]`
- `verify[]`
- `out_of_scope[]`
- `safety_boundary[]`
- `review_questions[]`
- `blocked_followups[]`
- `links[]`
- `repo`
- `repo_path`
- `board_hint`
- `durable`
- `repo_facing`
- `human_board`
- `narrow_decision`
- `cortex_recall`
- `source_key`

Example:
- `~/.hermes/scripts/examples/mina_triage_router.packet.example.json`

## Surface interaction rules

### GitHub
Use when:
- repo-facing durable slice
- bug / feature / doc / ops item tied to code or repo doctrine
- discussion should stay attached to the repo

Rule:
- GitHub is the durable repo artifact.
- GitHub is **not** the live execution queue when worker/review/dependency handling matters.

### Linear
Use when:
- Joohyunkim-facing review / approval / checkpoint / follow-up
- mobile scan value exists
- human control plane should persist across sessions

Rule:
- Runtime subtasks do not belong here by default.

### Hermes Kanban
Use when:
- Mina/PM/worker lanes will actively consume the task
- assignment, retry history, review, dependency, AFK execution matter

Rule:
- Every promoted card should carry a bounded Agent Brief, DoD, verification path, and safety boundary.

### Cortex
Use when:
- latent intake
- blocked follow-up
- compact operational recall

Rule:
- do not mirror every GitHub issue / Linear issue / Kanban row into Cortex.

## Hermes-specific board heuristics
The helper may resolve board slug using:
1. `board_hint`
2. keyword match
3. category fallback

Known board surfaces include:
- `hermes`
- `mina-runtime-ops`
- `mina-memory-context`
- `mina-worker-routing`
- `mina-control-review-ux`
- `mina-external-integrations`
- `mina-research-evals`
- `mina-harness-loop`

Because v0 is read-only, heuristic resolution is acceptable.
If ambiguity remains, override with `board_hint` before promotion.

## Assignee hint doctrine
Assignee hints are advisory only.
The helper may suggest roles like:
- `pm`
- `backend-eng`
- `ops`
- `researcher`
- `analyst`
- `writer`

But v0 should never pretend the hint is canonical truth.

## Operator flow
1. Run Matt `triage` or equivalent shaping pass.
2. Normalize the item into one triage packet JSON.
   - for generic/manual intake: create the packet directly and run `mina_triage_router.py`
   - for existing human follow-up intake: use `python3 ~/.hermes/scripts/linear_followup_queue.py route-source ...` to normalize the Linear follow-up input shape into a triage packet and emit route/bundle output in one step
3. Run:
   - `python3 ~/.hermes/scripts/mina_triage_router.py resolve --input PACKET.json`
4. If the route looks right, render artifacts:
   - `format-kanban`
   - `format-linear`
   - `format-decision`
   - `format-github`
   - or `bundle`
5. Only then promote into the chosen surface.
   - for guarded follow-up front-door behavior: use `python3 ~/.hermes/scripts/linear_followup_queue.py handoff-source ...`
   - this command respects router verdict first and only performs live mutation when the matching guarded gate passes:
     - Linear: primary surface = `linear` + `--apply-linear` + Linear allowlisted `source_kind`
     - Kanban: primary surface = `kanban` + `--apply-kanban` + Kanban allowlisted `source_kind` + resolved board/assignee

## Promotion rule
`ready-for-agent` means the next step is usually:
1. resolve route
2. render Agent Brief
3. manually create/promote into Kanban
4. optionally publish durable GitHub slice
5. optionally create Linear checkpoint

For the existing Linear follow-up intake surface, `handoff-source` acts as a guarded control plane:
- if primary surface = `linear`, it may upsert into Linear only when `--apply-linear` is passed **and** `source_kind` is in the guarded Linear allowlist (default: `telegram_session`)
- if primary surface = `kanban`, it may create a Kanban task only when `--apply-kanban` is passed, `source_kind` is in the guarded Kanban allowlist (default: `telegram_session`), and route resolution produced a board + assignee
- live Kanban create is a dispatch boundary, not just storage: depending on board/assignee, the task may be claimed and started immediately by a worker
- if primary surface = `decision-card`, it emits a human decision packet and stops there
- otherwise it emits artifacts/receipts without live mutation

This repo should not leave agent-ready work floating in GitHub or Linear without an execution surface.

## One-line doctrine
`triage clarifies -> router resolves -> operator promotes -> execution/memory surfaces stay truthful`
