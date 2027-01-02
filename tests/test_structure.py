"""Offline checks for legal chunk boundaries and exact page coordinates."""
from contextlib import closing
import re
import sqlite3
from types import SimpleNamespace
import unicodedata
from zipfile import ZipFile

import pymupdf
import pytest

from backend.ingestion.manifest import build_manifest
from backend.ingestion.parser_adapter import parse_corpus
from backend.ingestion.structure import chunk_document
from backend.ingestion.structure_store import build_index


class WordTokenizer:
    """One ID per nonempty word, independent of any model cache."""

    def encode(self, text, add_special_tokens=False):
        count = len(text.split()) + (2 if add_special_tokens else 0)
        return list(range(count))


def extract(pages, *, omit=(), budget=118, tokenizer=None):
    """Check every retained character by position, even if two lines look alike."""
    tokenizer = tokenizer or WordTokenizer()
    original = dict(pages)
    rows = chunk_document(pages, tokenizer, budget=budget)
    assert pages == original
    expected = []
    for page, text in sorted(original.items()):
        excluded = set()
        for fragment in omit:
            for hit in re.finditer(re.escape(fragment), text):
                excluded.update(range(*hit.span()))
        expected.extend((page, i) for i, ch in enumerate(text)
                        if not ch.isspace() and i not in excluded)
    actual = []
    previous_end = (0, 0)
    for row in rows:
        assert row["text"].strip()
        assert len(tokenizer.encode(row["text"], add_special_tokens=False)) <= budget
        assert row["text"] == "\n".join(s["text"] for s in row["spans"])
        for span in row["spans"]:
            page, start, end = span["page"], span["start_char"], span["end_char"]
            assert previous_end <= (page, start)
            assert 0 <= start < end <= len(original[page])
            assert span["text"] == original[page][start:end]
            assert span["text"].strip()
            previous_end = (page, end)
            actual.extend((page, i) for i in range(start, end) if not original[page][i].isspace())
    assert actual == expected
    return rows


def containing(rows, phrase):
    row, = [r for r in rows if phrase in r["text"]]
    return row


def test_continuation_across_pages_preserves_both_coordinates_without_the_running_headers():
    first = "12          CÔNG BÁO/Số 559 + 560/Ngày 17-7-2019"
    second = "CÔNG BÁO/Số 559 + 560/Ngày 17-7-2019            13"
    pages = {
        1: f"{first}\nĐiều 2. Hồ sơ\n1. Người nộp hồ sơ phải cung cấp",
        2: f"{second}\n   giấy xác nhận hợp lệ.\n2. Bản sao phải được lưu trữ.\n",
    }
    rows = extract(pages, omit=[first, second])
    joined = containing(rows, "phải cung cấp")
    assert "giấy xác nhận" in joined["text"]
    assert {s["page"] for s in joined["spans"]} == {1, 2}
    assert (joined["article"], joined["clause"]) == ("Điều 2", "1")
    assert containing(rows, "Bản sao")["clause"] == "2"
    assert all("CÔNG BÁO" not in row["context"] for row in rows)


def test_keep_running_header_words_inside_real_content_and_drop_standalone_page_numbers():
    pages = {
        1: "Điều 6. Công bố\n1. Nội dung ghi trong CÔNG BÁO/Số 55/Ngày 12-7-2018 được sử dụng.\n1234\n",
        2: "1235\n2. Số văn bản là 2025.",
    }
    rows = extract(pages, omit=["1234", "1235"])
    assert containing(rows, "CÔNG BÁO/Số 55")["article"] == "Điều 6"
    assert containing(rows, "2025")["clause"] == "2"


def test_one_point_and_its_lead_have_context_but_do_not_leak_into_the_next_clause_or_article():
    pages = {1: (
        "Điều 3a. Điều kiện cấp phép\n"
        "1. Hồ sơ đề nghị gồm có:\n"
        "đ) Phiếu xác nhận.\n"
        "2. Người tiếp nhận ký tên.\n"
        "Điều 4. Thời hạn\n"
        "1. Trả kết quả trong ngày."
    )}
    rows = extract(pages)
    point = containing(rows, "Phiếu xác nhận")
    assert (point["article"], point["clause"], point["point"]) == ("Điều 3a", "1", "đ")
    evidence = point["context"] + "\n" + point["text"]
    assert "Điều 3a" in evidence and "Hồ sơ đề nghị" in evidence
    second = containing(rows, "ký tên")
    assert (second["article"], second["clause"], second["point"]) == ("Điều 3a", "2", "")
    assert "Hồ sơ đề nghị" not in second["context"]
    following = containing(rows, "Trả kết quả")
    assert (following["article"], following["clause"], following["point"]) == ("Điều 4", "1", "")
    assert "Điều 3a" not in following["context"]


def test_short_sibling_points_never_inherit_each_others_labels():
    pages = {1: "Điều 2. Thành phần\n1. Bao gồm:\na) Mục A;\nb) Mục B.\n"}
    rows = extract(pages)
    a, b = containing(rows, "Mục A"), containing(rows, "Mục B")
    assert a["clause"] == b["clause"] == "1"
    if a is b:
        assert a["point"] == ""
    else:
        assert (a["point"], b["point"]) == ("a", "b")


def test_combining_marks_and_repeated_lines_keep_their_distinct_source_positions():
    phrase = unicodedata.normalize("NFD", "Kết quả đối chiếu.")
    pages = {1: f"   Điều 3. Kiểm tra\r\n\t1. {phrase}\r\n\r\n  2. {phrase}   "}
    rows = extract(pages)
    assert [r["clause"] for r in rows if phrase in r["text"]] == ["1", "2"]


def test_reference_at_start_of_wrapped_line_is_not_a_new_heading():
    pages = {1: (
        "Điều 5. Thủ tục\n1. Người đề nghị thực hiện theo quy định tại\n"
        "Điều 9 của Luật này và hướng dẫn kèm theo.\n"
        "2. Người tiếp nhận lập hồ sơ."
    )}
    rows = extract(pages)
    assert all(r["article"] == "Điều 5" for r in rows)
    assert containing(rows, "Điều 9 của Luật này")["clause"] == "1"
    assert containing(rows, "lập hồ sơ")["clause"] == "2"


@pytest.mark.parametrize("opening,closing", [("“", "”"), ('"', '"')])
def test_quoted_replacement_cannot_take_over_the_amending_law(opening, closing):
    pages = {
        1: ("Điều 1. Sửa đổi, bổ sung một số điều\n"
            "1. Sửa đổi Điều 8 như sau:\n"
            f"{opening}Điều 8. Hồ sơ\n1. Bản chính."),
        2: (f"2. Bản sao.{closing}\n"
            "2. Bổ sung quy định khác.\nĐiều 2. Hiệu lực thi hành"),
    }
    rows = extract(pages)
    after = containing(rows, "Bổ sung quy định khác")
    assert (after["article"], after["clause"]) == ("Điều 1", "2")
    assert containing(rows, "Hiệu lực thi hành")["article"] == "Điều 2"


def test_long_clause_uses_actual_budget_and_keeps_every_word_in_order():
    pages = {1: "Điều 9. Ghi nhận\n1. " + " ".join(f"từ{i}" for i in range(270)) + "."}
    rows = extract(pages, budget=48)
    parts = [r for r in rows if "từ" in r["text"]]
    assert len(parts) >= 6
    assert all((r["article"], r["clause"]) == ("Điều 9", "1") for r in parts)
    assert re.findall(r"từ\d+", " ".join(r["text"] for r in rows)) == [f"từ{i}" for i in range(270)]


def test_contact_field_under_an_article_is_not_an_electronic_signature():
    rows = extract({1: "Điều 1. Biểu mẫu\n1. Họ và tên:\nEmail: người đề nghị\n2. Người ký xác nhận."})
    assert containing(rows, "Email: người đề nghị")["clause"] == "1"


def test_quote_begins_at_the_end_of_the_introductory_line():
    rows = extract({1: (
        "Điều 1. Sửa đổi\n1. Bổ sung nội dung sau: “\n"
        "Điều 8. Thay thế\n1. Bản chính.\n2. Bản sao.”\n"
        "2. Bổ sung nội dung tiếp theo."
    )})
    after = containing(rows, "Bổ sung nội dung tiếp theo")
    assert (after["article"], after["clause"]) == ("Điều 1", "2")


def test_wrapped_final_reference_in_a_list_cannot_reparent_the_next_clause():
    rows = extract({1: (
        "Điều 2. Sửa đổi\n25. Thay thế cụm từ tại điểm b khoản 3 Điều 31, điểm c khoản 1\n"
        "Điều 33.\n26. Bãi bỏ đoạn thứ hai."
    )})
    after = containing(rows, "Bãi bỏ đoạn thứ hai")
    assert (after["article"], after["clause"]) == ("Điều 2", "26")


@pytest.fixture
def corpus(tmp_path, vietnamese_font):
    with pymupdf.open() as pdf:
        for text in ("Điều 2. Hồ sơ\n1. Đăng ký", "tại cơ quan.\n2. Bổ sung hồ sơ."):
            page = pdf.new_page()
            page.insert_font(fontname="vn", fontfile=vietnamese_font)
            page.insert_text((50, 70), text, fontname="vn")
        with ZipFile(tmp_path / "input.zip", "w") as archive:
            archive.writestr("law.pdf", pdf.tobytes())
    build_manifest(tmp_path / "input.zip", tmp_path)
    parse_corpus(tmp_path, SimpleNamespace(prepare_chunks=lambda chunks: chunks))
    return tmp_path / "ingestion/ingestion.sqlite3", tmp_path / "chunking/structure.sqlite3"


def test_build_keeps_baseline_and_publishes_stable_links_across_pages(tmp_path, corpus):
    before, target = corpus
    original = before.read_bytes()
    snapshots = []
    for _ in range(2):
        report = build_index(tmp_path, WordTokenizer())
        assert report["documents"] == 1
        assert before.read_bytes() == original
        with closing(sqlite3.connect(target)) as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            rows = db.execute("""
                SELECT c.chunk_id,c.text,n.kind,n.label,s.page,s.start_char,s.end_char,s.text
                FROM chunks c JOIN nodes n ON n.node_id=c.parent_id JOIN spans s USING(chunk_id)
                ORDER BY c.chunk_index,s.seq
            """).fetchall()
            snapshots.append(rows)
            first = [r for r in rows if "Đăng ký" in r[1]]
            assert {r[4] for r in first} == {1, 2}
            assert all(r[2:4] == ("clause", "1") for r in first)
            assert len({r[0] for r in first}) == 1
            with closing(sqlite3.connect(before)) as baseline:
                pages = dict(baseline.execute("SELECT page,text FROM pages"))
            for _, _, _, _, page, start, end, text in rows:
                assert text == pages[page][start:end]
    assert snapshots[0] == snapshots[1]


@pytest.mark.parametrize("fault", ["missing", "changed"])
def test_corrupt_page_cannot_replace_a_published_index(tmp_path, corpus, fault):
    before, target = corpus
    build_index(tmp_path, WordTokenizer())
    good = target.read_bytes()
    with closing(sqlite3.connect(before)) as db, db:
        if fault == "missing":
            db.execute("DELETE FROM pages WHERE page=2")
        else:
            db.execute("UPDATE pages SET text='Does not match original PDF' WHERE page=1")
    with pytest.raises(ValueError):
        build_index(tmp_path, WordTokenizer())
    assert target.read_bytes() == good
