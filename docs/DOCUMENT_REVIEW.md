# Quản lý văn bản, phiên bản và trích dẫn

Bản 1.1 hỗ trợ quản lý hiệu lực, kiểm tra trích dẫn và lưu từng phiên bản của văn bản.

## Quy trình trên giao diện

1. Kho tài liệu → upload nhiều PDF. Mỗi file có kết quả riêng, lỗi một file không dừng các file tiếp theo.
2. Sau xử lý, mở **Hồ sơ và duyệt nguồn**. Điền mã văn bản, tên, phiên bản, URL nguồn công bố, căn cứ xuất xứ và ghi chú hiệu lực. Có thể chưa biết ngày nhưng phải ghi rõ lý do trong ghi chú.
3. Xem các đoạn gốc để duyệt, mở PDF đối chiếu Điều/Khoản/Điểm, trang và nội dung. Parser nhận diện cấu trúc đánh số ở đầu dòng; không tự suy luận cấu trúc khi không nhận diện được. Trường chưa nhận diện để rỗng. PDF nhiều cột, bảng phức tạp và scan cần chuẩn bị/kiểm tra riêng.
4. Điền tên người duyệt, ghi chú và chọn quyết định: duyệt, từ chối, hoặc rút duyệt. Chỉ `status=ready` và `review_status=approved` tham gia `/search` và `/ask`.
5. Để cập nhật PDF, dùng **Nạp phiên bản mới** trong hồ sơ bản cũ. Bản mới có ID nội dung riêng, cùng `family_id`, mã phiên bản không trùng trong nhóm và bắt đầu chờ duyệt. Nguồn/ngày của bản cũ không được tự sao chép sang bản mới.
6. Ghi quan hệ bản đang mở **sửa đổi/bổ sung** hoặc **thay thế** đúng phiên bản đích; ghi phạm vi/căn cứ và ngày nếu biết. Cấm tự tham chiếu, trùng quan hệ và vòng lặp. Quan hệ không tự sửa nội dung hay ngày hiệu lực bản đích; người vận hành cập nhật riêng khi có căn cứ.
7. Sửa hồ sơ, thêm/gỡ quan hệ làm bản nguồn về chờ duyệt. Mỗi thay đổi dùng `expected_revision`; hồ sơ đã bị sửa ở nơi khác trả 409, cần tải lại. Lịch sử lưu snapshot trước đây theo từng lần ghi nhận.

Tên người duyệt là thông tin tự khai bởi người giữ shared API key, chưa phải danh tính được SSO xác thực hoặc phân quyền reviewer.

## Hiệu lực

- `effective_from`: ngày bắt đầu nếu xác định được; `effective_to`: ngày đầu tiên không còn áp dụng (mốc cuối không bao gồm).
- Null nghĩa là chưa xác định, không đồng nghĩa có hiệu lực vô hạn. Luôn có `validity_note` ghi căn cứ và giới hạn hiểu biết.
- Nhãn `unknown`, `not_yet_effective`, `expired`, `within_recorded_dates` chỉ so với khoảng ngày đã nhập, không xác nhận đầy đủ hiệu lực pháp lý.
- Chưa có bộ máy suy diễn hợp nhất văn bản hay lọc thời điểm áp dụng. Có thể tra cả bản cũ đã duyệt; kết quả luôn ghi phiên bản và tình trạng ngày. Không tự gọi một bản là “đang có hiệu lực”.

## Trích dẫn

Mỗi nguồn có ID PDF = SHA-256, mã văn bản, phiên bản, revision hồ sơ, URL công bố, Điều/Khoản/Điểm nếu nhận diện được, số trang PDF 1-based, paragraph_id, chunk_id và start_char/end_char trong `page.get_text('text', sort=True)`. Đoạn trích không được chuẩn hóa mất dấu/xuống dòng.

SQLite giữ đoạn gốc và offsets. Vector result chỉ là ứng viên, phải khớp nội dung SQLite. Trình xem mở đúng PDF/trang, đánh dấu các vị trí khớp đoạn và hiển thị nguyên văn cùng định danh; một trang có đoạn lặp có thể có nhiều vùng được đánh dấu. API đoạn nguồn cho phép đối chiếu độc lập.

`/ask` dùng LLM chọn quote. Backend yêu cầu quote liên tục khớp chính xác nguồn đã truy xuất, citation ID hợp lệ, danh sách claim không rỗng; sau đó tự dựng `answer` từ quote, bỏ mọi lời diễn giải ngoài schema. Từng claim có citation, không có kết luận tự do không kèm nguồn. Nguồn bị xóa, rút duyệt hoặc đổi revision trong lúc sinh thì đáp án bị bỏ. Đây là trả lời bằng trích đoạn; không phải chứng minh suy luận pháp lý hoặc bảo đảm đã chọn đủ mọi ngoại lệ.

## Ingestion và xóa

- SHA-256 toàn file chống trùng. Upload trùng không ghi đè metadata; muốn sửa hồ sơ dùng PATCH có revision.
- Cùng bytes không được gán sang nhóm/phiên bản khác. Phiên bản khác bytes có namespace vector riêng; bản lỗi không trở thành nguồn.
- PDF và nội dung nguồn của từng ID không có API ghi đè. Đổi nội dung phải nạp bản mới. Sửa nhãn phiên bản qua hồ sơ có kiểm tra trùng nhóm, reset duyệt và lịch sử revision.
- Xóa đúng một ID dọn PDF, vector và chunks của ID đó; bản khác giữ nguyên. Giữ tombstone metadata, quan hệ và lịch sử để không âm thầm đổi đích citation cũ. `/documents/{id}` và nguồn file/đoạn trả 404 sau xóa; lịch sử và danh sách versions vẫn thấy bản đã xóa.
- Nạp lại đúng bytes đã xóa phục hồi cùng ID/nhóm/metadata/tên gốc, xử lý lại và bắt buộc duyệt lại. Không tự đưa bản phục hồi vào tra cứu.
- Job `processing` bị gián đoạn về queued; job deleting tiếp tục dọn khi restart. Dùng một process mỗi DATA_DIR.
- Nâng chunk schema 2 → 3 nạp lại từ PDF hiện có, không cần xóa kho. Không đổi embedding model trên cùng DATA_DIR. Dữ liệu cũ chưa có hồ sơ pháp lý được đưa về chờ duyệt.
