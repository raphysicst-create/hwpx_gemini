#!/usr/bin/env python3
"""List editable text slots in a HWPX template.

The keys (p:<n>, cell:<t>:<r>:<c>) are what edit_hwpx fills. It deliberately excludes container paragraphs that only wrap tables, pictures,
or text boxes, because editing them creates overlapping text.
"""

from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from lxml import etree

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
}


SECTION_RE = re.compile(r"Contents/section(\d+)\.xml")


def section_names(archive: zipfile.ZipFile) -> list[str]:
    """본문 구역 파일 이름(번호 차례)."""
    found = [(int(m[1]), name) for name in archive.namelist() if (m := SECTION_RE.fullmatch(name))]
    return [name for _, name in sorted(found)]


def join_sections(roots: list[etree._Element]) -> etree._Element:
    """구역이 여럿이면 한 뿌리 아래로 모은다. 문단·표 번호는 구역을 이어서 세므로 첫 구역의 번호는 그대로다."""
    if len(roots) == 1:
        return roots[0]
    joined = etree.Element("sections")
    joined.extend(roots)
    return joined


def _parse_section(path: Path) -> etree._Element:
    """모든 구역의 본문."""
    with zipfile.ZipFile(path, "r") as zf:
        return join_sections([etree.parse(BytesIO(zf.read(name))).getroot() for name in section_names(zf)])


def _node_text(node: etree._Element) -> str:
    return "".join(node.itertext())


def _direct_text(paragraph: etree._Element) -> str:
    return "".join(
        _node_text(t)
        for t in paragraph.xpath("./hp:run/hp:t", namespaces=NS)
    )


def _all_text(scope: etree._Element) -> str:
    return "".join(scope.xpath(".//hp:t//text()", namespaces=NS))


# 4차 보안 검수(2026-12-07, R4): 글자 수·미리보기를 text.split()으로 셌더니 'ab ' 300만 번인 문단(900만 자)에서
# 낱말 300만 개짜리 목록을 칸마다 만들었다(re.sub도 조각 목록을 만든다). 이제 글자마다 세거나(count)
# 한 번에 지운다(translate). WHITESPACE는 str.split()·str.isspace()가 띄어쓰기로 보는 글자 전부다(시험에서 유니코드 전체와 맞춰 본다).
WHITESPACE = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0 " + "".join(map(chr, range(0x2000, 0x200B))) \
    + "    　"
_NO_SPACE = dict.fromkeys(map(ord, WHITESPACE))
WORD_RX = re.compile(r"\S+")


def squeeze(text: str) -> str:
    """띄어쓰기를 모두 뺀 글("".join(text.split())과 같다). 낱말 목록을 만들지 않는다."""
    return text.translate(_NO_SPACE)


def _normalized_len(text: str) -> int:
    return len(text) - sum(map(text.count, WHITESPACE))


def _preview(text: str, limit: int) -> str:
    """띄어쓰기를 한 칸으로 줄인 글의 앞 limit자, 넘으면 '...'. 앞부분 낱말만 본다."""
    words: list[str] = []
    size = -1                       # " ".join(words)의 길이
    for m in WORD_RX.finditer(text):
        if size > limit:
            break
        words.append(m.group())
        size += len(words[-1]) + 1
    text = " ".join(words)
    return text if len(text) <= limit else text[:limit] + "..."


def _paragraph_slots(root: etree._Element, preview_len: int) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    for index, paragraph in enumerate(root.xpath(".//hp:p", namespaces=NS)):
        text = _direct_text(paragraph)
        if not text.strip():
            continue
        # 글상자·표를 품은 문단도 제 글(바로 아래 run의 글)이 있으면 칸으로 준다(안쪽 글은 안쪽 문단 칸으로).
        slots.append(
            {
                "key": f"p:{index}",
                "kind": "paragraph",
                "index": index,
                "max_chars": _normalized_len(text),
                "text_len": len(text),
                "text_len_nospace": _normalized_len(text),
                "preview": _preview(text, preview_len),
                "text": text,
            }
        )
    return slots


def owned_cells(table: etree._Element) -> list[etree._Element]:
    """Each cell belongs to its nearest table, never to an enclosing table too."""
    return [cell for cell in table.xpath(".//hp:tc", namespaces=NS)
            if cell.xpath("ancestor::hp:tbl[1]", namespaces=NS)[0] is table]


def cell_edit_block_reason(cell: etree._Element) -> str | None:
    # A whole-cell rewrite intentionally clears text in that cell. Never include
    # a nested table, drawing, field/control, or a second sub-list in that scope.
    for run in cell.xpath(".//hp:run", namespaces=NS):
        if any(child.tag != f"{{{NS['hp']}}}t" for child in run):
            return "중첩 표/그림/상자/제어 요소를 포함한 복합 셀"
    if any(node.getparent() is not cell for node in cell.xpath(".//hp:subList", namespaces=NS)):
        return "내부 문단 컨테이너를 포함한 복합 셀"
    return None


def _cell_slots(
    root: etree._Element,
    preview_len: int,
    include_empty: bool,
    blocked: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    for table_index, table in enumerate(root.xpath(".//hp:tbl", namespaces=NS)):
        seen: dict[tuple[str, str], int] = {}
        for cell in owned_cells(table):
            addr = cell.find("hp:cellAddr", namespaces=NS)
            if addr is None:
                continue
            row = addr.get("rowAddr", "0")
            col = addr.get("colAddr", "0")
            occurrence = seen.get((row, col), 0)
            seen[(row, col)] = occurrence + 1
            text = _all_text(cell)
            if not include_empty and not text.strip():
                continue
            key = f"cell:{table_index}:{row}:{col}"
            if occurrence:
                key += f":{occurrence}"
            reason = cell_edit_block_reason(cell)
            if reason or occurrence:
                blocked.append({"key": key, "reason": reason or "중복 좌표 셀은 전체 치환할 수 없음",
                                "next_action": "바깥 제목의 실제 p: 슬롯 또는 내부 셀을 선택하세요(누름틀은 fields로 채움)"})
                continue
            slots.append(
                {
                    "key": key,
                    "kind": "cell",
                    "table": table_index,
                    "row": int(row),
                    "col": int(col),
                    "occurrence": occurrence,
                    "max_chars": _normalized_len(text),
                    "text_len": len(text),
                    "text_len_nospace": _normalized_len(text),
                    "empty": not bool(text.strip()),
                    "preview": _preview(text, preview_len),
                    "text": text,
                }
            )
    return slots


def collect_slots(
    path: Path,
    preview_len: int = 80,
    include_empty_cells: bool = True,
    with_text: bool = False,
) -> dict[str, Any]:
    """with_text=True면 각 칸에 띄어쓰기를 그대로 둔 원래 글('text')도 넣는다."""
    root = _parse_section(path)
    paragraph_slots = _paragraph_slots(root, preview_len)
    blocked: list[dict[str, Any]] = []
    cell_slots = _cell_slots(root, preview_len, include_empty_cells, blocked)
    if not with_text:
        for slot in paragraph_slots + cell_slots:
            slot.pop("text", None)
    with zipfile.ZipFile(path) as archive:
        sections = section_names(archive)

    return {
        "source": str(path),
        "version": 1,
        "slots": paragraph_slots + cell_slots,
        "blocked_slots": blocked,
        "edit_scope": {"sections": sections},
        "warnings": ([f"구역이 {len(sections)}개인 문서입니다. 자리 번호는 구역을 이어서 셉니다."]
                     if len(sections) > 1 else []),
    }
