from __future__ import annotations

import copy
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import EventType, RunAgentInput, UserMessage

from advanced.ag_ui.app import run_investigation_stream
from student_agent.resilience import ResilientGateway


class _FakeEvidenceSource:
    async def list_tools(self) -> list[str]:
        return [
            "get_order",
            "get_order_items",
            "get_payments",
            "get_shipment",
            "get_refunds",
            "get_policy",
        ]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        del case_id, arguments
        if tool_name == "get_order":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_11111111111111111111111111",
                "result_hash": "sha256:01",
                "domain": "order",
                "data": {
                    "order_id": "ord_1",
                    "order_status": "canceled",
                    "found": True,
                },
            }
        if tool_name == "get_payments":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_22222222222222222222222222",
                "result_hash": "sha256:02",
                "domain": "payment",
                "data": {
                    "order_id": "ord_1",
                    "found": True,
                    "payments": [
                        {
                            "payment_reference": "pay_1",
                            "authorization_id": "auth_1",
                            "payment_value": 56.47,
                            "status": "captured",
                        }
                    ],
                },
            }
        if tool_name == "get_policy":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_33333333333333333333333333",
                "result_hash": "sha256:03",
                "domain": "policy",
                "data": {"topic": "refund"},
            }
        raise AssertionError(f"Unexpected tool: {tool_name}")


def _apply_patch(state: dict[str, Any], delta: list[Any]) -> None:
    for op in delta:
        kind = op.op if hasattr(op, "op") else op["op"]
        path = op.path if hasattr(op, "path") else op["path"]
        value = op.value if hasattr(op, "value") else op["value"]
        if kind == "add" and path == "/timeline/-":
            state["timeline"].append(value)
        elif kind == "replace":
            key = path.lstrip("/")
            state[key] = value


@pytest.mark.anyio
async def test_agui_event_order_state_patch_and_followup(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    # Copy case-set.json & contracts into tmp_path or point to repo_root?
    # Point to repo_root for case-set.json & contracts, and redirect traces by running in repo_root
    # Wait: let's use repo_root since agui-trace.jsonl is separate from trace.jsonl!
    thread_outputs: dict[str, dict[str, Any]] = {}

    @asynccontextmanager
    async def gw_factory():
        yield ResilientGateway(_FakeEvidenceSource())

    run_input = RunAgentInput(
        thread_id="t_test_1",
        run_id="r_test_1",
        state={},
        messages=[],
        tools=[],
        context=[],
        forwarded_props={"mode": "investigate", "case_id": "L3A_MOCK_001"},
    )

    events = [
        ev
        async for ev in run_investigation_stream(
            run_input,
            root=repo_root,
            thread_outputs=thread_outputs,
            gateway_factory=gw_factory,
        )
    ]

    # 1. Ordering rules: RUN_STARTED first, RUN_FINISHED last.
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_FINISHED

    # Every toolCallId has START -> ARGS -> END -> RESULT.
    tool_seq: dict[str, list[EventType]] = {}
    for ev in events:
        if ev.type in (
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        ):
            tool_seq.setdefault(ev.tool_call_id, []).append(ev.type)
    assert len(tool_seq) == 3
    for seq in tool_seq.values():
        assert seq == [
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        ]

    # STEP_STARTED and STEP_FINISHED match stepName.
    started_steps = [ev.step_name for ev in events if ev.type == EventType.STEP_STARTED]
    finished_steps = [ev.step_name for ev in events if ev.type == EventType.STEP_FINISHED]
    assert started_steps == finished_steps and len(started_steps) >= 3

    # TEXT_MESSAGE_START -> CONTENT+ -> END share messageId.
    msg_seq: dict[str, list[EventType]] = {}
    for ev in events:
        if ev.type in (
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
        ):
            msg_seq.setdefault(ev.message_id, []).append(ev.type)
    assert len(msg_seq) == 1
    for seq in msg_seq.values():
        assert seq[0] == EventType.TEXT_MESSAGE_START
        assert seq[-1] == EventType.TEXT_MESSAGE_END
        assert all(t == EventType.TEXT_MESSAGE_CONTENT for t in seq[1:-1])

    # 2. STATE_SNAPSHOT + STATE_DELTA reconstruction.
    state: dict[str, Any] = {}
    for ev in events:
        if ev.type == EventType.STATE_SNAPSHOT:
            state = copy.deepcopy(ev.snapshot)
        elif ev.type == EventType.STATE_DELTA:
            _apply_patch(state, ev.delta)

    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    timeline_types = {item["event_type"] for item in state["timeline"]}
    assert {
        "task_assigned",
        "tool_result_consumed",
        "handoff",
        "policy_decided",
        "verification_completed",
    }.issubset(timeline_types)

    # 3. Follow-up question in the same threadId answered from output.
    chat_input = RunAgentInput(
        thread_id="t_test_1",
        run_id="r_chat_1",
        state=state,
        messages=[UserMessage(id="u_1", content="hoàn bao nhiêu?")],
        tools=[],
        context=[],
        forwarded_props={"mode": "chat"},
    )
    chat_events = [
        ev
        async for ev in run_investigation_stream(
            chat_input, root=repo_root, thread_outputs=thread_outputs
        )
    ]
    assert chat_events[0].type == EventType.RUN_STARTED
    assert chat_events[-1].type == EventType.RUN_FINISHED
    reply_text = "".join(
        ev.delta for ev in chat_events if ev.type == EventType.TEXT_MESSAGE_CONTENT
    )
    assert "56.47" in reply_text
    assert "BRL" in reply_text


@pytest.mark.anyio
async def test_agui_solver_error_emits_run_error() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    thread_outputs: dict[str, dict[str, Any]] = {}

    async def broken_solver(case: dict[str, Any], gw: Any, trace: Any) -> dict[str, Any]:
        del case, gw, trace
        raise NotImplementedError("solver not ready")

    @asynccontextmanager
    async def gw_factory():
        yield ResilientGateway(_FakeEvidenceSource())

    run_input = RunAgentInput(
        thread_id="t_err_1",
        run_id="r_err_1",
        state={},
        messages=[],
        tools=[],
        context=[],
        forwarded_props={"mode": "investigate", "case_id": "L3A_MOCK_001"},
    )
    events = [
        ev
        async for ev in run_investigation_stream(
            run_input,
            root=repo_root,
            thread_outputs=thread_outputs,
            solver=broken_solver,
            gateway_factory=gw_factory,
        )
    ]
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_ERROR
    assert "NotImplementedError" in events[-1].message
    assert all(ev.type != EventType.RUN_FINISHED for ev in events)
