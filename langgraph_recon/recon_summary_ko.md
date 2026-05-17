# LangGraph 1.1 Harness Recon (요약)

## 1. Changed Surface Relevant to Harness Primitives

| Area | 1.1 Delta |
|------|-----------|
| **Checkpointing** | Checkpointer interface 3.0. `InMemorySaver` context managers return self. SQLite/Postgres checkpointer packages bumped (3.x). Compile-time validation of checkpointer type added. |
| **Interrupt** | New `interrupt(...)` primitive + `Command(resume=...)` to resume. `interrupt` stream mode values fixed. Sequential interrupt handling hardened with functional API. Time-travel resume to interrupt node fixed. |
| **Streaming** | Multi-mode list supported: `stream_mode=["updates","custom","checkpoints","tasks","debug"]`. `get_stream_writer()` for custom events inside nodes. Stream transformer infra added (v2 projections, DeltaChannel). `stream_events(version='v3')`. |
| **State/Reducers** | `Overwrite` sentinel to bypass reducer on a key. `set_node_defaults()` on `StateGraph`. Node-level error handlers added. `StateGraph` builder stays same; compile required before invoke/stream. |
| **Store** | `InMemoryStore` for cross-thread memory. Runtime injection into nodes (`Runtime[Context]`, `ToolRuntime`). SDK store auth improved (default-deny pattern docstrings). |
| **Trust / Auth** | SDK sentinel to skip auto-loading API key. SDK auth default-deny docstrings. Encrypted checkpoint serialization via `LANGGRAPH_AES_KEY`. |
| **Tooling** | Tool node injection improvements + dynamic tool calling via `tool` override. `ToolCallRequest` deprecates `setattr`. |

## 2. Exact Constructs/APIs Mina Should Track

```python
from langgraph.graph import StateGraph, START, END, MessagesState
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt, Command
from langgraph.config import get_stream_writer

# Compile with checkpointer
graph = builder.compile(checkpointer=InMemorySaver())

# Interrupt + resume
value = interrupt({"question": "Approve?", "context": ...})
graph.stream(Command(resume=True), config, stream_mode=["updates","custom"])

# Cross-thread store
from langgraph.store.memory import InMemoryStore
from langgraph.runtime import Runtime
builder = StateGraph(MessagesState, context_schema=Context)
```

## 3. Migration / Trust-Boundary Risks for Hermes + Cortex

- **1.0 → 1.1** is additive: interrupt primitive + Command resume are new, not breaking old `invoke()` flows.
- **Risk**: `stream_mode` now accepts a list; passing a string still works but list behavior is the intended 1.1 surface.
- **Risk**: `InMemorySaver` is dev-only. Production harness must swap to SQLite/Postgres checkpointer or self-managed store.
- **Risk**: `interrupt` requires `thread_id` + checkpointer; missing either = silent non-resumable behavior.
- **Risk**: `get_stream_writer()` unsupported on Python `<3.11` for async.
- **Risk**: SDK auth moved toward default-deny; if Hermes wraps LangGraph Server, auth integration must align.
- **No deprecation of core primitives**: `StateGraph`, `.compile()`, `invoke/stream/astream` stable.

## 4. Smallest Prototype to Run Next

File: `minimal_langgraph_110.py` (workspace: `langgraph_recon/`)
- Steps: A → human_gate (interrupt) → B
- Verifies: compile, checkpoint, custom stream, interrupt, Command resume, state continuity.
- Passed on installed `langgraph==1.1.0` / `langchain-core==1.4.0`.

Next smallest step: swap `InMemorySaver` → `langgraph-checkpoint-sqlite` and add `InMemoryStore` cross-thread memory read/write.
