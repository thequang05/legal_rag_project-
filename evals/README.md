# Đánh giá truy xuất trên bộ VietLegal

Thí nghiệm giữ nguyên bộ phân tích PDF và đo ảnh hưởng của hai thay đổi trong cách lọc ứng viên và mở rộng ngữ cảnh. Dùng PDF Công báo trong `data/VietLegal-Searchable-PDF/` và hai model đã lưu ở `data/model-cache/hub/`.

| Mục | Tệp và cách kiểm tra |
|---|---|
| Cấu hình gốc | `baseline.yaml` ghi commit gốc, checksum, phiên bản Python/PyMuPDF, phiên bản và revision của model/tokenizer, ngưỡng và cấu hình retrieval. CI so sánh trực tiếp `backend/parsing.py` với commit gốc và pytest kiểm tra checksum. |
| Câu hỏi và nhãn | `cases.jsonl` có 39 câu phát triển chọn trước khi so sánh. Nhãn có tên PDF, SHA-256, trang PDF tính từ 1, Điều/Khoản/Điểm nếu áp dụng và khoảng ký tự nửa mở trên văn bản gốc. |
| Kiểm thử hồi quy | `test_retrieval_regressions.py` kiểm tra 3 kiểu ứng viên với cùng khoảng cách 0,6, trường hợp 4 tài liệu × 25 đoạn và ngân sách mở rộng. |
| Kiểm thử tự động | `.github/workflows/ci.yml` chạy pytest và Node test với fixture cục bộ. `scripts.smoke_embedding` là bài kiểm tra model thật chạy riêng. |

## Chạy lại

Từ thư mục gốc dự án, dùng môi trường đã cài các phiên bản ghi trong `baseline.yaml`. Dùng cùng cấu hình model và chỉ mục cho hai lượt. File YAML được viết theo cú pháp JSON tương thích để runner đọc bằng thư viện chuẩn.

Đặt bộ câu hỏi đã gán nhãn tại `evals/cases.jsonl` và bộ PDF tại `data/VietLegal-Searchable-PDF/` trước khi chạy. Bộ câu hỏi, PDF, chỉ mục và log chi tiết được lưu cục bộ. [Báo cáo truy xuất](RETRIEVAL_RESULTS.md) lưu số liệu tổng hợp.

```sh
export PYTHONHASHSEED=0 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
.venv/bin/python -m evals.run_retrieval validate
.venv/bin/python -m evals.run_retrieval index --work-dir data/retrieval-sample
.venv/bin/python -m evals.run_retrieval compare --work-dir data/retrieval-sample
.venv/bin/python -m evals.run_retrieval index --work-dir data/retrieval-index
.venv/bin/python -m evals.run_retrieval index --scope full --work-dir data/retrieval-index
.venv/bin/python -m evals.run_retrieval compare --scope full --work-dir data/retrieval-index
```

`index` gọi luồng nạp của backend trên thư mục đánh giá riêng `data/retrieval-index/` trong ví dụ trên. Có thể chạy tiếp cùng thư mục sau khi gián đoạn. `--work-dir`, `--corpus`, `--model-cache` và `--output` cho phép chỉ định đường dẫn. Chỉ mục dùng trạng thái đủ điều kiện tìm kiếm cục bộ cho PDF công khai trong thí nghiệm. Các lệnh trên tái lập chỉ mục mẫu riêng và thứ tự thêm tài liệu của chỉ mục toàn bộ.

`compare` lấy code retrieval trước sửa từ Git và chạy chung SQLite, Chroma, BM25 và reranker với code hiện tại. Cả hai dùng top-k = 5 và ngưỡng cosine distance 0,5. Mỗi câu chạy cả hai nhánh, luân phiên thứ tự sau khi làm nóng. Bộ 158 PDF dùng cùng 39 câu của lượt phát triển, qua đó đo việc mở rộng phạm vi tìm kiếm trên cùng nhãn. Latency ghi riêng thời gian tìm kiếm và mở rộng, tính p95 theo phương pháp nearest rank.

## Đọc kết quả

Mỗi file `evals/results/*.json` ghi phiên bản, danh sách và SHA-256 của PDF trong snapshot, số trang, số đoạn trước/sau khi chia theo token và chỉ số từng nhóm. File `*.jsonl` ghi theo câu, gồm hạng dense và BM25, khoảng cách, top-k, evidence sau mở rộng và nhãn nào được phủ. Nhãn được tính là phủ khi các đoạn trả về bao trọn khoảng ký tự trên đúng PDF và trang. MRR tính theo hạng đầu tiên đủ để phủ ít nhất một nhãn. Hai bản hợp nhất dùng hash riêng.

Năm câu thiếu dữ kiện ghi lại retrieval có trả ứng viên hay không. Để đo từ chối ở `/ask` cần đánh giá riêng tầng sinh câu trả lời. Tập này được dùng trong phát triển và chưa có thẩm định nhãn độc lập. Nhãn nhiều bước chỉ đo việc tìm đủ các đoạn đã chỉ định.

Ngân sách mở rộng dùng 4.096 token nội dung theo tokenizer embedding và tối đa 60 đoạn. Các đoạn truy xuất ban đầu được giữ trước khi chọn ngữ cảnh xung quanh. Chi phí tính trước khi ghép đoạn chồng lấn và chưa bao gồm metadata hay prompt gửi LLM.

## Kiểm thử

```sh
env OPENAI_API_KEY= BACKEND_API_KEY= HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m pytest
node --test tests/frontend.test.mjs

# Tùy chọn, cần có model trong cache hoặc kết nối để tải model trước.
env HF_HOME="$PWD/data/model-cache" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m scripts.smoke_embedding
```
