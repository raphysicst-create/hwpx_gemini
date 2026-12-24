#!/usr/bin/env python3
"""Edit an existing HWPX while preserving its package and layout structure.

This script is intended for reference-form workflows: keep the original HWPX
archive, header.xml, content.hpf, BinData, table geometry, and style references
intact, then change only requested text nodes in the body sections (Contents/section*.xml).
"""

from __future__ import annotations

from hwpx_slots import (
    _normalized_len as _space_free_len, _parse_section, cell_edit_block_reason, join_sections, owned_cells, section_names,
)

import binascii
import bisect
import heapq
import re
import struct
import zlib
from dataclasses import dataclass
from io import BytesIO
from itertools import accumulate, islice
from pathlib import Path
from typing import Any, Callable, Iterable
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from lxml import etree

from hwpx_fields import (
    cell_budget_errors, collect_fields, fill_field, lines_over, put_lines, resolve_fields, settle, snapshot,
)
from hwpx_labels import fill_spots, has_blanks, is_blank_text, line_spots
from name_clock import NameTimeUp, check_time, name_limit, now
from page_guard import BlankRoom, _char_heights_by_id, _parse_header, collect_text_budget_profile

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
    "hh": "http://www.hancom.co.kr/hwpml/2011/head",
}

SECTION_PATH = "Contents/section0.xml"
MIMETYPE = "mimetype"
EXPECTED_MIMETYPE = "application/hwp+zip"

LOCAL_SIG = 0x04034B50
CENTRAL_SIG = 0x02014B50
EOCD_SIG = 0x06054B50


@dataclass(frozen=True)
class CellTarget:
    table_index: int
    row: int
    col: int
    text: str


@dataclass(frozen=True)
class ParagraphTarget:
    index: int
    text: str


@dataclass(frozen=True)
class CharStyle:
    height: int
    text_color: str
    shade_color: str
    bold: bool
    underline: bool
    strikeout: bool


@dataclass
class RawZipEntry:
    name: str
    local_start: int
    data_start: int
    data_end: int
    local_header: bytes
    compressed_data: bytes
    central_header: bytes
    central_name: bytes
    central_extra: bytes
    central_comment: bytes
    version_made: int
    version_needed: int
    flag: int
    compress_type: int
    mod_time: int
    mod_date: int
    crc: int
    compress_size: int
    file_size: int
    disk_start: int
    internal_attr: int
    external_attr: int


def _find_eocd(data: bytes) -> int:
    start = max(0, len(data) - 65557)
    idx = data.rfind(struct.pack("<I", EOCD_SIG), start)
    if idx < 0:
        raise SystemExit("ZIP EOCD를 찾을 수 없습니다.")
    return idx


def _parse_raw_zip(path: Path) -> tuple[bytes, list[RawZipEntry], bytes]:
    data = path.read_bytes()
    eocd_offset = _find_eocd(data)
    eocd = data[eocd_offset:]
    (
        sig,
        disk_no,
        cd_disk,
        disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        comment_len,
    ) = struct.unpack_from("<IHHHHIIH", eocd, 0)
    if sig != EOCD_SIG:
        raise SystemExit("ZIP EOCD 시그니처가 올바르지 않습니다.")
    if disk_no != 0 or cd_disk != 0 or disk_entries != total_entries:
        raise SystemExit("분할 ZIP은 지원하지 않습니다.")

    entries: list[RawZipEntry] = []
    pos = cd_offset
    for _ in range(total_entries):
        fields = struct.unpack_from("<IHHHHHHIIIHHHHHII", data, pos)
        (
            sig,
            version_made,
            version_needed,
            flag,
            compress_type,
            mod_time,
            mod_date,
            crc,
            compress_size,
            file_size,
            name_len,
            extra_len,
            comment_len,
            disk_start,
            internal_attr,
            external_attr,
            local_offset,
        ) = fields
        if sig != CENTRAL_SIG:
            raise SystemExit("중앙 디렉터리 시그니처가 올바르지 않습니다.")
        central_fixed = data[pos : pos + 46]
        central_name = data[pos + 46 : pos + 46 + name_len]
        central_extra = data[pos + 46 + name_len : pos + 46 + name_len + extra_len]
        central_comment = data[
            pos + 46 + name_len + extra_len : pos + 46 + name_len + extra_len + comment_len
        ]
        name = central_name.decode("utf-8")

        local = struct.unpack_from("<IHHHHHIIIHH", data, local_offset)
        (
            local_sig,
            _version_needed,
            _flag,
            _compress_type,
            _mod_time,
            _mod_date,
            _crc,
            _compress_size,
            _file_size,
            local_name_len,
            local_extra_len,
        ) = local
        if local_sig != LOCAL_SIG:
            raise SystemExit(f"로컬 헤더 시그니처가 올바르지 않습니다: {name}")
        local_header_len = 30 + local_name_len + local_extra_len
        data_start = local_offset + local_header_len
        data_end = data_start + compress_size
        local_header = data[local_offset:data_start]
        compressed_data = data[data_start:data_end]

        entries.append(
            RawZipEntry(
                name=name,
                local_start=local_offset,
                data_start=data_start,
                data_end=data_end,
                local_header=local_header,
                compressed_data=compressed_data,
                central_header=central_fixed,
                central_name=central_name,
                central_extra=central_extra,
                central_comment=central_comment,
                version_made=version_made,
                version_needed=version_needed,
                flag=flag,
                compress_type=compress_type,
                mod_time=mod_time,
                mod_date=mod_date,
                crc=crc,
                compress_size=compress_size,
                file_size=file_size,
                disk_start=disk_start,
                internal_attr=internal_attr,
                external_attr=external_attr,
            )
        )
        pos += 46 + name_len + extra_len + comment_len

    return data, entries, eocd


def _compress_like_original(data: bytes, compress_type: int) -> bytes:
    if compress_type == ZIP_STORED:
        return data
    if compress_type == ZIP_DEFLATED:
        compressor = zlib.compressobj(level=9, wbits=-15)
        return compressor.compress(data) + compressor.flush()
    raise SystemExit(f"지원하지 않는 압축 방식입니다: {compress_type}")


def _patch_local_header(
    header: bytes,
    crc: int,
    compress_size: int,
    file_size: int,
) -> bytes:
    out = bytearray(header)
    struct.pack_into("<III", out, 14, crc, compress_size, file_size)
    return bytes(out)


def _build_central_header(
    entry: RawZipEntry,
    crc: int,
    compress_size: int,
    file_size: int,
    local_offset: int,
) -> bytes:
    return (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            CENTRAL_SIG,
            entry.version_made,
            entry.version_needed,
            entry.flag,
            entry.compress_type,
            entry.mod_time,
            entry.mod_date,
            crc,
            compress_size,
            file_size,
            len(entry.central_name),
            len(entry.central_extra),
            len(entry.central_comment),
            entry.disk_start,
            entry.internal_attr,
            entry.external_attr,
            local_offset,
        )
        + entry.central_name
        + entry.central_extra
        + entry.central_comment
    )


def _build_eocd(original_eocd: bytes, entry_count: int, cd_size: int, cd_offset: int) -> bytes:
    out = bytearray(original_eocd)
    struct.pack_into("<HHII", out, 8, entry_count, entry_count, cd_size, cd_offset)
    return bytes(out)


def write_raw_preserving_zip(
    input_path: Path,
    output_path: Path,
    replacements: dict[str, bytes],
) -> None:
    _, entries, eocd = _parse_raw_zip(input_path)
    body = bytearray()
    central_parts: list[bytes] = []

    for entry in entries:
        local_offset = len(body)
        if entry.name in replacements:
            raw = replacements[entry.name]
            compressed = _compress_like_original(raw, entry.compress_type)
            crc = binascii.crc32(raw) & 0xFFFFFFFF
            compress_size = len(compressed)
            file_size = len(raw)
            local_header = _patch_local_header(
                entry.local_header,
                crc,
                compress_size,
                file_size,
            )
        else:
            compressed = entry.compressed_data
            crc = entry.crc
            compress_size = entry.compress_size
            file_size = entry.file_size
            local_header = entry.local_header

        body.extend(local_header)
        body.extend(compressed)
        central_parts.append(
            _build_central_header(
                entry,
                crc,
                compress_size,
                file_size,
                local_offset,
            )
        )

    cd_offset = len(body)
    central = b"".join(central_parts)
    body.extend(central)
    body.extend(_build_eocd(eocd, len(entries), len(central), cd_offset))
    output_path.write_bytes(bytes(body))


def _parse_xml(data: bytes) -> etree._ElementTree:
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False)
    return etree.parse(BytesIO(data), parser)


def _parse_char_styles(header_bytes: bytes | None) -> dict[str, CharStyle]:
    if not header_bytes:
        return {}

    try:
        header_root = _parse_xml(header_bytes).getroot()
    except etree.XMLSyntaxError:
        return {}

    styles: dict[str, CharStyle] = {}
    for char_pr in header_root.xpath(".//hh:charPr", namespaces=NS):
        cid = char_pr.get("id")
        if not cid:
            continue
        try:
            height = int(char_pr.get("height", "1000"))
        except ValueError:
            height = 1000
        underline = False
        underline_el = char_pr.find("hh:underline", namespaces=NS)
        if underline_el is not None:
            underline = underline_el.get("type", "NONE").upper() != "NONE"
        strikeout = False
        strikeout_el = char_pr.find("hh:strikeout", namespaces=NS)
        if strikeout_el is not None:
            strikeout = strikeout_el.get("shape", "NONE").upper() != "NONE"
        styles[cid] = CharStyle(
            height=height,
            text_color=char_pr.get("textColor", "#000000").upper(),
            shade_color=char_pr.get("shadeColor", "none").lower(),
            bold=char_pr.find("hh:bold", namespaces=NS) is not None,
            underline=underline,
            strikeout=strikeout,
        )
    return styles


def _serialize_xml_like_source(tree: etree._ElementTree, source_bytes: bytes) -> bytes:
    """Serialize XML while keeping the source file's byte-level conventions.

    HWPX readers can be stricter than a normal XML parser. In particular, Hancom
    generated section XML uses a declaration with double quotes, a space before
    `?>`, no newline before the root element, and CRLF inside some text nodes.
    lxml normalizes those details unless we restore them.
    """

    data = etree.tostring(
        tree,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )

    if source_bytes.startswith(b"<?xml"):
        src_decl_end = source_bytes.find(b"?>")
        out_decl_end = data.find(b"?>")
        if src_decl_end >= 0 and out_decl_end >= 0:
            source_decl = source_bytes[: src_decl_end + 2]
            body = data[out_decl_end + 2 :]
            if body.startswith(b"\n") and not source_bytes[src_decl_end + 2 :].startswith(
                b"\n"
            ):
                body = body[1:]
            data = source_decl + body

    if b"\r\n" in source_bytes:
        data = data.replace(b"\n", b"\r\n")

    return data


def _targets_from_slots(slot_values: dict[str, str]) -> tuple[list[ParagraphTarget], list[CellTarget]]:
    paragraphs: list[ParagraphTarget] = []
    cells: list[CellTarget] = []
    for key, text in slot_values.items():
        parts = key.split(":")
        if len(parts) == 2 and parts[0] == "p":
            paragraphs.append(ParagraphTarget(int(parts[1]), text))
        elif len(parts) in (4, 5) and parts[0] == "cell":
            table = int(parts[1])
            row = int(parts[2])
            col = int(parts[3])
            occurrence = int(parts[4]) if len(parts) == 5 else 0
            if occurrence != 0:
                raise SystemExit(f"같은 좌표가 겹친 칸은 첫 칸만 고칠 수 있습니다: {key}")
            cells.append(CellTarget(table, row, col, text))
        else:
            raise SystemExit(f"지원하지 않는 슬롯 키입니다: {key}")
    return paragraphs, cells


def _normalized_len(text: str) -> int:
    return _space_free_len(text)    # 낱말 목록도, 띄어쓰기 뺀 글도 만들지 않는다(4차 보안 검수 R4)


def _quality_errors(label: str, text: str, max_hangul_run: int) -> list[str]:
    errors: list[str] = []
    if max_hangul_run <= 0:
        return errors
    for match in re.finditer(r"[가-힣]{" + str(max_hangul_run + 1) + r",}", text):
        sample = match.group(0)
        errors.append(
            f"{label}: 띄어쓰기 없는 한글 문자열이 너무 깁니다"
            f"({len(sample)}자): {sample[:40]!r}"
        )
    return errors


def _text_nodes(scope: etree._Element) -> list[etree._Element]:
    return scope.xpath(".//hp:t", namespaces=NS)


def _node_text(node: etree._Element) -> str:
    return "".join(node.itertext())


def _direct_run_text_of(paragraph: etree._Element) -> str:
    return "".join(
        _node_text(t)
        for t in paragraph.xpath("./hp:run/hp:t", namespaces=NS)
    )


def _remove_linesegarrays(scope: etree._Element) -> int:
    removed = 0
    for node in list(scope.xpath(".//hp:linesegarray", namespaces=NS)):
        parent = node.getparent()
        if parent is None:
            continue
        parent.remove(node)
        removed += 1
    return removed


def _run_for_text_node(text_node: etree._Element) -> etree._Element | None:
    parent = text_node.getparent()
    if parent is None:
        return None
    qname = etree.QName(parent)
    if qname.namespace == NS["hp"] and qname.localname == "run":
        return parent
    return None


def _char_style_for_text_node(
    text_node: etree._Element,
    char_styles: dict[str, CharStyle],
) -> CharStyle | None:
    run = _run_for_text_node(text_node)
    if run is None:
        return None
    return char_styles.get(run.get("charPrIDRef", "0"))


def _style_emphasis_score(style: CharStyle | None, base_height: int | None = None) -> int:
    if style is None:
        return 100

    score = 0
    if style.bold:
        score += 1000
    if style.text_color not in ("#000000", "NONE", ""):
        score += 1000
    if style.shade_color not in ("none", "#ffffff", "#FFFFFF".lower(), ""):
        score += 600
    if style.underline:
        score += 500
    if base_height is not None:
        score += min(abs(style.height - base_height) // 10, 300)
    elif style.height < 850 or style.height > 1300:
        score += min(abs(style.height - 1000) // 10, 300)
    return score


def _is_plain_body_style(style: CharStyle | None) -> bool:
    if style is None:
        return False
    return (
        not style.bold
        and style.text_color in ("#000000", "NONE", "")
        and style.shade_color in ("none", "#ffffff", "")
        and not style.underline
    )


def _dominant_plain_height(
    nodes: Iterable[etree._Element],
    char_styles: dict[str, CharStyle],
) -> int | None:
    weights: dict[int, int] = {}
    for node in nodes:
        style = _char_style_for_text_node(node, char_styles)
        if not _is_plain_body_style(style):
            continue
        text_len = len(_node_text(node).strip())
        if text_len <= 0:
            continue
        weights[style.height] = weights.get(style.height, 0) + text_len
    if not weights:
        return None
    return max(weights.items(), key=lambda item: (item[1], item[0]))[0]


def _best_text_node_for_plain_rewrite(
    scope: etree._Element,
    char_styles: dict[str, CharStyle],
) -> etree._Element | None:
    nodes = _text_nodes(scope)
    if not nodes:
        return None

    nonempty = [node for node in nodes if _node_text(node).strip()]
    candidates = nonempty or nodes
    max_len = max((len(_node_text(node).strip()) for node in candidates), default=0)
    meaningful_min = max(2, int(max_len * 0.2))
    meaningful = [
        node for node in candidates if len(_node_text(node).strip()) >= meaningful_min
    ]
    if meaningful:
        candidates = meaningful
    base_height = _dominant_plain_height(candidates, char_styles)

    def sort_key(node: etree._Element) -> tuple[int, int]:
        style = _char_style_for_text_node(node, char_styles)
        return (_style_emphasis_score(style, base_height), -len(_node_text(node).strip()))

    return min(candidates, key=sort_key)


def _put_text_preserving_first_run(scope: etree._Element, text: str) -> bool:
    """Put text into the first hp:t in scope and clear the rest.

    This preserves paragraph/run/cell/table elements and the first run's
    charPrIDRef, while avoiding new structure. It is the safest fallback when a
    replacement spans multiple runs.
    """

    if scope.tag == f"{{{NS['hp']}}}tc" and cell_edit_block_reason(scope):
        raise SystemExit("복합 셀 전체 치환 금지: 내부 실제 문단/셀 슬롯을 선택하세요")
    nodes = _text_nodes(scope)
    if not nodes:
        runs = scope.xpath(".//hp:run", namespaces=NS)
        if not runs:
            return False
        t_node = etree.SubElement(
            runs[0],
            f"{{{NS['hp']}}}t",
        )
        t_node.text = text
        _remove_linesegarrays(scope)
        return True

    target = next((n for n in nodes if _node_text(n)), nodes[0])
    target.text = text
    for child in target:
        child.tail = ""
    for n in nodes:
        if n is not target:
            n.text = ""
            for child in n:
                child.tail = ""
    _remove_linesegarrays(scope)
    return True


def _direct_text_nodes(paragraph: etree._Element) -> list[etree._Element]:
    return paragraph.xpath("./hp:run/hp:t", namespaces=NS)


def _is_plain_editable_paragraph(paragraph: etree._Element) -> bool:
    if paragraph.xpath(".//hp:p", namespaces=NS):
        return False
    return bool(_direct_text_nodes(paragraph))


def _paragraph_primary_text_node(
    paragraph: etree._Element,
    char_styles: dict[str, CharStyle],
) -> etree._Element | None:
    if char_styles:
        return _best_text_node_for_plain_rewrite(paragraph, char_styles)
    nodes = _direct_text_nodes(paragraph)
    if not nodes:
        return None
    return max(nodes, key=lambda node: len(_node_text(node)))


DIFF_WORK_LIMIT = 1_000_000
DIFF_TOKEN_RE = re.compile(r"^\s+|\S+\s*")   # 낱말과 그 뒤 빈칸이 한 덩이(덩이 수를 반으로)
MAX_DIFF_TOKENS = 100_000                    # 낱말 비교에서 한쪽 덩이 목록의 최대 길이


def _token_count(text: str, cap: int) -> int:
    """text의 덩이 수. cap을 넘으면 cap + 1에서 멈춘다(목록을 만들지 않고 세기만 한다)."""
    return sum(1 for _ in islice(DIFF_TOKEN_RE.finditer(text), cap + 1))


def bounded_opcodes(a, b, limit: int = DIFF_WORK_LIMIT) -> list[tuple[str, int, int, int, int]]:
    """difflib.SequenceMatcher(None, a, b).get_opcodes()와 같은 모양(글이나 낱말 목록).

    2026. 12. 7. 보안 검수: 'a' 10만 자와 'a' 2만 자를 비교하면 SequenceMatcher가 몇 분을 쓴다.
    앞뒤의 같은 부분을 먼저 떼고, 남은 가운데 길이의 곱이 limit를 넘으면 먼저 고친 글자가 적은지(FEW_EDITS_MAX 이하)
    글자 단위로 보고(3차 검수 R2), 그것도 아니면 글을 낱말·빈칸 단위로 비교한다
    (2차 검수: 긴 문단의 맨 앞과 맨 뒤만 고쳐도 가운데를 통째로 바꾼 것으로 보아, 굵기·색이 다른 run들이 한 모양으로
    합쳐졌다). 바뀐 낱말 안은 남은 일 양만큼 글자 단위로 다시 본다. 낱말로도 너무 크면 가운데를 통째로 바꾼 것으로 본다.
    """
    n, m = len(a), len(b)
    p = 0
    while p < n and p < m and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and s < m - p and a[n - 1 - s] == b[m - 1 - s]:
        s += 1
    ops = [("equal", 0, p, 0, p)] if p else []
    ops += [(tag, i1 + p, i2 + p, j1 + p, j2 + p) for tag, i1, i2, j1, j2
            in _middle_opcodes(a[p:n - s], b[p:m - s], limit)]
    if s:
        ops.append(("equal", n - s, n, m - s, m))
    return ops


FEW_EDITS_MAX = 200   # 글자 단위로 찾는 고침(글자 하나 바꾸기·지우기·넣기) 수의 상한


def _few_edit_opcodes(a: str, b: str, work: int) -> list[tuple[str, int, int, int, int]] | None:
    """고친 글자가 적은 긴 글의 가장 적은 고침(Ukkonen의 대각선 방법: 약 (len(a)+len(b))·E의 일). 글자 하나 바꾸기·지우기·
    넣기를 각각 한 번의 고침으로 센다. 고침 수 E가 FEW_EDITS_MAX를 넘거나, 한 일(본 대각선 수 + 같은 글자 따라가기)이
    work를 넘으면 None.

    3차 보안 검수(2026-12-07, R2): 띄어쓰기 없는 긴 글(1200자 등)의 양 끝만 고쳐도, 글자 비교는 일이 너무 많고 낱말 비교는
    한 덩이 전체를 바꾼 것으로 봐서, 서로 다른 글자 모양의 run들이 한 모양으로 합쳐졌다. 바꾸기를 한 번으로 세므로 같은 글자가
    이어진 곳(가가가, 빈칸 줄)에서도 바꾼 글자가 제자리에 남는다(넣기·지우기만 세는 Myers 방법은 넣은 글자와 지운 글자를
    서로 멀리 떨어뜨려, run 경계 너머의 글자 모양이 바뀔 수 있었다). 점은 늘 표 안쪽(0..len(a), 0..len(b))에만 둔다."""
    n, m = len(a), len(b)
    if not n or not m:
        return ([("delete", 0, n, 0, 0)] if n else []) + ([("insert", 0, 0, 0, m)] if m else [])
    if abs(n - m) > FEW_EDITS_MAX:        # 길이 차이만큼은 꼭 지우거나 넣어야 한다
        return None
    left = work
    trace: list[dict[int, int]] = []     # e번째 고침까지: {대각선 k(= x - y): 닿은 가장 먼 x}
    prev: dict[int, int] = {}
    for e in range(min(max(n, m), FEW_EDITS_MAX) + 1):
        cur: dict[int, int] = {}
        for k in range(max(-e, -m), min(e, n) + 1):
            if e:
                moves = _edit_moves(prev, k, n, m)
                if not moves:
                    continue
                x = _best_move(moves)[0]
            else:
                x = 0
            slid, cost = _same_run(a, b, x, x - k, min(n - x, m - x + k))     # 같은 글자 따라가기
            x += slid
            left -= cost
            if left < 0:
                return None
            cur[k] = x
            if x == n and x - k == m:
                trace.append(cur)
                return _edit_ops(trace, n, m)
        trace.append(cur)
        prev = cur
    return None


SLIDE_SCAN = 8            # 같은 글자가 이보다 짧게 이어지면 한 글자씩 본다(보통 글: 일 양이 예전과 같다)
SLIDE_CHAR_COST = 256     # 그보다 길면 C에서 덩이로 비교한다. 비교한 글자 이만큼을 일 1로 센다


def _same_run(a: str, b: str, x: int, y: int, most: int) -> tuple[int, int]:
    """(a[x:]와 b[y:]가 앞에서부터 같은 글자 수(most까지), 쓴 일 양).

    4차 보안 검수(2026-12-07, R5): 같은 글자가 수천 개 이어진 글(x 1만 개 등)에서는 대각선마다 같은 글자를 한 글자씩
    따라가다 일 양을 다 써서, 고친 글자가 122개뿐인데도 통째로 바꾼 것으로 보았다(굵은 run까지 한 모양으로 합쳐짐).
    처음 SLIDE_SCAN 글자는 한 글자씩 보고, 그보다 길면 덩이를 두 배씩 늘려 보다가(startswith, C에서 비교) 다른 글자가 든
    덩이 안을 반씩 나눠 찾는다. 파이썬 걸음은 log(most)번이다."""
    got = 0
    while got < most and got < SLIDE_SCAN and a[x + got] == b[y + got]:
        got += 1
    if got < SLIDE_SCAN or got == most:
        return got, 1 + got
    work, compared, step, size = 1 + got, 0, SLIDE_SCAN, 0
    while got < most:
        size = min(step, most - got)
        work += 1
        compared += size
        if not a.startswith(b[y + got:y + got + size], x + got):
            break
        got += size
        step *= 2
    else:
        return got, work + compared // SLIDE_CHAR_COST
    lo, hi = 0, size          # 다른 글자가 든 덩이: 앞에서부터 같은 글자 수는 lo 이상 hi 미만
    while hi - lo > 1:
        mid = (lo + hi) // 2
        work += 1
        compared += mid
        if a.startswith(b[y + got:y + got + mid], x + got):
            lo = mid
        else:
            hi = mid
    return got + lo, work + compared // SLIDE_CHAR_COST


def _edit_moves(prev: dict[int, int], k: int, n: int, m: int) -> list[tuple[int, str]]:
    """대각선 k에서 이번 고침 하나로 갈 수 있는 시작점 (x, 종류): 같은 대각선에서 한 글자 바꾸기, k-1에서 a 글자 지우기,
    k+1에서 b 글자 넣기. 표 밖으로 나가는 것은 뺀다. 이 차례(바꾸기, 지우기, 넣기)가 같은 x일 때의 우선순위다."""
    moves = []
    s, r, d = prev.get(k), prev.get(k - 1), prev.get(k + 1)
    if s is not None and s < n and s - k < m:
        moves.append((s + 1, "sub"))
    if r is not None and r < n:
        moves.append((r + 1, "del"))
    if d is not None and d - k <= m:
        moves.append((d, "ins"))
    return moves


def _best_move(moves: list[tuple[int, str]]) -> tuple[int, str]:
    """가장 멀리 가는 시작점. 같으면 앞의 것(바꾸기 > 지우기 > 넣기)."""
    best = moves[0]
    for move in moves[1:]:
        if move[0] > best[0]:
            best = move
    return best


def _edit_ops(trace: list[dict[int, int]], n: int, m: int) -> list[tuple[str, int, int, int, int]]:
    """trace를 (n, m)에서 거꾸로 따라가 SequenceMatcher.get_opcodes() 모양으로 만든다(붙어 있는 고침은 한 덩이)."""
    x, y = n, m
    steps: list[tuple[str, int, int, int, int]] = []
    for e in range(len(trace) - 1, 0, -1):
        k = x - y
        sx, how = _best_move(_edit_moves(trace[e - 1], k, n, m))   # 앞으로 갈 때와 같은 규칙으로 고른 시작점
        sy = sx - k
        if x > sx:
            steps.append(("equal", sx, x, sy, y))
        x, y = (sx - 1, sy - 1) if how == "sub" else (sx - 1, sy) if how == "del" else (sx, sy - 1)
        steps.append(("edit", x, sx, y, sy))
    if x:
        steps.append(("equal", 0, x, 0, y))
    ops: list[tuple[str, int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in reversed(steps):
        if tag == "edit" and ops and ops[-1][0] == "edit":
            ops[-1] = ("edit", ops[-1][1], i2, ops[-1][3], j2)
        else:
            ops.append((tag, i1, i2, j1, j2))
    return [(("replace" if i1 < i2 and j1 < j2 else "delete" if i1 < i2 else "insert") if tag == "edit" else tag,
             i1, i2, j1, j2) for tag, i1, i2, j1, j2 in ops]


def _middle_opcodes(a, b, limit: int) -> list[tuple[str, int, int, int, int]]:
    import difflib

    if len(a) * len(b) <= limit:
        return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    if isinstance(a, str) and isinstance(b, str):
        ops = _few_edit_opcodes(a, b, limit)     # 긴 글의 작은 수정: 글자 단위로 가장 적게(3차 검수 R2)
        if ops is not None:
            return ops
        # 3차 보안 검수 N2: 예전에는 덩이 목록을 다 만든 뒤에 크기를 봐서, 'a ' 400만 번인 문단 하나로 목록만 수백 MB를 썼다.
        # 덩이 수를 먼저 센다(목록 없이, 상한에서 멈춤). 곱이 limit 안일 때만 목록을 만든다.
        na = _token_count(a, min(limit, MAX_DIFF_TOKENS))
        nb = _token_count(b, min(limit // max(na, 1), MAX_DIFF_TOKENS))
        if na <= MAX_DIFF_TOKENS and nb <= MAX_DIFF_TOKENS and na * nb <= limit:
            ta, tb = DIFF_TOKEN_RE.findall(a), DIFF_TOKEN_RE.findall(b)
            at, bt = [0], [0]
            for token in ta:
                at.append(at[-1] + len(token))
            for token in tb:
                bt.append(bt[-1] + len(token))
            left = limit
            ops: list[tuple[str, int, int, int, int]] = []
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
                a1, a2, b1, b2 = at[i1], at[i2], bt[j1], bt[j2]
                work = (a2 - a1) * (b2 - b1)
                if tag == "replace" and work <= left:
                    left -= work
                    ops += [(t, x1 + a1, x2 + a1, y1 + b1, y2 + b1) for t, x1, x2, y1, y2
                            in difflib.SequenceMatcher(None, a[a1:a2], b[b1:b2], autojunk=False).get_opcodes()]
                else:
                    ops.append((tag, a1, a2, b1, b2))
            return ops
    return [("replace", 0, len(a), 0, len(b))]


def patch_text_nodes(nodes: list[etree._Element], new_text: str) -> bool:
    """Change only the characters that differ, inside the text pieces that hold them.

    Bold/size/colour live on the runs, so an edit that stays inside one piece
    (node text or a tab's tail) keeps every run's formatting. A change that crosses
    a piece boundary is split at the boundary when most of the text stays the same.
    Returns False when a piece has nested markup, or when a change crosses a boundary
    in a near-total rewrite; the caller then falls back to rewriting the whole scope.
    """
    pieces: list[tuple[etree._Element, str]] = []
    for node in nodes:
        pieces.append((node, "text"))
        for child in node:
            if len(child) or (child.text or ""):
                return False
            pieces.append((child, "tail"))
    values = [getattr(el, attr) or "" for el, attr in pieces]
    old = "".join(values)
    if not pieces:
        return False
    if old == new_text:
        return True
    ops = bounded_opcodes(old, new_text)
    # 4차 보안 검수(2026-12-07, R5): 바뀜이 조각 경계를 걸치면 예전에는 False를 돌려, 부른 쪽이 문단 전체를 한 모양으로
    # 다시 썼다(멀리 있는 굵은 글까지 풀렸다). 글의 반 이상이 그대로인 고침이면 경계에서 나눠 각 조각에 둔다: 지우기는
    # 그대로 나누고, 바꾸기는 조각마다 옛 글자 수만큼 새 글을 앞에서부터 주고 남은 새 글은 마지막 조각에 둔다.
    # 거의 다 바꾼 글은 예전처럼 False: 새 글을 옛 run 길이대로 나누면 굵기가 아무 글자에나 붙는다.
    split_ok = _mostly_equal(ops, len(old))
    return _apply_changes(pieces, values, [(i1, i2, new_text[j1:j2]) for tag, i1, i2, j1, j2 in ops if tag != "equal"],
                          split_ok)


def _mostly_equal(ops: list[tuple[str, int, int, int, int]], old_len: int) -> bool:
    return 2 * sum(i2 - i1 for tag, i1, i2, _, _ in ops if tag == "equal") >= old_len


def _piece_ends(values: list[str]) -> list[int]:
    return list(accumulate(map(len, values)))


def _apply_changes(
    pieces: list[tuple[etree._Element, str]],
    values: list[str],
    changes: list[tuple[int, int, str]],
    split_ok: bool = True,
) -> bool:
    """이은 글의 [i1:i2)를 새 글로 바꾸는 고침들을 그 글이 든 조각 안에 놓는다. 조각을 걸치는 고침은 split_ok일 때만 나눈다."""
    ends = _piece_ends(values)
    starts = [0, *ends[:-1]]
    edits: dict[int, list[tuple[int, int, str]]] = {}
    for i1, i2, rep in changes:
        # 이 바뀜을 품는 조각(시작 <= i1, i2 <= 끝)들은 이어진 한 묶음이다(조각은 차례로 붙어 있다). 묶음의 처음과 끝을
        # 반씩 나눠 찾는다: 조각을 하나하나 보면 바뀜 수백 개 × run 수십만 개짜리 문단이 몇십 초를 썼다(3차 검수 뒤).
        fits = range(bisect.bisect_left(ends, i2), bisect.bisect_right(starts, i1))
        if fits:
            # pure insert: prefer the piece that ends here (keeps the left text's look), then an empty piece here
            k = fits[0] if i1 < i2 else min(fits, key=lambda k: (starts[k] == i1 and len(values[k]) > 0, not values[k]))
            edits.setdefault(k, []).append((i1 - starts[k], i2 - starts[k], rep))
            continue
        if not split_ok:
            return False
        # 경계를 걸친 바뀜(i1 < i2: 넣기만 하는 바뀜은 늘 한 조각에 든다): i1을 품는 조각부터 i2 앞에서 시작하는 조각까지
        covered = [k for k in range(bisect.bisect_right(ends, i1), bisect.bisect_left(starts, i2)) if starts[k] < ends[k]]
        at = 0
        for n_k, k in enumerate(covered):
            lo, hi = max(starts[k], i1), min(ends[k], i2)
            give = rep[at:] if n_k == len(covered) - 1 else rep[at:at + hi - lo]
            at += len(give)
            edits.setdefault(k, []).append((lo - starts[k], hi - starts[k], give))
    for k, inside in edits.items():
        value, parts, at = values[k], [], 0
        for a, b, rep in sorted(inside):           # 바뀜은 겹치지 않는다: 앞에서부터 한 번에 이어 붙인다
            parts += [value[at:a], rep]
            at = b
        parts.append(value[at:])
        setattr(pieces[k][0], pieces[k][1], "".join(parts))
    return True


def _set_paragraph_plain_text(
    paragraph: etree._Element,
    text: str,
    char_styles: dict[str, CharStyle],
) -> bool:
    """Replace a paragraph with readable plain text using one dominant run.

    This avoids slicing a sentence across pre-existing bold/italic runs. It is
    intended for real document rewrites, not small placeholder filling.
    """

    if not _is_plain_editable_paragraph(paragraph):
        # 글상자·표를 품은 문단: 제 글(바로 아래 run의 글)만 고치고 안쪽 문단은 건드리지 않는다.
        nodes = _direct_text_nodes(paragraph)
        if not nodes:
            return False
        if not patch_text_nodes(nodes, text):
            target = next((n for n in nodes if _node_text(n)), nodes[0])
            for node in nodes:
                node.text = ""
                for child in node:
                    child.tail = ""
            target.text = text
        for lsa in paragraph.findall("hp:linesegarray", NS):
            paragraph.remove(lsa)
        return True

    # 바뀐 글자만 그 자리에서 바꾸면 굵게·크기 같은 글자 모양이 그대로 남는다.
    if patch_text_nodes(_direct_text_nodes(paragraph), text):
        _remove_linesegarrays(paragraph)
        return True

    target = _paragraph_primary_text_node(paragraph, char_styles)
    if target is None:
        return False

    for node in _text_nodes(paragraph):
        node.text = ""
        for child in node:
            child.tail = ""

    target.text = text
    _remove_linesegarrays(paragraph)
    return True


def set_paragraphs(
    root: etree._Element,
    targets: Iterable[ParagraphTarget],
    char_styles: dict[str, CharStyle],
) -> int:
    paragraphs = root.xpath(".//hp:p", namespaces=NS)
    changed = 0
    for target in targets:
        check_time()
        if target.index >= len(paragraphs):
            raise SystemExit(
                f"문단 인덱스 범위 초과: {target.index} "
                f"(문서 문단 수: {len(paragraphs)})"
            )
        if not _set_paragraph_plain_text(paragraphs[target.index], target.text, char_styles):
            raise SystemExit(
                f"문단을 직접 편집할 수 없습니다: {target.index}. "
                "표/그림/텍스트상자를 품은 컨테이너 문단이거나 직접 hp:t가 없습니다. "
                "내부 실제 텍스트 문단 인덱스를 사용하세요."
            )
        changed += 1
    return changed


MAX_REPLACE_GROWTH = 400_000
MARK_SECONDS = 2.0                            # 이름을 쓰지 않은 고치기에서 누름틀의 '채움' 표시에 쓰는 시간 상한
MARK_NOTE = "누름틀이 너무 많거나 커서, 글이 바뀐 누름틀에 '채움' 표시를 다 하지 못했습니다. 한글에서 누름틀 글의 색과 인쇄를 확인하세요"
MAX_REPLACE_STEPS = 1_000_000                 # 문서 하나에서 옛 글이 나온 자리를 보는 횟수
MAX_SKIPPED_SAMPLES = 3


def _digits(text: str, start: int, end: int) -> bool:
    return 0 <= start and end <= len(text) and text[start:end].isdecimal()


# '1.2kg'처럼 뒤에 단위가 붙은 소수. '3.25(금)'·'2027.3.25'는 날짜일 수 있어 소수로 보지 않는다
DECIMAL_RE = re.compile(r"(?<![\d.])\d{1,12}\.\d{1,12}(?=[^\W\d_]|[%‰℃°])")


def _cuts_decimal(text: str, start: int, end: int) -> bool:
    """text[start:end]의 한쪽 끝이 소수의 점에 닿았는가: '1.2kg' 속 '2kg', '약 1.2kg' 속 '약 1'."""
    for dot in (start - 1, end):
        if text[max(dot, 0):dot + 1] == "." and _digits(text, dot - 1, dot) and _digits(text, dot + 1, dot + 2):
            left = dot
            while left > max(dot - 13, 0) and text[left - 1].isdecimal():
                left -= 1
            if DECIMAL_RE.match(text, left):
                return True
    return False


def _cuts_number(text: str, start: int, end: int) -> bool:
    """text[start:end]가 더 긴 숫자의 한 토막인가: '25명' 속 '5명', '1,150,000' 속 '150,000', '1.2kg' 속 '2kg'."""
    if _cuts_decimal(text, start, end):
        return True
    if _digits(text, start, start + 1):
        if _digits(text, start - 1, start):
            return True
        if (text[max(start - 1, 0):start] == "," and _digits(text, start - 2, start - 1)
                and _digits(text, start, start + 3) and not _digits(text, start + 3, start + 4)):
            return True
    if _digits(text, end - 1, end):
        if _digits(text, end, end + 1):
            return True
        if (text[end:end + 1] == "," and _digits(text, end + 1, end + 4)
                and not _digits(text, end + 4, end + 5)):
            return True
    return False


def _whole_number_sample(text: str, start: int, end: int) -> str:
    """알릴 때 보일 글: 토막이 난 숫자 전체와 옛 글."""
    left, right = start, end
    while left > max(start - 20, 0) and (text[left - 1].isdecimal() or text[left - 1] in ",."):
        left -= 1
    while right < min(end + 20, len(text)) and (text[right].isdecimal() or text[right] in ",."):
        right += 1
    return text[left:right].strip(",.")


def _find_hits(
    text: str,
    replacements: dict[str, str],
    steps: list[int],
    skipped: dict[str, list[str]],
) -> list[tuple[int, int, str]]:
    """옛 글이 나온 자리들(앞에서부터, 같은 자리면 긴 옛 글 먼저, 겹치지 않게). 숫자의 토막은 빼고 skipped에 적는다."""
    heap = [(at, -len(old), old) for old in replacements if (at := text.find(old)) >= 0]
    heapq.heapify(heap)
    hits: list[tuple[int, int, str]] = []
    done = 0
    while heap:
        steps[0] -= 1
        if steps[0] < 0:
            raise SystemExit("바꿀 글이 나온 자리가 너무 많습니다. 더 긴 옛 글로 나눠 고치세요")
        start, size, old = heap[0]
        end = start - size
        if start < done:
            again = done
        elif _cuts_number(text, start, end):
            samples = skipped.setdefault(old, [])
            sample = _whole_number_sample(text, start, end)
            if len(samples) < MAX_SKIPPED_SAMPLES and sample not in samples:
                samples.append(sample)
            again = start + 1
        else:
            hits.append((start, end, old))
            again = done = end
        at = text.find(old, again)
        if at < 0:
            heapq.heappop(heap)
        else:
            heapq.heapreplace(heap, (at, size, old))
    return hits


def _text_pieces(node: etree._Element) -> Iterable[tuple[etree._Element, str]]:
    """hp:t 안의 글 조각(요소와 text·tail)을 글 순서대로. 주석 안의 글은 뺀다."""
    yield node, "text"
    for child in node:
        if isinstance(child.tag, str):
            yield from _text_pieces(child)
        yield child, "tail"


def _hit_changes(ends: list[int], start: int, end: int, old: str, new: str, seen_ops: dict[str, list]) -> list[tuple[int, int, str]]:
    """찾은 자리 하나를 고침 목록으로. 글자 모양이 다른 조각에 걸쳤으면 달라진 글자만 바꾼다('3월 25일'→'4월 25일'은 3만).
    거의 다 다른 글이면 옛 글이 가장 많이 든 조각에 새 글을 통째로 둔다('◦'과 '대상:'이 나뉜 '◦대상:'이면 '대상:' 쪽).
    seen_ops: 옛 글 → 새 글과 비교한 결과(문서 하나에서 옛 글마다 한 번만 비교한다)."""
    first = bisect.bisect_right(ends, start)
    if end <= ends[first]:
        return [(start, end, new)]
    if old not in seen_ops:
        seen_ops[old] = bounded_opcodes(old, new)
    ops = seen_ops[old]
    if _mostly_equal(ops, len(old)):
        return [(start + i1, start + i2, new[j1:j2]) for tag, i1, i2, j1, j2 in ops if tag != "equal"]
    cuts = [start, *ends[first:bisect.bisect_left(ends, end)], end]
    low, high = max(zip(cuts, cuts[1:]), key=lambda part: part[1] - part[0])
    return [change for change in ((start, low, ""), (low, high, new), (high, end, "")) if change[0] < change[1]]


def replace_text(
    root: etree._Element,
    replacements: dict[str, str],
    max_growth: int = MAX_REPLACE_GROWTH,
    skipped: dict[str, list[str]] | None = None,
) -> int:
    """문단마다 옛 글을 새 글로 한 번에 바꾼다. 바뀐 문단 수를 돌려준다.

    한 번만 훑으므로 앞 치환이 만든 글을 뒤 치환이 다시 바꾸지 않는다(3월→4월, 4월→5월을 함께 넣어도 된다).
    글자 모양이 다른 run에 걸친 글도 바뀐 글자만 그 자리에서 고친다. 문단 안의 표·글상자는 그 안의 문단으로 따로 고친다.
    숫자의 토막('25명' 속 '5명')은 바꾸지 않고 skipped에 {옛 글: [본 숫자]}로 적는다.
    """

    changed = 0
    left = max_growth
    steps = [MAX_REPLACE_STEPS]
    seen_ops: dict[str, list] = {}
    if skipped is None:
        skipped = {}
    if not replacements:
        return 0
    for paragraph in root.xpath(".//hp:p", namespaces=NS):
        check_time()
        pieces = [piece for node in _direct_text_nodes(paragraph) for piece in _text_pieces(node)]
        values = [getattr(element, attr) or "" for element, attr in pieces]
        hits = _find_hits("".join(values), replacements, steps, skipped)
        if not hits:
            continue
        left -= sum(max(len(replacements[old]) - len(old), 0) for _, _, old in hits)
        if left < 0:
            raise SystemExit("치환 결과가 너무 커집니다. 바꿀 글을 나눠 주세요")
        ends = _piece_ends(values)
        _apply_changes(pieces, values, [change for start, end, old in hits
                                        for change in _hit_changes(ends, start, end, old, replacements[old], seen_ops)])
        for cache in paragraph.findall("hp:linesegarray", NS):
            paragraph.remove(cache)
        changed += 1
    return changed


def _find_cells(root: etree._Element, targets: Iterable[CellTarget]) -> list[etree._Element]:
    """자리마다 그 칸. 자리가 많아도 표는 하나에 한 번만 훑는다."""
    targets = list(targets)
    tables = root.xpath(".//hp:tbl", namespaces=NS)
    left: dict[int, set[tuple[int, int]]] = {}
    for target in targets:
        if target.table_index >= len(tables):
            raise SystemExit(
                f"표 인덱스 범위 초과: {target.table_index} "
                f"(문서 표 수: {len(tables)})"
            )
        left.setdefault(target.table_index, set()).add((target.row, target.col))
    found: dict[tuple[int, int, int], etree._Element] = {}
    for number, coords in left.items():
        for cell in owned_cells(tables[number]):
            check_time()
            if not coords:
                break
            addr = cell.find("hp:cellAddr", namespaces=NS)
            if addr is None:
                continue
            coord = (int(addr.get("rowAddr", "-1")), int(addr.get("colAddr", "-1")))
            if coord in coords:                 # 주소가 겹치면 앞의 칸
                coords.discard(coord)
                found[(number, *coord)] = cell
    for target in targets:
        if (target.table_index, target.row, target.col) not in found:
            raise SystemExit(
                f"셀을 찾을 수 없습니다: table={target.table_index}, "
                f"row={target.row}, col={target.col}"
            )
    return [found[(target.table_index, target.row, target.col)] for target in targets]


def set_cells(root: etree._Element, targets: Iterable[CellTarget]) -> int:
    # Validate every scope before mutating even one node.
    targets = list(targets)
    selected = list(zip(targets, _find_cells(root, targets)))
    for target, cell in selected:
        if cell_edit_block_reason(cell):
            raise SystemExit(f"복합 셀 전체 치환 금지: table={target.table_index}, row={target.row}, col={target.col}. "
                             "바깥 제목의 실제 문단 또는 내부 셀을 선택하세요")
    changed = 0
    for target, cell in selected:
        check_time()
        if "\n" in target.text and is_blank_text(_node_text(cell)):
            _put_text_preserving_first_run(cell, "")        # 빈 칸에 여러 줄: 문단을 늘리지 않고 줄바꿈으로 넣는다
            put_lines(_text_nodes(cell)[0], target.text)
            changed += 1
            continue
        if patch_text_nodes(_text_nodes(cell), target.text):
            _remove_linesegarrays(cell)
            changed += 1
            continue
        if not _put_text_preserving_first_run(cell, target.text):
            raise SystemExit(
                f"셀에 hp:t 텍스트 노드가 없습니다: "
                f"table={target.table_index}, row={target.row}, col={target.col}"
            )
        changed += 1
    return changed


def _blank_paragraph(paragraphs: list[etree._Element], index: int) -> etree._Element:
    if index >= len(paragraphs):
        raise SystemExit(f"문단 인덱스 범위 초과: {index} (문서 문단 수: {len(paragraphs)})")
    return paragraphs[index]


def _blank_budget_errors(paragraph: etree._Element, values: dict[int, str], room: BlankRoom) -> list[str]:
    """줄 속 빈자리: 채운 줄이 빈자리 너비(본문이면 한 줄)를, 표 칸 안이면 칸 크기를 넘는지."""
    names = ", ".join(repr(text[:20]) for text in values.values())
    if any("\n" in text for text in values.values()):
        raise SystemExit(f"줄 속 빈자리에는 줄바꿈을 넣을 수 없습니다: {names}")
    found = line_spots(paragraph)
    if found is None or not has_blanks(found[1], values):
        raise SystemExit(f"문단에 채울 빈자리가 없습니다: {names}")
    line, spots = found
    cell = next(paragraph.iterancestors(f"{{{NS['hp']}}}tc"), None)
    used, limit = room.cell(cell) if cell is not None else (_normalized_len(line.text), room.line(paragraph))
    after = used + sum(_normalized_len(text) - _normalized_len(line.text[spots[n].start:spots[n].end])
                       for n, text in values.items())
    return [f"빈자리 {names}: 줄 글자 수 초과: max={limit}, input={after}"] if after > limit else []


def _budget_cells_by_coord(input_path: Path) -> dict[tuple[int, int, int, int], int]:
    profile = collect_text_budget_profile(input_path)
    budgets: dict[tuple[int, int, int, int], int] = {}
    for slot in profile.get("slots", []):
        if slot.get("kind") != "cell":
            continue
        meta = slot.get("meta", {})
        try:
            key = (
                int(meta.get("table", 0)),
                int(meta.get("row", 0)),
                int(meta.get("col", 0)),
                int(meta.get("occurrence", 0)),
            )
            budgets[key] = int(slot.get("max_chars", 0))
        except (TypeError, ValueError):
            continue
    return budgets


def _paragraph_budgets_by_index(input_path: Path) -> dict[int, int]:
    budgets: dict[int, int] = {}
    for idx, paragraph in enumerate(_parse_section(input_path).xpath(".//hp:p", namespaces=NS)):
        budgets[idx] = _normalized_len(_direct_run_text_of(paragraph))
    return budgets


def preflight_text_budget(
    input_path: Path,
    replacements: dict[str, str],
    cells: Iterable[CellTarget],
    paragraphs: Iterable[ParagraphTarget],
    max_hangul_run: int,
    fields: dict[str, str] | None = None,
    blanks: dict[int, dict[int, str]] | None = None,
) -> list[str]:
    """예산·품질 검사. 품질 오류는 멈추고, 칸 너비를 넘는 글은 목록으로 돌려준다(막지 않는다)."""
    errors: list[str] = []
    budget_errors: list[str] = []

    for old, new in replacements.items():
        errors.extend(_quality_errors(f"바꿀 글 {old!r}", new, max_hangul_run))
        old_len = _normalized_len(old)
        new_len = _normalized_len(new)
        if new_len > old_len:
            budget_errors.append(
                f"치환값 글자 수 초과: {old!r}({old_len}) -> {new!r}({new_len})"
            )

    cell_budgets = _budget_cells_by_coord(input_path)
    section_root = _parse_section(input_path)
    if fields:
        for name, text in fields.items():
            errors.extend(_quality_errors(f"누름틀 {name[:40]!r}", text, max_hangul_run))
        budget_errors.extend(cell_budget_errors(resolve_fields(collect_fields(section_root), fields),
                                                _parse_header(input_path)))
    heights = _char_heights_by_id(_parse_header(input_path)) if cells or blanks else {}
    room = BlankRoom(heights)
    if blanks:
        every = list(section_root.iter(f"{{{NS['hp']}}}p"))
        for index, values in blanks.items():
            check_time()
            for text in values.values():
                errors.extend(_quality_errors(f"문단 {index}의 빈자리", text, max_hangul_run))
            budget_errors.extend(_blank_budget_errors(_blank_paragraph(every, index), values, room))
    cells = list(cells)
    for cell, element in zip(cells, _find_cells(section_root, cells)):
        check_time()
        if is_blank_text(_node_text(element)) and (over := lines_over(element, cell.text, heights)):
            budget_errors.append(f"셀 table={cell.table_index}, row={cell.row}, col={cell.col}, {over}")
        if cell_edit_block_reason(element):
            errors.append(f"복합 셀 전체 치환 금지: table={cell.table_index}, row={cell.row}, col={cell.col}")
        errors.extend(
            _quality_errors(
                f"표 칸 table={cell.table_index}, row={cell.row}, col={cell.col}",
                cell.text,
                max_hangul_run,
            )
        )
        key = (cell.table_index, cell.row, cell.col, 0)
        max_chars = cell_budgets.get(key)
        new_len = _normalized_len(cell.text)
        if max_chars is None:
            errors.append(
                f"셀 예산을 찾을 수 없습니다: table={cell.table_index}, "
                f"row={cell.row}, col={cell.col}"
            )
            continue
        if new_len > max_chars:
            budget_errors.append(
                f"셀 입력값 글자 수 초과: table={cell.table_index}, "
                f"row={cell.row}, col={cell.col}, max={max_chars}, "
                f"input={new_len}, text={cell.text!r}"
            )

    paragraph_budgets = _paragraph_budgets_by_index(input_path)
    all_paragraphs = section_root.xpath(".//hp:p", namespaces=NS) if paragraphs else []
    for paragraph in paragraphs:
        # 제 글(바로 아래 run의 hp:t)이 있으면 고칠 수 있다. 글상자·표를 품은 문단은 제 글만 고친다.
        if paragraph.index >= len(all_paragraphs) or not _direct_text_nodes(all_paragraphs[paragraph.index]):
            errors.append(
                f"문단을 직접 편집할 수 없습니다: index={paragraph.index}. "
                "표/그림/텍스트상자 컨테이너가 아닌 내부 실제 텍스트 문단을 선택하세요."
            )
            continue
        errors.extend(
            _quality_errors(
                f"문단 {paragraph.index}",
                paragraph.text,
                max_hangul_run,
            )
        )
        max_chars = paragraph_budgets.get(paragraph.index)
        new_len = _normalized_len(paragraph.text)
        if max_chars is None:
            errors.append(f"문단 예산을 찾을 수 없습니다: index={paragraph.index}")
            continue
        if new_len > max_chars:
            budget_errors.append(
                f"문단 입력값 글자 수 초과: index={paragraph.index}, "
                f"max={max_chars}, input={new_len}, text={paragraph.text!r}"
            )

    # 품질 오류(붙여쓴 한글, 편집 불가 문단, 예산 미확인 셀)는 늘 멈춘다.
    if errors:
        raise SystemExit(
            "입력 전 글자수 예산 검사 실패:\n - " + "\n - ".join(errors + budget_errors)
        )
    return budget_errors


def _validate_input(zf: ZipFile) -> None:
    names = zf.namelist()
    if MIMETYPE not in names:
        raise SystemExit("mimetype 파일이 없습니다.")
    if SECTION_PATH not in names:
        raise SystemExit(f"{SECTION_PATH} 파일이 없습니다.")
    mimetype = zf.read(MIMETYPE).decode("utf-8").strip()
    if mimetype != EXPECTED_MIMETYPE:
        raise SystemExit(f"지원하지 않는 mimetype입니다: {mimetype}")


def _with_mark_limit(work: Callable[[], Any], seconds: float | None, notes: list[str] | None) -> Any:
    """누름틀 표시 일을 seconds 안에서 한다(None이면 부른 쪽의 상한만). 넘으면 None을 돌려주고 notes에 적는다."""
    try:
        with name_limit(None if seconds is None else now(), seconds):
            return work()
    except NameTimeUp:
        if seconds is None:
            raise
        if notes is not None and MARK_NOTE not in notes:
            notes.append(MARK_NOTE)
        return None


def _pack_from_original(
    input_path: Path,
    output_path: Path,
    replacements: dict[str, str],
    cells: list[CellTarget],
    paragraphs: list[ParagraphTarget],
    fields: dict[str, str] | None = None,
    skipped: dict[str, list[str]] | None = None,
    blanks: dict[int, dict[int, str]] | None = None,
    notes: list[str] | None = None,
) -> tuple[int, int, int, int]:
    """blanks: 문단 번호 → {그 문단의 몇 번째 빈자리: 글}. (치환 수, 칸 수, 문단 수, 채운 누름틀 수)를 돌려준다.
    notes: 고쳤지만 다 하지 못한 일이 있으면 여기에 적는다."""
    if (input_path.resolve() == output_path.resolve()
            or (output_path.exists() and input_path.samefile(output_path))):
        raise SystemExit("원본을 덮어쓰지 않습니다. 별도 출력 사본 경로를 선택하세요")
    try:
        source = ZipFile(input_path, "r")
    except BadZipFile:
        raise SystemExit(f"올바른 ZIP/HWPX 파일이 아닙니다: {input_path}")

    with source as src:
        _validate_input(src)
        names = src.namelist()
        header_bytes = src.read("Contents/header.xml") if "Contents/header.xml" in names else None
        char_styles = _parse_char_styles(header_bytes)
        sources = {name: src.read(name) for name in section_names(src)}
        sections = {name: _parse_xml(data).getroot() for name, data in sources.items()}
        root = join_sections(list(sections.values()))

        # 누름틀은 고치기 전에 짝지어 둔다: 치환·자리 고치기로 안내문이 바뀐 누름틀도 채운 것으로 표시한다.
        # 이름으로 채울 때는 부른 쪽의 시간 상한을 따른다. 아니면 표시에만 짧은 상한을 두고, 넘으면 표시 없이 고치고 알린다.
        marking = MARK_SECONDS if not fields and not blanks else None
        def read_marks() -> tuple[list, list]:
            found = collect_fields(root)
            return found, snapshot(found)

        all_fields, before = _with_mark_limit(read_marks, marking, notes) or ([], None)
        targets = resolve_fields(all_fields, fields or {})
        every = list(root.iter(f"{{{NS['hp']}}}p")) if blanks else []
        text_changes = replace_text(root, replacements, skipped=skipped)
        cell_changes = set_cells(root, cells)
        paragraph_changes = set_paragraphs(root, paragraphs, char_styles)
        for index, values in (blanks or {}).items():
            check_time()
            fill_spots(_blank_paragraph(every, index), values)
        filled = [item for item, text in targets if fill_field(item, text)]
        if before is not None:
            _with_mark_limit(lambda: settle(before, filled), marking, notes)
        check_time()

        write_raw_preserving_zip(
            input_path,
            output_path,
            {name: _serialize_xml_like_source(etree.ElementTree(section), sources[name])
             for name, section in sections.items()},
        )

    return text_changes, cell_changes, paragraph_changes, len(filled)
