# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Cài thêm phụ thuộc nâng cao (nếu chưa cài):

```sh
python -m pip install -e ".[dev,advanced]"
```

## 1. MCP Apps (`advanced/mcp_apps/`)

- `server.py`: MCP server `case-review` dùng `mcp.server.apps.Apps`, chỉ đọc `outputs/` và `traces/trace.jsonl`, hỗ trợ:
  - `review_case(case_id)` gắn UI `ui://case-review/review.html` (hiển thị đánh giá, hoàn tiền, timeline trace, và phát hiện `evidence_ref` không liên kết `tool_result_consumed`);
  - `flag_case(case_id, reason_code)` (`visibility=["app"]`), ghi idempotent vào `review/flags.jsonl`;
  - `list_cases()`, `list_flagged()`.
- `review.html`: HTML tự chứa, giao tiếp JSON-RPC qua `postMessage`, render bằng `textContent`.

Chạy server & test in-process:

```sh
python -m pytest -q advanced/mcp_apps/test_case_review.py
python -m advanced.mcp_apps.server
```

## 2. AG-UI (`advanced/ag_ui/`)

- `app.py`: Backend Starlette + `ag-ui-protocol` bọc `solve_case` bằng `ObservingGateway` và `ObservingTrace` (ghi trace riêng vào `traces/agui-trace.jsonl`), stream SSE các event `RUN_STARTED`, `STATE_SNAPSHOT`, `TOOL_CALL_*`, `STEP_*`, `STATE_DELTA`, `TEXT_MESSAGE_*`, `RUN_FINISHED` / `RUN_ERROR`, và hỗ trợ chat hỏi đáp từ output đã có.
- `index.html`: Giao diện 2 khung (Timeline điều tra + Chat) tự parse SSE bằng `fetch` (`ReadableStream`) và áp dụng JSON Patch.

Chạy web app & test thứ tự sự kiện:

```sh
python -m pytest -q advanced/ag_ui/test_agui.py
day24 mock-server                                         # terminal 1
uvicorn advanced.ag_ui.app:create_app --factory --port 8003  # terminal 2, mở http://127.0.0.1:8003
```
