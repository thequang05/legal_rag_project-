# Kết quả đánh giá truy xuất trên bộ VietLegal

Đối chứng dùng code retrieval tại commit `a3a9b1e` và phiên bản đã sửa trên cùng chỉ mục của từng lần đo. Parser khớp SHA-256 tại commit gốc. Môi trường đo dùng Python 3.12.16, PyMuPDF 1.28.2 và các model cục bộ được khóa revision trong [cấu hình baseline](baseline.yaml).

## Bộ câu hỏi và phạm vi

39 câu phát triển gồm 10 câu trực tiếp, 7 câu không dấu, 8 câu tra số hiệu, 9 câu nhiều bước và 5 câu thiếu căn cứ. Đã xác minh 45 đoạn theo hash của PDF, trang và vị trí ký tự. Số liệu độ phủ tính trên 34 câu có căn cứ kỳ vọng.

| Phạm vi | PDF | Trang | Chunk gốc | Chunk đã chia token |
|---|---:|---:|---:|---:|
| Mẫu 8 PDF | 8 | 409 | 5.389 | 5.576 |
| Toàn bộ | 158 | 5.551 | 71.669 | 74.415 |

## Kết quả trước và sau sửa

| Chỉ số | Mẫu 8 PDF · Gốc | Mẫu 8 PDF · Sau sửa | Toàn bộ · Gốc | Toàn bộ · Sau sửa |
|---|---:|---:|---:|---:|
| Top 5 phủ ít nhất một đoạn đúng | 16/34 | 16/34 | 12/34 | 12/34 |
| Top 5 phủ toàn bộ đoạn đúng | 11/34 | 11/34 | 10/34 | 10/34 |
| Phủ toàn bộ đoạn đúng sau mở rộng | 14/34 | 14/34 | 11/34 | 11/34 |
| MRR | 0,2544 | 0,2544 | 0,2118 | 0,2118 |
| p95 tìm kiếm và mở rộng (ms) | 1.032 | 1.126 | 3.475 | 3.191 |

- **Mẫu 8 PDF** có 3 câu đổi top 5 và 14 câu đổi đoạn sau mở rộng. Log cục bộ ở `evals/results/development.jsonl`.
- **Toàn bộ** có 0 câu đổi top 5 và 10 câu đổi đoạn sau mở rộng. Log cục bộ ở `evals/results/full.jsonl`.

Độ phủ theo các nhãn đã chốt giữ nguyên sau sửa ở cả hai phạm vi. Khi tìm trên toàn bộ kho, top 5 phủ ít nhất một đoạn ở 7/10 câu trực tiếp, 4/8 câu tra số hiệu, 1/9 câu nhiều bước và 0/7 câu không dấu. Sau mở rộng, chưa câu nhiều bước nào được phủ đủ toàn bộ đoạn cần thiết trên kho 158 PDF.

Hai bảng thời gian lấy từ các lượt đo riêng, sau khi lập chỉ mục xong, mỗi câu chạy một lượt cho mỗi nhánh. Trên toàn bộ kho, p95 giảm trong lượt đo này. Câu số 35 về bản gốc Luật Doanh nghiệp tăng từ 3.560 lên 8.938 ms. Độ trễ có thể dao động giữa các lượt chạy.

## Hồi quy

- Ứng viên chỉ có dense tại khoảng cách 0,6 bị loại ở ngưỡng 0,5. Ứng viên của BM25, kể cả ứng viên đồng thời có dense, được áp biên 0,2.
- Trong ca 4 tài liệu × 25 đoạn, code gốc loại kết quả xếp hạng đầu vì cắt 60 đoạn sau khi sắp theo ID. Phiên bản đã sửa giữ cả bốn kết quả ban đầu và áp ngân sách 4.096 token nội dung khi thêm đoạn lân cận.
- Hai ca tái hiện lỗi thất bại khi thay bằng phương thức từ commit gốc. Phiên bản đã sửa qua 53 test Python, 8 test JavaScript và smoke test embedding thật. Workflow chạy offline trên GitHub khi có push, pull request hoặc yêu cầu chạy thủ công.

Các kết quả ở đây đo truy xuất căn cứ trên bộ phát triển. Cả năm câu thiếu dữ kiện đều được retriever trả ứng viên ở hai nhánh. Cần đo riêng hành vi của tầng sinh câu trả lời nếu dùng các câu này để kiểm tra từ chối.
