# Báo cáo Day 24 · Track 3 · Nguyễn Nhựt Linh · 2A202603492

Fork: https://github.com/codenhenhe/K5-L3A-Track3-Day24-NguyenNhutLinh-2A202603492-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `a13a723`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi 503 tiêm vào nên mọi lời gọi MCP đều thành công ngay ở lần thử đầu tiên (`server_calls = requests = 351`), không cần retry và không có case nào bị fallback. |
| `fault=0.05` | ~18 (khoảng 15–22) | 0 | Với 351 requests và `max_attempts = 3` (`RetryPolicy` trong `resilience.py`), số lần retry kỳ vọng khoảng $351 \times (0.05 + 0.05^2) \approx 18.4$. Xác suất một request lỗi cả 3 lần là $0.05^3 = 0.000125$, trên 351 requests kỳ vọng chỉ $\approx 0.044$ ca nên gần như chắc chắn 0 fallback. |
| `fault=0.2` | ~84 (khoảng 75–95) | 2–4 | Số lần retry kỳ vọng trên 351 requests là $351 \times (0.2 + 0.2^2) \approx 84.2$. Xác suất một request trượt cả 3 lần thử là $0.2^3 = 0.008$, tương ứng kỳ vọng $351 \times 0.008 \approx 2.81$ requests vượt quá `max_attempts = 3` và ném `GatewayError(transient)` khiến khoảng 2–4 case rơi vào fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: dự đoán `retries = 0`, `fallback_cases = 0` khớp hoàn toàn với kết quả thực tế (`retries = 0`, `fallback_cases = 0`).
- Ở `fault=0.05`: dự đoán `retries ~18`, `fallback_cases = 0` khớp chính xác với thực tế (`retries = 18`, `fallback_cases = 0`).
- Ở `fault=0.2`: thực tế đạt `retries = 82` (nằm trong khoảng dự đoán `75–95`) và `fallback_cases = 4` (nằm trong khoảng `2–4`). Điểm lệch nhỏ là `requests` thực tế giảm từ `351` xuống `343` (ít hơn 8 requests so với giả định ban đầu là 351): cơ chế là khi 3 case bị lỗi ngay ở `get_order` (`L3A_MOCK_001`, `L3A_MOCK_082`, `L3A_MOCK_090`) và 1 case bị lỗi ở `get_shipment` (`L3A_MOCK_084`), `cli.py` bắt `GatewayError` và dừng xử lý case đó sớm nên không phát sinh thêm các lời gọi tool phía sau (`get_payments`, `get_order_items`, `get_policy`).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `63163b15e625` | 351 | 351 | 0 | 0 | 0 |
| `fault=0.05` | `63163b15e625` | 351 | 369 | 18 | 0 | 0 |
| `fault=0.2` | `63163b15e625` | 343 | 425 | 82 | 4 | 4 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở điều kiện `fault=0.05`, `RetryPolicy` (`max_attempts = 3`) che phủ toàn bộ 18 lỗi 503 tạm thời (`retries = 18`, `failures = 0`, `fallback_cases = 0` trên 351 `requests`). Khi tăng lên `fault=0.2`, dù retry xử lý thành công 82 lần gọi lỗi, vẫn có 4 requests vượt quá ngưỡng `max_attempts = 3` (`failures = 4`, `fallback_cases = 4`), tức mức `fault=0.2` vượt quá khả năng che lỗi tuyệt đối của chính sách 3 lần thử.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi `request` logic có thể phải gửi lại nhiều lần tới server khi gặp 503, nên `server_calls = requests + retries`. Cụ thể: ở `fault=0`, `server_calls - requests = 351 - 351 = 0`; ở `fault=0.05`, `server_calls - requests = 369 - 351 = 18` (đúng bằng `retries = 18`, tăng 5,13% số lần gọi server); ở `fault=0.2`, `server_calls - requests = 425 - 343 = 82` (đúng bằng `retries = 82`, tăng 23,91% số lần gọi server).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** 4 case bị fallback ở điều kiện `fault=0.2` là `L3A_MOCK_001` (lỗi tại `get_order`), `L3A_MOCK_082` (lỗi tại `get_order`), `L3A_MOCK_084` (lỗi tại `get_shipment`) và `L3A_MOCK_090` (lỗi tại `get_order`). Thay vì đoán kết luận, hệ thống hạ cấp an toàn về `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0` và `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`, bảo toàn nguyên tắc không bịa bằng chứng nhưng làm giảm tỷ lệ tự động giải quyết từ 100/100 case (ở `fault=0` và `fault=0.05`) xuống 96/100 case (ở `fault=0.2`).

## 2. Naive so với resilient (`day24 simulate`)

| `scenario` | `naive` | `naive calls` | `resilient` | `resilient calls` | `retry` | `dedup` | `llm` | `detail` |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | - | |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | - | `naive: TimeoutError: MCP tool get_payments timed out` |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | - | `naive: RuntimeError: MCP tool get_order failed: 503 service unavailable` |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | - | |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | - | `transient -> insufficient_evidence` |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | - | `not_found -> insufficient_evidence` |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | - | `invalid_response -> insufficient_evidence` |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | - | |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` | `naive: LLMError: overloaded` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` | `naive: ValueError: no JSON object in response` |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | `rule_fallback` | `LLM down -> rule` |

- **Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:** Ở kịch bản `server_503_twice`, client `naive` crash ngay ở lần gọi đầu (`calls = 1`) với `RuntimeError: 503 service unavailable`, làm sập cả pipeline. Trong `resilience.py`, hàm `classify()` nhận diện marker `"503"` / `"unavailable"` là `ErrorKind.TRANSIENT`, sau đó `ResilientGateway` áp dụng `RetryPolicy` (`max_attempts = 3` với exponential backoff và jitter) để thử lại ở các lần 2 và 3 (`calls = 4`, `retry = 2`) giúp case hoàn thành `OK`. Tương tự, ở `duplicate_calls`, `naive` gửi cả 5 lời gọi trùng lên server (`calls = 5`), còn `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` và cache kết quả theo case nên chỉ gọi server 2 lần và chống trùng 3 lần (`dedup = 3`).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`

- **Case `L3A_MOCK_007`**:
  - **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
  - **Agent & Tool**: `coordinator` giao `order-agent` (`task_assigned: LOOKUP_ORDER`) gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả về `data.found = false` kèm `evidence_ref = "ev_MOCK_1lCGVY0AEmLmYoAwrFa4XHzuidv-mixr"`. `order-agent` emit `tool_result_consumed` và `handoff` với `ORDER_NOT_FOUND`.
  - **Kết luận & Confidence**: `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.25`, `recommended_refund_brl = 0.0`, `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`. Kết quả `found=false` vẫn là bằng chứng hợp lệ xác nhận đơn hàng không tồn tại trong hệ thống nguồn, tránh suy đoán sai.

### 3.2 Một case có `data_conflicts`

- **Case `L3A_MOCK_021`**:
  - **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
  - **Agent & Tool**: `order-agent` gọi `get_order` (`ev_MOCK_yTfU5GU8wd7E_noAMHrJaJshrhaJbi-z`); `shipment-agent` gọi `get_shipment` (`ev_MOCK_udy0KvcmwCvmR-yDtSXgJYea3kJlS15J`); `order-agent` gọi `get_order_items` (`ev_MOCK_Jv_UdVvvNl2wlNacqURL3KFu5pDzPZPK`). Khi đối chiếu thấy `order.order_delivered_customer_date` khác với `shipment.delivered_at`, `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_v_tLCZV98va8jtxkoB7JYfbrpUdtNnH4`) và `get_policy(topic="late_delivery")` (`ev_MOCK_9Htz3-M53FPYZpQgj9UVmq_QD_1ec262`).
  - **Kết luận & Confidence**: Theo policy `data_sources`, nguồn `shipment` được chọn làm chuẩn và ghi vào `data_conflicts` (`field = "delivered_at"`, `selected_source = "shipment"`, `resolution_code = "CARRIER_TRACKING_AUTHORITATIVE"`). Đơn giao trễ so với ngày dự kiến nhưng seller bàn giao đúng `shipping_limit_date`, nên kết luận `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, `recommended_refund_brl = 14.1`, `confidence = 0.95`.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case `L3A_MOCK_033`** (case dễ nhầm ranh giới nếu xử lý sai đơn vị thời gian):
  - **Lời khách**: `"Order cdd1432a23108f3aff0acc23792b8285 arrived more than a week late, I want a refund of the shipping."`
  - **Agent & Tool**: `order-agent` gọi `get_order` (`ev_MOCK_Z-Ne3uBnG2pgj--fxqc2cJqJsgp2Ktss`), `shipment-agent` gọi `get_shipment` (`ev_MOCK_RBKKOKW0qUPZYhTYPD2ReYjBxWtsqxy1`), `order-agent` gọi `get_order_items` (`ev_MOCK_cuFh5bnEe2YN0l9WrT6ARZyqDvMFeF_e`), `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_C85Y8WD58YZLFY_4rEo4zGf3aiZfW4X4`).
  - **Vì sao dễ sai / chưa tối ưu & cách sửa**: Thứ nhất, nếu không đối chiếu ngày lịch (`delivered_date <= estimated_delivery_date`) mà tin lời khách hoặc so cả giờ với mốc `00:00:00` của `estimated_delivery_date`, case này sẽ bị gán nhầm thành `late_delivery_*` thay vì `unsupported_claim` (`DELIVERED_WITHIN_ESTIMATE`, `no_action`, `confidence = 0.95`). Thứ hai, trong phiên bản hiện tại, `_handle_delivery` gọi `get_order_items` trước khi kiểm tra `deliv_date <= est_date`, dẫn tới tốn thêm 1 lời gọi `get_order_items` không thật sự cần thiết cho kết luận `unsupported_claim`. Cách sửa: dời bước gọi `get_order_items` xuống **sau** khi xác nhận `deliv_date > est_date` để tăng `evidence precision` và giảm số lần gọi MCP.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các tình huống `refund`, `duplicate_charge`, `payment_mismatch` và `data_conflicts` là dữ liệu tổng hợp theo mẫu, nên ngưỡng phát hiện (ví dụ trùng `authorization_id` + số tiền) có thể chưa bao phủ các ngoại lệ phức tạp như hoàn tiền một phần nhiều đợt trên sàn thật. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại ý định `_detect_intent` bằng từ khoá đạt độ chính xác cao trên 18 mẫu câu tiếng Anh của bài mô phỏng, nhưng sẽ giảm độ tin cậy khi gặp tin nhắn tự nhiên đa ngôn ngữ, viết tắt hoặc chứa nhiều khiếu nại lồng nhau. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 được tiêm độc lập trên từng request với độ trễ cố định ở local, chưa phản ánh hiện tượng lỗi dây chuyền (cascading failure) hay nghẽn mạng kéo dài nhiều phút khiến `RetryPolicy` không thể hồi phục chỉ sau vài giây. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá theo tập nhãn và rule chuẩn của bộ đề, nên các mức `confidence` (ví dụ `0.95` vs `0.9`) hoặc `cause_code` chưa phản ánh mức độ hài lòng thực tế của khách hàng hay chi phí vận hành của nhân viên CSKH. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: Dùng AI (Antigravity) để hỗ trợ tra cứu tài liệu, rà soát code và kiểm tra đối chiếu số liệu.
- **Tài liệu đã đọc**: `README.md`, `CHECKPOINTS.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `contracts/schemas/l3a-output-v2.schema.json`.
- **Người đã trao đổi**: Làm việc cá nhân theo tài liệu hướng dẫn của khoá học.

## 6. Bonus (nếu làm)

Đã hoàn thành cả 2 phần nâng cao trong thư mục `advanced/` (xem hướng dẫn chạy tại `advanced/README.md`):

### 6.1 MCP Apps (`advanced/mcp_apps/`)
- **Thành phần**: `server.py` (MCP server `case-review` dùng `mcp.server.apps.Apps`) và `review.html` (HTML tự chứa, giao tiếp JSON-RPC qua `postMessage`, dùng `textContent`, không dùng `innerHTML`).
- **Kiểm tra**:
  - `python -m pytest -q advanced/mcp_apps/test_case_review.py`: **3 passed** (kiểm tra `_meta.ui.resourceUri`, `visibility=["app"]`, MIME `text/html;profile=mcp-app`, phát hiện `evidence_ref` không liên kết, chặn path traversal `../secrets`, và tính idempotent của `flag_case`).
- **Ảnh chụp UI** (`advanced/screenshots/mcp-apps-review.png`):

![MCP Apps Case Review UI](../../advanced/screenshots/mcp-apps-review.png)

### 6.2 AG-UI (`advanced/ag_ui/`)
- **Thành phần**: `app.py` (Starlette + `ag-ui-protocol`, bọc `solve_case` qua `ObservingGateway` và `ObservingTrace`, ghi trace riêng vào `traces/agui-trace.jsonl`, không sửa `solve_case`) và `index.html` (giao diện 2 khung Timeline + Chat tự parse SSE và JSON Patch).
- **Kiểm tra**:
  - `python -m pytest -q advanced/ag_ui/test_agui.py`: **2 passed** (kiểm tra thứ tự sự kiện `RUN_STARTED` → `TOOL_CALL_*` / `STEP_*` / `STATE_DELTA` → `TEXT_MESSAGE_*` → `RUN_FINISHED`, tái tạo state đạt `status="done"` với đủ 5 loại trace event, trả lời câu hỏi tiếp theo từ output, và kết thúc bằng `RUN_ERROR` khi solver ném lỗi).
- **Ảnh chụp Timeline & Chat** (`advanced/screenshots/ag-ui-timeline-chat.png`):

![AG-UI Timeline and Chat](../../advanced/screenshots/ag-ui-timeline-chat.png)
