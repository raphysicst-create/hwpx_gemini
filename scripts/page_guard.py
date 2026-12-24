#!/usr/bin/env python3
"""
page_guard.py - HWPX 레퍼런스 대비 페이지 드리프트 위험 검사

실제 렌더러의 쪽수 계산을 대체할 수는 없지만, 쪽수 변화로 이어지기 쉬운 구조 변경을 잡는다.
- collect_metrics: 문단 수 / 표 수 / 표 모양(rowCnt, colCnt, width, height) / pageBreak·columnBreak 수
- collect_text_budget_profile: 표 칸마다 칸 너비로 어림한 글자 수(edit_hwpx가 칸 너비 넘김을 알릴 때 씀)
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, asdict, field
from io import BytesIO
from pathlib import Path
from typing import Any, List, Tuple

from lxml import etree
from hwpx_labels import line_spots, lines_too_big, open_room
from hwpx_slots import _normalized_len, _parse_section, owned_cells
from name_clock import check_time

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
}


@dataclass
class Metrics:
    paragraph_count: int
    page_break_count: int
    column_break_count: int
    table_count: int
    table_shapes: List[Tuple[str, str, str, str, str, str]]


@dataclass
class TextSlot:
    kind: str
    key: str
    text_len: int
    text_len_nospace: int
    max_chars: int
    text_preview: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def _read_header_xml_bytes(hwpx_path: Path) -> bytes | None:
    with zipfile.ZipFile(hwpx_path, "r") as zf:
        if "Contents/header.xml" not in zf.namelist():
            return None
        return zf.read("Contents/header.xml")


def _parse_header(hwpx_path: Path) -> etree._Element | None:
    header_bytes = _read_header_xml_bytes(hwpx_path)
    if header_bytes is None:
        return None
    return etree.parse(BytesIO(header_bytes)).getroot()


def _text_of_t_node(t_node: etree._Element) -> str:
    return "".join(t_node.itertext())


def _text_of(scope: etree._Element) -> str:
    return "".join(
        _text_of_t_node(t)
        for t in scope.xpath(".//hp:t", namespaces=NS)
    )


def _preview(text: str, limit: int = 40) -> str:
    head = text[:limit + 1].replace("\n", " ")       # 앞부분만 바꾼다(칸 글은 수백만 자일 수 있다)
    return head if len(head) <= limit else head[:limit] + "..."


def collect_metrics(hwpx_path: Path) -> Metrics:
    root = _parse_section(hwpx_path)

    paragraphs = root.xpath(".//hp:p", namespaces=NS)

    page_break_count = sum(1 for p in paragraphs if p.get("pageBreak") == "1")
    column_break_count = sum(1 for p in paragraphs if p.get("columnBreak") == "1")

    tables = root.xpath(".//hp:tbl", namespaces=NS)
    table_shapes: List[Tuple[str, str, str, str, str, str]] = []
    for t in tables:
        sz = t.find("hp:sz", namespaces=NS)
        width = sz.get("width", "") if sz is not None else ""
        height = sz.get("height", "") if sz is not None else ""
        table_shapes.append(
            (
                t.get("rowCnt", ""),
                t.get("colCnt", ""),
                width,
                height,
                t.get("repeatHeader", ""),
                t.get("pageBreak", ""),
            )
        )

    return Metrics(
        paragraph_count=len(paragraphs),
        page_break_count=page_break_count,
        column_break_count=column_break_count,
        table_count=len(tables),
        table_shapes=table_shapes,
    )


def _char_heights_by_id(header_root: etree._Element | None) -> dict[str, int]:
    if header_root is None:
        return {}

    heights: dict[str, int] = {}
    for char_pr in header_root.xpath(".//hh:charPr", namespaces={**NS, "hh": "http://www.hancom.co.kr/hwpml/2011/head"}):
        cid = char_pr.get("id")
        if not cid:
            continue
        try:
            heights[cid] = int(char_pr.get("height", "1000"))
        except ValueError:
            heights[cid] = 1000
    return heights


def _first_run_char_height(scope: etree._Element, char_heights: dict[str, int]) -> int:
    run = scope.find(".//hp:run", namespaces=NS)
    if run is None:
        return 1000
    char_id = run.get("charPrIDRef", "0")
    return char_heights.get(char_id, 1000)


def _int_attr(el: etree._Element | None, name: str, default: int = 0) -> int:
    if el is None:
        return default
    try:
        return int(el.get(name, str(default)))
    except ValueError:
        return default


def _cell_lines(cell: etree._Element, char_height: int) -> tuple[int, int]:
    """Estimate a conservative single-cell text budget: (characters per line, lines).

    HWPX uses HWPUNIT. char height is 100x point size. A Korean glyph is roughly
    square, so using 0.95 * char_height as average advance gives a practical
    guard without depending on a renderer.
    """

    cell_sz = cell.find("hp:cellSz", namespaces=NS)
    margin = cell.find("hp:cellMargin", namespaces=NS)
    width = _int_attr(cell_sz, "width")
    height = _int_attr(cell_sz, "height")
    margin_x = _int_attr(margin, "left") + _int_attr(margin, "right")
    margin_y = _int_attr(margin, "top") + _int_attr(margin, "bottom")
    inner_width = max(width - margin_x, 0)
    inner_height = max(height - margin_y, char_height)
    avg_advance = max(int(char_height * 0.95), 1)
    chars_per_line = max(inner_width // avg_advance, 1)
    line_count = max(inner_height // max(int(char_height * 1.55), 1), 1)
    return chars_per_line, line_count


def _estimated_cell_capacity(cell: etree._Element, char_height: int) -> int:
    chars_per_line, line_count = _cell_lines(cell, char_height)
    return chars_per_line * line_count


class BlankRoom:
    """'성명: ____'처럼 채울 자리가 있는 문단의 글자 예산. 쪽 너비와 칸 글자 수는 한 번만 센다."""

    def __init__(self, char_heights: dict[str, int]) -> None:
        self.heights = char_heights
        self._widths: dict[etree._Element, int] = {}
        self._used: dict[etree._Element, int] = {}

    def _body_width(self, section: etree._Element) -> int:
        """본문 너비(쪽 너비 - 좌우 여백, 단이 여럿이면 나눈다). 쪽 정보가 없으면 0."""
        if section not in self._widths:
            page = section.find(".//hp:secPr/hp:pagePr", namespaces=NS)
            margin = None if page is None else page.find("hp:margin", namespaces=NS)
            columns = max(_int_attr(section.find(".//hp:colPr", namespaces=NS), "colCount", 1), 1)
            width = _int_attr(page, "width") - sum(_int_attr(margin, side) for side in ("left", "right", "gutter"))
            self._widths[section] = max(width // columns, 0)
        return self._widths[section]

    def cell(self, cell: etree._Element) -> tuple[int, int]:
        """(지금 글자 수, 예산)."""
        if cell not in self._used:
            self._used[cell] = _normalized_len(_text_of(cell))
        used = self._used[cell]
        return used, max(used, _estimated_cell_capacity(cell, _first_run_char_height(cell, self.heights)))

    def line(self, paragraph: etree._Element) -> int | None:
        """표 밖 문단: 빈자리 너비, 본문이면 한 줄까지. 채울 자리가 없으면 None."""
        found = line_spots(paragraph)
        if found is None or all(spot.filled for spot in found[1]):
            return None
        line, spots = found
        home = paragraph.getparent()
        whole = 0
        if home is not None and etree.QName(home).localname == "sec":
            whole = self._body_width(home) // max(_first_run_char_height(paragraph, self.heights), 1)
        return max(_normalized_len(line.text), open_room(line, spots), whole)


# 원작 page_guard.py에서 그대로 옮김(표 밖 문단의 글자 예산, 2026-12-07 되살림).
def _direct_run_text_of(paragraph: etree._Element) -> str:
    return "".join(
        _text_of_t_node(t)
        for t in paragraph.xpath("./hp:run/hp:t", namespaces=NS)
    )


def _is_inside_cell(el: etree._Element) -> bool:
    parent = el.getparent()
    while parent is not None:
        if etree.QName(parent).localname == "tc":
            return True
        parent = parent.getparent()
    return False


INNER_PARAGRAPHS = etree.XPath(".//hp:p", namespaces=NS)           # 문단마다 식을 다시 풀지 않게 한 번만 만든다
NOT_TEXT = etree.XPath("./hp:run/*[not(self::hp:t)]", namespaces=NS)


def _is_container_paragraph(el: etree._Element) -> bool:
    if etree.QName(el).localname != "p":
        return False
    return bool(INNER_PARAGRAPHS(el) or NOT_TEXT(el))


def collect_text_budget_profile(hwpx_path: Path) -> dict[str, Any]:
    root = _parse_section(hwpx_path)
    header = _parse_header(hwpx_path)
    char_heights = _char_heights_by_id(header)
    blank_room = BlankRoom(char_heights)
    look_for_blanks = not lines_too_big(root)      # 너무 큰 문서는 빈자리를 찾지 않고 원본 글자 수만 허용한다(더 엄격한 쪽)
    slots: list[TextSlot] = []

    # 원작 그대로: 표 밖·안의 모든 실제 글 문단(컨테이너 문단 제외). 예산 = 원본 글자 수(띄어쓰기 뺌).
    # 원작의 "".join(text.split()) 대신 _normalized_len(같은 수, 낱말 목록을 만들지 않음)을 쓴다.
    paragraphs = root.xpath(".//hp:p", namespaces=NS)
    for idx, p in enumerate(paragraphs):
        check_time()
        if _is_container_paragraph(p):
            continue
        text = _direct_run_text_of(p)
        if not text:
            text = _text_of(p)
        nospace = _normalized_len(text)
        inside_cell = _is_inside_cell(p)
        slots.append(
            TextSlot(
                kind="paragraph",
                key=f"p:{idx}",
                text_len=len(text),
                text_len_nospace=nospace,
                max_chars=(blank_room.line(p) if look_for_blanks and not inside_cell else None) or nospace,
                text_preview=_preview(text),
                meta={
                    "paraPrIDRef": p.get("paraPrIDRef", ""),
                    "styleIDRef": p.get("styleIDRef", ""),
                    "pageBreak": p.get("pageBreak", ""),
                    "columnBreak": p.get("columnBreak", ""),
                    "inside_cell": inside_cell,
                },
            )
        )

    tables = root.xpath(".//hp:tbl", namespaces=NS)
    for table_idx, table in enumerate(tables):
        seen_cells: dict[tuple[str, str], int] = {}
        for cell in owned_cells(table):
            check_time()
            addr = cell.find("hp:cellAddr", namespaces=NS)
            if addr is None:
                continue
            row = addr.get("rowAddr", "")
            col = addr.get("colAddr", "")
            coord = (row, col)
            occurrence = seen_cells.get(coord, 0)
            seen_cells[coord] = occurrence + 1
            text = _text_of(cell)
            # 5차 보안 검수(2026-12-07, R4 남은 길): "".join(text.split())은 칸 글의 낱말 목록을 통째로 만들었다
            # ('ab ' 300만 번인 칸 하나에 +160MB). 띄어쓰기 뺀 글자 수만 세면 된다.
            nospace = _normalized_len(text)
            char_height = _first_run_char_height(cell, char_heights)
            estimated = _estimated_cell_capacity(cell, char_height)
            slots.append(
                TextSlot(
                    kind="cell",
                    key=f"cell:{table_idx}:{row}:{col}:{occurrence}",
                    text_len=len(text),
                    text_len_nospace=nospace,
                    max_chars=max(nospace, estimated),
                    text_preview=_preview(text),
                    meta={
                        "table": table_idx,
                        "row": row,
                        "col": col,
                        "occurrence": occurrence,
                        "estimated_capacity": estimated,
                        "char_height": char_height,
                        "borderFillIDRef": cell.get("borderFillIDRef", ""),
                    },
                )
            )

    return {
        "version": 1,
        "source": str(hwpx_path),
        "budget_unit": "non_whitespace_characters",
        "slots": [dict(vars(slot)) for slot in slots],
    }


def empty_cell_room(hwpx_path: Path, wanted: set[tuple[int, int, int]]) -> dict[tuple[int, int, int], int]:
    """빈 칸 (표, 줄, 칸)마다 들어갈 글자 수. 문서 전체의 예산을 만들지 않고 물어본 칸만 잰다."""
    heights = _char_heights_by_id(_parse_header(hwpx_path))
    tables = {number for number, _, _ in wanted}
    room: dict[tuple[int, int, int], int] = {}
    for number, table in enumerate(_parse_section(hwpx_path).xpath(".//hp:tbl", namespaces=NS)):
        for cell in owned_cells(table) if number in tables else ():
            addr = cell.find("hp:cellAddr", namespaces=NS)
            key = (number, _int_attr(addr, "rowAddr"), _int_attr(addr, "colAddr"))
            if key in wanted and key not in room:
                room[key] = _estimated_cell_capacity(cell, _first_run_char_height(cell, heights))
    return room


# 원작 page_guard.py에서 그대로 옮김(편집 결과의 칸 글자 예산 비교).
def _slots_by_key(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(slot.get("key")): slot
        for slot in profile.get("slots", [])
        if slot.get("key")
    }


def compare_text_budget_profile(
    budget_profile: dict[str, Any],
    output_profile: dict[str, Any],
    strict_paragraphs: bool = True,
) -> list[str]:
    errors: list[str] = []
    ref_slots = _slots_by_key(budget_profile)
    out_slots = _slots_by_key(output_profile)

    missing = sorted(set(ref_slots) - set(out_slots))
    extra = sorted(set(out_slots) - set(ref_slots))
    if missing:
        errors.append(f"예산 슬롯 누락: {', '.join(missing[:10])}")
    if extra:
        errors.append(f"예산 외 슬롯 추가: {', '.join(extra[:10])}")

    for key, ref in ref_slots.items():
        out = out_slots.get(key)
        if out is None:
            continue
        if ref.get("kind") != out.get("kind"):
            errors.append(f"{key} 슬롯 종류 불일치: ref={ref.get('kind')}, out={out.get('kind')}")
            continue

        max_chars = int(ref.get("max_chars", 0))
        out_len = int(out.get("text_len_nospace", 0))
        ref_len = int(ref.get("text_len_nospace", 0))
        kind = ref.get("kind")

        inside_cell = bool(ref.get("meta", {}).get("inside_cell"))
        if kind == "paragraph" and inside_cell:
            continue

        if kind == "paragraph" and strict_paragraphs and ref_len != out_len:
            errors.append(
                f"{key} 문단 글자 수 불일치: ref={ref_len}, out={out_len}, "
                f"text={out.get('text_preview', '')!r}"
            )
        elif out_len > max_chars:
            errors.append(
                f"{key} 글자 예산 초과: max={max_chars}, out={out_len}, "
                f"text={out.get('text_preview', '')!r}"
            )

    return errors
