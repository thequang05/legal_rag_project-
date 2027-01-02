"""Legal units and bounded retrieval chunks backed by exact page spans."""
from dataclasses import dataclass, field
import re
from unicodedata import normalize

GAZETTE = re.compile(
    r"(?:\d+\s*)?CÔNG\s+BÁO\s*/\s*Số\s*[\d +–\u00ad-]+\s*/\s*Ngày\s*\d{1,2}[-/\u00ad]\d{1,2}[-/\u00ad]\d{4}(?:\s+\d+)?$",
    re.I,
)
CHAPTER = re.compile(r"^Chương\s+([IVXLCDM]+|\d+)(?:[.:]?\s+(.+))?$")
SECTION = re.compile(r"^Mục\s+(\d+[a-zđ]?)(?:[.:]?\s+(.+))?$")
ARTICLE = re.compile(r"^(Điều\s+\d+[a-zđ]?)(?:[.:](?!\d)|$)")
CLAUSE = re.compile(r'^(?:Khoản\s+)?(\d{1,3}[a-zđ]?)[.)](?=\s|[^\W\d_]|[“"])')
FOOTNOTED_CLAUSE = re.compile(r"^(\d{1,3})\.(\d{1,3})\s+\S")
CLAUSE_NOTE = re.compile(r"(?m)^[ \t]*(\d{1,3})[ \t]+Khoản này\b")
# Superscript footnote digits can be joined to both the marker and the first word.
POINT = re.compile(r"^([a-zđ]{1,2})\)(?=\s|\d{1,3}[^\W\d_])")
SIGNATURE = re.compile(r"^(?:Người ký|Ký bởi|Email|Cơ quan|Thời gian ký|Ngày ký):", re.I)
APPENDIX = re.compile(r"Phụ lục(?:\s+(?:số\s+)?(?:\d+|[IVXLCDM]+))?", re.I)


@dataclass
class Node:
    kind: str
    label: str
    parent: int | None
    lines: list = field(default_factory=list)


def _lines(pages, omitted):
    for p, text in sorted(pages.items()):
        lines = list(re.finditer(r"(?m)^[^\S\n]*(\S(?:[^\n]*\S)?)[^\S\n]*$", text))
        # Use individual lines even for PDF layouts with large vertical gaps.
        if not lines and text.strip():
            raise ValueError(f"Cannot read page {p}")
        publication = bool(lines and lines[0][1].startswith("VĂN PHÒNG CHÍNH PHỦ XUẤT BẢN")
                           and "congbao.chinhphu" in text)
        signature = bool(p == 1 and lines and re.match(r"^(?:Người ký|Ký bởi):", lines[0][1], re.I))
        for i, m in enumerate(lines):
            start, end = m.span(1)
            line = normalize("NFC", m[1])
            reason = None
            if publication:
                reason = "publisher"
            elif (i < 6 or i == len(lines)-1) and GAZETTE.fullmatch(line):
                reason = "gazette"
            elif signature and i < 5 and SIGNATURE.match(line):
                reason = "signature"
            elif (i in (0, len(lines)-1) and len(lines) > 1 and re.fullmatch(r"\d{1,4}", line)
                  and not 1900 <= int(line) <= 2100):
                reason = "page_number"
            if reason != "signature":
                signature = False
            if reason:
                omitted.append((p, start, end, m[1], reason))
            else:
                yield p, start, end, line


def _tree(pages, omitted):
    nodes = [Node("document", "", None)]
    ranks = ["document", "certification", "appendix", "chapter", "section", "article", "clause", "point"]
    notes = {p: set(CLAUSE_NOTE.findall(text)) for p, text in pages.items()}
    active = [0]
    quoted = 0
    previous = ""
    for page, start, end, line in _lines(pages, omitted):
        path = {nodes[i].kind for i in active}
        kind, label = None, ""
        if not quoted:
            if " ".join(line.split()) == "VĂN PHÒNG QUỐC HỘI XÁC THỰC VĂN BẢN HỢP NHẤT":
                # Preserve the certification separately from the final provision.
                kind, label = "certification", "Xác thực văn bản hợp nhất"
            elif APPENDIX.fullmatch(line):
                kind, label = "appendix", line
            elif (m := CHAPTER.fullmatch(line)) and (not m[2] or m[2].isupper()):
                kind, label = "chapter", "Chương " + m[1]
            elif (m := SECTION.fullmatch(line)) and (not m[2] or m[2].isupper()):
                kind, label = "section", "Mục " + m[1]
            elif m := ARTICLE.match(line):
                reference = (not line[m.end():].strip() and previous
                             and not previous.endswith((".", ":", "!", "?")) and not previous.isupper())
                # An amendment can list multiple replacements but omit an opening quote.
                # Only infer it for a target explicitly listed in the lead-in.
                lead = " ".join(pages[p][a:b] for p,a,b in nodes[active[-1]].lines[:4]).split("“")[0]
                number = m[1].split()[-1]
                if ("clause" in path and previous.endswith((":", "”.", "”;"))
                        and "như sau:" in lead and re.search("sửa đổi|bổ sung", lead, re.I)
                        and re.search(r"Điều\s+(?:\d+[a-zđ]?,\s*)*" + number + r"\b", lead)):
                    quoted = 1
                elif not reference:
                    kind, label = "article", " ".join(m[1].split())
            elif "article" in path and (m := CLAUSE.match(line)):
                kind, label = "clause", m[1]
            elif ("article" in path and (m := FOOTNOTED_CLAUSE.match(line))
                  and m[2] in notes[page]):
                kind, label = "clause", m[1]
            elif "article" in path and (m := POINT.match(line)):
                kind, label = "point", m[1]
        # Quoted replacement provisions belong to the amending provision.
        # Some gazettes repeat the opening quote for the first numbered paragraph.
        if quoted or re.match(r'^(?:.*?:\s*)?[“"]', line):
            marks = line.replace("’’", "”").replace("''", "”")
            if quoted and re.match(r"^“1\.\s", line) and not previous.endswith(":"):
                quoted -= 1
            quoted = max(0, quoted + marks.count("“") - marks.count("”"))
            if marks.count('"') % 2:
                quoted = int(not quoted)
        previous = line
        if kind:
            while (nodes[active[-1]].kind == "certification"
                   or ranks.index(nodes[active[-1]].kind) >= ranks.index(kind)):
                active.pop()
            nodes.append(Node(kind, label, active[-1]))
            active.append(len(nodes)-1)
        nodes[active[-1]].lines.append((page, start, end))
    return nodes


def _path(nodes, i):
    path = {}
    while i is not None:
        node = nodes[i]
        path[node.kind] = i
        i = node.parent
    return path


def _segments(pages, lines):
    result = []
    for p, start, end in lines:
        if (result and result[-1][0] == p
                and not pages[p][result[-1][2]:start].strip()):
            result[-1] = (p, result[-1][1], end)
        else:
            result.append((p, start, end))
    return result


def _text(pages, spans):
    return "\n".join(pages[p][start:end] for p, start, end in spans)


def _boundaries(text, tokenizer, budget, preferred):
    """Pack complete sibling provisions, then sentences, then words, in order."""
    start = 0
    while start < len(text):
        tail = text[start:]
        if hasattr(tokenizer, "encode_with_offsets"):
            offsets = tokenizer.encode_with_offsets(tail)
            if len(offsets) <= budget:
                yield start, len(text)
                return
            limit = offsets[budget-1][1]
        else:
            if len(tokenizer.encode(tail, add_special_tokens=False)) <= budget:
                yield start, len(text)
                return
            lo, hi = 1, len(tail)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len(tokenizer.encode(tail[:mid], add_special_tokens=False)) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            limit = lo
        if limit <= 0:
            raise ValueError("No usable token boundary")
        candidates = [x-start for x in preferred if start < x <= start+limit]
        cut = max(candidates, default=0)
        if cut < limit * .35:
            sentences = [m.end() for m in re.finditer(r'[.;!?](?=\s)', tail[:limit+1])
                         if m.end() <= limit]
            cut = max(sentences, default=0)
        if cut < limit * .35:
            cut = max((m.start() for m in re.finditer(r"\s+", tail[:limit+1])), default=0)
        cut = cut or limit
        while cut > 0 and len(tokenizer.encode(tail[:cut].rstrip(), add_special_tokens=False)) > budget:
            cut -= 1
        if not tail[:cut].strip():
            raise ValueError("Token budget too small for source")
        yield start, start+len(tail[:cut].rstrip())
        start += cut
        while start < len(text) and text[start].isspace():
            start += 1


def _slice(pages, spans, left, right):
    pos = 0
    for p, start, end in spans:
        a = start + max(0, left - pos)
        b = min(end, start + right - pos)
        if a < b:
            yield dict(page=p, start_char=a, end_char=b, text=pages[p][a:b])
        pos += end-start+1


def _group(nodes):
    # Group a heading with its first clause, and each clause with its own points.
    groups = []
    for i, node in enumerate(nodes):
        if not node.lines:
            continue
        if node.kind == "clause" and groups and groups[-1] == [node.parent]:
            groups[-1].append(i)
        elif node.kind == "point" and groups and node.parent in groups[-1]:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def build_document(pages, tokenizer, budget=118):
    if budget < 1:
        raise ValueError("Invalid token budget")
    omitted = []
    nodes = _tree(pages, omitted)
    chunks = []
    for group in _group(nodes):
        spans = _segments(pages, [s for i in group for s in nodes[i].lines])
        text = _text(pages, spans)
        positions = []
        pos = 0
        for p, start, end in spans:
            for i in group:
                page, a, _ = nodes[i].lines[0]
                if page == p and start <= a < end:
                    positions.append((pos+a-start, i))
            pos += end-start+1
        preferred = [a for a, i in positions if nodes[i].kind == "point"]
        for left, right in _boundaries(text, tokenizer, budget, preferred):
            pieces = list(_slice(pages, spans, left, right))
            covered = [i for (a, i), b in zip(positions, [x[0] for x in positions[1:]]+[len(text)])
                       if a < right and b > left]
            path = _path(nodes, covered[-1])
            points = [nodes[i].label for i in covered if nodes[i].kind == "point"]
            parent = path.get("clause", path.get("article", covered[0]))
            content = "\n".join(s["text"] for s in pieces)
            if content != text[left:right]:
                raise ValueError("Source mapping changed")
            context = []
            for level, width in (("article", 140), ("clause", 200)):
                if level in path:
                    lead = _text(pages, _segments(pages, nodes[path[level]].lines))
                    if not content.startswith(lead[:min(width, len(content))]) and lead[:width] not in content:
                        context.append(" ".join(lead[:width].split()))
            labels = {kind: nodes[path[kind]].label if kind in path else ""
                      for kind in ("chapter", "section", "article", "clause")}
            chunks.append(dict(**labels, point=points[0] if len(points)==1 else "",
                               points=points, parent=parent, members=covered, text=content,
                               context=" | ".join(context), spans=pieces))
    return nodes, chunks, omitted


def chunk_document(pages, tokenizer, budget=118):
    return build_document(pages, tokenizer, budget)[1]
