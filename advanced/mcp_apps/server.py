from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

REVIEW_UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
_HTML_PATH = Path(__file__).with_name("review.html")


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"Invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(f"Invalid reason_code: {reason_code!r}")
    return reason_code


def _load_trace_events(trace_path: Path, case_id: str) -> list[dict[str, Any]]:
    if not trace_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("case_id") == case_id:
            events.append(ev)
    return events


def _load_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for line in flags_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def create_server(root: Path | None = None) -> MCPServer:
    """Create the `case-review` MCP Apps server reading only outputs/ and traces/."""
    repo_root = (root or Path.cwd()).resolve()
    outputs_dir = repo_root / "outputs"
    trace_path = repo_root / "traces" / "trace.jsonl"
    flags_path = repo_root / "review" / "flags.jsonl"

    apps = Apps()
    apps.add_html_resource(
        REVIEW_UI_URI,
        _HTML_PATH.read_text(encoding="utf-8"),
        name="case-review-ui",
        title="Case Review UI",
        description="Interactive human-in-the-loop review panel for Day 24 case outputs.",
        prefers_border=True,
    )

    @apps.tool(
        resource_uri=REVIEW_UI_URI,
        name="review_case",
        title="Review Case",
        description="Inspect a finalized case output, trace timeline, and evidence linkage.",
    )
    def review_case(case_id: str) -> CallToolResult:
        cid = _validate_case_id(case_id)
        out_path = outputs_dir / f"{cid}.json"
        if not out_path.is_file():
            raise ValueError(f"Case output not found: {cid}")
        output = json.loads(out_path.read_text(encoding="utf-8"))
        trace_events = _load_trace_events(trace_path, cid)

        consumed_by: dict[str, list[str]] = {}
        for ev in trace_events:
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor", "unknown"))
                for ref in ev.get("evidence_refs") or []:
                    consumed_by.setdefault(ref, [])
                    if actor not in consumed_by[ref]:
                        consumed_by[ref].append(actor)

        evidence_summary = []
        unlinked_count = 0
        for ref in output.get("evidence_refs") or []:
            agents = consumed_by.get(ref, [])
            linked = len(agents) > 0
            if not linked:
                unlinked_count += 1
            evidence_summary.append({"ref": ref, "agents": agents, "linked": linked})

        timeline = [
            {
                "occurred_at": ev.get("occurred_at"),
                "actor": ev.get("actor"),
                "event_type": ev.get("event_type"),
                "decision_code": ev.get("decision_code"),
                "tool_name": ev.get("tool_name"),
            }
            for ev in trace_events
        ]

        structured: dict[str, Any] = {
            "case_id": cid,
            "assessment": output.get("assessment", {}),
            "financial_resolution": output.get("financial_resolution", {}),
            "responsible_parties": output.get("root_cause_analysis", {}).get(
                "responsible_parties", []
            ),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_refs": evidence_summary,
            "unlinked_evidence_count": unlinked_count,
        }

        assessment = structured["assessment"]
        fin = structured["financial_resolution"]
        text_summary = (
            f"{cid}: issue={assessment.get('primary_issue')}, "
            f"status={assessment.get('case_status')}, "
            f"confidence={assessment.get('confidence')}, "
            f"refund={fin.get('recommended_refund_brl')} BRL, "
            f"unlinked_evidence={unlinked_count}"
        )
        return CallToolResult(
            content=[TextContent(type="text", text=text_summary)],
            structuredContent=structured,
        )

    @apps.tool(
        resource_uri=REVIEW_UI_URI,
        visibility=["app"],
        name="flag_case",
        title="Flag Case",
        description="Flag a case for manual follow-up from the review UI (idempotent).",
    )
    def flag_case(case_id: str, reason_code: str) -> dict[str, Any]:
        cid = _validate_case_id(case_id)
        code = _validate_reason_code(reason_code)
        existing = _load_flags(flags_path)
        for item in existing:
            if item.get("case_id") == cid and item.get("reason_code") == code:
                return {"flagged": True, "duplicate": True, "case_id": cid, "reason_code": code}

        flags_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "case_id": cid,
            "reason_code": code,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        with flags_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {"flagged": True, "duplicate": False, **record}

    server = MCPServer(name="case-review", extensions=[apps])

    @server.tool(description="List available case IDs in outputs/ (up to limit).")
    def list_cases(limit: int = 100) -> list[str]:
        if not outputs_dir.is_dir():
            return []
        return sorted(p.stem for p in outputs_dir.glob("*.json"))[: max(1, min(limit, 500))]

    @server.tool(description="List all flagged cases recorded in review/flags.jsonl.")
    def list_flagged() -> list[dict[str, Any]]:
        return _load_flags(flags_path)

    return server


if __name__ == "__main__":
    create_server().run()
