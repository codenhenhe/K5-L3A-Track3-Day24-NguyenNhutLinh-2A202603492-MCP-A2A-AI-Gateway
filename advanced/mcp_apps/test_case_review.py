from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE
from mcp.shared.exceptions import MCPError

from advanced.mcp_apps.server import REVIEW_UI_URI, create_server


def _seed_case(root: Path, case_id: str, *, include_unlinked_ref: bool = False) -> None:
    (root / "outputs").mkdir(parents=True, exist_ok=True)
    (root / "traces").mkdir(parents=True, exist_ok=True)

    linked_ref = "ev_MOCK_11111111111111111111111111"
    unlinked_ref = "ev_MOCK_99999999999999999999999999"
    refs = [linked_ref, unlinked_ref] if include_unlinked_ref else [linked_ref]

    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {
            "primary_issue": "canceled_order_paid",
            "case_status": "action_required",
            "confidence": 0.95,
        },
        "affected_entities": {
            "order_ids": ["ord_1"],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": ["pay_1"],
            "shipment_ids": [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CANCELED_ORDER_CAPTURED", "rank": 1}],
            "responsible_parties": [{"party_type": "platform", "party_id": None}],
        },
        "evidence_refs": refs,
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 56.47,
            "refund_lines": [
                {"reason_code": "CANCELED_ORDER_REFUND", "amount_brl": 56.47, "entity_id": "ord_1"}
            ],
        },
        "resolution_actions": ["ISSUE_FULL_REFUND"],
    }
    (root / "outputs" / f"{case_id}.json").write_text(
        json.dumps(output), encoding="utf-8"
    )

    trace_events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_000000000001",
            "case_id": case_id,
            "event_type": "task_assigned",
            "occurred_at": "2026-12-10T10:00:00Z",
            "actor": "coordinator",
            "target": "order-agent",
            "decision_code": "LOOKUP_ORDER",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_000000000002",
            "case_id": case_id,
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T10:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": [linked_ref],
        },
    ]
    (root / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(ev) for ev in trace_events) + "\n", encoding="utf-8"
    )


@pytest.mark.anyio
async def test_mcp_apps_tools_and_resource(tmp_path: Path) -> None:
    _seed_case(tmp_path, "L3A_MOCK_001")
    server = create_server(tmp_path)

    async with Client(server) as client:
        tools_res = await client.list_tools()
        tools_by_name = {t.name: t for t in tools_res.tools}

        assert "review_case" in tools_by_name
        assert "flag_case" in tools_by_name
        assert "list_cases" in tools_by_name
        assert "list_flagged" in tools_by_name

        assert tools_by_name["review_case"].meta["ui"]["resourceUri"] == REVIEW_UI_URI
        assert tools_by_name["flag_case"].meta["ui"]["visibility"] == ["app"]

        res = await client.read_resource(REVIEW_UI_URI)
        assert res.contents
        item = res.contents[0]
        assert item.mime_type == APP_MIME_TYPE
        assert "textContent" in item.text
        assert "innerHTML" not in item.text


@pytest.mark.anyio
async def test_review_case_detects_unlinked_evidence_and_rejects_traversal(tmp_path: Path) -> None:
    _seed_case(tmp_path, "L3A_MOCK_002", include_unlinked_ref=True)
    server = create_server(tmp_path)

    async with Client(server) as client:
        result = await client.call_tool("review_case", {"case_id": "L3A_MOCK_002"})
        assert not result.is_error
        structured = result.structured_content
        assert structured is not None
        assert structured["unlinked_evidence_count"] == 1
        by_ref = {r["ref"]: r for r in structured["evidence_refs"]}
        assert by_ref["ev_MOCK_11111111111111111111111111"]["linked"] is True
        assert by_ref["ev_MOCK_99999999999999999999999999"]["linked"] is False

        bad = await client.call_tool("review_case", {"case_id": "../secrets"})
        assert bad.is_error


@pytest.mark.anyio
async def test_flag_case_is_idempotent_and_lists_cases(tmp_path: Path) -> None:
    _seed_case(tmp_path, "L3A_MOCK_001")
    server = create_server(tmp_path)

    async with Client(server) as client:
        cases_res = await client.call_tool("list_cases", {})
        assert "L3A_MOCK_001" in cases_res.content[0].text

        await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "HIGH_REFUND_AMOUNT"}
        )
        await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "HIGH_REFUND_AMOUNT"}
        )

        flags_file = tmp_path / "review" / "flags.jsonl"
        lines = [ln for ln in flags_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1

        flagged_res = await client.call_tool("list_flagged", {})
        assert "HIGH_REFUND_AMOUNT" in flagged_res.content[0].text
