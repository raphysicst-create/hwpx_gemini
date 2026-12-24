#!/usr/bin/env python3
"""이름표가 붙은 빈칸 찾기: 표에서 '성명' 옆(또는 아래) 빈 칸, 줄 속 '성명: ______', '신청인        (인)'.

누름틀이 없는 서식용이다. 찾은 자리는 고치기 목록에서 쓰는 키로 나타낸다.
  cell:<표>:<줄>:<칸>    빈 표 칸(글 전체를 넣는다)
  blank:<문단>:<순서>    문단 안에서 몇 번째 빈자리(그 자리의 띄어쓰기·밑줄만 바꾼다)
이름은 겹치지 않을 만큼만 길게 짓는다: '성명' → '보호자 성명' → '학생 정보 성명#2'(명단의 둘째 줄).
조금 채운 뒤 예전 이름으로 다시 불러도 다른 칸에 들어가면 안 되므로, 번호는 채워도 변하지 않는 것(표 번호, 이름표의 순서,
이름표에서 몇 번째 칸인가)으로만 매기고 이미 글이 든 칸도 함께 센다. 신청자 성명을 채운 뒤의 '성명'도 보호자 칸이 되지 않는다.

검증: python tests/test_labels.py
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import islice
from typing import Iterable, NamedTuple

from lxml import etree

from hwpx_slots import WHITESPACE, _all_text, _normalized_len, cell_edit_block_reason, owned_cells, squeeze
from name_clock import ScanLimit, check_time

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
BLANK_PREFIX = "blank:"
MAX_LABEL_CHARS = 30            # 이보다 긴 글은 이름표가 아니라 설명으로 본다
MAX_LINE_CHARS = 1000           # 이보다 긴 문단에서는 빈자리를 찾지 않는다
MAX_MARKS = 60                  # 한 줄에서 볼 쌍점·밑줄 자리 수
MAX_GRID = 15_000               # 문서의 표 칸 수(합친 칸은 넓이로, 표 속 표의 칸은 겹친 표 수만큼) 상한. 넘으면 이름을 찾지 않고 알린다
MAX_LINE_WORK = 6_000_000       # 문서의 줄을 훑는 일의 상한. 아래 값과 줄마다 (글자 수 x 쌍점·밑줄·괄호 수)를 더한다
LINE_BASE = 200                 # 문단 하나(겹친 문단은 겹친 수만큼), 누름틀 하나
PIECE_BASE = 40                 # 글 조각(run, t) 하나
MAX_NODES = 300_000             # 문서의 XML 요소 수 상한(본문 + header.xml)
MAX_TEXT = 1_000_000            # 문서의 글자 수 상한

GAP = r"[ \t\u00a0\u3000_]"
NOT_GAP = r"(?<![ \t\u00a0\u3000_])"          # 이어진 띄어쓰기는 첫 글자에서만 찾기 시작한다(길이에 비례)
SEAL = r"(?:\(\s*(?:인|서명|날인|서명\s*(?:또는|및)\s*(?:날인|인))\s*\)|㊞)"
YEAR = r"(?:(?:19|20)\d{0,2})?"
DATE = rf"{YEAR}{GAP}*+년{GAP}{{2,}}+월{GAP}{{2,}}+일|{YEAR}{GAP}*+\.{GAP}{{2,}}+\.{GAP}{{2,}}+\.?"
SEAL_RE = re.compile(SEAL)
DATE_RE = re.compile(DATE)
DATE_LINE_RE = re.compile(rf"{GAP}*+({DATE}){GAP}*+")
SEAL_LINE_RE = re.compile(rf"({GAP}{{2,}}+){SEAL}{GAP}*+")
PHONE_RE = re.compile(r"(?=.*\s)[\s(]*[-–)][\s]+[-–]?\s*")                          # '    -     -    ', '(   )    -   '
GAP_RE = re.compile(rf"{GAP}*+")
WIDE_RE = re.compile(rf"{GAP}{{3,}}+")
LINE_RE = re.compile(rf"[:：]|(?<!_)_{{3,}}+|{NOT_GAP}{GAP}{{3,}}+(?={SEAL})")
NEXT_LABEL_RE = re.compile(r"(?:[^\s:：_] ?){1,15}[:：]|(?:[가-힣][ \u3000]+){1,6}[가-힣]\s*[:：]")
CUT_RE = re.compile(rf"\t|_+|{SEAL}|니다\.\s*|{NOT_GAP}{GAP}{{2,}}+(?=(?:[^\s:：_] ?){{2,15}}$)"
                    rf"|(?:(?<=\S\S)|(?<=[^\s가-힣])){GAP}{{3,}}+(?=[가-힣](?:{GAP}++[가-힣]){{0,6}}$)")          # 이름표가 시작하는 곳
MARK_RE = re.compile(r"^(?:[\s○◦❍●•∙·※*▶▷◆◇▪\-–]+|\d{1,2}[.)]\s*|[가-하][.)]\s*|\(\d{1,2}\)\s*|[①-⑳]\s*)+")
SPACED_RE = re.compile(r"[가-힣](?: [가-힣])+")
SENTENCE_RE = re.compile(r"(?:니다|세요|시오)[.!]?$")
LIST_ITEM_RE = re.compile(r"\s*(?:[○◦❍●•∙·※▶▷◆◇▪\-–]|\d{1,2}[.)]|[가-하][.)]|[①-⑳])")
CHECKBOX_RE = re.compile(r"[□☐■☑✓]")
MARK_CHARS_RE = re.compile(r"[:：(㊞]|_{3,}+")


def grid_too_big(root: etree._Element) -> bool:
    area = sum(1 for cell in root.iter(HP + "tc") for _ in cell.iterancestors(HP + "tbl"))
    check_time()
    for span in root.iter(HP + "cellSpan"):
        area += max(_number(span, "rowSpan", 1), 1) * max(_number(span, "colSpan", 1), 1) - 1
    return area > MAX_GRID


def lines_too_big(root: etree._Element) -> bool:
    """줄 속 빈자리를 찾는 일이 상한을 넘는가. 찾기 전에 문서를 한 번만 훑어 센다."""
    work = PIECE_BASE * sum(1 for _ in root.iter(HP + "run", HP + "t")) + LINE_BASE * sum(1 for _ in root.iter(HP + "fieldBegin"))
    for paragraph in root.iter(HP + "p"):
        check_time()
        if work > MAX_LINE_WORK:
            return True
        line = read_line(paragraph)
        marks = 0 if line is None else sum(1 for _ in islice(MARK_CHARS_RE.finditer(line.text), MAX_MARKS))
        depth = max(sum(1 for _ in paragraph.iterancestors(HP + "p")), 1)      # 표 칸 속 문단까지는 1
        work += LINE_BASE * depth + (len(line.text) * marks if marks else 0)
    return work > MAX_LINE_WORK


def check_size(root: etree._Element, header: etree._Element | None) -> None:
    """빈칸 이름을 쓰는 도구가 맨 먼저 부른다. 상한보다 큰 문서는 일부만 찾지 않고 멈춘다."""
    nodes = sum(1 for part in (root, header) if part is not None for _ in part.iter())
    if nodes > MAX_NODES or sum(map(len, root.itertext())) > MAX_TEXT \
            or grid_too_big(root) or lines_too_big(root):
        raise ScanLimit("표 칸이나 줄이 너무 많은 문서라 빈칸의 이름을 찾지 못했습니다. "
                        "slots_hwpx의 자리(slots)를 보고 slot_changes로 채우세요")


def clean_label(text: str) -> str:
    """이름표로 쓸 글('1. 성    명 :' → '성명'). 이름표가 아니면 빈 글."""
    if len(text) > 400:
        return ""
    label = MARK_RE.sub("", " ".join(text.split())).rstrip(" :：")
    if SPACED_RE.fullmatch(label):
        label = squeeze(label)
    if (not re.search(r"[가-힣A-Za-z]", label) or len(squeeze(label)) > MAX_LABEL_CHARS
            or CHECKBOX_RE.search(label) or SENTENCE_RE.search(label) or SEAL_RE.search(label)):
        return ""
    return label


# ---------------------------------------------------------------- 줄 속 빈자리

class Spot(NamedTuple):
    label: str                 # 빈 글이면 이름표 없는 도장 자리(표 칸의 이름을 따른다)
    start: int
    end: int
    wipe: bool = False         # 밑줄·날짜 틀이면 그 글을 모두 지우고 넣는다. 띄어쓰기면 너비를 지킨다
    colon: bool = True         # 이름표 뒤에 쌍점이 있는가
    filled: bool = False       # '성명: 김하나'처럼 이미 글이 있는 자리(순서를 셀 때만 쓴다)


class Line(NamedTuple):
    text: str                                                  # 탭은 '\t'로 넣어 이은 글
    pieces: list[tuple[etree._Element, str, int, int]]         # (요소, 'text'/'tail', 시작, 끝)


def read_line(paragraph: etree._Element) -> Line | None:
    """문단의 제 글. 누름틀·그림·표를 품었거나 글 안에 다른 표시가 있으면 None."""
    pieces: list[tuple[etree._Element, str, int, int]] = []
    parts: list[str] = []
    at = 0
    for run in paragraph.findall(HP + "run"):
        for node in run:
            if node.tag == HP + "ctrl":
                if node.find(HP + "fieldBegin") is not None or node.find(HP + "fieldEnd") is not None:
                    return None
                continue
            if node.tag == HP + "secPr":
                continue
            if node.tag != HP + "t":
                return None
            for element, attr in [(node, "text"), *((child, "tail") for child in node)]:
                if element is not node:
                    if len(element) or element.text:
                        return None
                    parts.append("\t")
                    at += 1
                value = getattr(element, attr) or ""
                pieces.append((element, attr, at, at + len(value)))
                parts.append(value)
                at += len(value)
                if at > MAX_LINE_CHARS:
                    return None
    return Line("".join(parts), pieces) if pieces else None


def find_spots(text: str) -> list[Spot]:
    """한 줄의 이름표 자리들(앞에서부터). 뒤가 줄 끝·(인)·다음 이름표일 때만 빈자리로 보고, 글이 있으면 filled로 넣는다."""
    if m := DATE_LINE_RE.fullmatch(text):
        return [Spot("날짜", m.start(1), m.end(1), True)]
    if m := SEAL_LINE_RE.fullmatch(text):
        return [Spot("", 0, m.end(1), "_" in m[1], False)]
    spots: list[Spot] = []
    seen = 0                                                   # 여기까지는 앞 자리가 썼다
    for m in islice(LINE_RE.finditer(text), MAX_MARKS):
        if m.start() < seen:
            continue
        colon = text[m.start()] in ":："
        head = text[seen:m.start()].rstrip()
        cut = max((c.end() for c in CUT_RE.finditer(head)), default=0)
        if not cut and spots and spots[-1].filled and (gap := WIDE_RE.search(head, GAP_RE.match(head).end())):
            cut = gap.end()                                    # '성별: 남   반: ____'의 '남'은 앞 이름표의 값이다
        if not colon and spots and spots[-1].filled and not cut:
            continue                                           # '신청인: 김하나      (인)'의 (인) 앞은 이미 채운 자리다
        label = clean_label(head[cut:])
        start = m.end() if colon else m.start()
        end = GAP_RE.match(text, start).end()
        rest = text[end:]
        if colon and (date := DATE_RE.match(text, end)):
            start, end, rest, wipe = date.start(), date.end(), text[date.end():].strip(), True
            fits = not rest or SEAL_RE.match(rest)
        else:
            wipe = "_" in text[start:end]
            wide = end - start >= 2 or "\t" in text[start:end]
            fits = not rest or SEAL_RE.match(rest) or (wide and NEXT_LABEL_RE.match(rest))
        if label and fits:
            spots.append(Spot(label, start, end, wipe, colon))
            seen = end
        elif colon:
            seen = m.end()
            if label:
                spots.append(Spot(label, start, start, filled=True))
    return spots


def is_bare(text: str, spot: Spot) -> bool:
    """'성명:'처럼 뒤에 빈자리가 보이지 않는 이름표."""
    return spot.end - spot.start < 2 and "\t" not in text[spot.start:spot.end]


def line_spots(paragraph: etree._Element) -> tuple[Line, list[Spot]] | None:
    """문단의 이름표 자리. 바로 아래 문단이 목록이면 '준비물:'은 제목이지 빈칸이 아니다. 표 칸의 '성명:'은 옆 칸이 빈칸이다."""
    line = read_line(paragraph)
    if line is None:
        return None
    spots = find_spots(line.text)
    if spots and not spots[-1].filled and is_bare(line.text, spots[-1]) and spots[-1].end == len(line.text):
        below = paragraph.getnext()
        inside = next(paragraph.iterancestors(HP + "tc"), None) is not None
        if inside or (below is not None and below.tag == HP + "p" and (
                below.find(HP + "run/" + HP + "tbl") is not None
                or LIST_ITEM_RE.match("".join(t.text or "" for t in below.findall(HP + "run/" + HP + "t"))))):
            spots.pop()
    return (line, spots) if spots else None


def has_blanks(spots: list[Spot], numbers: Iterable[int]) -> bool:
    return all(n < len(spots) and not spots[n].filled for n in numbers)


def half_width(text: str) -> int:
    """글 너비(반각 1, 한글·전각 2)."""
    return sum(1 if ord(ch) < 0x1100 else 2 for ch in text)


def spot_edit(line: Line, spot: Spot, value: str) -> list[tuple[etree._Element, str, int, int, str]]:
    """빈자리에 글을 넣는 고침들: (요소, 'text'/'tail', 그 조각 안 시작, 끝, 새 글). 글은 빈자리가 가장 많이 든 조각에 넣는다."""
    parts = [(max(spot.start, s), min(spot.end, e), piece) for piece in line.pieces for _, _, s, e in [piece]
             if max(spot.start, s) < min(spot.end, e)]
    follows = bool(line.text[spot.end:].strip())
    if not parts:                                              # 바로 뒤가 탭이나 줄 끝: 이름표 뒤에 이어 쓴다
        element, attr, s, _ = next(p for p in line.pieces if p[2] <= spot.start <= p[3] and (p[3] > p[2] or p is line.pieces[-1]))
        lead = "" if line.text[:spot.start].endswith((" ", "\t")) or not spot.start else " "
        return [(element, attr, spot.start - s, spot.start - s, lead + value + (" " if follows and spot.end == spot.start else ""))]
    best = max(parts, key=lambda part: part[1] - part[0])
    a, b, (element, attr, s, _) = best
    lead = " " if a and not line.text[a - 1].isspace() else ""
    sealed = SEAL_RE.match(line.text[spot.end:].lstrip()) is not None
    gap = 0 if not follows else 1 if sealed else 3              # 다음 이름표와는 떼어 둔다
    if spot.wipe:
        tail = " " * (gap if b == spot.end or not line.text[b:b + 1].isspace() else 0)
        return [(el, at, x - ps, y - ps, lead + value + tail if (x, y) == (a, b) else "") for x, y, (el, at, ps, _) in parts]
    room = half_width(line.text[a:b]) - half_width(lead + value)
    if sealed and not spot.colon:                              # '신청인        김하나 (인)': 도장 쪽에 붙여 쓴다
        return [(element, attr, a - s, b - s, " " * max(room - 1, 0) + lead + value + " ")]
    return [(element, attr, a - s, b - s, lead + value + " " * max(room, gap if b == spot.end else 0))]


def fill_spots(paragraph: etree._Element, values: dict[int, str]) -> None:
    """문단의 n번째 빈자리들에 글을 넣는다. 뒤에서부터 고쳐 앞 자리의 위치를 지킨다."""
    found = line_spots(paragraph)
    if found is None or not has_blanks(found[1], values):
        raise SystemExit("줄 속 빈자리를 찾을 수 없습니다. 같은 줄을 changes나 slot_changes로도 고쳤으면 하나만 쓰세요")
    line, spots = found
    edits = [edit for n in sorted(values, reverse=True) for edit in reversed(spot_edit(line, spots[n], values[n]))]
    for element, attr, a, b, new in edits:
        old = getattr(element, attr) or ""
        setattr(element, attr, old[:a] + new + old[b:])
    for cache in paragraph.findall(HP + "linesegarray"):
        paragraph.remove(cache)


# ---------------------------------------------------------------- 표

@dataclass(eq=False)
class Cell:
    element: etree._Element
    row: int
    col: int
    rows: int
    cols: int
    blank: bool
    label: str
    left: "Cell | None" = None
    right: "Cell | None" = None
    above: "Cell | None" = None


def is_blank_text(text: str) -> bool:
    """비었거나, 밑줄뿐이거나, '    년    월    일'·'   -    -   ' 같은 틀만 있는 글."""
    if not text.strip(WHITESPACE + "_"):
        return True
    return len(text) <= 100 and bool(DATE_LINE_RE.fullmatch(text) or PHONE_RE.fullmatch(text))


def _number(element: etree._Element | None, name: str, default: int) -> int:
    value = "" if element is None else element.get(name, "")
    return int(value) if value.isdecimal() and len(value) < 6 else default


def read_table(table: etree._Element) -> list[Cell]:
    """칸들과 이웃(왼쪽·오른쪽·위). 주소가 겹친 표는 빈 목록. 칸 수는 check_size가 먼저 막는다."""
    cells: list[Cell] = []
    grid: dict[tuple[int, int], Cell] = {}
    for element in owned_cells(table):
        check_time()
        addr, span = element.find(HP + "cellAddr"), element.find(HP + "cellSpan")
        if addr is None:
            return []
        text = _all_text(element)
        sealed = len(text) <= 100 and bool(SEAL_LINE_RE.fullmatch(text))
        cell = Cell(element, _number(addr, "rowAddr", 0), _number(addr, "colAddr", 0),
                    max(_number(span, "rowSpan", 1), 1), max(_number(span, "colSpan", 1), 1),
                    sealed or (is_blank_text(text) and cell_edit_block_reason(element) is None), "")
        cell.label = "" if cell.blank else clean_label(text)
        cells.append(cell)
        for r in range(cell.row, cell.row + cell.rows):
            for c in range(cell.col, cell.col + cell.cols):
                if (r, c) in grid:
                    return []
                grid[r, c] = cell
    for cell in cells:
        cell.left = grid.get((cell.row, cell.col - 1))
        cell.right = grid.get((cell.row, cell.col + cell.cols))
        cell.above = grid.get((cell.row - 1, cell.col))
    return sorted(cells, key=lambda cell: (cell.row, cell.col))


class Place(NamedTuple):
    """빈 칸 하나의 이름."""
    cell: Cell
    path: list[str]            # 이름표들(바깥부터)
    label: Cell                # 가장 가까운 이름표 칸
    nth: int                   # 그 이름표에 딸린 칸들 가운데 몇 번째인가(채운 칸도 센다)
    extent: int                # 딸린 칸의 수
    over: bool                 # 이름표가 위(머리글)에 있는가


HEADER_WORDS = {"구분", "번호", "순번", "연번", "순", "no", "no.", "항목", "분류"}      # 이 말로 시작하는 줄은 머리글 줄이다


class Layout:
    """표의 짜임. 같은 자리·같은 너비로 위아래 이어진 칸들을 기둥으로 보고, 빈 칸이 든 기둥의 채워진 칸은 이름표가 아니라 값으로 본다."""

    def __init__(self, cells: list[Cell]) -> None:
        self.cells = cells
        self.width = max((cell.col + cell.cols for cell in cells), default=0)
        self.top: dict[Cell, Cell] = {}
        self.depth: dict[Cell, int] = {}
        self.size: dict[Cell, int] = {}                      # 기둥의 칸 수
        self.open: set[Cell] = set()                         # 빈 칸이 든 기둥의 맨 윗칸
        self.start: dict[Cell, Cell] = {}                    # 높이가 같게 이어진 줄의 첫 칸
        self.pos: dict[Cell, int] = {}                       # 그 줄에서 몇 번째 칸인가(0부터)
        self.numbered: set[Cell] = set()                     # 1, 2, 3처럼 이름표가 못 되는 글이 든 기둥의 맨 윗칸
        self.wider: dict[Cell, Cell] = {}                    # 왼쪽에서 가장 가까운, 더 여러 줄에 걸친 이름표
        for cell in cells:
            above, left = cell.above, cell.left
            whole = cell.cols == self.width                  # 한 칸짜리 줄: 글이 나올 때마다 새 이름표다
            linked = above is not None and (above.col, above.cols) == (cell.col, cell.cols) and (cell.blank or not whole)
            self.top[cell] = top = self.top[above] if linked else cell
            self.depth[cell] = self.depth[above] + 1 if linked else 0
            self.size[top] = max(self.size.get(top, 0), self.depth[cell] + 1)
            if cell.blank:
                self.open.add(top)
            elif linked and not cell.label:
                self.numbered.add(top)
            level = left is not None and (left.row, left.rows) == (cell.row, cell.rows)
            self.start[cell] = self.start[left] if level else cell
            self.pos[cell] = self.pos[left] + 1 if level else 0
            if left is not None:
                wider = left if left.label and left.rows > cell.rows else self.wider.get(left)
                if wider is not None and wider.rows > cell.rows:
                    self.wider[cell] = wider

    def in_open(self, cell: Cell) -> bool:
        return self.top[cell] in self.open

    def in_header(self, top: Cell) -> bool:
        """머리글 줄의 칸인가. '성명 | 김하나 | 학교 | 한빛초' 같은 줄이면 값은 늘 홀수째(0부터)에 온다."""
        start = self.start[top]
        return self.pos[top] % 2 == 0 or start in self.numbered or squeeze(start.label).lower() in HEADER_WORDS

    def in_pairs(self, top: Cell) -> bool:
        """'항목 | 내용 | 항목 | 내용'처럼 둘째 칸의 말이 넷째 칸에 되풀이되는 머리글 줄인가."""
        row = [self.start[top]]
        while len(row) < 4 and row[-1].right is not None:
            row.append(row[-1].right)
        return len(row) == 4 and top.label == row[1].label == row[3].label

    def is_value(self, cell: Cell) -> bool:
        """채워진 칸이 이름표가 아니라 값인가. 기둥 맨 위의 글은 머리글이지만, 이름표 바로 옆에 홀로 있으면 값이다."""
        if cell.blank or not self.in_open(cell):
            return False
        if self.top[cell] is not cell:
            return True
        left, right = cell.left, cell.right
        return (not self.in_header(cell) and left is not None and bool(left.label) and left.rows == cell.rows and not self.in_open(left)
                and not (right is not None and right.row == cell.row and self.in_open(right)))

    def groups(self, cell: Cell, beside: bool = False) -> list[str]:
        """이름표를 묶는 큰 이름표들(바깥부터): 왼쪽의 여러 줄 칸('보호자' | 성명), 위의 여러 칸 머리('보호자' 아래 성명),
        옆 이름표이면 같은 줄의 맨 왼쪽 칸('학생 1' | 성명 | ____)."""
        out: list[str] = []
        while len(out) < 4:
            above = cell.above
            if cell in self.wider:
                cell = self.wider[cell]
            elif above is not None and above.label and above.cols > cell.cols:
                cell = above
            elif beside and not out and self.pos[cell] == 1 and cell.left.label and not self.is_value(cell) and not self.in_open(cell.left):
                cell = cell.left
            else:
                break
            out.insert(0, cell.label)
        return out

    def places(self) -> list[Place]:
        """이름표를 찾은 빈 칸들과, 빈 칸 사이에 섞인 값 칸들."""
        side: dict[Cell, Cell] = {}          # 왼쪽 이름표(같은 높이의 빈 칸·값은 건너뛴다)
        steps: dict[Cell, int] = {}
        lead: dict[Cell, Cell] = {}          # 머리글 아래 줄에서 맨 왼쪽 이름표: 남 | 3명 | ____ 이면 '3명'이 아니라 '남'
        out: list[Place] = []

        def level(a: Cell | None, b: Cell) -> bool:
            return a is not None and (a.row, a.rows) == (b.row, b.rows) and (
                a.blank or self.is_value(a) or (not a.label and self.top[a] is not a))        # '3'처럼 이름표가 못 되는 값

        after: dict[Cell, int] = {}          # 오른쪽으로 이어진 빈 칸·값의 수. 칸마다 줄 끝까지 다시 걷지 않게 뒤에서부터 한 번만 센다
        for cell in reversed(self.cells):
            after[cell] = after[cell.right] + 1 if level(cell.right, cell) else 0

        for cell in self.cells:
            check_time()
            left = cell.left
            if left is not None and left.label and not self.is_value(left):
                side[cell], steps[cell] = left, 1
            elif level(left, cell) and left in side:
                side[cell], steps[cell] = side[left], steps[left] + 1
            value = self.is_value(cell)
            if left in lead and (left.row, left.rows) == (cell.row, cell.rows):
                lead[cell] = lead[left]
            elif cell.label and self.top[cell] is not cell and not value:
                lead[cell] = cell
            if not (cell.blank or value):
                continue
            beside, top = side.get(cell), self.top[cell]
            over = top if top is not cell and top.label and not (beside is not None and self.is_value(top)) else None
            alone = steps.get(cell) == 1 and not level(cell.right, cell)
            if beside is not None and alone and over is not None and not beside.row <= over.row < beside.row + beside.rows:
                last = cell.right is None or (cell.right.row, cell.right.rows) != (cell.row, cell.rows)
                if (self.pos[beside] == 0 and last) or (self.pos[beside] % 2 == 0 and self.in_pairs(over)):
                    over = None                                                 # 성명 | ____ (위에 '항목 | 내용'이 있어도)
            if over is not None:                                                # 남 | ____ | ____ (위에 1학년, 2학년), 명단
                if beside is None:
                    path = [*self.groups(over), over.label]
                else:
                    first = lead.get(beside, beside)
                    near = [beside.label] if first is not beside else []
                    path = [*self.groups(beside), *near, first.label, over.label]
                out.append(Place(cell, path, over, self.depth[cell], self.size[over] - 1, True))
            elif beside is not None:
                out.append(Place(cell, [*self.groups(beside, True), beside.label], beside, steps[cell],
                                 steps[cell] + after[cell], False))
        return out


# ---------------------------------------------------------------- 문서 전체

@dataclass(eq=False)
class Blank:
    path: list[str]            # 이름표들(바깥부터). 마지막이 가장 가까운 이름표
    slot: str                  # cell:… 또는 blank:…. 이미 글이 든 자리(filled)는 빈 글
    order: int
    element: etree._Element    # 표 칸 또는 이름표가 든 문단
    spot: Spot | None = None
    shape: str = ""            # '년 월 일' 같은 틀
    label: tuple = ()          # 이름표의 자리(문단 번호, 줄 속 순서). 번호를 셀 때 이것으로 묶고 줄 세운다
    nth: int = 1
    extent: int = 1
    name: str = ""
    names: list[str] = field(default_factory=list)              # 짧은 이름부터 긴 이름까지

    def __post_init__(self) -> None:
        self.names = [" ".join(self.path[-n:]) for n in range(1, len(self.path) + 1)]

    @property
    def filled(self) -> bool:
        return not self.slot


def _caption(table: etree._Element, seen: dict[etree._Element, str]) -> str:
    """표 바로 앞 문단의 글('1. 학생 정보'). 같은 이름이 여러 표에 있을 때 가르는 데 쓴다. seen: 이미 읽은 문단."""
    holder = next(table.iterancestors(HP + "p"), None)
    for _ in range(3):
        if holder is None or holder.tag != HP + "p":
            return ""
        if holder not in seen:
            seen[holder] = "".join(t.text or "" for t in holder.findall(HP + "run/" + HP + "t"))
        if seen[holder].strip():
            label = clean_label(seen[holder])
            return "" if re.search(r"[:：_]", label) else label      # '성명: ____' 줄은 표 제목이 아니다
        holder = holder.getprevious()
    return ""


def _give_names(blanks: list[Blank], depth: int = 1) -> None:
    """겹치지 않는 가장 짧은 이름. 끝까지 같거나 더 길게 부를 이름이 없으면 '#1'부터 번호를 붙인다."""
    def short(blank: Blank, n: int) -> str:
        return blank.names[min(n, len(blank.names)) - 1]

    groups: dict[str, list[Blank]] = {}
    for blank in blanks:
        groups.setdefault(squeeze(short(blank, depth)), []).append(blank)
    for group in groups.values():
        check_time()
        if len(group) == 1:
            group[0].name = short(group[0], depth) + ("#1" if depth > len(group[0].names) else "")
        elif len({squeeze(blank.names[-1]) for blank in group}) == 1:
            order = {label: n for n, label in enumerate(sorted({blank.label for blank in group}), 1)}
            many = any(blank.extent > 1 for blank in group)
            for blank in group:
                blank.name = short(blank, depth) + (
                    f"#{blank.nth}" if len(order) == 1 else f"#{order[blank.label]}" + (f"-{blank.nth}" if many else ""))
        else:
            _give_names(group, depth + 1)


def collect_blanks(root: etree._Element, taken: set[str]) -> list[Blank]:
    """문서 순서대로 이름표가 붙은 빈칸. taken: 누름틀이 이미 쓰는 이름(띄어쓰기 뺀 것).
    같은 이름표가 붙은 채워진 자리도 filled로 함께 낸다(목록에는 보이지 않고, 이름이 겹치는지 볼 때 쓴다).
    문서가 너무 크지 않은지는 부르는 쪽이 check_size로 먼저 본다."""
    index = {p: n for n, p in enumerate(root.iter(HP + "p"))}
    found: list[Blank] = []
    spare: list[tuple[str, Blank]] = []                          # 빈칸과 이름표가 같으면 넣을 채워진 자리
    beside: dict[etree._Element, list[str]] = {}                 # 표 칸 → 그 칸의 이름표들(칸 안 줄의 바깥 이름)
    captions: dict[etree._Element, str] = {}

    def first_line(cell: Cell) -> int:
        inner = next(cell.element.iter(HP + "p"), None)
        return index.get(inner, 0)

    for number, table in enumerate(root.iter(HP + "tbl")):
        check_time()
        cells = read_table(table)
        if not cells:
            continue
        layout = Layout(cells)
        caption = _caption(table, captions)
        heading: dict[int, str] = {}                             # 줄 → 그 위의 온 너비 제목('보호자 정보')
        last = ""
        for cell in cells:
            if cell.col == 0 and cell.cols == layout.width and cell.label:
                last = cell.label
            heading[cell.row] = last

        def outer(cell: Cell, path: list[str]) -> list[str]:
            return [f"표 {number + 1}", *(x for x in dict.fromkeys((caption, heading[cell.row])) if x and x not in path), *path]

        places = layout.places()
        used = {place.label for place in places}
        heads = {place.label.row for place in places if place.over}           # 머리글 줄
        for place in places:
            check_time()
            cell = place.cell
            path = beside[cell.element] = outer(cell, place.path)
            text = _all_text(cell.element)
            if not cell.blank:                                   # 이미 채운 칸: 번호를 셀 때만 쓴다
                spare.append((squeeze(path[-1]), Blank(path, "", first_line(cell), cell.element, label=(first_line(place.label), 0),
                                                       nth=place.nth, extent=place.extent)))
                continue
            if SEAL_RE.search(text):
                continue                                         # 도장 자리는 아래에서 줄 속 빈자리로 넣는다
            shape = " ".join(text.split()) if text.strip(WHITESPACE + "_") else ""
            found.append(Blank(path, f"cell:{number}:{cell.row}:{cell.col}", first_line(cell), cell.element,
                               shape=shape, label=(first_line(place.label), 0), nth=place.nth, extent=place.extent))
        for cell in cells:
            check_time()
            if cell.label and cell not in used and not layout.is_value(cell):
                spare.append((squeeze(cell.label), Blank(outer(cell, [*layout.groups(cell), cell.label]), "",
                                                         first_line(cell), cell.element, label=(first_line(cell), 0),
                                                         extent=max(layout.size[layout.top[cell]] - layout.depth[cell] - 1, 1)
                                                         if cell.row in heads else 1)))
    for paragraph, order in index.items():
        check_time()
        lined = line_spots(paragraph)
        if lined is None:
            continue
        line, spots = lined
        home = next(paragraph.iterancestors(HP + "tc"), None)
        if home is not None and is_blank_text(line.text):
            continue                                             # 날짜 틀만 있는 칸은 위에서 칸으로 넣었다
        around = beside.get(home, []) if home is not None else []
        for n, spot in enumerate(spots):
            path = [*around, spot.label] if spot.label else around
            if spot.filled:
                spare.append((squeeze(spot.label), Blank(path, "", order, paragraph, spot, label=(order, n))))
            elif path:
                shape = line.text[spot.start:spot.end].replace("_", " ").split() if spot.wipe else []
                found.append(Blank(path, f"{BLANK_PREFIX}{order}:{n}", order, paragraph, spot, " ".join(shape), (order, n)))
    labels = {squeeze(blank.path[-1]) for blank in found}
    found += [blank for label, blank in spare if label in labels]
    found.sort(key=lambda blank: (blank.order, blank.spot.start if blank.spot else -1))
    _give_names(found)
    used_names = set(taken)
    for blank in found:
        check_time()
        name, n = blank.name, 1
        while squeeze(blank.name) in used_names:
            blank.name = f"{name}(칸)" if n == 1 else f"{name}(칸 {n})"
            n += 1
        used_names.add(squeeze(blank.name))
    return found


class LabelIndex:
    """이름 → 빈칸. 목록에 나온 이름이 먼저, 없으면 더 짧거나 긴 이름('성명', '보호자 성명')도 하나뿐일 때 받는다."""

    def __init__(self, blanks: list[Blank]) -> None:
        self.exact = {squeeze(blank.name): blank for blank in blanks}
        self.loose: dict[str, list[Blank]] = {}
        for blank in blanks:
            check_time()
            for name in {squeeze(name) for name in blank.names}:
                self.loose.setdefault(name, []).append(blank)

    def find(self, name: str) -> Blank | None:
        key = squeeze(name)
        matches = [self.exact[key]] if key in self.exact else self.loose.get(key, [])
        if len(matches) == 1 and matches[0].filled:
            raise SystemExit(f"{matches[0].name[:40]!r} 칸에는 이미 글이 있습니다. 바꾸려면 changes에 지금 글과 새 글을 넣으세요")
        if len(matches) > 1:
            shown = ", ".join(repr(blank.name) + ("(이미 글 있음)" if blank.filled else "") for blank in matches[:8])
            shown += " …" if len(matches) > 8 else ""
            raise SystemExit(f"{name[:40]!r} 칸이 {len(matches)}곳입니다: {shown}. 어느 칸인지 이 이름대로 넣으세요. "
                             "사용자의 말로 알 수 없으면 마음대로 고르지 말고 되물으세요")
        return matches[0] if matches else None


def open_room(line: Line, spots: list[Spot]) -> int:
    """빈자리를 채워도 줄이 늘지 않는 글자 수(띄어쓰기 뺌): 빈자리 밖 글 + 빈자리 너비."""
    holes = [line.text[spot.start:spot.end] for spot in spots if not spot.filled]
    return _normalized_len(line.text) - sum(map(_normalized_len, holes)) + sum(half_width(hole) // 2 for hole in holes)
