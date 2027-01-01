# Nạp PDF luật từ tệp ZIP

Lệnh `scripts/ingest_corpus.py` kiểm tra từng PDF trong ZIP, lưu bản gốc theo SHA-256 và tạo danh sách nguồn cho bước trích xuất văn bản. Lệnh chạy độc lập với mô hình tìm kiếm và bộ nhãn đánh giá.

## Luồng xử lý và lựa chọn thiết kế

1. Khóa kho ghi. Sao chép ZIP vào thư mục tạm và tính SHA-256 trong cùng lượt đọc. Nếu đường dẫn ZIP bị thay sau đó, dữ liệu được nạp vẫn khớp mã đã ghi. Cách này tốn thêm dung lượng tạm tối đa bằng hạn mức ZIP.
2. Kiểm tra danh sách mục trước khi giải nén. Ghi PDF vào tên tạm do chương trình tạo, xác minh kích thước, CRC, SHA-256, đầu và cuối PDF, số trang và dấu hiệu PyMuPDF phải tự sửa cấu trúc. Quy tắc nghiêm có thể loại tệp vẫn mở được trên trình đọc khoan dung. Kiểm tra này chưa kết luận được chất lượng chữ trên từng trang.
3. Lưu PDF theo SHA-256 và đăng ký duy nhất theo cặp `scope` và `sha256`. Tên tệp có thể thay đổi nên chỉ dùng để tra nguồn. Hai trường trạng thái riêng giúp kiểm soát việc xử lý và việc duyệt độc lập.
4. Ghi hai tệp JSONL trước khi hoàn tất giao dịch SQLite. Khi gặp lỗi ghi đã kiểm thử, hoàn tác giao dịch, xóa PDF vừa thêm và phục hồi JSONL trước đó. Đây là cơ chế xử lý ngoại lệ trong tiến trình. Khả năng tiếp tục sau khi tiến trình bị dừng đột ngột hoặc mất điện chưa được kiểm chứng.

## Chạy lại trong kho tạm

Từ thư mục gốc dự án, chạy hai lượt trên cùng thư mục tạm để kiểm tra tính lặp lại. ZIP nằm cạnh thư mục dự án.

```sh
review_dir=$(mktemp -d)
for run in 1 2
do
    .venv/bin/python scripts/ingest_corpus.py ../VietLegal-Searchable-PDF.zip \
        --data-dir "$review_dir" \
        --expected-sha256 4f57217e0db2a54775bccc6dbe7d67299636f3b94ee7cb7bb9f966fe7832a018 || break
    shasum -a 256 "$review_dir/ingestion/manifest.jsonl"
done
```

Dùng `--data-dir` để chọn một thư mục dữ liệu khác. Tham số `--expected-sha256` là tùy chọn để so khớp ZIP với bản đã đo. Với ZIP mới, dùng checksum tương ứng.

## Kết quả kiểm tra ngày 01/01/2027

Hai lượt phải có cùng mã manifest trong cùng một kho. Hai lượt nạp vào kho trống đều chặn truy cập CSV, Excel và TSV. Kết quả được đối chiếu với ZIP, PDF gốc và kho hiện có. Mọi trường đều khớp giữa hai kho sau khi bỏ qua UUID riêng của từng kho.

| Kiểm tra | Kết quả trên ZIP VietLegal |
|---|---|
| Số SHA-256 PDF phân biệt | 158/158 |
| Số trang theo cấu trúc PDF | 5.551 |
| Tổng dung lượng PDF | 98.018.991 byte |
| Bản trùng trong ZIP / PDF bị loại | 0 / 0 |
| Đối chiếu từng byte với ZIP và thư mục PDF gốc | Khớp 158/158 |
| Chạy lại trên cùng thư mục | Giữ nguyên ID và nội dung manifest |
| Số lần mở CSV, Excel hoặc TSV trong hai lượt | 0 |
| Trạng thái ban đầu | 158 nguồn có `legal`, `pending`, `draft` |

### Các trường hợp kiểm thử

Bộ kiểm thử dùng một ZIP chứa ba PDF khác nhau và năm bản sao. Cả năm bản sao được nhận diện đúng. Sáu mẫu hỏng được thử riêng, mỗi lần kèm một PDF hợp lệ. Các tỷ lệ phát hiện chỉ áp dụng cho mẫu thử vì bộ dữ liệu thật không có tệp trùng hoặc hỏng.

| Tình huống | Kết quả |
|---|---|
| PDF rỗng, chỉ có phần đầu, thiếu EOF, thiếu trailer, thiếu xref hoặc sai startxref | Loại 6/6 mẫu hỏng và giữ 6/6 mẫu hợp lệ. |
| Liên kết tượng trưng trỏ ra ngoài kho | Chặn 5/5 đường dẫn thử gồm SQLite, ba tệp phụ và tệp khóa. |
| Lỗi ghi từng tệp JSONL hoặc SQLite bị khóa khi hoàn tất giao dịch | Khôi phục dữ liệu của lô trước trong cả 3 trường hợp. |
| Thay ZIP sau khi tính SHA-256 | Tên PDF và mã SHA-256 vẫn khớp bản đã kiểm tra. |

Cả 41 kiểm thử nạp dữ liệu đều đạt trên Python 3.12.16 và PyMuPDF 1.28.2.

## Kiểm tra bản lưu

`data/ingestion/manifest.jsonl` chứa một dòng cho mỗi mục PDF hợp lệ trong ZIP đã nạp. Cùng nội dung dưới nhiều tên sẽ dùng chung `file_id` và cùng bản lưu tại `data/raw/legal/<sha256>.pdf`. Tên chỉ dùng để tra lại mục trong ZIP. `file_id` là UUID tạo lúc đăng ký lần đầu trong một kho. Dùng SHA-256 để đối chiếu giữa các kho độc lập.

Bảng `source_files` trong `data/ingestion/ingestion.sqlite3` lưu các nguồn qua nhiều lần nạp, với khóa duy nhất theo `scope` và `sha256`. Cột `parse_status` theo dõi xử lý nội dung, cột `review_status` theo dõi duyệt nguồn. Nạp lại giữ nguyên hai trạng thái. Việc trích xuất văn bản, chia đoạn và xác minh vị trí ký tự diễn ra ở bước xử lý nội dung.

```sh
sqlite3 -readonly data/ingestion/ingestion.sqlite3 \
    'SELECT scope, parse_status, review_status, COUNT(*), COUNT(DISTINCT sha256), SUM(page_count)
     FROM source_files GROUP BY scope, parse_status, review_status'
.venv/bin/python -B -m pytest -q tests/test_batch_ingestion.py tests/test_ingestion_integrity.py
env OPENAI_API_KEY= BACKEND_API_KEY= HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 ANONYMIZED_TELEMETRY=False .venv/bin/python -B -m pytest -q
node --test tests/frontend.test.mjs
```

Đoạn lệnh sau đối chiếu kho vừa nạp ở chế độ chỉ đọc, khi tất cả nguồn còn ở trạng thái ban đầu. Đoạn kiểm tra dừng ở sai lệch đầu tiên.

```sh
.venv/bin/python -B - <<'PY'
from pathlib import Path
from hashlib import sha256
import json, sqlite3
from zipfile import ZipFile

base = Path("data")
folder = base / "ingestion"
rows = [json.loads(line) for line in (folder / "manifest.jsonl").read_text().splitlines()]
assert len(rows) == len({r["sha256"] for r in rows}) == 158
assert sum(r["page_count"] for r in rows) == 5551
assert not (folder / "rejected.jsonl").read_bytes()
db = sqlite3.connect(f"file:{folder}/ingestion.sqlite3?mode=ro", uri=True)
db.row_factory = sqlite3.Row
sources = {r["file_id"]: dict(r) for r in db.execute("SELECT * FROM source_files WHERE scope='legal'")}
db.close()
assert len(sources) == len({r["file_id"] for r in rows}) == 158
archive = Path("../VietLegal-Searchable-PDF.zip")
digest = sha256(archive.read_bytes()).hexdigest()
assert digest == "4f57217e0db2a54775bccc6dbe7d67299636f3b94ee7cb7bb9f966fe7832a018"
with ZipFile(archive) as z:
    assert sorted(r["filename"] for r in rows) == sorted(i.filename for i in z.infolist() if not i.is_dir())
    for r in rows:
        assert r["archive_sha256"] == digest
        assert (r["scope"], r["parse_status"], r["review_status"]) == ("legal", "pending", "draft")
        assert sources[r["file_id"]].items() <= r.items()
        content = z.read(r["filename"])
        assert sha256(content).hexdigest() == r["sha256"] and len(content) == r["size_bytes"]
        assert r["storage_key"] == f'raw/legal/{r["sha256"]}.pdf'
        assert content == (base / r["storage_key"]).read_bytes()
        assert content == (base / "VietLegal-Searchable-PDF" / r["filename"]).read_bytes()
print("Khớp 158/158 PDF, 5.551 trang theo manifest.")
PY
```

## Xử lý lỗi

- **Mã thoát 0** — Toàn bộ PDF hợp lệ. Số bản trùng được đếm theo nội dung trong ZIP.
- **Mã thoát 1** — Có PDF bị loại, chẳng hạn PDF hỏng, có mật khẩu hoặc vượt giới hạn trang. Các tệp hợp lệ vẫn được đăng ký.
- **Mã thoát 2** — ZIP bị cách ly hoặc có lỗi khi chạy. Kiểm tra thông báo trên terminal. ZIP sai hash kỳ vọng, sai CRC, chứa đường dẫn nguy hiểm, liên kết, tên trùng, mục ngoài PDF hoặc vượt hạn mức đều bị loại cả lô trước khi công bố PDF.

Cách ly là từ chối nhập ZIP và ghi nguyên nhân vào `data/ingestion/rejected.jsonl`. ZIP đầu vào vẫn ở vị trí gốc. Tệp này ghi các mục bị loại của lượt kiểm tra gần nhất. Khi cả ZIP bị cách ly hoặc toàn bộ PDF bị loại, manifest hợp lệ trước đó được giữ lại. Đối chiếu mã thoát và `archive_sha256` để xác định lượt chạy.

Giới hạn mặc định là 256 MiB cho ZIP, 2.000 mục, 512 MiB tổng dung lượng sau giải nén, 20 MiB và 500 trang mỗi PDF. Hỗ trợ ZIP lưu trực tiếp hoặc nén Deflate.
