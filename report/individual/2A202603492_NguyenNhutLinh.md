# Báo cáo Day 24 · Track 3 · Nguyễn Nhựt Linh · 2A202603492

Fork: https://github.com/codenhenhe/K5-L3A-Track3-Day24-NguyenNhutLinh-2A202603492-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: (xem commit trước lần chạy `fault=0` trong lịch sử git)

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi 503 tiêm vào nên mọi lời gọi MCP đều thành công ngay ở lần thử đầu tiên (`server_calls = requests = 351`), không cần retry và không có case nào bị fallback. |
| `fault=0.05` | ~18 (khoảng 15–22) | 0 | Với 351 requests và `max_attempts = 3` (`RetryPolicy` trong `resilience.py`), số lần retry kỳ vọng khoảng $351 \times (0.05 + 0.05^2) \approx 18.4$. Xác suất một request lỗi cả 3 lần là $0.05^3 = 0.000125$, trên 351 requests kỳ vọng chỉ $\approx 0.044$ ca nên gần như chắc chắn 0 fallback. |
| `fault=0.2` | ~84 (khoảng 75–95) | 2–4 | Số lần retry kỳ vọng trên 351 requests là $351 \times (0.2 + 0.2^2) \approx 84.2$. Xác suất một request trượt cả 3 lần thử là $0.2^3 = 0.008$, tương ứng kỳ vọng $351 \times 0.008 \approx 2.81$ requests vượt quá `max_attempts = 3` và ném `GatewayError(transient)` khiến khoảng 2–4 case rơi vào fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

Không làm phần bonus.
