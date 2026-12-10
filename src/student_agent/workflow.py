from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ErrorKind, GatewayError, ResilientGateway, idempotency_key
from .trace import TraceWriter


def _parse_dt(value: str | None) -> datetime | None:
    """Parse ISO or space-separated timestamps from Olist / MCP evidence."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def _parse_date(value: str | None) -> date | None:
    dt = _parse_dt(value)
    return dt.date() if dt is not None else None


def _round2(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))


def _detect_intent(message: str) -> str:
    msg = message.lower()
    if any(
        k in msg
        for k in ("haven't received my refund", "where is the refund", "refund for canceled")
    ):
        return "refund_status"
    if any(k in msg for k in ("canceled", "cancelled", "never heard back")):
        return "canceled"
    if any(k in msg for k in ("out of stock", "unavailable")):
        return "unavailable"
    if any(
        k in msg
        for k in (
            "charged twice",
            "double charge",
            "same charge twice",
            "more than one charge",
            "several payments",
            "charged more",
            "does not match",
            "wrong with the payment",
        )
    ):
        return "payment"
    if any(k in msg for k in ("late", "promised date", "never received", "arrived")):
        return "delivery"
    return "general"


class _CaseContext:
    """Tracks evidence refs and emits standardized multi-agent trace events."""

    def __init__(self, case_id: str, gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case_id = case_id
        self.gateway = gateway
        self.trace = trace
        self.consumed: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {}

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    async def call_tool(self, actor: str, tool_name: str, **kwargs: Any) -> dict[str, Any]:
        evidence = await self.gateway.call(tool_name, case_id=self.case_id, **kwargs)
        ref = evidence["evidence_ref"]
        data = evidence["data"]
        if not isinstance(data, dict):
            raise GatewayError(
                ErrorKind.INVALID_RESPONSE, tool_name, "expected object data",
                attempts=1, key=idempotency_key(self.case_id, tool_name, kwargs),
            )
        self.consumed[ref] = (tool_name, kwargs, data)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return evidence

    def policy_decided(self, decision_code: str, ref: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[ref],
        )


def _verify_and_finalize(
    output: dict[str, Any], ctx: _CaseContext
) -> dict[str, Any]:
    """Verifier checks consistency, money totals, evidence ownership, and confidence."""
    cited = _unique(output["evidence_refs"])
    trusted = [ref for ref in cited if ref in ctx.consumed]
    entities: dict[str, set[str]] = {name: set() for name in output["affected_entities"]}
    refund_ids: set[str] = set()
    for ref in trusted:
        tool, arguments, data = ctx.consumed[ref]
        if order_id := arguments.get("order_id"):
            entities["order_ids"].add(order_id)
        if tool == "get_order_items":
            entities["item_ids"].update(
                item["item_id"] for item in data.get("items", []) if item.get("item_id")
            )
            entities["seller_ids"].update(
                item["seller_id"] for item in data.get("items", []) if item.get("seller_id")
            )
        elif tool == "get_payments":
            entities["payment_references"].update(
                entry["payment_reference"] for entry in data.get("payments", [])
                if entry.get("payment_reference")
            )
        elif tool == "get_shipment" and data.get("shipment_id"):
            entities["shipment_ids"].add(data["shipment_id"])
        elif tool == "get_refunds":
            refund_ids.update(
                entry["refund_id"] for entry in data.get("refunds", []) if entry.get("refund_id")
            )

    fin = output["financial_resolution"]
    line_sum = _round2(sum(line["amount_brl"] for line in fin["refund_lines"]))
    refund_entities = entities["order_ids"] | entities["payment_references"] | refund_ids
    assessment = output["assessment"]
    status = assessment["case_status"]
    issue = None
    if trusted != cited or (not trusted and assessment["primary_issue"] != "insufficient_evidence"):
        issue = "INVALID_EVIDENCE_REFS"
    elif any(
        not set(values).issubset(entities[name])
        for name, values in output["affected_entities"].items()
    ) or any(line["entity_id"] not in refund_entities for line in fin["refund_lines"]):
        issue = "UNSUPPORTED_ENTITY"
    elif line_sum != _round2(fin["recommended_refund_brl"]):
        issue = "REFUND_TOTAL_MISMATCH"
    elif (status == "no_action" and line_sum > 0) or (
        status == "action_required" and not output["resolution_actions"]
    ):
        issue = "INCONSISTENT_ACTION"

    if issue:
        output = _build_output(
            case_id=ctx.case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            cause_code=issue,
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=trusted,
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        assessment = output["assessment"]
        fin = output["financial_resolution"]

    if assessment["primary_issue"] == "insufficient_evidence":
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(float(assessment["confidence"]), 0.35)
        fin["recommended_refund_brl"] = 0.0
        fin["refund_lines"] = []

    # Clamp confidence to [0.0, 1.0].
    assessment["confidence"] = max(0.0, min(1.0, round(float(assessment["confidence"]), 2)))

    decision_code = f"DOWNGRADED_{issue}" if issue else "PASS"
    ctx.trace.emit(
        case_id=ctx.case_id,
        event_type="verification_completed",
        actor="verifier",
        decision_code=decision_code[:80],
        evidence_refs=output["evidence_refs"][:20],
    )
    return output


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str] | None = None,
    item_ids: list[str] | None = None,
    seller_ids: list[str] | None = None,
    payment_references: list[str] | None = None,
    shipment_ids: list[str] | None = None,
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]] | None = None,
    recommended_refund_brl: float = 0.0,
    refund_lines: list[dict[str, Any]] | None = None,
    resolution_actions: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": confidence,
        },
        "affected_entities": {
            "order_ids": _unique(order_ids or []),
            "item_ids": _unique(item_ids or []),
            "seller_ids": _unique(seller_ids or []),
            "payment_references": _unique(payment_references or []),
            "shipment_ids": _unique(shipment_ids or []),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _unique(evidence_refs),
        "data_conflicts": data_conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round2(recommended_refund_brl),
            "refund_lines": refund_lines or [],
        },
        "resolution_actions": resolution_actions or [],
    }


async def _handle_payments(
    ctx: _CaseContext,
    case_id: str,
    order_id: str,
    order_ref: str,
    customer_id: str | None,
) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_tool("payment-agent", "get_payments", order_id=order_id)
    pay_data = pay_ev["data"]
    pay_ref = pay_ev["evidence_ref"]
    payments = [p for p in pay_data.get("payments", []) if p.get("status") == "captured"]
    pay_refs = [p["payment_reference"] for p in payments if p.get("payment_reference")]
    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")

    ctx.assign("order-agent", "CHECK_ORDER_ITEMS")
    items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
    items_data = items_ev["data"]
    items_ref = items_ev["evidence_ref"]
    items = items_data.get("items", [])
    item_ids = [it["item_id"] for it in items if it.get("item_id")]
    seller_ids = _unique([it.get("seller_id", "") for it in items])
    ctx.handoff("order-agent", "ITEMS_CHECKED")

    ctx.assign("policy-agent", "GET_PAYMENTS_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="payments")
    pol_ref = pol_ev["evidence_ref"]
    ctx.policy_decided("POLICY_PAYMENTS_APPLIED", pol_ref)
    ctx.handoff("policy-agent", "POLICY_READY")

    if not pay_data.get("found", True) or not payments:
        return _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            cause_code="NO_PAYMENT_RECORDS",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_ref, pay_ref],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    # Check duplicate capture: same authorization_id and same payment_value.
    seen_auth: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in payments:
        auth_id = p.get("authorization_id")
        val = _round2(float(p.get("payment_value", 0.0)))
        if auth_id:
            key = (auth_id, val)
            if key in seen_auth:
                duplicates.append(p)
            else:
                seen_auth[key] = p

    if duplicates:
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE",
                "amount_brl": _round2(float(d["payment_value"])),
                "entity_id": d.get("payment_reference") or order_id,
            }
            for d in duplicates
        ]
        total_dup = _round2(sum(line["amount_brl"] for line in refund_lines))
        return _build_output(
            case_id=case_id,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            cause_code="DUPLICATE_PAYMENT_CAPTURE",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=[order_ref, pay_ref, items_ref, pol_ref],
            recommended_refund_brl=total_dup,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE"],
        )

    total_captured = _round2(sum(float(p.get("payment_value", 0.0)) for p in payments))
    order_total = _round2(
        sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items)
    )

    if items and total_captured > order_total:
        diff = _round2(total_captured - order_total)
        return _build_output(
            case_id=case_id,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.92,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            cause_code="OVERCHARGE_ABOVE_ORDER_TOTAL",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=[order_ref, pay_ref, items_ref, pol_ref],
            recommended_refund_brl=diff,
            refund_lines=[
                {
                    "reason_code": "PAYMENT_OVERCHARGE",
                    "amount_brl": diff,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE"],
        )

    if not items or total_captured < order_total:
        return _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            cause_code="CANNOT_RECONCILE_PAYMENT_TOTAL",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_ref, pay_ref, items_ref, pol_ref],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    if len(payments) > 1:
        return _build_output(
            case_id=case_id,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            cause_code="VALID_SPLIT_PAYMENT",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=[order_ref, pay_ref, items_ref, pol_ref],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_SPLIT_PAYMENT"],
        )

    return _build_output(
        case_id=case_id,
        primary_issue="unsupported_claim",
        case_status="no_action",
        confidence=0.9,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=pay_refs,
        cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
        responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
        evidence_refs=[order_ref, pay_ref, items_ref, pol_ref],
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["CLOSE_NO_ACTION"],
    )


async def _handle_delivery(
    ctx: _CaseContext,
    case_id: str,
    order_id: str,
    order_data: dict[str, Any],
    order_ref: str,
    customer_id: str | None,
) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await ctx.call_tool("shipment-agent", "get_shipment", order_id=order_id)
    ship_data = ship_ev["data"]
    ship_ref = ship_ev["evidence_ref"]
    ctx.handoff("shipment-agent", "SHIPMENT_CHECKED")

    ctx.assign("order-agent", "CHECK_ORDER_ITEMS")
    items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
    items_data = items_ev["data"]
    items_ref = items_ev["evidence_ref"]
    items = items_data.get("items", [])
    item_ids = [it["item_id"] for it in items if it.get("item_id")]
    seller_ids = _unique([it.get("seller_id", "") for it in items])
    ctx.handoff("order-agent", "ITEMS_CHECKED")

    if not ship_data.get("found", True):
        return _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            cause_code="SHIPMENT_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_ref, ship_ref, items_ref],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    shipment_id = ship_data.get("shipment_id")
    shipment_ids = [shipment_id] if shipment_id else []
    order_deliv = order_data.get("order_delivered_customer_date")
    ship_deliv = ship_data.get("delivered_at")

    data_conflicts: list[dict[str, Any]] = []
    evidence_refs = [order_ref, ship_ref, items_ref]

    # Check source conflict on delivery date.
    if order_deliv and ship_deliv and _parse_dt(order_deliv) != _parse_dt(ship_deliv):
        ctx.assign("policy-agent", "RESOLVE_DATA_CONFLICT")
        ds_ev = await ctx.call_tool("policy-agent", "get_policy", topic="data_sources")
        ds_ref = ds_ev["evidence_ref"]
        ctx.policy_decided("PREFER_SHIPMENT_TRACKING", ds_ref)
        ctx.handoff("policy-agent", "CONFLICT_RESOLVED")
        evidence_refs.append(ds_ref)
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        )

    authoritative_deliv = ship_deliv or order_deliv
    deliv_date = _parse_date(authoritative_deliv)
    est_date = _parse_date(order_data.get("order_estimated_delivery_date"))

    ctx.assign("policy-agent", "GET_LATE_DELIVERY_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="late_delivery")
    pol_ref = pol_ev["evidence_ref"]
    ctx.policy_decided("POLICY_LATE_DELIVERY_APPLIED", pol_ref)
    ctx.handoff("policy-agent", "POLICY_READY")
    evidence_refs.append(pol_ref)

    if deliv_date is None or est_date is None:
        return _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            shipment_ids=shipment_ids,
            cause_code="MISSING_DELIVERY_DATES",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=evidence_refs,
            data_conflicts=data_conflicts,
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    if deliv_date <= est_date:
        return _build_output(
            case_id=case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            shipment_ids=shipment_ids,
            cause_code="DELIVERED_WITHIN_ESTIMATE",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["DENY_LATE_DELIVERY_CLAIM"],
        )

    # Late delivery: compare handed_to_carrier_at vs latest shipping_limit_date (date + time).
    total_freight = _round2(sum(float(it.get("freight_value", 0.0)) for it in items))
    handed_dt = _parse_dt(ship_data.get("handed_to_carrier_at")) or _parse_dt(
        order_data.get("order_delivered_carrier_date")
    )
    limit_dts = [
        dt for dt in (_parse_dt(it.get("shipping_limit_date")) for it in items) if dt is not None
    ]
    if handed_dt is None or not limit_dts:
        return _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            shipment_ids=shipment_ids,
            cause_code="MISSING_HANDOVER_DATES",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=evidence_refs,
            data_conflicts=data_conflicts,
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )

    latest_limit = max(limit_dts)
    if handed_dt > latest_limit:
        parties = (
            [{"party_type": "seller", "party_id": sid} for sid in seller_ids[:5]]
            if seller_ids
            else [{"party_type": "seller", "party_id": None}]
        )
        return _build_output(
            case_id=case_id,
            primary_issue="late_delivery_seller",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            shipment_ids=shipment_ids,
            cause_code="SELLER_LATE_HANDOVER",
            responsible_parties=parties,
            evidence_refs=evidence_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=total_freight,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": total_freight,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_FREIGHT_VALUE"],
        )

    carrier_id = ship_data.get("carrier_id") or None
    return _build_output(
        case_id=case_id,
        primary_issue="late_delivery_logistics",
        case_status="action_required",
        confidence=0.95,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        shipment_ids=shipment_ids,
        cause_code="CARRIER_TRANSIT_DELAY",
        responsible_parties=[{"party_type": "logistics_provider", "party_id": carrier_id}],
        evidence_refs=evidence_refs,
        data_conflicts=data_conflicts,
        recommended_refund_brl=total_freight,
        refund_lines=[
            {
                "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                "amount_brl": total_freight,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["REFUND_FREIGHT_VALUE"],
    )


async def _handle_refund_or_canceled(
    ctx: _CaseContext,
    case_id: str,
    order_id: str,
    order_status: str,
    order_ref: str,
    customer_id: str | None,
    intent: str,
    received_at: datetime | None,
) -> dict[str, Any]:
    if intent == "refund_status":
        ctx.assign("refund-agent", "CHECK_REFUNDS")
        ref_ev = await ctx.call_tool("refund-agent", "get_refunds", order_id=order_id)
        ref_data = ref_ev["data"]
        ref_ref = ref_ev["evidence_ref"]
        refunds = ref_data.get("refunds", [])
        ctx.handoff("refund-agent", "REFUNDS_CHECKED")

        if ref_data.get("found", True) and refunds:
            ctx.assign("policy-agent", "GET_REFUND_SLA_POLICY")
            pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="refund_sla")
            pol_ref = pol_ev["evidence_ref"]
            ctx.policy_decided("POLICY_REFUND_SLA_APPLIED", pol_ref)
            ctx.handoff("policy-agent", "POLICY_READY")

            latest = max(refunds, key=lambda row: _parse_dt(row.get("requested_at")) or datetime.min)
            r_status = str(latest.get("status", "")).lower()
            r_amount = latest.get("amount", latest.get("amount_brl"))
            r_id = latest.get("refund_id")

            if r_status == "failed" and r_id and isinstance(r_amount, (int, float)) and r_amount > 0:
                r_amount = _round2(r_amount)
                return _build_output(
                    case_id=case_id,
                    primary_issue="refund_failed",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=[order_ref, ref_ref, pol_ref],
                    recommended_refund_brl=r_amount,
                    refund_lines=[
                        {
                            "reason_code": "REISSUE_FAILED_REFUND",
                            "amount_brl": r_amount,
                            "entity_id": r_id,
                        }
                    ],
                    resolution_actions=["REISSUE_REFUND"],
                )

            due_at = _parse_dt(latest.get("expected_by"))
            processing_days = pol_ev["data"].get("processing_days")
            requested_at = _parse_dt(latest.get("requested_at"))
            if due_at is None and requested_at is not None and isinstance(processing_days, int):
                due_at = requested_at + timedelta(days=processing_days)
            if r_status == "pending" and received_at and due_at and received_at <= due_at:
                return _build_output(
                    case_id=case_id,
                    primary_issue="refund_pending",
                    case_status="no_action",
                    confidence=0.95,
                    order_ids=[order_id],
                    cause_code="REFUND_PENDING_WITHIN_SLA",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=[order_ref, ref_ref, pol_ref],
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["INFORM_CUSTOMER_REFUND_SLA"],
                )

            if r_status == "completed":
                return _build_output(
                    case_id=case_id,
                    primary_issue="unsupported_claim",
                    case_status="no_action",
                    confidence=0.9,
                    order_ids=[order_id],
                    cause_code="REFUND_ALREADY_COMPLETED",
                    responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
                    evidence_refs=[order_ref, ref_ref, pol_ref],
                    resolution_actions=["CLOSE_NO_ACTION"],
                )
            return _build_output(
                case_id=case_id,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.3,
                order_ids=[order_id],
                cause_code="REFUND_REQUIRES_MANUAL_REVIEW",
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=[order_ref, ref_ref, pol_ref],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )

        if order_status not in ("canceled", "unavailable"):
            return _build_output(
                case_id=case_id,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.25,
                order_ids=[order_id],
                cause_code="NO_REFUND_RECORDS",
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=[order_ref, ref_ref],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )

    # Canceled or unavailable order: check payments (and items for unavailable).
    item_ids: list[str] = []
    seller_ids: list[str] = []
    evidence_refs = [order_ref]

    if order_status == "unavailable":
        ctx.assign("order-agent", "CHECK_ORDER_ITEMS")
        items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
        items_data = items_ev["data"]
        evidence_refs.append(items_ev["evidence_ref"])
        items = items_data.get("items", [])
        item_ids = [it["item_id"] for it in items if it.get("item_id")]
        seller_ids = _unique([it.get("seller_id", "") for it in items])
        ctx.handoff("order-agent", "ITEMS_CHECKED")

    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_tool("payment-agent", "get_payments", order_id=order_id)
    pay_data = pay_ev["data"]
    evidence_refs.append(pay_ev["evidence_ref"])
    payments = [p for p in pay_data.get("payments", []) if p.get("status") == "captured"]
    pay_refs = [p["payment_reference"] for p in payments if p.get("payment_reference")]
    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")

    ctx.assign("policy-agent", "GET_REFUND_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="refund")
    pol_ref = pol_ev["evidence_ref"]
    evidence_refs.append(pol_ref)
    ctx.policy_decided("POLICY_REFUND_APPLIED", pol_ref)
    ctx.handoff("policy-agent", "POLICY_READY")

    if not payments:
        return _build_output(
            case_id=case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.9,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            cause_code="NO_CAPTURED_PAYMENT_FOUND",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=evidence_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["CLOSE_NO_ACTION"],
        )

    total_captured = _round2(sum(float(p.get("payment_value", 0.0)) for p in payments))
    if order_status == "unavailable":
        parties = (
            [{"party_type": "seller", "party_id": sid} for sid in seller_ids[:5]]
            if seller_ids
            else [{"party_type": "seller", "party_id": None}]
        )
        return _build_output(
            case_id=case_id,
            primary_issue="unavailable_order_paid",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            cause_code="UNAVAILABLE_ORDER_CAPTURED",
            responsible_parties=parties,
            evidence_refs=evidence_refs,
            recommended_refund_brl=total_captured,
            refund_lines=[
                {
                    "reason_code": "UNAVAILABLE_ORDER_REFUND",
                    "amount_brl": total_captured,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["ISSUE_FULL_REFUND"],
        )

    return _build_output(
        case_id=case_id,
        primary_issue="canceled_order_paid",
        case_status="action_required",
        confidence=0.95,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=pay_refs,
        cause_code="CANCELED_ORDER_CAPTURED",
        responsible_parties=[{"party_type": "platform", "party_id": None}],
        evidence_refs=evidence_refs,
        recommended_refund_brl=total_captured,
        refund_lines=[
            {
                "reason_code": "CANCELED_ORDER_REFUND",
                "amount_brl": total_captured,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["ISSUE_FULL_REFUND"],
    )


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent coordinator, specialist agents, policy agent, and verifier."""
    case_id = case["case_id"]
    customer_id = case.get("customer_id")
    order_ids = case.get("referenced_order_ids") or []
    order_id = order_ids[0] if order_ids else ""
    ctx = _CaseContext(case_id, gateway, trace)

    if not order_id:
        output = _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            cause_code="MISSING_ORDER_REFERENCE",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(output, ctx)

    # 1. Order agent looks up the order.
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await ctx.call_tool("order-agent", "get_order", order_id=order_id)
    order_data = order_ev["data"]
    order_ref = order_ev["evidence_ref"]

    if not order_data.get("found", True):
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        output = _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_ref],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(output, ctx)

    ctx.handoff("order-agent", "ORDER_FOUND")

    order_status = str(order_data.get("order_status", "")).lower()
    intent = _detect_intent(case.get("customer_message", ""))
    received_at = _parse_dt(case.get("received_at"))

    if order_status in ("canceled", "unavailable") or intent == "refund_status":
        output = await _handle_refund_or_canceled(
            ctx, case_id, order_id, order_status, order_ref, customer_id, intent, received_at
        )
    elif intent == "payment":
        output = await _handle_payments(ctx, case_id, order_id, order_ref, customer_id)
    elif intent in ("canceled", "unavailable"):
        output = _build_output(
            case_id=case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.85,
            order_ids=[order_id],
            cause_code="ORDER_STATUS_CONTRADICTS_CLAIM",
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            evidence_refs=[order_ref],
            resolution_actions=["CLOSE_NO_ACTION"],
        )
    else:
        output = await _handle_delivery(
            ctx, case_id, order_id, order_data, order_ref, customer_id
        )

    return _verify_and_finalize(output, ctx)
