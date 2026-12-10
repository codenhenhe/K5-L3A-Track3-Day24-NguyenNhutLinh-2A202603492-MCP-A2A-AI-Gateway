# Architecture Record · Day 24 · Track 3

## 1. System overview

Hệ thống điều tra khiếu nại thương mại điện tử theo mô hình **Coordinator – Specialist Agents – Verifier**, giao tiếp với dữ liệu hoàn toàn qua **MCP Evidence Gateway** (`ResilientGateway`):

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (workflow.solve_case)
   ├── task_assigned ──▶ Order/Item Agent ──▶ get_order, get_order_items
   ├── task_assigned ──▶ Payment Agent    ──▶ get_payments
   ├── task_assigned ──▶ Shipment Agent   ──▶ get_shipment
   ├── task_assigned ──▶ Refund Agent     ──▶ get_refunds
   ├── task_assigned ──▶ Policy Agent     ──▶ get_policy(topic)
   │                         │
   │                         ▼ (handoff + evidence_ref)
   └──────────────────▶ Verifier (_verify_and_finalize)
                             │
                             ▼ (verification_completed)
                       outputs/<case_id>.json + traces/trace.jsonl
```

Mọi dữ liệu thô đều đi qua `ResilientGateway` (idempotency, retry có giới hạn, timeout). Khi không có đủ bằng chứng hoặc hết retry, hệ thống hạ cấp an toàn về `insufficient_evidence` (`needs_investigation`) thay vì suy đoán.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff | Quyền gọi tool |
| --- | --- | --- | --- | --- |
| Coordinator | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân tích ý định khiếu nại (`_detect_intent`), điều phối tuần tự, tổng hợp bản nháp output | `task_assigned` tới từng specialist, nhận `handoff` và chuyển sang Verifier | Không gọi tool MCP |
| Order/item (`order-agent`) | `case_id`, `order_id` | Tra cứu trạng thái đơn hàng (`get_order`), danh sách item, giá, phí ship và `shipping_limit_date` (`get_order_items`) | `ORDER_FOUND` / `ORDER_NOT_FOUND`, `ITEMS_CHECKED` | `get_order`, `get_order_items` |
| Payment (`payment-agent`) | `case_id`, `order_id` | Kiểm tra các giao dịch `captured`, phát hiện trùng `authorization_id` + số tiền hoặc thu thừa | `PAYMENTS_CHECKED` | `get_payments` |
| Shipment (`shipment-agent`) | `case_id`, `order_id` | Kiểm tra thông tin vận chuyển, thời điểm bàn giao `handed_to_carrier_at` và ngày giao `delivered_at` | `SHIPMENT_CHECKED` | `get_shipment` |
| Refund (`refund-agent`) | `case_id`, `order_id` | Kiểm tra trạng thái hoàn tiền (`pending` / `failed` / đã hoàn) | `REFUNDS_CHECKED` | `get_refunds` |
| Policy (`policy-agent`) | `case_id`, `topic` | Tra cứu luật nghiệp vụ (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) | `policy_decided` + `POLICY_READY` / `CONFLICT_RESOLVED` | `get_policy` |
| Verifier (`verifier`) | Bản nháp output + danh sách `consumed_refs` | Kiểm tra toàn bộ invariant trước khi chốt output; hạ cấp nếu vi phạm | `verification_completed` (`PASS` hoặc `ADJUSTED_*`) | Không gọi tool MCP |

Mỗi specialist agent chỉ được gọi đúng tool thuộc miền của mình; Coordinator và Verifier không gọi trực tiếp MCP tool.

## 3. Giao tiếp giữa các agent

- **Correlation theo `case_id`**: Mọi event trong `_CaseContext` và mọi lời gọi `gateway.call(..., case_id=case_id)` đều gắn `case_id` để cô lập phạm vi dữ liệu và cache.
- **Message envelope & Trace**:
  - Coordinator giao việc bằng `task_assigned` (`actor="coordinator"`, `target=<agent>`, `decision_code=<MÃ_NHIỆM_VỤ>`).
  - Specialist sau khi gọi MCP emit `tool_result_consumed` (`tool_name`, `evidence_refs=[ref]`) và trả kết quả về Coordinator qua `handoff` (`target="coordinator"`, `decision_code=<TRẠNG_THÁI>`).
  - Policy agent emit thêm `policy_decided` kèm `evidence_refs` của policy đã áp dụng.
  - Verifier emit `verification_completed` ở bước cuối cùng trước khi `cli.py` ghi `case_finalized`.
- **Điều kiện handoff & chống vòng lặp**: Luồng điều phối là đồ thị có hướng không chu trình (DAG) theo từng nhánh (`order` → `refund/payment/delivery` → `policy` → `verifier`), không có vòng lặp gọi lại giữa các agent. Giới hạn thời gian mỗi lần gọi MCP là `call_timeout = 60s` trong `RetryPolicy`.
- **Bảo mật trace**: Chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name` và `evidence_refs`; không ghi prompt, chain-of-thought hay dữ liệu cá nhân của khách hàng.

## 4. Evidence lifecycle

1. **Xác thực MCP response**: `MCPGateway` kiểm tra mỗi phản hồi theo contract `day24-mcp-evidence-v1` (có `evidence_ref` hợp lệ dạng `ev_...`, `result_hash`, `domain`, `data`).
2. **Lưu & tiêu thụ (`_CaseContext`)**: Khi `call_tool` nhận evidence, `evidence_ref` được lưu vào `ctx.consumed_refs` của đúng `case_id` đó và emit ngay sự kiện `tool_result_consumed` lên `trace.jsonl`.
3. **Liên kết vào output**: Chỉ các `evidence_ref` thực sự dùng để ra quyết định mới được đưa vào `output["evidence_refs"]`. Các kết quả `found=false` vẫn là evidence hợp lệ (bằng chứng vắng mặt) và được trích dẫn bình thường.
4. **Cô lập giữa các case**: `gateway.forget_case(case_id)` xoá cache của case sau khi kết thúc, và `idempotency_key` luôn băm kèm `case_id` nên evidence không bao giờ bị dùng chéo giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: `max_attempts = 3`, exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter `±25%`, `call_timeout=60s` (`resilience.py`) | Hết retry ném `GatewayError(transient)`; `cli.py` ghi `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (tool error hoặc `found=false`) | Không: cache âm theo `idempotency_key` | `found=false` được xử lý thành `insufficient_evidence` (nếu thiếu dữ liệu chốt) hoặc `unsupported_claim` (nếu mâu thuẫn lời khách) | `tool_result_consumed`, `ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Response sai evidence contract | Không | `GatewayError(invalid_response)`, không dùng dữ liệu hỏng, rơi về fallback | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống dùng rule-based `_detect_intent` thuần nên không phụ thuộc LLM | Không áp dụng (rule-only) |
| Source conflict (`order` vs `shipment`) | Không | Gọi `get_policy(topic="data_sources")`, chọn `shipment.delivered_at` làm nguồn chuẩn và ghi vào `data_conflicts` | `policy_decided`, `PREFER_SHIPMENT_TRACKING` |
| Invalid specialist result / invariant fail | Không | Verifier (`_verify_and_finalize`) tự chỉnh lại tổng tiền, xoá refund nếu `no_action`, ép confidence ≤ 0.35 nếu `insufficient_evidence` | `verification_completed`, `ADJUSTED_*` |

Retry luôn có giới hạn (`max_attempts = 3`) và idempotent theo `(case_id, tool_name, arguments)`. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

Trước khi trả kết quả về CLI để validate schema, `_verify_and_finalize` kiểm tra 6 bất biến:

1. **Evidence ownership**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải nằm trong `ctx.consumed_refs` của chính `case_id` hiện tại (loại bỏ trùng lặp, tối đa 30 ref).
2. **Money totals**: `recommended_refund_brl` phải bằng tổng `refund_lines[].amount_brl` (làm tròn 2 chữ số thập phân).
3. **Status / financial consistency**: Nếu `case_status == "no_action"` thì `recommended_refund_brl == 0.0` và `refund_lines == []`.
4. **Action consistency**: Nếu `case_status == "action_required"` thì `resolution_actions` không được rỗng.
5. **Insufficient evidence guard**: Nếu `primary_issue == "insufficient_evidence"` thì bắt buộc `case_status = "needs_investigation"`, `confidence <= 0.35`, `recommended_refund_brl = 0.0` và `refund_lines = []`.
6. **Confidence bounds & Schema**: `confidence` bị chặn trong `[0.0, 1.0]`, sau đó `cli.py` validate toàn bộ JSON theo `l3a-output-v2.schema.json`.

## 7. Reproducibility

- **Cấu hình & mô hình**: Chạy hoàn toàn tất định (deterministic) bằng rule-based logic (`LLM_PROVIDER=` để trống trong `.env`), không sử dụng seed ngẫu nhiên trong `workflow.py`.
- **Phiên bản & phụ thuộc**: Python `>=3.11`, các thư viện cố định trong `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`).
- **Xử lý đồng thời**: Các case chạy tuần tự từng case một (`for case_id in case_set.case_ids` trong `cli.py`), mỗi lần chạy gọi MCP server local tại `http://127.0.0.1:8001/mcp` với `MCP_API_KEY` bắt đầu bằng MSSV (không lưu API key vào git).
- **Lệnh tái lập kết quả**:
  - Chạy server: `day24 mock-server` (hoặc thêm `--fault-rate 0.05` / `0.2` khi thử nghiệm độ bền).
  - Chạy workflow: `day24 run --note "<nhãn>"`
  - Kiểm tra & đóng gói: `day24 validate`, `day24 package`, `day24 verify --mssv 2A202603492`.
