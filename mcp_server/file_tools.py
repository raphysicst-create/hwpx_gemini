"""받은 HWPX 파일을 다루는 MCP 도구 4개와, 내려받기 링크로 문서를 다시 만드는 일.

도구(원작 hwpxskill 스크립트를 그대로 부른다)
  read_hwpx   글 뽑기(text_extract: plain·markdown) 또는 구조 보기(analyze_template: structure)
  slots_hwpx  고칠 자리 목록(hwpx_slots: p:<문단>, cell:<표>:<줄>:<칸>, 자리마다 글자 예산)
  edit_hwpx   양식 그대로 고치기(edit_hwpx 슬롯·치환·누름틀 채우기 → fix_namespaces → finalize 줄 배치 캐시 제거)
              → validate·줄 배치 경고·page_guard(원본과 문단·표·글자 예산 비교)
  check_hwpx  검사(validate·줄 배치, 기준 파일이 있으면 page_guard, content_guard 금지·필수 낱말·자리표시,
              골라 쓰는 문서 문체 검사 gonmun_lint). 검사 보고는 checks.py
파일 넣는 길은 inputs.py(base64·이 서버 링크·올린 파일 번호·로컬 폴더 경로).
올린 파일과 그 고친 결과는 선택 보관소에 암호문으로만 남는다.

링크 속 '만드는 법'(claims)
  {"p": 계획(안) 입력} 또는 {"f": 로컬 폴더 기준 경로, "h": sha256} 에 고치기 목록 "e": [{"s": 슬롯(누름틀은 'field:<이름>'), "r": 치환, "o": 예산 초과 허용}]
  링크를 열면(render_download) 처음부터 다시 만들고 고치기를 차례로 다시 한다. base64로 받은 파일은
  서버에 남지 않아 다시 만들 수 없으므로 그 고친 결과는 링크 없이 hwpx_base64로만 준다.

검증: py -3 tests/test_file_tools.py; py -3 tests/test_upload.py
"""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, NamedTuple

from lxml import etree

from mcp_server import blob_store, download_link, inputs, tools, upload_store
from mcp_server.edit_safety import budget_replacements, unit_replacements, unit_warnings
from mcp_server.checks import check_text, content_report, lint_report, page_guard_report, validate_report
from mcp_server.edit_inputs import (
    MAX_SLOT_VALUES, MAX_TEXT_VALUE_CHARS, MAX_TOTAL_INPUT_CHARS, SLOT_KEY_RE,
    edit_request, not_found_note, resolve_replacements,
)
from mcp_server.tools import ToolError, Workdir, _call_script

import analyze_template  # noqa: E402  (tools가 scripts/를 sys.path에 넣는다)
import edit_hwpx  # noqa: E402
import finalize_hwpx  # noqa: E402
import fix_namespaces  # noqa: E402
import hwpx_fields  # noqa: E402
import hwpx_labels  # noqa: E402
import hwpx_slots  # noqa: E402
import name_clock  # noqa: E402
import page_guard  # noqa: E402
import text_extract  # noqa: E402

MAX_REPLACEMENT_GROWTH = 200_000      # 치환으로 늘어날 글자 수 추정 상한
MAX_EDIT_CHAIN = 20                   # 링크 하나에 담는 고치기 횟수
MAX_TEXT_OUT_CHARS = 300_000          # read_hwpx가 돌려줄 글 상한
MAX_SLOTS_OUT = 3000
MAX_FIELDS_OUT = MAX_SLOT_VALUES         # 한 번에 채울 수 있는 수만큼 보여 준다
MAX_BLANKS_OUT = 150                    # 이름표 빈칸은 이만큼만 보여 준다(빈 명단이 길면 답이 너무 커진다). 채우기는 모두 된다
HANGUL_RUN_LIMIT = 24                 # 원작 edit_hwpx 기본값: 띄어쓰기 없이 붙은 한글 글자 수 상한
FORMATS = ("plain", "markdown", "structure")
SECTION_NAME_RE = re.compile(r"Contents/section\d+\.xml")
FIELDS_USAGE = ("이름으로 채우는 빈칸입니다. edit_hwpx의 fields=[{\"name\": \"이름\", \"text\": \"글\"}]로 채웁니다. "
                "slot이 없는 것은 누름틀(filled가 false면 안내문은 인쇄되지 않음), slot이 있는 것은 '성명' 같은 이름표 옆 빈칸입니다. "
                "shape가 있으면 그 틀(예: 년 월 일)까지 바꿔 쓸 글 전체를 넣습니다. 사용자가 준 값만 채우고 모르는 칸은 비워 둡니다.")
READ_HINT = "빈칸을 채우려면 slots_hwpx로 자리와 이름을 먼저 보세요."
BUDGET_ERROR = ("글자 예산(칸 크기)을 넘는 글이 있어 고치지 않았습니다. 더 짧은 글로 다시 부르세요. "
                "allow_over_budget은 사용자가 길어도 된다고 할 때만 켭니다: ")


class Source(NamedTuple):
    path: Path
    claims: dict[str, Any] | None     # 이 파일을 다시 만드는 법(base64로 받은 파일은 None)
    filename: str


# ---------------------------------------------------------------- 입력

def load_source(wd: Workdir, args: dict[str, Any], prefix: str) -> Source:
    """네 입력 길 중 하나로 받은 파일을 임시 폴더에 두고 안전 검사한다."""
    ways = inputs.given_ways(args, prefix)
    if len(ways) != 1:
        raise ToolError(f"{prefix}_base64 · {prefix}_link · {prefix}_file_id · {prefix}_path 중 하나만 넣으세요.")
    field = f"{prefix}_{ways[0]}"
    value = args[field]
    target = wd.path / f"{prefix}.hwpx"
    try:
        if ways[0] == "base64":
            target.write_bytes(inputs.decode_base64(value, field))
            claims, name = None, "문서.hwpx"
        elif ways[0] == "path":
            _, rel = inputs.resolve_local(value, field)
            data = inputs.read_local(rel, None, field)
            target.write_bytes(data)
            claims, name = {"f": rel, "h": hashlib.sha256(data).hexdigest()}, Path(rel).name
        elif ways[0] == "file_id":
            if not upload_store.enabled():
                raise ToolError("이 서버는 보관 칸이 꺼져 있어 올린 파일을 쓸 수 없습니다")
            loaded = upload_store.load(value)
            if loaded is None:
                raise ToolError("파일을 찾을 수 없습니다(아직 안 올렸거나, 열리는 시간이 지났거나, 번호가 틀림). "
                                "upload_link로 새 링크를 받아 다시 올려 주세요")
            name, data = loaded
            target.write_bytes(data)
            claims = {"fid": value}
        else:
            claims = inputs.read_link(value, field)
            claims.pop("exp", None)
            name = materialize(claims, target)
        inputs.check_zip_safety(target)
    except inputs.InputError as exc:
        raise ToolError(str(exc))
    return Source(target, claims, name)


# ---------------------------------------------------------------- 고치기·다시 만들기

def _all_t_text(path: Path) -> str:
    """모든 구역의 hp:t 글을 한 번씩 이은 글(첫 MCP 판의 늘어남 계산과 같은 글, 정규식 대신 lxml).
    text_extract.extract_plain(include_tables=True)는 표를 품은 문단 글과 칸 글을 따로 내 표 글이 두 번 들어간다."""
    hp_t = f"{{{hwpx_slots.NS['hp']}}}t"
    with zipfile.ZipFile(path) as zf:
        names = sorted(n for n in zf.namelist() if SECTION_NAME_RE.fullmatch(n))
        return "".join("".join(t.itertext()) for n in names for t in etree.fromstring(zf.read(n)).iter(hp_t))


def _check_replacement_growth(doc_text: str, replacements: dict[str, str]) -> None:
    """치환이 문서를 불리지 못하게 한다(늘어날 글자 수를 두 배로 넉넉히 센다)."""
    if not replacements:
        return
    growth = 0
    for old, new in replacements.items():
        if len("".join(old.split())) < 2:
            raise ToolError(f"치환할 옛 글은 공백 아닌 글자 2개 이상이어야 합니다: {old[:20]!r}")
        if old in new:
            raise ToolError(f"새 글 안에 옛 글이 들어 있으면 치환할 수 없습니다: {old[:20]!r}")
        growth += doc_text.count(old) * max(len(new) - len(old), 0) * 2
    if growth > MAX_REPLACEMENT_GROWTH:
        raise ToolError(f"치환 결과가 너무 커집니다(약 {growth}자 늘어남 > {MAX_REPLACEMENT_GROWTH}).")


@contextmanager
def _names_in_time(started: float | None) -> Iterator[None]:
    """이름으로 채우는 고치기 전체(검사까지)에 거는 시간 상한. 넘으면 결과를 주지 않고 ToolError로 끝난다."""
    try:
        with name_clock.name_limit(started):
            yield
    except name_clock.ScanLimit as exc:
        raise ToolError(str(exc.code))


def apply_edit(source: Path, output: Path, edit: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """실제 공백 키를 edit에 반영하고 원작 편집·정리 순서로 고친다. (고친 수·못 찾은 글, 예산 초과)."""
    doc_text = _call_script(_all_t_text, source)
    _check_replacement_growth(doc_text, edit["r"])
    replacements, missing = resolve_replacements(doc_text, edit["r"])
    edit["r"] = edit_request({**edit, "r": unit_replacements(doc_text, replacements)})["r"]
    if not edit["s"] and not any(old in doc_text for old in edit["r"]):
        raise ToolError("바뀐 글이 없습니다. " + not_found_note(missing))
    names = _name_slots(source, edit)
    fields, blanks, plain = _split_slots(edit["s"])
    try:
        paragraphs, cells = edit_hwpx._targets_from_slots(plain)
    except SystemExit as exc:
        raise ToolError(str(exc.code))
    except (ValueError, IndexError) as exc:
        raise ToolError(f"슬롯 키 형식 오류: {exc}")
    _check_replacement_growth(doc_text, edit["r"])
    original_text = _call_script(text_extract.extract_plain, source, include_tables=True)
    budget = budget_replacements(original_text, edit["r"])
    over = _call_script(edit_hwpx.preflight_text_budget, source, budget, cells, paragraphs, HANGUL_RUN_LIMIT,
                        fields, blanks)
    if over and not edit["o"]:
        raise ToolError(BUDGET_ERROR + "; ".join(_with_names(over[:5], names))[:600])
    packed = output.with_name(output.stem + "-packed.hwpx")
    skipped: dict[str, list[str]] = {}
    undone: list[str] = []
    text_n, cell_n, para_n, field_n = _call_script(
        edit_hwpx._pack_from_original, source, packed, edit["r"], cells, paragraphs, fields, skipped, blanks, undone)
    partial = [f"더 긴 숫자의 일부라 바꾸지 않음: {', '.join(map(repr, found))} 속 {old[:40]!r}. "
               "이 숫자도 바꾸려면 숫자 전체를 옛 글로 넣으세요" for old, found in list(skipped.items())[:10]]
    named_cells = sum(key.startswith("cell:") for key in names)
    cell_n, field_n = cell_n - named_cells, field_n + named_cells + sum(map(len, blanks.values()))
    if not (text_n or cell_n or para_n or field_n):
        raise ToolError("바뀐 글이 없습니다. " + (". ".join(partial) if partial and not missing else
                                            ". ".join([*partial, not_found_note(missing)])))
    _call_script(fix_namespaces.fix_hwpx_namespaces, packed)
    removed = _call_script(finalize_hwpx.strip_linesegarray, packed, output)
    info = {"text_replacements": text_n, "cells_updated": cell_n, "paragraphs_updated": para_n,
            "fields_filled": field_n, "linesegarray_removed": removed, "not_found": missing,
            "warnings": partial + undone + unit_warnings(original_text, _call_script(
                text_extract.extract_plain, output, include_tables=True))}
    return info, over


def _uses_names(edit: dict[str, Any]) -> bool:
    """누름틀·이름표 빈칸을 채우는 고치기인가(시간 상한을 거는 기준)."""
    return any(key.startswith((hwpx_fields.SLOT_PREFIX, hwpx_labels.BLANK_PREFIX)) for key in edit["s"])


def _name_slots(source: Path, edit: dict[str, Any]) -> dict[str, str]:
    """이름표 빈칸의 이름('field:성명')을 실제 자리('cell:0:0:1')로 바꿔 edit에 적는다. {자리: 이름}을 돌려준다.
    링크에는 자리가 남으므로 다시 만들 때 이름을 또 찾지 않는다. 누름틀 이름은 그대로 둔다."""
    prefix = hwpx_fields.SLOT_PREFIX
    wanted = {key[len(prefix):]: text for key, text in edit["s"].items() if key.startswith(prefix)}
    if not _uses_names(edit):
        return {}
    root = _call_script(hwpx_slots._parse_section, source)
    _call_script(hwpx_labels.check_size, root, _call_script(page_guard._parse_header, source))
    if not wanted:
        return {}
    fields, slots = _call_script(hwpx_fields.split_names, root, wanted)
    rest = {key: text for key, text in edit["s"].items() if not key.startswith(prefix)}
    if both := [slots[key][0] for key in slots if key in rest]:
        raise ToolError(f"같은 빈칸을 fields와 slot_changes로 함께 고치려 합니다: {both[0][:40]!r}")
    filled = {key: value for key, value in slots.items() if value[1].strip()}         # 빈 글이면 빈칸 그대로
    edit["s"] = {**rest, **{prefix + name: text for name, text in fields.items()},
                 **{key: text for key, (_, text) in filled.items()}}
    return {key: name for key, (name, _) in filled.items()}


def _split_slots(slots: dict[str, str]) -> tuple[dict[str, str], dict[int, dict[int, str]], dict[str, str]]:
    """자리 고치기 → (누름틀 이름: 글, 문단 번호: {몇 번째 빈자리: 글}, 나머지 p:·cell: 자리)."""
    fields: dict[str, str] = {}
    blanks: dict[int, dict[int, str]] = {}
    plain: dict[str, str] = {}
    for key, text in slots.items():
        if key.startswith(hwpx_fields.SLOT_PREFIX):
            fields[key[len(hwpx_fields.SLOT_PREFIX):]] = text
        elif key.startswith(hwpx_labels.BLANK_PREFIX):
            paragraph, n = key[len(hwpx_labels.BLANK_PREFIX):].split(":")
            blanks.setdefault(int(paragraph), {})[int(n)] = text
        else:
            plain[key] = text
    return fields, blanks, plain


def _with_names(errors: list[str], names: dict[str, str]) -> list[str]:
    """예산 오류 앞에 그 칸의 이름을 붙인다."""
    places = {"table={}, row={}, col={},".format(*key.split(":")[1:4]): name for key, name in names.items() if key.startswith("cell:")}
    return [next((f"{name[:40]!r} 칸: " for place, name in places.items() if place in error), "") + error for error in errors]


def edited_name(name: str) -> str:
    stem = name[:-5] if name.lower().endswith(".hwpx") else name
    return f"{stem}.hwpx" if stem.endswith("(고침)") else f"{stem} (고침).hwpx"


def materialize(claims: dict[str, Any], out: Path) -> str:
    """링크 속 만드는 법 → out에 HWPX를 다시 만든다. 파일 이름을 돌려준다. 잘못된 내용은 ToolError."""
    edits = claims.get("e", [])
    if not isinstance(edits, list) or len(edits) > MAX_EDIT_CHAIN or not all(isinstance(e, dict) for e in edits):
        raise ToolError("링크 내용이 올바르지 않습니다.")
    started = name_clock.now()
    with Workdir() as wd:
        if isinstance(claims.get("p"), dict) and claims["p"].get("kind") in ("compose", "document"):
            params, _ = tools.compose_params(claims["p"])
            current, _ = tools.compose_document(wd, params)
            name = tools.download_filename(params)
        elif "fid" in claims:
            loaded = upload_store.load(claims["fid"])
            if loaded is None:
                raise ToolError("링크가 만료되었거나 올바르지 않습니다. upload_link로 새 링크를 받아 다시 올려 주세요.")
            name, data = loaded
            current = wd.path / "uploaded.hwpx"
            current.write_bytes(data)
            try:
                inputs.check_zip_safety(current)
            except inputs.InputError as exc:
                raise ToolError(str(exc))
        elif isinstance(claims.get("f"), str) and isinstance(claims.get("h"), str):
            try:
                data = inputs.read_local(claims["f"], claims["h"], "링크")
                current = wd.path / "local.hwpx"
                current.write_bytes(data)
                inputs.check_zip_safety(current)
            except inputs.InputError as exc:
                raise ToolError(str(exc))
            name = Path(claims["f"]).name
        else:
            raise ToolError("링크 내용이 올바르지 않습니다.")
        for i, raw in enumerate(edits):
            nxt = wd.path / f"edit{i}.hwpx"
            step = edit_request(raw)
            with _names_in_time(started if _uses_names(step) else None):
                apply_edit(current, nxt, step)
            current = nxt
        shutil.copyfile(current, out)
    return edited_name(name) if edits else name


def render_download(claims: dict[str, Any]) -> tuple[str, bytes]:
    """내려받기 링크 → (파일 이름, HWPX 바이트). 입력은 처음처럼 다시 검사한다."""
    claims = {k: v for k, v in claims.items() if k != "exp"}
    with Workdir() as wd:
        out = wd.path / "download.hwpx"
        name = materialize(claims, out)
        return name, out.read_bytes()


def _encode(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


# ---------------------------------------------------------------- 도구

def tool_read_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    fmt = args.get("format", "plain")
    if fmt not in FORMATS:
        raise ToolError(f"format은 {', '.join(FORMATS)} 중 하나여야 합니다.")
    with Workdir() as wd:
        src = load_source(wd, args, "hwpx")
        if fmt == "markdown":
            text = _call_script(text_extract.extract_markdown, src.path)
        elif fmt == "plain":
            text = _call_script(text_extract.extract_plain, src.path, include_tables=bool(args.get("include_tables", True)))
        else:
            text = _call_script(_structure, src.path)
    result: dict[str, Any] = {"format": fmt, "filename": src.filename, "text": text[:MAX_TEXT_OUT_CHARS],
                              "to_fill_blanks": READ_HINT}
    if src.claims is not None and "fid" in src.claims:
        result["file_id"] = src.claims["fid"]
    if len(text) > MAX_TEXT_OUT_CHARS:
        result["truncated"] = f"글이 길어 앞 {MAX_TEXT_OUT_CHARS:,}자만 줍니다(전체 {len(text):,}자)."
    return result


def _fields(path: Path, started: float) -> dict[str, Any]:
    """채울 빈칸이 있으면 {"fields": 누름틀 다음 이름표 빈칸, "fields_usage": 쓰는 법}. 문서가 너무 커서
    이름을 찾지 않았으면 {"fields_not_listed": 이유}. started: 도구가 시작된 때(시간 상한을 여기부터 센다)."""
    try:
        with name_clock.name_limit(started):
            root, header = hwpx_slots._parse_section(path), page_guard._parse_header(path)
            hwpx_labels.check_size(root, header)
            found, hidden = hwpx_fields.describe_fields(root, MAX_FIELDS_OUT)
            blanks, more = hwpx_fields.describe_blanks(root, header, MAX_BLANKS_OUT)
    except name_clock.ScanLimit as exc:
        return {"fields_not_listed": str(exc.code)}
    if not (found or blanks):
        return {}
    note = f" 빈칸 {more}개는 목록에서 줄였습니다. '성명#40'처럼 같은 방식의 이름으로 채울 수 있습니다." if more else ""
    note += f" 누름틀 {hidden}개는 목록에서 줄였습니다." if hidden else ""
    return {"fields": found + blanks, "fields_usage": FIELDS_USAGE + note}


def _structure(path: Path) -> str:
    """원작 analyze_template의 출력(글꼴·테두리·글자/문단 모양·쪽·본문 구조)."""
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        header = etree.fromstring(zf.read("Contents/header.xml")) if "Contents/header.xml" in names else None
        section = etree.fromstring(zf.read("Contents/section0.xml"))
    lines: list[str] = []
    if header is not None:
        analyze_template.FONT_MAP.clear()
        for fn in (analyze_template.analyze_fonts, analyze_template.analyze_borderfills,
                   analyze_template.analyze_charprops, analyze_template.analyze_paraprops):
            lines.extend(fn(header))
    lines.append(analyze_template.analyze_section(section))
    return "\n".join(lines)


def tool_slots_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    started = name_clock.now()
    with Workdir() as wd:
        src = load_source(wd, args, "hwpx")
        profile = _call_script(hwpx_slots.collect_slots, src.path, 80,
                               include_empty_cells=bool(args.get("include_empty_cells", True)))
        fields = _call_script(_fields, src.path, started)
        slots = profile["slots"]
        empty = {(slot["table"], slot["row"], slot["col"]): slot for slot in slots[:MAX_SLOTS_OUT] if slot.get("empty")}
        for key, size in _call_script(page_guard.empty_cell_room, src.path, set(empty)).items():
            empty[key]["max_chars"] = size        # 빈 칸의 예산은 0이 아니라 칸 크기다
    result: dict[str, Any] = {
        "usage": "edit_hwpx의 slot_values에 {\"p:12\": \"본문\", \"cell:0:2:1\": \"값\"} 모양으로 넣는다. "
                 "max_chars(띄어쓰기 뺀 글자 수)를 넘으면 거부된다.",
        "filename": src.filename,
        "slots": slots[:MAX_SLOTS_OUT],
        "blocked_slots": profile["blocked_slots"][:MAX_SLOTS_OUT],
        "warnings": profile["warnings"],
    }
    result.update(fields)
    if len(slots) > MAX_SLOTS_OUT:
        result["truncated"] = f"자리가 많아 앞 {MAX_SLOTS_OUT}개만 줍니다(전체 {len(slots)}개)."
    return result


def tool_edit_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    started = name_clock.now()
    edit = edit_request({"s": args.get("slot_values"), "r": args.get("replacements"), "fields": args.get("fields"),
                         "changes": args.get("changes"), "slot_changes": args.get("slot_changes"),
                         "o": args.get("allow_over_budget", False)})
    base = (ctx or {}).get("base_url")
    with Workdir() as wd:
        src = load_source(wd, args, "hwpx")
        out = wd.path / "result.hwpx"
        with _names_in_time(started if _uses_names(edit) else None):
            info, over = apply_edit(src.path, out, edit)
            result: dict[str, Any] = {"edit": info, "validate": validate_report(out),
                                      "page_guard": page_guard_report(src.path, out), "filename": edited_name(src.filename)}
        notes = [f"예산 초과(허용함): {x}" for x in over[:10]]
        notes += info["warnings"]
        if info["not_found"]:
            notes.append(not_found_note(info["not_found"]))
        _deliver_edit(src, out, edit, result, base, bool(args.get("return_base64", False)), notes)
        return result


def _deliver_edit(src: Source, out: Path, edit: dict[str, Any], result: dict[str, Any],
                  base: str | None, want_b64: bool, notes: list[str]) -> None:
    """고친 파일의 보관·재생 링크 또는 base64를 결과에 붙인다."""
    url = None
    stored_id = None
    if src.claims is not None and "fid" in src.claims and base:
        try:
            stored_id = upload_store.store(out.read_bytes(), result["filename"])
            url = download_link.make_url(base, {"fid": stored_id})
        except blob_store.BlobError:
            pass
    elif src.claims is not None and base:
        chain = list(src.claims.get("e", [])) + [edit]
        if len(chain) <= MAX_EDIT_CHAIN:
            url = download_link.make_url(base, {**src.claims, "e": chain})
    if url:
        result["download_url"] = url
        result["link_open_for"] = download_link.ttl_label()
        if stored_id:
            result["file_id"] = stored_id
    else:
        want_b64 = True
        notes.append("고친 파일을 보관 칸에 맡기지 못해 결과를 hwpx_base64로 줍니다." if src.claims and "fid" in src.claims else
                     "base64로 받은 파일(또는 링크에 담기에 너무 긴 고치기)은 서버에 남지 않아 링크로 다시 만들 수 "
                     "없습니다. 결과를 hwpx_base64로 줍니다." if src.claims is None else
                     f"고치기가 너무 많거나 길어 링크에 담지 못했습니다(한 링크에 {MAX_EDIT_CHAIN}번까지). "
                     "결과를 hwpx_base64로 줍니다.")
    if want_b64:
        result["hwpx_base64"] = _encode(out)
    if notes:
        result["notes"] = notes


def tool_check_hwpx(args: dict[str, Any], ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    with Workdir() as wd:
        src = load_source(wd, args, "hwpx")
        ref = load_source(wd, args, "reference") if inputs.given_ways(args, "reference") else None
        result: dict[str, Any] = {"filename": src.filename, "validate": validate_report(src.path)}
        text = check_text(src.path)
        if ref is not None:
            result["page_guard"] = page_guard_report(ref.path, src.path)
        content = content_report(args, text, check_text(ref.path) if ref is not None else None)
        if content is not None:
            result["content_guard"] = content
        if bool(args.get("gonmun_lint", False)):
            result["gonmun_lint"] = lint_report(text)
        return result


TOOL_FUNCS = {
    **tools.TOOL_FUNCS,
    "read_hwpx": tool_read_hwpx,
    "slots_hwpx": tool_slots_hwpx,
    "edit_hwpx": tool_edit_hwpx,
    "check_hwpx": tool_check_hwpx,
}
