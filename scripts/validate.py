#!/usr/bin/env python3
"""Validate the structural integrity of an HWPX file.

Checks:
  - Valid ZIP archive
  - Required files present (HWPX 최소 패키지 11개 — REQUIRED_FILES 참고)
  - mimetype content is correct
  - mimetype is the first ZIP entry and stored without compression
  - All XML files are well-formed
  - content.hpf manifest hrefs exist in the package
  - section image references point to manifest items
  - table cell addresses and spans fill the row/column grid exactly
  - body text holds no tool output, Markdown syntax or characters lost to encoding
"""

import re
from pathlib import Path
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from lxml import etree

from name_clock import check_time  # noqa: E402

# HWPX 최소 패키지 11개 파일.
# 2026. 8. 20.: 이전에는 아래 4개(mimetype·content.hpf·header.xml·section0.xml)만
# 검사해서, Preview/ 2개와 META-INF/container.rdf가 빠진 9파일 패키지가 전 검사를
# 통과했다. 한글은 그래도 열리기 때문에 COM 실열림 검사로도 잡히지 않는다.
# output/ 26건 중 5건이 같은 3개 파일 누락 — 전부 동일 문서 유형의 재패키징 경로.
REQUIRED_FILES = [
    "mimetype",
    "version.xml",
    "settings.xml",
    "Contents/content.hpf",
    "Contents/header.xml",
    "Contents/section0.xml",
    "META-INF/container.xml",
    "META-INF/container.rdf",
    "META-INF/manifest.xml",
    "Preview/PrvImage.png",
    "Preview/PrvText.txt",
]

EXPECTED_MIMETYPE = "application/hwp+zip"

NS = {
    "opf": "http://www.idpf.org/2007/opf/",
    "hc": "http://www.hancom.co.kr/hwpml/2011/core",
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
}

# 2026. 11. 1.: 행을 지운 뒤 rowAddr를 다시 매기지 않은 표가 전 검사를 통과했고,
# 한글은 그 파일의 PDF 저장에서 끝나지 않았다. 표 하나에 보고하는 오류 수만 제한한다.
GRID_ERROR_LIMIT = 3
# 2026. 12. 7. 보안 검수: 올린 문서의 칸 하나에 rowSpan·colSpan을 10만씩 적으면 격자 좌표 100억 개를
# 만들려다 서버 메모리가 바닥났다. 격자 크기(rowCnt × colCnt)를 표마다·문서 전체로 묶고,
# 표 밖으로 나가는 칸은 좌표를 만들기 전에 건너뛴다. 실제 문서 표는 수백 칸이다.
TABLE_GRID_LIMIT = 50_000
DOC_GRID_LIMIT = 200_000

# 2026. 11. 1.: 값 대조 366/370으로 완료 보고된 문서에 kordoc 머리글, 잘린 명령 출력,
# 인코딩이 깨진 ?? 문단이 본문으로 들어갔다. 표본 문서 40개에서 오탐 0건.
# 2026. 12. 22.: "정말 될까??", "# 1반 준비물", "A**B" 같은 보통 글도 걸려 문서를 만들지 못했다. 깨진 글은
# 물음표 덩이가 이어지거나('??? ????') 글자 없이 물음표만 넷 이상일 때, 마크다운은 짝이 맞는 ** 와 ## 이상일 때만 본다.
BODY_JUNK = (
    ("kordoc header", re.compile(r"\[포맷:\s*\w+\s*\\?\|")),
    ("command output", re.compile(r"Warning: truncated output|Total output lines:")),
    ("lost characters", re.compile(r"(?<!\?)\?{2,}+\s++\?{2}|^[^\w?]*+\?{4,}+[^\w?]*+$")),
    ("Markdown syntax", re.compile(r"\*\*(?=[^\s*])[^*]*[^\s*]\*\*|</?t[drh]\b|^#{2,6} |\|\s*---")),
)
BODY_JUNK_LIMIT = 5


def body_junk_errors(section_name: str, root: etree._Element) -> list[str]:
    """Return errors for text that came from a tool instead of the document."""

    found: list[str] = []
    for node in root.xpath(".//hp:t[not(parent::hp:t)]", namespaces=NS):          # 안에 또 든 hp:t의 글은 바깥 글에 이미 있다
        check_time()
        text = "".join(node.itertext())
        found.extend(
            f"{section_name}: {name} in body: {text.strip()[:40]!r}"
            for name, pattern in BODY_JUNK
            if pattern.search(text)
        )
    if len(found) > BODY_JUNK_LIMIT:
        hidden = len(found) - BODY_JUNK_LIMIT
        found = found[:BODY_JUNK_LIMIT] + [f"{section_name}: {hidden} more body junk errors"]
    return found


def table_grid_errors(section_name: str, root: etree._Element, budget: list[int] | None = None) -> list[str]:
    """Return errors for tables whose cells do not fill rowCnt x colCnt exactly.

    budget: grid cells left for the whole document, as a one-item list shared by every section
    (validate() passes one list; without it the limit applies to this section alone).
    """

    errors: list[str] = []
    if budget is None:
        budget = [DOC_GRID_LIMIT]
    for number, table in enumerate(root.xpath(".//hp:tbl", namespaces=NS)):
        check_time()
        label = f"{section_name} table {number}"
        table_rows = table.xpath("./hp:tr", namespaces=NS)
        # rowCnt·colCnt가 없는 표(올린 양식에 있음)는 실제 칸에서 크기를 얻는다.
        try:
            rows = int(table.get("rowCnt", len(table_rows)))
            cols = int(
                table.get(
                    "colCnt",
                    max(
                        (
                            sum(
                                int(span.get("colSpan", "1"))
                                for span in tr.xpath("./hp:tc/hp:cellSpan", namespaces=NS)
                            )
                            for tr in table_rows
                        ),
                        default=0,
                    ),
                )
            )
        except ValueError:
            errors.append(f"{label}: invalid rowCnt/colCnt")
            continue
        # 2026. 12. 7. 2차 보안 검수: rowCnt=10억·colCnt=0, 칸 rowSpan=10억·colSpan=0이면 넓이가 0이라 한도를
        # 지나고, 좌표를 만드는 바깥 반복만 10억 번 돌았다. 표 크기와 칸 크기는 모두 1 이상이어야 한다.
        if rows < 1 or cols < 1:
            errors.append(f"{label}: invalid rowCnt/colCnt")
            continue
        if rows * cols > min(TABLE_GRID_LIMIT, budget[0]):
            errors.append(f"{label}: table grid too large to check ({rows}x{cols})")
            continue
        budget[0] -= rows * cols
        found: list[str] = []
        hidden = 0           # GRID_ERROR_LIMIT 넘는 오류는 글을 만들지 않고 개수만 센다(칸 수만큼 쌓이지 않게)

        def note(message: str) -> None:
            nonlocal hidden
            if len(found) < GRID_ERROR_LIMIT:
                found.append(message)
            else:
                hidden += 1

        filled: set[tuple[int, int]] = set()
        covered = 0          # 칸들이 덮은 격자 수(겹침 포함). 격자보다 커지면 겹친 것이니 더 세지 않는다
        if len(table_rows) != rows:
            note(f"rowCnt={rows} but {len(table_rows)} rows")
        for row_index, tr in enumerate(table_rows):
            for tc in tr.xpath("./hp:tc", namespaces=NS):
                check_time()
                addr = tc.find("hp:cellAddr", NS)
                span = tc.find("hp:cellSpan", NS)
                try:
                    col, row = int(addr.get("colAddr")), int(addr.get("rowAddr"))
                    col_span, row_span = int(span.get("colSpan")), int(span.get("rowSpan"))
                except (AttributeError, TypeError, ValueError):
                    note(f"row {row_index} has a cell without cellAddr/cellSpan")
                    continue
                if row != row_index:
                    note(f"row {row_index} has rowAddr={row}")
                if row_span < 1 or col_span < 1:
                    note(f"cell ({row},{col}) has span {row_span}x{col_span}")
                    continue
                if row < 0 or col < 0 or row + row_span > rows or col + col_span > cols:
                    note(f"cell ({row},{col}) span {row_span}x{col_span} exceeds table")
                    continue
                covered += row_span * col_span
                if covered > rows * cols:
                    note(f"cell ({row},{col}) overlaps another cell")
                    break
                cells = {
                    (y, x)
                    for y in range(row, row + row_span)
                    for x in range(col, col + col_span)
                }
                if cells & filled:
                    note(f"cell ({row},{col}) overlaps another cell")
                filled |= cells
            if covered > rows * cols:
                break
        if len(filled) != rows * cols:
            note(f"{len(filled)} of {rows * cols} grid cells filled")
        for message in found:
            errors.append(f"{label}: {message}")
        if hidden:
            errors.append(f"{label}: {hidden} more grid errors")
    return errors


def validate(hwpx_path: str) -> list[str]:
    """Validate HWPX file and return a list of error messages (empty = valid)."""

    errors: list[str] = []
    path = Path(hwpx_path)

    if not path.is_file():
        return [f"File not found: {hwpx_path}"]

    # Check valid ZIP
    try:
        zf = ZipFile(hwpx_path, "r")
    except BadZipFile:
        return [f"Not a valid ZIP archive: {hwpx_path}"]

    with zf:
        names = zf.namelist()

        # Check required files
        for required in REQUIRED_FILES:
            if required not in names:
                errors.append(f"Missing required file: {required}")

        # Check mimetype content
        if "mimetype" in names:
            mimetype_content = zf.read("mimetype").decode("utf-8").strip()
            if mimetype_content != EXPECTED_MIMETYPE:
                errors.append(
                    f"Invalid mimetype: expected '{EXPECTED_MIMETYPE}', "
                    f"got '{mimetype_content}'"
                )

            # Check mimetype is first entry
            if names[0] != "mimetype":
                errors.append(
                    f"mimetype is not the first ZIP entry (found at index "
                    f"{names.index('mimetype')})"
                )

            # Check mimetype is stored without compression
            info = zf.getinfo("mimetype")
            if info.compress_type != ZIP_STORED:
                errors.append(
                    f"mimetype should use ZIP_STORED (0), "
                    f"got compress_type={info.compress_type}"
                )

        parsed_xml: dict[str, etree._Element] = {}

        # 같은 이름이 두 번 든 zip은 zf.read(이름)가 늘 마지막 것을 읽어, 큰 항목 하나를 이름 수만큼 다시 파싱한다
        # (2026. 12. 7. 2차 보안 검수). 올린 파일은 check_zip_safety가 먼저 막고, 여기서는 오류로 알리고 한 번씩만 읽는다.
        if len(set(names)) != len(names):
            errors.append("Duplicate ZIP entry names")

        # Check XML well-formedness
        for name in dict.fromkeys(names):
            check_time()
            if name.endswith(".xml") or name.endswith(".hpf"):
                try:
                    data = zf.read(name)
                    parsed_xml[name] = etree.fromstring(data)
                except etree.XMLSyntaxError as e:
                    errors.append(f"Malformed XML in {name}: {e}")

        content = parsed_xml.get("Contents/content.hpf")
        if content is not None:
            manifest_ids: set[str] = set()
            for item in content.xpath(".//opf:item", namespaces=NS):
                item_id = item.get("id", "")
                href = item.get("href", "")
                if item_id:
                    manifest_ids.add(item_id)
                if href and href not in names:
                    errors.append(f"content.hpf references missing file: {href}")

            for section_name, section_root in parsed_xml.items():
                if not section_name.startswith("Contents/section"):
                    continue
                for img in section_root.xpath(".//hc:img", namespaces=NS):
                    check_time()
                    ref = img.get("binaryItemIDRef", "")
                    if ref and ref not in manifest_ids:
                        errors.append(
                            f"{section_name} image references missing manifest item: {ref}"
                        )

        grid_budget = [DOC_GRID_LIMIT]      # 구역마다가 아니라 문서 전체로 센다
        for section_name, section_root in parsed_xml.items():
            if section_name.startswith("Contents/section"):
                errors.extend(table_grid_errors(section_name, section_root, grid_budget))
                errors.extend(body_junk_errors(section_name, section_root))

    return errors
