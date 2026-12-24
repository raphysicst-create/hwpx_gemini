#!/usr/bin/env python3
"""Finalize and quality-check an HWPX file after XML-level editing.

This tool intentionally reuses edit_hwpx.write_raw_preserving_zip() so unchanged
ZIP entries keep their original local headers and compressed payloads. That is
important for form-preserving edits where a normal ZipFile rewrite can change
metadata that Hancom is sensitive to.
"""

from __future__ import annotations

import math
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from edit_hwpx import write_raw_preserving_zip  # noqa: E402
from name_clock import check_time  # noqa: E402

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
}

LINESEG_CLOSE = b"</hp:linesegarray>"
# The next linesegarray start tag, or the start of a comment, CDATA section or
# processing instruction (skipped whole: a tag written inside them is not one).
LINESEG_SCAN_RE = re.compile(rb"<hp:linesegarray(?![A-Za-z0-9_])|<!--|<!\[CDATA\[|<\?")  # not-error-text
SKIP_TO = {b"<!--": b"-->", b"<![CDATA[": b"]]>", b"<?": b"?>"}  # not-error-text


def strip_linesegarray_from_bytes(data: bytes) -> tuple[bytes, int]:
    """Remove cached line-layout arrays (hp:linesegarray elements) from one XML payload.

    As before, a start tag ends at its first '>' and is the whole element when
    it ends with '/>'; otherwise the element ends at the first closing tag after
    it. The payload is read once (6th security review: the old pattern read on
    to the end of the payload for every start tag without a closing tag, so
    50,000 of them in a comment took minutes). Comments, CDATA sections and
    processing instructions are skipped, and once no closing tag is left none
    is looked for again.
    """

    out: list[bytes] = []
    keep_from = pos = removed = 0
    no_close_from = len(data) + 1           # no closing tag at or after this offset
    while (m := LINESEG_SCAN_RE.search(data, pos)) is not None:
        token = m.group(0)
        if token in SKIP_TO:
            end = data.find(SKIP_TO[token], m.end())
            if end < 0:
                break                       # unclosed: nothing after it is markup
            pos = end + len(SKIP_TO[token])
            continue
        gt = data.find(b">", m.end())
        if gt < 0:
            break
        if data[gt - 1:gt] == b"/":
            end = gt + 1
        else:
            close = data.find(LINESEG_CLOSE, gt + 1) if gt + 1 < no_close_from else -1
            if close < 0:
                no_close_from = min(no_close_from, gt + 1)
                pos = gt + 1
                continue
            end = close + len(LINESEG_CLOSE)
        out.append(data[keep_from:m.start()])
        keep_from = pos = end
        removed += 1
    out.append(data[keep_from:])
    return b"".join(out), removed


def strip_linesegarray(hwpx_path: str | Path, output_path: str | Path | None = None) -> int:
    """Strip hp:linesegarray elements from Contents/*.xml entries.

    Only XML entries whose bytes actually change are replaced. All other package
    entries are copied byte-for-byte through the raw ZIP writer.
    """

    src = Path(hwpx_path)
    dst = Path(output_path) if output_path else src
    replacements: dict[str, bytes] = {}
    total_removed = 0

    with zipfile.ZipFile(src, "r") as zf:
        for name in zf.namelist():
            if not (name.startswith("Contents/") and name.endswith(".xml")):
                continue
            original = zf.read(name)
            changed, removed = strip_linesegarray_from_bytes(original)
            if removed:
                replacements[name] = changed
                total_removed += removed

    if replacements:
        write_raw_preserving_zip(src, dst, replacements)
    elif src != dst:
        dst.write_bytes(src.read_bytes())

    return total_removed


def _text_of(elem: etree._Element) -> str:
    return "".join(elem.xpath(".//hp:t/text()", namespaces=NS))


def _paragraph_texts(elem: etree._Element) -> list[str]:
    return [_text_of(p).strip() for p in elem.xpath("./hp:p", namespaces=NS)]


def _cell_addr(tc: etree._Element) -> tuple[int, int]:
    addr = tc.find("hp:cellAddr", NS)
    if addr is None:
        return (-1, -1)
    return int(addr.get("rowAddr", "-1")), int(addr.get("colAddr", "-1"))


def _cell_size(tc: etree._Element) -> tuple[int, int]:
    size = tc.find("hp:cellSz", NS)
    if size is None:
        return (0, 0)
    return int(size.get("width", "0")), int(size.get("height", "0"))


def _weighted_len(text: str) -> int:
    total = 0
    for ch in text:
        total += 2 if ord(ch) > 127 else 1
    return total


def _is_heading(text: str) -> bool:
    text = text.strip()
    if not text:
        return False
    return bool(
        re.match(r"^(\[|【|▶|\d+[.)]\s|[가-힣][.)]\s|[A-Z][.)]\s|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+[.)]\s)", text)
        or (len(text) <= 18 and text.endswith(":"))
    )


def _has_visible_indent(text: str) -> bool:
    return bool(re.match(r"^(\s+|[-*]\s+|[▶※]\s*|\d+[.)]\s+|[가-힣][.)]\s+)", text))


def find_layout_warnings(
    hwpx_path: str | Path,
    *,
    max_cell_paragraph_chars: int = 90,
    min_long_cell_height: int = 6000,
) -> list[dict[str, Any]]:
    """Find likely text-format and table-layout risks."""

    warnings: list[dict[str, Any]] = []

    with zipfile.ZipFile(hwpx_path, "r") as zf:
        section_names = [
            name for name in zf.namelist()
            if name.startswith("Contents/section") and name.endswith(".xml")
        ]

        for section_name in section_names:
            root = etree.fromstring(zf.read(section_name))

            for table_index, tbl in enumerate(root.xpath(".//hp:tbl", namespaces=NS), start=1):
                for tc in tbl.xpath(".//hp:tc", namespaces=NS):
                    check_time()
                    row, col = _cell_addr(tc)
                    _, height = _cell_size(tc)
                    paras = [p for p in _paragraph_texts(tc) if p]
                    if not paras:
                        continue

                    text = " ".join(paras)
                    longest_para = max((_weighted_len(p) for p in paras), default=0)
                    estimated_lines = max(1, math.ceil(_weighted_len(text) / 80))

                    if len(paras) == 1 and longest_para > max_cell_paragraph_chars:
                        warnings.append({
                            "type": "long_single_paragraph_cell",
                            "section": section_name,
                            "table": table_index,
                            "row": row,
                            "col": col,
                            "height": height,
                            "message": "표 셀의 긴 텍스트가 한 문단에 몰려 있습니다. 문단/목록으로 나누는 것이 안전합니다.",
                            "sample": text[:120],
                        })

                    if (longest_para > max_cell_paragraph_chars or estimated_lines >= 3) and height < min_long_cell_height:
                        warnings.append({
                            "type": "short_row_for_long_cell",
                            "section": section_name,
                            "table": table_index,
                            "row": row,
                            "col": col,
                            "height": height,
                            "message": "텍스트 양에 비해 표 행 높이가 낮아 렌더링 밀림 위험이 있습니다.",
                            "sample": text[:120],
                        })

                    if len(paras) >= 3 and height < min_long_cell_height:
                        warnings.append({
                            "type": "multi_paragraph_short_cell",
                            "section": section_name,
                            "table": table_index,
                            "row": row,
                            "col": col,
                            "height": height,
                            "message": "여러 문단이 들어간 셀의 행 높이가 낮습니다.",
                            "sample": text[:120],
                        })

            top_paras = root.xpath("./hp:p[not(.//hp:tbl)]", namespaces=NS)
            prev_text = ""
            for p in top_paras:
                text = _text_of(p)
                if not text:
                    continue
                if _is_heading(prev_text) and not _is_heading(text) and not _has_visible_indent(text):
                    warnings.append({
                        "type": "body_paragraph_without_visible_indent",
                        "section": section_name,
                        "message": "제목 다음 본문 문단에 눈에 보이는 들여쓰기나 목록 표지가 없습니다.",
                        "heading": prev_text[:80],
                        "sample": text[:120],
                    })
                prev_text = text

    return warnings
