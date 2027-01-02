from backend.ingestion.structure import build_document


class Words:
    def encode(self, text, add_special_tokens=False):
        return text.split()


def test_missing_space_does_not_hide_a_clause_or_turn_a_decimal_into_a_clause():
    pages = {1: "Điều 1. Test\n3. Bắt đầu\n4.Thời hạn\n5.25% mỗi năm"}
    nodes, _, _ = build_document(pages, Words())
    assert [n.label for n in nodes if n.kind == "clause"] == ["3", "4"]


def test_quoted_term_and_attached_footnote_keep_their_parents():
    pages = {1: 'Điều 43. Danh hiệu\n1.“Huân chương” được trao cho\na) Người có công\n'
                '2. Điều kiện\na)22Thành lập cơ sở\nb) Đăng ký'}
    nodes, _, _ = build_document(pages, Words())
    assert [(n.label, nodes[n.parent].label) for n in nodes if n.kind == "point"] == [
        ("a", "1"), ("a", "2"), ("b", "2")]


def test_years_and_decimals_are_not_clause_markers_but_documented_footnotes_are():
    pages = {1: "Điều 2. Test\n1. Từ năm\n2014) đến năm\n2025. Việc lập\n"
                "2.25 phần trăm\n3.33 Người sử dụng\n33 Khoản này được sửa đổi",
             2: "4.33 Không có chú thích trên trang này"}
    nodes, _, _ = build_document(pages, Words())
    assert [n.label for n in nodes if n.kind == "clause"] == ["1", "3"]


def test_certification_preserves_source_and_detaches_from_last_clause():
    footer = "VĂN PHÒNG QUỐC HỘI    XÁC THỰC VĂN BẢN HỢP NHẤT\nSố 10"
    _, rows, _ = build_document({1: "Điều 1. Hiệu lực\n3. Nội dung\n" + footer}, Words())
    assert rows[-1]["text"] == footer
    assert not any(rows[-1][k] for k in ("article", "clause", "context"))


def test_heading_without_space_and_missing_open_quote_in_replacement():
    pages = {1: "Điều 1.Thay đổi\n1. Bổ sung Điều 9a, 9b như sau:\n“Điều 9a. A\n1. Một.”.",
             2: "Điều 9b. B\n1. Hai.”.\n2. Nội dung kế tiếp.\nĐiều 2.Hiệu lực"}
    nodes, rows, _ = build_document(pages, Words())
    assert [n.label for n in nodes if n.kind == "article"] == ["Điều 1", "Điều 2"]
    assert rows[-2]["clause"] == "2" and rows[-2]["article"] == "Điều 1"


def test_appendix_title_resets_structure_but_reference_does_not():
    pages = {1: "Điều 3. Hồ sơ\n1. Căn cứ\nPhụ lục IV và biểu mẫu.",
             2: "Phụ lục I\nDANH MỤC\nSTT\n123\nTên",
             3: "PHỤ LỤC SỐ 02\nBẢNG GIÁ"}
    nodes, chunks, _ = build_document(pages, Words())
    assert [n.label for n in nodes if n.kind == "appendix"] == ["Phụ lục I", "PHỤ LỤC SỐ 02"]
    assert chunks[0]["article"] == "Điều 3" and "Phụ lục IV" in chunks[0]["text"]
    assert "123" in chunks[1]["text"]
    assert all(not c["article"] and not c["clause"] for c in chunks[1:])


def test_repeated_open_quote_and_curly_apostrophes_in_amendments():
    pages = {1: "Điều 1. Bổ sung\n51. Bổ sung như sau:\n“Điều 10. A\n“1. Quy định.”.",
             2: "52. Bổ sung như sau:\n“3. Nội dung.’’.\n53. Kế tiếp.\nĐiều 2. Hiệu lực"}
    _, rows, _ = build_document(pages, Words())
    assert [(r["article"],r["clause"]) for r in rows] == [
        ("Điều 1","51"), ("Điều 1","52"), ("Điều 1","53"), ("Điều 2","")]
