# Trích xuất và kiểm tra đoạn văn bản

Giao diện cục bộ đặt ảnh trang PDF cạnh đoạn trích, đánh dấu vùng gốc và lưu nhận xét vào SQLite. Có thể duyệt mẫu 50 đoạn hoặc tìm trong toàn bộ kho. Quyết định đánh giá đoạn trích độc lập với quyền sử dụng tài liệu trong ứng dụng hỏi đáp.

## Mở giao diện

Nếu đã có dữ liệu trong bảng `raw_chunks`, chạy từ thư mục gốc dự án.

```sh
.venv/bin/python scripts/review_chunks.py
```

Truy cập [http://127.0.0.1:8787](http://127.0.0.1:8787). Tùy chọn `--data-dir` đổi thư mục dữ liệu và `--port` đổi cổng. Dịch vụ chỉ lắng nghe trên máy cục bộ, dành cho máy cá nhân đáng tin cậy. Không chuyển tiếp cổng ra Internet.

1. Mở **Mẫu 50**. Tập mẫu gồm tối đa 50 đoạn, xếp theo mã SHA-256 của đoạn để lấy mẫu giả ngẫu nhiên ổn định giữa các lượt chạy cùng dữ liệu và parser. Mỗi đoạn có cùng cơ hội vào mẫu, do đó văn bản dài có thể xuất hiện nhiều lần.
2. Đối chiếu vùng vàng với nội dung bên phải. Số trang đếm từ 1 theo thứ tự trang PDF. Số in trên trang Công báo có thể khác. Có thể tắt vùng đánh dấu, phóng to, thu nhỏ hoặc xem vừa trang.
3. Kiểm tra chữ có bị mất, dính tiêu đề, ngắt sai câu hay gán nhầm Điều, Khoản, Điểm. Nhãn **Khớp nguyên văn** xác nhận phần văn bản bằng đúng lát cắt ký tự trên trang. Người đọc vẫn cần đánh giá ranh giới và ý nghĩa pháp lý. Ví dụ, một dòng tiêu đề đứng riêng vẫn có thể khớp từng ký tự nhưng thiếu nội dung để trả lời câu hỏi.
4. Mở **Chi tiết trích xuất** để xem mã đoạn, SHA-256 của PDF, ngữ cảnh và tất cả đoạn con sau chia token. Khoảng `[start, end)` tính từ ký tự thứ 0 của trang, có lấy ký tự đầu và bỏ vị trí cuối.
5. Chọn **Đạt** hoặc **Không đạt** để lưu cả quyết định lẫn ghi chú. **Lưu ghi chú** giữ trạng thái đang có. **Bỏ đánh giá** đưa đoạn về chưa duyệt và giữ lại ghi chú. Để xóa cả hai, xóa nội dung ô ghi chú rồi bỏ đánh giá. Nếu hai tab cùng sửa một đoạn, tab lưu sau phải tải lại để tránh ghi đè.
6. Dùng phím mũi tên trái/phải để chuyển đoạn, hoặc lọc **Chưa duyệt** để đoạn đã chấm tự rời danh sách. **Toàn bộ** cho phép tìm theo tên tệp, nội dung và số điều. **Xuất kết quả** tải JSON của tất cả đoạn có quyết định hoặc ghi chú trong kho, kể cả đoạn ngoài bộ lọc hiện tại. Tệp xuất chứa nội dung nguồn nên cần giữ cục bộ.

## Tạo lại dữ liệu

Cần [đăng ký PDF](PDF_INGESTION.md) trước. Dùng bản model có sẵn trong cache theo [cấu hình gốc](../evals/baseline.yaml). Lệnh dưới đây đọc các PDF đã đăng ký trong `data/raw/legal/` và ghi vào `data/ingestion/ingestion.sqlite3`.

```sh
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false \
  .venv/bin/python scripts/parse_corpus.py --data-dir data --model-cache data/model-cache/hub
```

Chạy lệnh khi đã dừng công cụ duyệt để tránh tranh chấp ghi. Lệnh tạo lại dữ liệu trích xuất của mọi PDF thuộc `legal`, lần lượt từng tệp. Tên tệp hiển thị và trạng thái hiện tại lấy từ `source_files`. Tệp `manifest.jsonl` là bản ghi tại thời điểm nạp, do đó có thể vẫn ghi `pending`. Việc chạy lại không sửa manifest, tệp PDF, mã parser hay quyết định duyệt tài liệu.

### Cách lưu và kiểm tra

| Bảng | Dữ liệu và điều kiện kiểm tra |
|---|---|
| `pages` | Văn bản từng trang lấy bằng PyMuPDF với `sort=True`, gắn với `file_id` và số trang. |
| `raw_chunks` | Đầu ra của `extract_chunks` trước khi chia token. Lưu riêng phần ngữ cảnh do `build_contexts` tạo để giữ nguyên chuỗi gốc. |
| `token_chunks` | Các phần do `VectorIndex.prepare_chunks` tạo, liên kết về `raw_id` với vị trí tuyệt đối trên trang và thứ tự con. Chấp nhận phần chồng lấn, kiểm tra không có khoảng trống làm mất nội dung. |
| `page_errors` | Trang và lý do cần xử lý. Trang 0 biểu thị lỗi toàn tệp. Giao diện hiện nút xem lỗi khi hàng đợi có dữ liệu. |
| `chunk_reviews` | Quyết định, ghi chú, phiên bản và thời điểm lưu. Định danh đoạn gắn với nội dung PDF, vị trí, văn bản, nhãn và ngữ cảnh. Khi những trường này thay đổi, kết quả cũ không tự áp dụng cho đoạn mới. |

Bộ trích xuất kiểm tra SHA-256, đọc một bản sao tạm và kiểm tra lại nguồn trước khi ghi. Mỗi PDF dùng một giao dịch. Nếu có trang lỗi, lô của riêng PDF đó bị loại, trạng thái chuyển sang `error` và các PDF khác tiếp tục. Có thể sửa nguồn theo quy trình nạp rồi chạy lại. Không có OCR tự động. Nếu không thể căn chỉnh thứ tự từ trên ảnh với chuỗi trang, giao diện cảnh báo và bỏ vùng đánh dấu. Phần đánh dấu cắt giữa từ dùng chiều rộng ký tự ước lượng. Kiểm tra nguyên văn luôn dựa trên chuỗi ký tự.

Việc lưu cả trang, đoạn gốc và phần đã chia làm tăng dung lượng SQLite. Đổi lại, có thể kiểm tra lỗi trước và sau chia token mà không cần tạo embedding, lập chỉ mục hay gọi dịch vụ bên ngoài. Công cụ không thực hiện checkpoint để tiếp tục giữa chừng.

## Kết quả trên bộ VietLegal ngày 01/01/2027

Hai lượt trích xuất đều cho cùng tập mã đoạn gốc. Lượt kiểm tra cuối dùng Python 3.12.16, PyMuPDF 1.28.2 và bản model `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`. Thời gian chạy đo được là 180,83 giây, đỉnh bộ nhớ thường trú của tiến trình là 914 MiB.

| Chỉ số | Kết quả |
|---|---:|
| PDF đã trích xuất, còn ở trạng thái duyệt nguồn draft | 158/158 |
| Trang | 5.551 |
| Đoạn gốc | 71.669 |
| Đoạn gốc có ngữ cảnh | 63.473 |
| Đoạn sau chia token | 74.415 |
| Đoạn gốc có 1 / 2 / 3 đoạn con | 68.941 / 2.710 / 18 |
| Sai vị trí ký tự, thiếu liên kết cha hoặc mất nội dung | 0 |
| Trang lỗi | 0 |

Đối chiếu độc lập với 158 PDF ban đầu và kết quả chia token đã lưu cho thấy mọi đoạn đều khớp. Tập kiểm tra trên giao diện gồm 50 đoạn từ 39 PDF. Kiểm tra tự động đã mở đúng tệp ảnh và nhận được vùng đánh dấu cho cả 50 mẫu. Chất lượng về ngữ nghĩa vẫn cần người đọc chấm.

### Kiểm tra lại

```sh
env OPENAI_API_KEY= BACKEND_API_KEY= HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  ANONYMIZED_TELEMETRY=False .venv/bin/python -B -m pytest -q
node --test tests/*.test.mjs
git diff --exit-code a3a9b1e -- backend/parsing.py
```

Truy vấn chỉ đọc dưới đây kiểm tra tổng số đoạn, văn bản trích ra từ vị trí ký tự, liên kết cha và hàng đợi lỗi. Hàm `substr` của SQLite đếm từ 1.

```sh
sqlite3 -readonly data/ingestion/ingestion.sqlite3 <<'SQL'
SELECT parse_status, review_status, count(*), sum(page_count)
FROM source_files WHERE scope='legal' GROUP BY parse_status, review_status;

SELECT count(*) AS raw_count,
       sum(r.text <> substr(p.text, r.start_char + 1, r.end_char - r.start_char)) AS wrong_raw
FROM raw_chunks r JOIN pages p USING(file_id,page) JOIN source_files USING(file_id)
WHERE scope='legal';

SELECT count(*) AS parts,
       sum(t.text <> substr(p.text, t.start_char + 1, t.end_char - t.start_char)
           OR t.start_char < r.start_char OR t.end_char > r.end_char) AS wrong_part
FROM token_chunks t JOIN raw_chunks r USING(raw_id) JOIN pages p USING(file_id,page)
JOIN source_files USING(file_id) WHERE scope='legal';

SELECT count(*) AS missing_children FROM raw_chunks r JOIN source_files USING(file_id)
WHERE scope='legal' AND NOT EXISTS (SELECT 1 FROM token_chunks t WHERE t.raw_id=r.raw_id);
SELECT count(*) AS errors FROM page_errors JOIN source_files USING(file_id) WHERE scope='legal';
PRAGMA foreign_key_check;
SQL
```
