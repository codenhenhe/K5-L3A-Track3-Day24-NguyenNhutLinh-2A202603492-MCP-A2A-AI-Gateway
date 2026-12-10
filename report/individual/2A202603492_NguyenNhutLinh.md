# Báo cáo Day 24 · Track 3 · Nguyễn Nhựt Linh · 2A202603492

Fork: https://github.com/codenhenhe/K5-L3A-Track3-Day24-NguyenNhutLinh-2A202603492-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Gateway không tiêm lỗi nên dự kiến mỗi lời gọi hoàn tất ở lần đầu. |
| `fault=0.05` | 18 | 0 | Với khoảng 351 yêu cầu như lần `dev` và tối đa 3 lần thử, kỳ vọng khoảng 18 lượt thử lại. Xác suất một lời gọi lỗi cả 3 lần là khoảng 0,0125%. |
| `fault=0.2` | 84 | 3 | Giả sử các lần tiêm lỗi độc lập và có quy mô tương tự lần `dev`, ước tính 351 × (0,2 + 0,2²) lượt thử lại và khoảng 351 × 0,2³ lần hết lượt, làm một số case phải dừng sớm. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 0 | 0 | Gateway không tiêm lỗi nên dự kiến mỗi lời gọi hoàn tất ở lần đầu. | <điền> | <điền> | <điền> |
| `fault=0.05` | 18 | 0 | Với khoảng 351 yêu cầu như lần `dev` và tối đa 3 lần thử, kỳ vọng khoảng 18 lượt thử lại. Xác suất một lời gọi lỗi cả 3 lần là khoảng 0,0125%. | <điền> | <điền> | <điền> |
| `fault=0.2` | 84 | 3 | Giả sử các lần tiêm lỗi độc lập và có quy mô tương tự lần `dev`, ước tính 351 × (0,2 + 0,2²) lượt thử lại và khoảng 351 × 0,2³ lần hết lượt, làm một số case phải dừng sớm. | <điền> | <điền> | <điền> |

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

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
