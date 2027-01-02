# So sánh hai cách chia đoạn văn bản pháp luật

Công cụ này dùng cùng một trang PDF để xem ranh giới của hai cách chia. Kết quả được lưu riêng. Ứng dụng hỏi đáp và chỉ mục đang phục vụ người dùng vẫn giữ nguyên.

## Mở công cụ

Dùng bản [trích xuất V1](CHUNK_REVIEW.md) đã có đủ trang và đoạn con. Cần các PDF đã đăng ký và tokenizer trong cache theo [cấu hình đánh giá](../evals/baseline.yaml). Từ thư mục gốc, chỉ chạy lệnh đầu khi cần dựng mới V2.

```sh
.venv/bin/python scripts/build_structure.py
.venv/bin/python scripts/compare_chunks.py
```

Mở [giao diện cục bộ](http://127.0.0.1:8787/). Nếu công cụ duyệt V1 đang dùng cổng này, chạy thêm tùy chọn `--port 8788` rồi mở [cổng 8788](http://127.0.0.1:8788/). Chỉ dùng trên máy cá nhân, tránh chuyển tiếp cổng. Cả hai lệnh hỗ trợ `--data-dir`. Dừng máy chủ so sánh trước khi dựng lại dữ liệu.

1. **Mẫu 50** lấy tối đa 50 trang khác nhau theo thứ tự mã đoạn V1. **Toàn bộ** cho phép tìm theo tên PDF và nhập số trang. Số trang tính từ 1 theo tệp, có thể khác số in trên Công báo.
2. Dùng mũi tên trên thẻ để chuyển đoạn. Thẻ kia chọn đoạn trùng nhiều ký tự nhất trên trang đang xem. Một đoạn có thể khớp với nhiều đoạn phía kia. Nếu chỉ chọn tiêu đề đã lọc, thẻ V2 có thể trống.
3. Bật tắt từng lớp đánh dấu dưới ảnh. V1 tô vàng, V2 gạch chân xanh và tô vùng tương ứng. Xem **Chi tiết** để kiểm tra văn bản, ngữ cảnh và khoảng ký tự. Chọn **Xem phần nối** để đi sang trang còn lại. Mở **Đã lọc** để kiểm tra phần bị loại.
4. Kiểm tra xem đoạn có đủ câu dẫn, điều kiện, ngoại lệ và đúng Điều, Khoản, Điểm hay không. Xem các đoạn trên trang rồi chấm **cả trang**. Bấm **Lưu đánh giá** để ghi lựa chọn và ghi chú. **Bỏ lựa chọn** giữ lại ghi chú cho đến khi bạn xóa và lưu.
5. **Xuất đánh giá** tải JSON gồm các trang có lựa chọn hoặc ghi chú trong phiên bản dữ liệu hiện tại. Kho cục bộ `data/chunking/comparisons.sqlite3` tách biệt với đánh giá V1. Hai tab cùng sửa một trang sẽ bị kiểm tra phiên bản khi lưu. Nên xuất kết quả trước khi dựng lại.

## Cách chia và kiểm tra nguồn

V1 hiển thị đoạn gốc của trình phân tích theo trang. Trong phép đo truy xuất, V1 dùng các đoạn con sau khi chia theo giới hạn token của model. V2 đọc các trang đã trích xuất, kiểm tra SHA-256 của PDF và đối chiếu lại văn bản từng trang bằng PyMuPDF với `sort=True`. Không dùng CSV tham chiếu để tạo cấu trúc.

V2 nhận diện Chương, Mục, Điều, Khoản, Điểm và phụ lục. Nội dung được trích trong luật sửa đổi nằm trong điều khoản sửa đổi. Tiêu đề Điều đi cùng Khoản đầu, các Điểm cùng Khoản có thể được gộp. Khi quá 118 token, bộ chia ưu tiên ranh giới Điểm, sau đó đến dấu câu và khoảng trắng. Mỗi đoạn có một hoặc nhiều khoảng `[start_char, end_char)` trên văn bản gốc từng trang. Ngữ cảnh bổ sung được lưu riêng, không đưa vào phần trích nguyên văn.

Dữ liệu V2 nằm ở `data/chunking/structure.sqlite3`. Các bảng `nodes` và `node_spans` lưu cây cùng vị trí nguồn, `members` nối đoạn với nút, `chunks` và `spans` lưu đoạn và các phần nguyên văn. Bảng `omitted` giữ những dòng đã lọc và lý do. Lệnh dựng chỉ thay tệp V2 khi đã xử lý xong toàn bộ tài liệu và kiểm tra liên kết.

### Kết quả đối chiếu ngày 02/01/2027

Trên 158 PDF với 5.551 trang, V1 có 71.669 đoạn gốc. Bảng sau so sánh ở mức đoạn dùng để tìm kiếm.

| Chỉ số | V1 | V2 |
|---|---:|---:|
| Đoạn dùng để tìm kiếm | 74.415 | 43.844 |
| Dưới 50 ký tự | 10.675 | 2.075 |
| Dưới 100 ký tự | 29.153 | 5.527 |
| Chứa chuỗi `CÔNG BÁO/` | 5.546 | 0 |
| Nối nhiều trang | 0 | 2.285 |

Đã đối chiếu 46.129 khoảng nguồn của V2. Không phát hiện sai vị trí, chồng lấn hay mất ký tự ngoài khoảng trắng và 6.154 dòng đã ghi vào bảng lọc. Trong đó có 5.544 dòng Công báo, 575 dòng chữ ký điện tử và 35 dòng thông tin xuất bản. Năm trang thông tin xuất bản bị lọc toàn bộ. Các con số này đo độ khớp nguồn. Việc gán nhãn pháp lý vẫn dựa trên quy tắc và cần duyệt thủ công.

## Đo truy xuất

Dùng [các tệp đánh giá cục bộ](../evals/README.md), đúng phiên bản thư viện và cache model đã cấu hình. Ba lệnh dưới đây đọc kho mặc định trong `data/` và ghi báo cáo JSON cùng chi tiết từng câu dạng JSONL vào `evals/results/chunking/`.

```sh
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONHASHSEED=0 TOKENIZERS_PARALLELISM=false
.venv/bin/python -m evals.compare_chunking --scope full
.venv/bin/python -m evals.compare_chunking --scope full --rerank
.venv/bin/python -m evals.compare_chunking --scope development --hybrid --rerank
```

Cả ba lượt dùng cùng 39 câu phát triển. Có 34 câu với 45 khoảng bằng chứng trên 8 PDF. Năm câu thiếu căn cứ được tách khỏi điểm truy xuất. Việc tăng kho lên 158 PDF tạo thêm tài liệu cạnh tranh. Đây vẫn là tập phát triển đã được xem khi rà lỗi cấu trúc, bao gồm phần xác thực văn bản hợp nhất. Chưa kiểm tra trên bộ câu hỏi độc lập.

**Recall@5** tính tỷ lệ khoảng bằng chứng được bao phủ trọn vẹn bởi 5 kết quả đầu của từng câu, sau đó lấy trung bình trên 34 câu. **Đủ** đếm số câu tìm được toàn bộ căn cứ. **MRR@10** dùng hạng đầu tiên bao phủ đủ ít nhất một khoảng. Mỗi cặp số trong bảng theo thứ tự V1 rồi V2.

| Cách tìm | PDF | Recall@5 | Đủ trong top 5 | Đủ sau mở rộng | MRR@10 |
|---|---:|---:|---:|---:|---:|
| BM25 | 158 | 53,43% → 59,31% | 16 → 18 | 19 → 18 | 0,433 → 0,521 |
| BM25 và xếp hạng lại | 158 | 51,47% → 63,24% | 16 → 19 | 20 → 20 | 0,399 → 0,535 |
| BM25, vector và xếp hạng lại | 8 | 38,24% → 55,39% | 11 → 17 | 17 → 17 | 0,297 → 0,325 |

Trên 158 PDF với BM25 và xếp hạng lại, 7 câu tăng Recall@5, 25 câu giữ nguyên và 2 câu giảm. Nhóm tìm số hiệu tăng từ 4/8 lên 8/8 câu đủ căn cứ. Nhóm hỏi trực tiếp giảm từ 7/10 xuống 5/10. Hai trường hợp nên xem trong giao diện là **DOC_136 trang 3, Điều 6 Khoản 2 Điểm a** và **DOC_066 trang 1, Điều 2 Khoản 1 Điểm b**. V2 gộp các điểm ngắn. Cả hai bằng chứng từ hạng 2 ở V1 rơi khỏi 10 kết quả đầu ở V2.

Hai cách mở rộng dùng cùng giới hạn 4 đoạn lân cận mỗi kết quả, tối đa 60 đoạn và 4.096 token nội dung. V1 lấy tối đa hai đoạn mỗi phía cùng tài liệu. V2 ưu tiên các đoạn gần nhất cùng nút cha. Ở lượt BM25 có xếp hạng lại, trung bình trên 39 câu giảm từ 1.074,62 xuống 709,31 token. Kết quả sau mở rộng chịu tác động của cả cách chia và cách chọn đoạn lân cận.

Phép thử kết hợp dùng cosine chính xác, BM25 và hợp nhất theo thứ hạng trên 8 PDF. Khi thêm ngữ cảnh cho embedding, hàm `with_context` rút ngắn phần dẫn để khớp giới hạn 128 token. Có 8.300 đoạn V2 sẽ vượt giới hạn nếu giữ nguyên toàn bộ phần dẫn. Chưa đo cấu hình kết hợp trên cả 158 PDF. Kết quả không đo khả năng từ chối khi thiếu căn cứ, độ chính xác câu trả lời hay hiệu lực văn bản.

### Kiểm thử ngoại tuyến

```sh
.venv/bin/python -m pytest -q
node --test tests/*.test.mjs
```

Các ca kiểm thử dùng PDF mẫu để kiểm tra đoạn liên trang, ký tự tiếng Việt, chú thích dính số Khoản, trích dẫn sửa đổi, phần xác thực, tính toàn vẹn của vị trí nguồn và xung đột khi lưu đánh giá.
