from __future__ import annotations

import uuid
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.app.db.checkpoints import CheckpointManager


class _RecoveryState(TypedDict):
    question: str
    answer: str
    step_count: int


def _ask_node(state: _RecoveryState) -> dict[str, object]:
    user_reply = interrupt({"prompt": state["question"]})
    return {
        "answer": str(user_reply),
        "step_count": state["step_count"] + 1,
    }


def _finalize_node(state: _RecoveryState) -> dict[str, object]:
    return {
        "step_count": state["step_count"] + 1,
    }


def _build_graph(checkpointer: object) -> object:
    builder = StateGraph(_RecoveryState)
    builder.add_node("ask", _ask_node)
    builder.add_node("finalize", _finalize_node)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


async def test_aiomysql_saver_persists_and_recovers_across_restart() -> None:
    """Verify LangGraph interrupt state survives closing and reopening AIOMySQLSaver."""
    thread_id = f"m0-recovery-{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}

    # Phase 1: Start run, hit interrupt(), then shut down pool completely
    async with CheckpointManager(use_test_db=True) as mgr1:
        ok, detail = await mgr1.health_check()
        assert ok is True
        assert detail == "ok"

        graph1 = _build_graph(mgr1.saver)
        first_result = await graph1.ainvoke(
            {"question": "请选择目的地", "answer": "", "step_count": 0},
            config=config,
        )
        assert "__interrupt__" in first_result

        paused_state = await graph1.aget_state(config)
        assert paused_state.next == ("ask",)

    # Phase 2: Fresh CheckpointManager & pool (simulates API process restart)
    async with CheckpointManager(use_test_db=True) as mgr2:
        graph2 = _build_graph(mgr2.saver)
        recovered_state = await graph2.aget_state(config)
        assert recovered_state.next == ("ask",)
        assert recovered_state.values["question"] == "请选择目的地"

        resumed_result = await graph2.ainvoke(Command(resume="上海虹桥"), config=config)
        assert resumed_result["answer"] == "上海虹桥"
        assert resumed_result["step_count"] == 2

        final_state = await graph2.aget_state(config)
        assert final_state.next == ()
