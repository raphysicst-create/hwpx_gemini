#!/usr/bin/env python3
"""Normalize HWPX namespace prefixes and header itemCnt values.

Some generators serialize OWPML XML with automatic prefixes such as ns0/ns1.
Hancom usually accepts namespace URIs, but standard hh/hc/hp/hs prefixes are
more compatible with viewers and make diffs easier to inspect.
"""

from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from edit_hwpx import write_raw_preserving_zip  # noqa: E402
from name_clock import check_time  # noqa: E402

NS_MAP = {
    "http://www.hancom.co.kr/hwpml/2011/head": "hh",
    "http://www.hancom.co.kr/hwpml/2011/core": "hc",
    "http://www.hancom.co.kr/hwpml/2011/paragraph": "hp",
    "http://www.hancom.co.kr/hwpml/2011/section": "hs",
}


ITEM_CNT_RE = re.compile(r'itemCnt="(\d+)"')
SKIP_TO = {"<!--": "-->", "<![CDATA[": "]]>", "<?": "?>"}  # not-error-text


def _set_item_count(header_xml: str, container: str, actual: int) -> str:
    r"""In each <hh:{container} start tag (whitespace after the name, up to the
    first '>'), set the last itemCnt="digits" to actual.

    The text is read once, skipping comments, CDATA sections and processing
    instructions (6th security review: the old pattern
    <hh:X\s+[^>]*itemCnt=" let two repeats share the same spaces, and every
    fake start tag in a comment read on to the same '>' again).
    """

    scan = re.compile(re.escape(f"<hh:{container}") + r"(?=\s)|<!--|<!\[CDATA\[|<\?")  # not-error-text
    out: list[str] = []
    keep_from = pos = 0
    while (m := scan.search(header_xml, pos)) is not None:
        token = m.group(0)
        if token in SKIP_TO:
            end = header_xml.find(SKIP_TO[token], m.end())
            if end < 0:
                break                       # unclosed: nothing after it is markup
            pos = end + len(SKIP_TO[token])
            continue
        gt = header_xml.find(">", m.end())
        if gt < 0:
            gt = len(header_xml)            # like [^>]*: with no '>' the tag runs to the end
        last = None
        for last in ITEM_CNT_RE.finditer(header_xml, m.end(), gt):
            pass
        if last is not None:
            out += [header_xml[keep_from:last.start(1)], str(actual)]
            keep_from = last.end(1)
        pos = gt + 1
    out.append(header_xml[keep_from:])
    return "".join(out)


def _fix_item_counts(header_xml: str) -> str:
    count_map = {
        "charProperties": r"<hh:charPr\b",
        "borderFills": r"<hh:borderFill\b",
        "paraProperties": r"<hh:paraPr\b",
        "styles": r"<hh:style\b",
    }
    for container, child_re in count_map.items():
        actual = len(re.findall(child_re, header_xml))
        if actual > 0:
            header_xml = _set_item_count(header_xml, container, actual)
    return header_xml


def fix_xml_bytes(name: str, data: bytes) -> bytes:
    text = data.decode("utf-8")
    ns_aliases: dict[str, str] = {}
    for match in re.finditer(r'xmlns:(ns\d+)="([^"]+)"', text):
        alias, uri = match.group(1), match.group(2)
        if uri in NS_MAP:
            ns_aliases[alias] = NS_MAP[uri]

    for old_prefix, new_prefix in ns_aliases.items():
        check_time()
        text = text.replace(f"xmlns:{old_prefix}=", f"xmlns:{new_prefix}=")
        text = text.replace(f"<{old_prefix}:", f"<{new_prefix}:")
        text = text.replace(f"</{old_prefix}:", f"</{new_prefix}:")

    if name == "Contents/header.xml":
        text = _fix_item_counts(text)

    return text.encode("utf-8")


def fix_hwpx_namespaces(hwpx_path: str | Path, output_path: str | Path | None = None) -> int:
    src = Path(hwpx_path)
    dst = Path(output_path) if output_path else src
    replacements: dict[str, bytes] = {}

    with zipfile.ZipFile(src, "r") as zf:
        for name in zf.namelist():
            if not (name.startswith("Contents/") and name.endswith(".xml")):
                continue
            original = zf.read(name)
            changed = fix_xml_bytes(name, original)
            if changed != original:
                replacements[name] = changed

    if replacements:
        write_raw_preserving_zip(src, dst, replacements)
    elif src != dst:
        dst.write_bytes(src.read_bytes())

    return len(replacements)
