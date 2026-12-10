from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    Event,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

_INDEX_HTML = Path(__file__).with_name("index.html")
SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]


class ObservingGateway:
    """Wraps ResilientGateway to emit AG-UI TOOL_CALL_* events without altering solve_case."""

    def __init__(self, inner: Any, queue: asyncio.Queue[Event | None]) -> None:
        self._inner = inner
        self._queue = queue

    async def call(self, tool_name: str, *, case_id: str, **arguments: Any) -> dict[str, Any]:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=call_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))
        evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        summary = {
            "evidence_ref": evidence.get("evidence_ref"),
            "domain": evidence.get("domain"),
            "found": evidence.get("data", {}).get("found", True),
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"tm_{uuid.uuid4().hex[:12]}",
                tool_call_id=call_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: Any) -> Any:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=call_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))
        outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        summary = {
            "ok": outcome.ok,
            "evidence_ref": outcome.evidence.get("evidence_ref") if outcome.evidence else None,
            "domain": outcome.evidence.get("domain") if outcome.evidence else None,
            "found": outcome.evidence.get("data", {}).get("found", True)
            if outcome.evidence
            else False,
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"tm_{uuid.uuid4().hex[:12]}",
                tool_call_id=call_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return outcome


class ObservingTrace:
    """Wraps TraceWriter to emit AG-UI STEP_* and STATE_DELTA events."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[Event | None]) -> None:
        self._inner = inner
        self._queue = queue
        self._active_steps: dict[str, str] = {}

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        ev_type = event.get("event_type")
        actor = event.get("actor")
        target = event.get("target")

        if ev_type == "task_assigned" and target:
            step_name = f"{target}:{event.get('decision_code') or 'TASK'}"
            self._active_steps[str(target)] = step_name
            self._queue.put_nowait(StepStartedEvent(step_name=step_name))
        elif ev_type == "handoff" and actor:
            step_name = self._active_steps.pop(str(actor), f"{actor}:HANDOFF")
            self._queue.put_nowait(StepFinishedEvent(step_name=step_name))

        timeline_item = {
            "event_type": ev_type,
            "actor": actor,
            "target": target,
            "decision_code": event.get("decision_code"),
            "tool_name": event.get("tool_name"),
            "evidence_refs": event.get("evidence_refs", []),
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_item}]
            )
        )
        return event


def answer_followup(question: str, output: dict[str, Any] | None) -> str:
    """Rule-based Q&A strictly from the finalized case output."""
    if not output:
        return "Chưa có kết quả điều tra trong phiên này. Hãy chạy điều tra một case trước."
    q = question.lower()
    assessment = output.get("assessment", {})
    fin = output.get("financial_resolution", {})
    parties = output.get("root_cause_analysis", {}).get("responsible_parties", [])
    refs = output.get("evidence_refs", [])
    conflicts = output.get("data_conflicts", [])

    if any(k in q for k in ("hoàn", "tiền", "bao nhiêu", "refund", "brl")):
        amount = fin.get("recommended_refund_brl", 0.0)
        lines = fin.get("refund_lines", [])
        return (
            f"Đề xuất hoàn {amount} {fin.get('currency', 'BRL')} "
            f"({len(lines)} dòng hoàn: {', '.join(l.get('reason_code', '') for l in lines) or 'không có'})."
        )
    if any(k in q for k in ("ai", "trách nhiệm", "bên nào", "responsible", "seller", "carrier")):
        desc = ", ".join(
            f"{p.get('party_type')} ({p.get('party_id') or 'N/A'})" for p in parties
        )
        return f"Bên chịu trách nhiệm: {desc or 'chưa xác định'}."
    if any(k in q for k in ("bằng chứng", "evidence", "ref")):
        return f"Các evidence_ref đã dùng ({len(refs)}): {', '.join(refs) or 'không có'}."
    if any(k in q for k in ("xung đột", "conflict")):
        if not conflicts:
            return "Không có xung đột nguồn dữ liệu nào được ghi nhận."
        return "; ".join(
            f"{c.get('field')}: chọn {c.get('selected_source')} ({c.get('resolution_code')})"
            for c in conflicts
        )
    return (
        f"Case {output.get('case_id')}: vấn đề chính là {assessment.get('primary_issue')} "
        f"(trạng thái {assessment.get('case_status')}, confidence {assessment.get('confidence')}), "
        f"hoàn {fin.get('recommended_refund_brl', 0.0)} {fin.get('currency', 'BRL')}."
    )


async def run_investigation_stream(
    run_input: RunAgentInput,
    *,
    root: Path,
    thread_outputs: dict[str, dict[str, Any]],
    solver: SolverFn = solve_case,
    gateway_factory: Callable[[], AsyncIterator[Any]] | None = None,
) -> AsyncIterator[Event]:
    """Yield AG-UI events for either live investigation or follow-up chat."""
    thread_id = run_input.thread_id
    run_id = run_input.run_id
    props = run_input.forwarded_props or {}
    mode = props.get("mode", "investigate")

    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)

    if mode == "chat":
        question = ""
        for msg in reversed(run_input.messages or []):
            content = getattr(msg, "content", None)
            if isinstance(content, str) and content.strip():
                question = content.strip()
                break
        reply = answer_followup(question, thread_outputs.get(thread_id))
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        yield TextMessageStartEvent(message_id=msg_id, role="assistant")
        yield TextMessageContentEvent(message_id=msg_id, delta=reply)
        yield TextMessageEndEvent(message_id=msg_id)
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
        return

    case_id = str(props.get("case_id", "")).strip()
    if not case_id:
        yield RunErrorEvent(message="Thiếu case_id trong forwardedProps", code="MISSING_CASE_ID")
        return

    try:
        case_set = load_case_set(root)
        if case_id not in case_set.cases:
            yield RunErrorEvent(message=f"Không tìm thấy case {case_id}", code="CASE_NOT_FOUND")
            return
        case = case_set.cases[case_id]
        contracts = Contracts(root / "contracts" / "schemas")
        trace_path = root / "traces" / "agui-trace.jsonl"
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        base_trace = TraceWriter(trace_path, contracts)

        yield StateSnapshotEvent(
            snapshot={"status": "running", "case_id": case_id, "timeline": [], "output": None}
        )

        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        obs_trace = ObservingTrace(base_trace, queue)

        async def _execute() -> dict[str, Any]:
            if gateway_factory is not None:
                async with gateway_factory() as raw_gw:
                    obs_gw = ObservingGateway(raw_gw, queue)
                    return await solver(case, obs_gw, obs_trace)
            settings = Settings.load(root)
            async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as raw:
                resilient = ResilientGateway(raw)
                obs_gw = ObservingGateway(resilient, queue)
                return await solver(case, obs_gw, obs_trace)

        task = asyncio.create_task(_execute())

        def _on_done(_t: asyncio.Task[dict[str, Any]]) -> None:
            queue.put_nowait(None)

        task.add_done_callback(_on_done)

        while True:
            ev = await queue.get()
            if ev is None:
                break
            yield ev

        output = await task
        thread_outputs[thread_id] = output

        yield StateDeltaEvent(
            delta=[
                {"op": "replace", "path": "/output", "value": output},
                {"op": "replace", "path": "/status", "value": "done"},
            ]
        )

        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        summary = answer_followup("tóm tắt", output)
        yield TextMessageStartEvent(message_id=msg_id, role="assistant")
        yield TextMessageContentEvent(message_id=msg_id, delta=summary)
        yield TextMessageEndEvent(message_id=msg_id)
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
    except Exception as exc:
        yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}", code="SOLVER_ERROR")


def create_app(root: Path | None = None) -> Starlette:
    repo_root = (root or Path.cwd()).resolve()
    thread_outputs: dict[str, dict[str, Any]] = {}
    encoder = EventEncoder()

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(_INDEX_HTML.read_text(encoding="utf-8"))

    async def agui_run(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)

        async def sse_gen() -> AsyncIterator[bytes]:
            async for event in run_investigation_stream(
                run_input, root=repo_root, thread_outputs=thread_outputs
            ):
                yield encoder.encode(event).encode("utf-8")

        return StreamingResponse(sse_gen(), media_type=encoder.get_content_type())

    return Starlette(routes=[Route("/", index), Route("/agui/run", agui_run, methods=["POST"])])
