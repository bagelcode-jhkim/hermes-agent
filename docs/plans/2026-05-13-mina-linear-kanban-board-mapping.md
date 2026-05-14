# Mina Linear ↔ Hermes Kanban Board Mapping

> **For Hermes:** Keep Linear as the human control plane and Hermes Kanban as the execution plane. Prefer thin-link contracts and area-level boards over full hierarchy mirroring.

**Goal:** Make Mina work visibly trackable across Linear and Hermes Kanban without paying the operational cost of a full 1:1 mirror of every Linear hierarchy lane.

**Architecture:**
- **Linear** = control plane for hierarchy, prioritization, roadmap, and human review.
- **Hermes Kanban** = execution plane for dispatch, worker runs, receipts, blockers, and closure evidence.
- **Mapping rule** = create durable Kanban boards for active **Area** lanes; keep **Strategy** lanes in Linear until they justify a dedicated execution surface.

---

## 1. Accepted operating model

### 1.1 Control plane vs execution plane

- `Mina / Executive` stays in Linear only.
- `Mina / Strategy / *` stays in Linear by default.
- `Mina / Area / *` gets a corresponding Hermes Kanban board.
- A strategy lane may be promoted into its own Kanban board later if:
  - work spans multiple weeks,
  - there are multiple concurrent subtasks,
  - repeated agent dispatch is expected,
  - or operators need a dedicated runtime/control surface.

### 1.2 Why area-level boards first

This gives the best locality/leverage tradeoff:
- enough separation for routing and visibility,
- low board sprawl,
- clear ownership by execution domain,
- and easy future promotion for especially hot strategy lanes.

---

## 2. Canonical board taxonomy

### 2.1 Verified Linear hierarchy

Verified active Linear projects:
- `Mina / Executive`
- `Mina / Strategy / Token ROI`
- `Mina / Strategy / Self-Evolution`
- `Mina / Strategy / Stability and Recovery`
- `Mina / Strategy / Digital Clone`
- `Mina / Area / Control Surfaces and Review UX`
- `Mina / Area / Memory and Context`
- `Mina / Area / Runtime and Ops`
- `Mina / Area / Worker and Model Routing`
- `Mina / Area / Research and Evals`
- `Mina / Area / External Integrations`

### 2.2 Canonical Hermes Kanban boards

These boards are the default execution surfaces for the Area lanes:

- `mina-runtime-ops`
  - Linear parent: `Mina / Area / Runtime and Ops`
  - Scope: gateway, scheduler, watchdog, recovery, run-state truth, operational guardrails

- `mina-memory-context`
  - Linear parent: `Mina / Area / Memory and Context`
  - Scope: memory stack, retrieval, graph digest, startup packs, continuity shaping

- `mina-worker-routing`
  - Linear parent: `Mina / Area / Worker and Model Routing`
  - Scope: profile routing, model strategy, quota-aware dispatch, worker control

- `mina-control-review-ux`
  - Linear parent: `Mina / Area / Control Surfaces and Review UX`
  - Scope: approval UX, dashboards, observability, reviewer loops, operator-facing controls

- `mina-external-integrations`
  - Linear parent: `Mina / Area / External Integrations`
  - Scope: Linear, Slack, Google Workspace, Telegram, webhooks, external adapters

- `mina-research-evals`
  - Linear parent: `Mina / Area / Research and Evals`
  - Scope: research ingestion, eval harnesses, benchmark loops, synthesis workflows

### 2.3 Existing special-purpose boards that remain valid

These are still useful as bounded workstream boards rather than canonical area boards:
- `mina-closure-loop`
- `mina-harness-loop`
- `mina-aihero-adoption`
- `tailscale-network-cleanup`

Rule:
- **canonical area boards** = durable routing defaults
- **special-purpose boards** = temporary or initiative-scoped execution surfaces

---

## 3. Mapping spec

## 3.1 Project-to-board mapping

Default rule:
- if a Linear issue belongs to an Area project, route it to that Area board.
- if a Linear issue belongs only to a Strategy project, keep it Linear-only first and promote into Kanban only when execution starts.
- if a Linear issue spans multiple areas, choose the board that owns the execution bottleneck and backlink the others.

### 3.2 Issue-to-task contract

Every Linear issue that is promoted into Hermes Kanban should have these fields recorded in its description or a structured comment block:

```text
Hermes Kanban
- board: <kanban_board_slug>
- task: <kanban_task_id>
- status: <triage|todo|ready|running|blocked|done>
- latest_run: <run/session handle if present>
- receipt: <artifact path or URL>
```

Every Hermes Kanban task should carry the reciprocal Linear reference in the task body or task comments:

```text
Linear
- issue_id: <linear_issue_id>
- issue_url: <linear_issue_url>
- project: <linear_project_name>
- strategy_context: <optional strategy lane names>
```

### 3.3 Promotion rule

A Linear issue should be promoted into Hermes Kanban when one or more are true:
- real implementation or investigation begins,
- work needs agent dispatch,
- the task benefits from persistent blocker/runtime visibility,
- subtasks or review loops are likely,
- or closure evidence must be retained.

A Linear issue can remain Linear-only when it is:
- just prioritization,
- just discussion,
- just roadmap shaping,
- or too small to justify execution tracking.

### 3.4 Multi-project issues

If an issue sits under a Strategy lane and an Area lane at the same time:
- use the **Area board** as the execution source of truth,
- keep the Strategy lane as the portfolio lens,
- record the Strategy lane name in task metadata/body for later reporting.

Example:
- Strategy: `Mina / Strategy / Stability and Recovery`
- Area: `Mina / Area / Runtime and Ops`
- Hermes board: `mina-runtime-ops`

---

## 4. Strategy-lane promotion policy

Keep these in Linear by default:
- `Mina / Strategy / Token ROI`
- `Mina / Strategy / Self-Evolution`
- `Mina / Strategy / Stability and Recovery`
- `Mina / Strategy / Digital Clone`

Promote a strategy lane into its own Hermes board only if it becomes an execution hotspot.

Reserved future slugs:
- `mina-strategy-token-roi`
- `mina-strategy-self-evolution`
- `mina-strategy-stability`
- `mina-strategy-digital-clone`

Do **not** create these until there is repeated board-level churn.

---

## 5. Creation status

Verified created boards:
- `mina-runtime-ops`
- `mina-memory-context`
- `mina-worker-routing`
- `mina-control-review-ux`
- `mina-external-integrations`
- `mina-research-evals`

These now exist under `~/.hermes/kanban/boards/<slug>/kanban.db` and are ready for use.

---

## 6. Immediate operator workflow

### 6.1 When creating or triaging a Linear issue

1. decide whether it is strategy-only or execution-bound.
2. if execution-bound, assign the canonical Area board.
3. create or link the Hermes Kanban task.
4. write the bidirectional link block.
5. use Kanban as the execution truth; use Linear as the management/review lens.

### 6.2 When Hermes starts work first

1. create task on the canonical Area board.
2. create or link the Linear issue.
3. add the same reciprocal references.
4. keep runtime notes and receipts in Kanban/artifacts, not only in Linear comments.

---

## 7. Next low-cost integration steps

1. add a tiny helper that prints the canonical board for a given Linear project name.
2. add optional Kanban metadata fields for `linear_issue_id` and `linear_issue_url`.
3. add a small formatter that emits the standard Linear comment block from a task id.
4. later, add webhook or MCP-driven sync only after the manual link contract proves stable.

---

## 8. Decision summary

- Do **not** mirror the whole Linear hierarchy into Kanban.
- Use **Area-level canonical boards** as the execution default.
- Keep **Strategy lanes in Linear** until execution heat justifies promotion.
- Require **bidirectional links** between Linear issues and Kanban tasks.
- Treat Kanban as execution truth and Linear as operator/management visibility.
