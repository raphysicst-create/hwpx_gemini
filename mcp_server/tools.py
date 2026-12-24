"""MCP 새 문서 도구와 파일 올리기 링크: 계획서·일반 문서를 나누어 만든다.

무엇을 하나
  - 입력(제목·블록)을 검사하고(compose.validate_params) 틀린 요일·날짜 표기를 바로잡는다(fixups).
  - compose가 짠 서식표·본문을 scripts/의 build_hwpx → fix_namespaces로 HWPX로 묶고 validate로 구조를 검사한다.
    검사를 못 통과하면 링크를 주지 않는다. 요청마다 새 임시 폴더에서 서버가 정한 이름의 파일만 쓴다.
  - 결과는 내려받기 링크(download_link.py: 입력을 암호화해 링크에 넣음, 기본 1일·환경 변수로 바꿈)와
    링크가 열리는 시간(link_open_for), 빈칸·안내 목록이다.
  - 링크를 열면 file_tools.render_download가 같은 입력으로 문서를 다시 만든다(입력도 처음처럼 다시 검사).
  - return_base64가 참이면 파일 자체도 hwpx_base64로 준다(바로 이어서 고치거나 검사할 때).

검증: py -3 tests/test_compose.py; py -3 tests/test_create.py; py -3 tests/test_upload.py
"""

from __future__ import annotations

import base64
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_hwpx  # noqa: E402
import fix_namespaces  # noqa: E402
import hwpx_slots  # noqa: E402
import name_clock  # noqa: E402
import validate as validate_mod  # noqa: E402

from lxml import etree  # noqa: E402

from mcp_server import compose, download_link, fixups  # noqa: E402

MAX_HWPX_BYTES = 3 * 1024 * 1024        # 만든 파일 상한
MAX_TOTAL_INPUT_CHARS = 200_000         # 정리된 입력(JSON) 글자 상한
MAX_NOTES = 15
FILENAME_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
TOTAL_LABEL_RE = re.compile(r"^\s*(?:합\s*계|총\s*계|총\s*액|계)\s*$")
AMOUNT_RE = re.compile(r"^\s*+금?\s*+(\d{1,3}(?:,\d{3})+|\d+)\s*+원?\s*+$")


class ToolError(Exception):
    """사용자에게 그대로 보여 줄 도구 오류."""


class Workdir:
    """요청 하나용 임시 폴더. 파일 이름은 서버가 정한 고정 이름만 쓴다."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hwpxmcp-")
        self.path = Path(self._tmp.name)

    def __enter__(self) -> "Workdir":
        return self

    def __exit__(self, *exc: object) -> None:
        self._tmp.cleanup()


def _call_script(fn, *args, **kwargs):
    """scripts/ 함수는 오류 때 SystemExit을 던진다. 서버가 죽지 않게 ToolError로 바꾼다."""
    try:
        name_clock.check_time()          # 이름으로 채우는 중이면 단계마다 시간 상한을 본다
        result = fn(*args, **kwargs)
        name_clock.check_time()
        return result
    except SystemExit as exc:
        raise ToolError(str(exc.code) if exc.code not in (None, 0) else "스크립트가 중단되었습니다.")
    except ToolError:
        raise
    except etree.LxmlError as exc:
        raise ToolError(f"{type(exc).__name__}: {str(exc)[:300]}")
    except Exception as exc:  # 예상 못 한 오류: 안쪽 객체의 글을 내보내지 않고 종류만 말한다
        raise ToolError(f"문서를 처리하지 못했습니다(내부 오류 {type(exc).__name__})")


def compose_params(args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """compose_hwpx 입력 검사. 내려받기 링크도 같은 값으로 다시 짠다."""
    try:
        params, warnings = compose.validate_params(args)
    except compose.ComposeError as exc:
        raise ToolError(str(exc))
    size = len(json.dumps(params, ensure_ascii=False))
    if size > MAX_TOTAL_INPUT_CHARS:
        raise ToolError(f"넣을 글 전체가 너무 깁니다({size} > {MAX_TOTAL_INPUT_CHARS}자).")
    return params, warnings


def compose_document(wd: Workdir, params: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    """블록 → 서식표·본문 → HWPX → 구조 검사. (결과 파일, 엔진 보고). 검사 실패·너무 큰 파일은 ToolError."""
    try:
        header, section, report = compose.build_section(params)
    except compose.ComposeError as exc:
        raise ToolError(str(exc))
    header_path = wd.path / "header.xml"
    section_path = wd.path / "section0.xml"
    header_path.write_bytes(header)
    section_path.write_bytes(section)
    out = wd.path / "composed.hwpx"
    _call_script(build_hwpx.build, header_path, section_path, params["title"] or None, out)
    _call_script(fix_namespaces.fix_hwpx_namespaces, out)
    errors = _call_script(validate_mod.validate, str(out))
    if errors:
        raise ToolError("만든 파일이 구조 검사를 통과하지 못해 내려받기 링크를 주지 않습니다. "
                        "내용(특히 표·특수 문자)을 줄이거나 바꿔 다시 시도하세요. "
                        f"검사 결과: {'; '.join(str(x) for x in errors[:3])[:400]}")
    size = out.stat().st_size
    if size > MAX_HWPX_BYTES:
        raise ToolError(f"만든 파일이 너무 큽니다({size / (1024 * 1024):.1f}MB). 내용을 나누어 만드세요.")
    return out, report


def download_filename(params: dict[str, Any]) -> str:
    name = FILENAME_BAD_RE.sub(" ", (params.get("title") or "").split("\n")[0]).strip()[:60]
    default = "문서" if params.get("kind") == "document" else "계획(안)"
    return f"{name or default}.hwpx"


def document_text(path: Path) -> str:
    """본문 글(문단마다 한 줄). 빈칸 찾기에 쓴다."""
    with zipfile.ZipFile(path) as zf:
        root = etree.fromstring(zf.read("Contents/section0.xml"))
    lines = ["".join(p.xpath(".//hp:t//text()", namespaces=hwpx_slots.NS))
             for p in root.xpath(".//hp:p", namespaces=hwpx_slots.NS)]
    return "\n".join(line for line in lines if line)


class SumCell(NamedTuple):
    table: int
    row: int
    col: int
    above: int      # 같은 열 위쪽 숫자 칸들의 합
    written: int    # 합계 칸에 적힌 값
    count: int      # 더한 숫자 칸 수


def _sum_cells(root: Any) -> list[SumCell]:
    """'합계'(총계·계) 줄이 하나인 표에서 그 줄의 숫자 칸마다 위쪽 합과 적힌 값. '소계'가 있는 표는 보지 않는다."""
    ns = hwpx_slots.NS
    found: list[SumCell] = []
    for t_no, table in enumerate(root.xpath(".//hp:tbl", namespaces=ns)):
        grid: dict[tuple[int, int], Any] = {}
        for cell in hwpx_slots.owned_cells(table):
            addr = cell.find("hp:cellAddr", ns)
            if addr is not None:
                grid[(int(addr.get("rowAddr", "0")), int(addr.get("colAddr", "0")))] = cell
        text = {k: "".join(c.xpath(".//hp:t//text()", namespaces=ns)) for k, c in grid.items()}
        rows = sorted({r for r, _ in grid})
        labels = [text.get((r, 0), "") for r in rows]
        totals = [r for r, label in zip(rows, labels) if TOTAL_LABEL_RE.match(label)]
        if len(totals) != 1 or any("소계" in label for label in labels):
            continue
        last = totals[0]
        for (r, c) in sorted(grid):
            m = AMOUNT_RE.match(text[(r, c)]) if r == last and c > 0 else None
            if not m:
                continue
            above = [AMOUNT_RE.match(text.get((rr, c), "")) for rr in rows if rr < last]
            nums = [int(a[1].replace(",", "")) for a in above if a]
            found.append(SumCell(t_no, r, c, sum(nums), int(m[1].replace(",", "")), len(nums)))
    return found


def table_sum_notes(path: Path) -> list[str]:
    """합계가 위 숫자들의 합과 맞지 않으면 알린다."""
    root = _call_script(hwpx_slots._parse_section, path)
    return [f"표 t{s.table}의 합계가 맞지 않음: 위 칸들의 합 {s.above:,}, 적힌 값 {s.written:,}"
            for s in _sum_cells(root) if s.count >= 2 and s.above != s.written][:5]


def _result(url: str, filename: str, blanks: list[str], notes: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {"download_url": url, "link_open_for": download_link.ttl_label(), "filename": filename}
    if blanks:
        result["blanks"] = blanks
    if len(notes) > MAX_NOTES:
        notes = notes[:MAX_NOTES - 1] + [f"(안내가 {len(notes) - MAX_NOTES + 1}개 더 있다.)"]
    if notes:
        result["notes"] = notes
    return result


def tool_compose_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """계획(안) HWPX를 만들고 내려받기 링크를 준다. ctx: {"base_url": 이 서버 주소}."""
    return _create_document({**args, "kind": "compose"}, ctx)


def tool_create_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """제목·본문·표로 된 일반 HWPX 문서를 만든다."""
    return _create_document({**args, "kind": "document"}, ctx)


def _create_document(args: dict[str, Any], ctx: dict[str, Any] | None) -> dict[str, Any]:
    """두 새 문서 도구의 날짜 보정·검증·링크·빈칸 안내를 같이 처리한다."""
    base = (ctx or {}).get("base_url")
    if not base:
        raise ToolError("서버 주소를 알 수 없어 링크를 만들 수 없습니다.")
    fixed: list[str] = []
    year = fixups.context_year(fixups.all_strings(args))
    args = fixups.fix_tree(args, year, fixed)       # 틀린 요일·날짜 표기는 묻지 않고 바로잡는다
    off = fixups.off_days(fixups.all_strings(args), year)
    if off:
        fixed.append(f"주말·공휴일에 걸린 날짜(확인 필요): {', '.join(off)}")
    want_b64 = bool(args.pop("return_base64", False)) if isinstance(args, dict) else False
    params, warnings = compose_params(args)
    if params["kind"] == "document":
        from mcp_server.document_style import add_footer
        params, extra = compose_params(add_footer(params, fixed))
        warnings += extra
    with Workdir() as wd:
        result_path, report = compose_document(wd, params)
        url = download_link.make_url(base, {"p": params})
        if url is None:
            raise ToolError("문서가 너무 길어 내려받기 링크에 담을 수 없습니다. 두 문서로 나누어 만드세요.")
        notes = fixed + warnings + report["warnings"] + table_sum_notes(result_path)
        blanks = fixups.find_blanks(document_text(result_path))
        result = _result(url, download_filename(params), blanks, notes)
        if want_b64:
            result["hwpx_base64"] = base64.b64encode(result_path.read_bytes()).decode("ascii")
        return result


def tool_upload_link(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """파일 올리기 링크를 만들고 같은 양식으로 읽기·고치기 순서를 알려 준다."""
    from mcp_server import upload_store
    if not upload_store.enabled():
        raise ToolError("이 서버는 보관 칸(Vercel Blob)이 꺼져 있어 파일을 받을 수 없습니다. "
                        "사용자에게 그렇게 알리고, 받은 파일을 새로 만들어 대신하지 않는다.")
    base = (ctx or {}).get("base_url")
    if not base:
        raise ToolError("서버 주소를 알 수 없어 링크를 만들 수 없습니다.")
    try:
        url, file_id = upload_store.make_upload_url(base)
    except (upload_store.UploadError, ValueError, RuntimeError) as exc:
        raise ToolError("올리기 링크를 만들 수 없습니다. 서버 설정을 확인해 주세요.") from exc
    life = download_link.ttl_label()
    return {"upload_url": url, "file_id": file_id, "link_open_for": life,
            "say": "아래 링크를 열어 한글(HWPX) 파일을 올린 뒤 '올렸어'라고 말해 주세요. "
                   f"(링크는 {life} 동안 열림)",
            "next": "올렸다고 하면 read_hwpx(hwpx_file_id=file_id)로 읽고, 요청대로 "
                    "edit_hwpx(hwpx_file_id=file_id, changes)로 양식 그대로 고친다. 새로 만들지 않는다."}


TOOL_FUNCS = {"upload_link": tool_upload_link, "create_hwpx": tool_create_hwpx,
              "compose_hwpx": tool_compose_hwpx}
