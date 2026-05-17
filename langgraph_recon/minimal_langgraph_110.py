"""
Minimal LangGraph 1.1 harness prototype.
Verifies: compile, checkpoint, interrupt, custom streaming, state graph.
Install: uv pip install langgraph==1.1.0 langchain-core
"""
import asyncio
from typing import Annotated, Any
import operator
from typing_extensions import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt, Command
from langgraph.config import get_stream_writer


# --- State ---
class HarnessState(TypedDict):
    messages: Annotated[list[dict], operator.add]
    step_count: int
    approved: bool


# --- Nodes ---
def step_a(state: HarnessState) -> dict:
    writer = get_stream_writer()
    writer({"stage": "step_a", "step": state.get("step_count", 0)})
    return {
        "messages": [{"role": "assistant", "content": "step_a done"}],
        "step_count": state.get("step_count", 0) + 1,
    }


def human_gate(state: HarnessState) -> dict:
    """Interrupt for human approval; resumes with Command(resume=...)."""
    writer = get_stream_writer()
    writer({"stage": "human_gate", "waiting": True})
    # 1.1 interrupt primitive: raises Interrupt inside the loop
    value = interrupt({
        "question": "Approve to proceed?",
        "context": state["messages"][-1]["content"] if state["messages"] else "",
    })
    return {
        "messages": [{"role": "user", "content": str(value)}],
        "approved": bool(value),
    }


def step_b(state: HarnessState) -> dict:
    writer = get_stream_writer()
    writer({"stage": "step_b", "approved": state.get("approved", False)})
    return {
        "messages": [{"role": "assistant", "content": "step_b done"}],
        "step_count": state.get("step_count", 0) + 1,
    }


# --- Graph ---
builder = StateGraph(HarnessState)
builder.add_node("step_a", step_a)
builder.add_node("human_gate", human_gate)
builder.add_node("step_b", step_b)
builder.add_edge(START, "step_a")
builder.add_edge("step_a", "human_gate")
builder.add_edge("human_gate", "step_b")
builder.add_edge("step_b", END)

# Compile with in-memory checkpointing (swap for real backend in production)
checkpointer = InMemorySaver()
graph = builder.compile(checkpointer=checkpointer)


# --- Run ---
def run_harness():
    thread_id = "harness-thread-1"
    config = {"configurable": {"thread_id": thread_id}}

    # 1) Initial run up to interrupt
    print("=== START ===")
    for chunk in graph.stream(
        {"messages": [{"role": "user", "content": "go"}], "step_count": 0, "approved": False},
        config,
        stream_mode=["updates", "custom"],  # 1.1: list of stream modes
    ):
        print(chunk)

    # 2) Resume from interrupt with a Command
    print("=== RESUME ===")
    for chunk in graph.stream(
        Command(resume=True),  # 1.1: resume via Command, not raw dict
        config,
        stream_mode=["updates", "custom"],
    ):
        print(chunk)

    # 3) Verify state continuity
    state = graph.get_state(config)
    print("=== FINAL STATE ===")
    print(state)


if __name__ == "__main__":
    run_harness()
