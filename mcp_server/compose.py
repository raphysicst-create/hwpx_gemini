"""계획(안)과 일반 문서 모양 엔진: 블록으로 HWPX 본문과 서식표를 만든다.

검증: py -3 tests/test_compose.py; py -3 tests/test_create.py

AI는 '무엇을 쓸지'만 블록으로 넘기고, 모양은 이 모듈이 정한다.
사용: validate_params(args)로 입력을 정리한 뒤 build_section(params)로 XML을 만든다.
  - 번호·글머리표와 진짜 내어쓰기(둘째 줄이 글자 시작에 맞춰짐)
  - 진짜 표(바깥 0.4mm, 머리행 아래 이중선, 안쪽 0.12mm, 머리행 색, 숫자 오른쪽 정렬, 칸 합치기)
  - 계획안의 장 상자(Ⅰ 목 적), 제목 상자, 쪽 번호
  - 붙임 줄(번호 정렬)과 '끝.' 자리, 붙임 서식은 같은 파일 뒤쪽 새 쪽에

블록 형식(validate_params가 검사한다)
  {"type": "item", "level": 1, "text": "...", "label": "일시"}    번호/글머리 항목(level 1~8)
  {"type": "text", "text": "...", "align": "center", "bold": true} 그냥 문단
  {"type": "note", "text": "..."}                                  ※ 보충
  {"type": "table", "head": [...], "rows": [[...]], "widths": [...]} 표(칸: 글 또는 {"text","colspan","rowspan","bold","align"})
  {"type": "chapter", "text": "목적"}  {"type": "section", "text": "운영 개요"}   장·절 제목(plan)
  {"type": "box", "text": "..."}                                   테두리 상자(핵심 안내·요약, 첫 줄 굵게)
  {"type": "pagebreak"}  {"type": "blank"}

kind=document는 번호·상자 없는 일반 문서이며, 나머지는 기존 계획(안) 모양이다. style 값은 쓰지 않는다.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lxml import etree

from mcp_server.fixups import COPY_UNITS, ESCAPED_NL_RE, read_bool
from mcp_server.hwpx_styles import MM, NS, StyleSheet, text_width_em

ROOT = Path(__file__).resolve().parents[1]
BASE_CONTENTS = ROOT / "templates" / "base" / "Contents"
HP = "{%s}" % NS["hp"]
PAGE_W = 59528

BLOCK_TYPES = ("item", "text", "note", "table", "chapter", "section", "pagebreak", "blank", "box", "heading")
MAX_BLOCKS = 400
MAX_TEXT = 5000
MAX_ROWS = 150
MAX_COLS = 12
MAX_ATTACH = 10
MAX_LEVEL = 8
# 4차 보안 검수(2026-12-07, R8): 입력 글자 수(200,000자)는 막지만 빈 행([])은 열 수만큼 빈칸이 되고 글 속 줄바꿈은
# 줄마다 문단이 되어, 작은 입력이 큰 XML이 됐다(빈 행 150개짜리 표 100개 → 칸 18만 개, 요소 160만 개, 70초 넘게).
# 만들면서 문서 전체로 센다(Builder.spend). 표는 칸을 만들기 전에 센다. 보통 문서는 칸 수백 개, 줄 수백 줄이다.
MAX_DOC_CELLS = 5000      # 표 칸(빈칸 채움·상자 포함)
MAX_DOC_LINES = 10000     # 문단(본문 줄과 표 칸 안 줄)
MAX_DOC_LOOKS = 100       # 표 칸에 준 바탕색·글자색·글자 크기 조합의 가짓수(가짓수마다 서식이 하나씩 생긴다)

ROMAN = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"
HEAD_FILL = "#E6EEF7"
FLOW_FILL = "#DCE6F2"                  # 한 줄 흐름도(1단계 ▶ 2단계)의 단계 칸
LABEL_FILL = "#F2F2F2"                 # 「항목 | 내용」 표의 항목 이름 칸, 합계 줄, 상자
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
CHAPTER_FILL = "#ECF5FF"               # 장 이름 칸(아주 옅은 파랑)
CHAPTER_NO_FILL = "#0077B0"            # 장 번호 칸(파랑)
SECTION_NO_FILL = "#18304B"            # 절 번호 칸(짙은 남색)

# 사람이 이미 붙여 보낸 번호·글머리표(자동으로 붙이므로 지운다). 숫자 바로 앞의 '-'·'–'는 음수 부호이므로 남긴다
# ('-5℃ 이하'가 '5℃ 이하'로 뒤집히지 않게). 뒤가 날짜('-3월 25일', '-2027. 3. 25.')나 번호('-1. 항목', '-2) 항목')면 글머리표다.
LEADING_MARKER_RE = re.compile(
    r"^\s*(?:(?:[1-9]|1\d|20)\.(?!\d)(?!\s*\d{1,2}\s*\.(?!\s*\d{1,2}\s*\.))|\d{1,2}\.(?!\d)(?!\s*\d{1,2}\s*\.)|[가-하]\.|\d{1,2}\)|[가-하]\)|\(\d{1,2}\)|\([가-하]\)|[①-⑳]|[㉮-㉻]|○(?!○)|[◦❍□■●•∙·※]|[\-–](?!\d)|[\-–](?=\d{1,4}(?:\s*(?:년|월|학년)|\.\s*\d{1,2}\s*\.))|[\-–](?=\d{1,2}(?:\.\s|\))))\s*")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
MULTILINE_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
MARKDOWN_HEAD_RE = re.compile(r"^#{2,6} +", re.M)       # '## 준비물'. '# 1반'처럼 하나인 것은 번호 기호로 보고 둔다
# 5차 보안 검수(2026-12-07): 숫자나 띄어쓰기가 길게 이어진 글에서 찾기 시작하는 곳마다 그 줄을 끝까지 다시 훑던
# 정규식(시간이 글 길이의 제곱)을, 같은 곳을 찾되 이어진 숫자·띄어쓰기의 첫 글자에서만 시작하거나(?<!\d)·(?<!\s) 되짚지 않게(*+) 고쳤다.
# END_MARK_RE: 이어진 띄어쓰기 가운데서는 시작하지 않는다(그 앞 칸에서 시작한 것과 같은 곳을 찾는다).
END_MARK_RE = re.compile(r"(?:^|(?<=[.)])|(?<=[^\s.)]\s))\s*+끝\s*+\.\s*+$")   # AI가 직접 쓴 '끝.'(서버가 붙이므로 지움)
TYPED_ATTACH_RE = re.compile(r"^\s*붙\s*임\s*[:：]?\s+(\S.*)$", re.S)   # AI가 본문 글로 쓴 붙임 줄
# '붙임 없음.': 옛 패턴 \s*\.?\s*는 같은 띄어쓰기를 둘이 나눠 가져 5,000자에 0.25초(제곱)였다. 같은 글을 되짚지 않고 본다.
NO_ATTACH_RE = re.compile(r"\s*+없\s*+음\s*+\.?\s*+")
ITEM_NO_RE = re.compile(r"(?<!\S)(\d{1,2})\.\s+")
COPIES_RE = re.compile(r"(?<!\d)\d+\s*(?:" + COPY_UNITS + r")\s*\.?$")
NUMERIC_RE = re.compile(r"^[\s\-+]?[\d,]+(\.\d+)?\s*(원|%|명|개|회|건|시간|부|매)?$")
# 장·절을 '이름: 내용'으로 보낸 것(Gemini가 그렇게 보내기도 함). 이름은 한글 낱말만(14:00 같은 시각은 아님)
HEADING_PAIR_RE = re.compile(r"^\s*([가-힣][가-힣\s·및]{0,13}?)\s*[:：]\s*(\S.*)$", re.S)
HEADING_NO_RE = re.compile(r"^\s*(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]{1,3}|[IVX]{1,5}|\d{1,2})\s*[.)]?\s+")   # 'Ⅰ. 목적'의 'Ⅰ. '
# 개요에 들어갈 이름표(장 이름이 아님): 일시·장소·대상 등
FIELD_NAME_RE = re.compile(r"^(?:일\s*시|일\s*자|날\s*짜|(?:운영|교육|행사|신청|접수)?\s*기\s*간|시\s*간|장\s*소"
                           r"|(?:참가|참석|교육|운영|신청)?\s*대\s*상|(?:참가|참석)?\s*인\s*원|주\s*최|주\s*관)$")
ATTACH_NAME_RE = re.compile(r"^붙\s*임")
# 표 금액 칸의 한글 읽기 '(금일십만원)'은 본문 표기다. 표에서는 숫자만 둔다.
# 괄호 안은 (띄어쓰기* 금)? [읽기 글자·띄어쓰기]+ (원 띄어쓰기*)? 로 옛 패턴 \(\s*금?\s*[…\s]+원?\s*\)과 같은 글을 찾는다.
# 옛 패턴은 같은 띄어쓰기를 반복 네 군데가 나눠 가질 수 있어서 '1원(' 뒤 띄어쓰기 900개에 몇 분 걸렸다(n⁴, 6차 보안 검수 3-A).
# 이제 띄어쓰기는 한 군데에서만 읽고 되짚지 않는다(*+, ++). 괄호 안에는 ')'가 없으므로 맞는 곳과 길이는 그대로다.
WON_READING_RE = re.compile(r"(\d)\s*+원\s*+\((?:\s*+금)?[일이삼사오육칠팔구십백천만억영\s]++(?:원\s*+)?\)")
# 머리 칸 '(원)'·'(단위: 원)'. 옛 패턴 \s*[:：]?\s*도 같은 띄어쓰기를 둘이 나눠 가졌다(제곱).
WON_HEAD_RE = re.compile(r"\(\s*+원\s*+\)|\(\s*+단위\s*+(?:[:：]\s*+)?원\s*+\)")
WON_CELL_RE = re.compile(r"^\s*+금?\s*+(\d{1,3}(?:,\d{3})+|\d+)\s*+원?\s*+$")


class ComposeError(Exception):
    pass


# ---------------------------------------------------------------- 스타일 값

@dataclass
class Look:
    margins_mm: tuple[float, float, float, float]      # 왼쪽, 오른쪽, 위, 아래
    header_mm: float
    footer_mm: float
    body_font: str
    body_pt: float
    table_font: str
    table_pt: float
    title_font: str
    line: int = 160
    page_number: bool = False
    level_step_em: float = 1.0
    level_base_em: float = 0.0
    ratio: int = 100            # 본문 장평(%). 계획안 계열은 97: 줄 끝이 덜 벌어진다
    table_ratio: int = 100      # 표 글 장평(%)
    row_min: int = 0            # 표 한 줄 높이의 아래 한계(HWPUNIT). 서식(서명부·신청서)의 줄 높이에 적용
    cell_line: int = 130        # 표 칸 글 줄 간격(%)
    head_plus: float = 0        # 표 머리행 글자를 본문 칸보다 키우는 크기(pt)
    head_fill: str = ""         # 표 머리행 바탕색(비우면 HEAD_FILL)
    head_double: bool = True    # 머리행 아래 두 줄 선

    @property
    def text_width(self) -> int:
        left, right, _, _ = self.margins_mm
        return int(PAGE_W - (left + right) * MM)


LOOKS = {
    # 계획안(개조식): Ⅰ 장 상자, 1. 절 제목, ○ - · 글머리, ※ 보충
    "plan": Look((20, 20, 15, 15), 10, 10, "휴먼명조", 14, "맑은 고딕", 12, "HY헤드라인M",
                 line=160, page_number=True, level_step_em=1.0, level_base_em=0.5, ratio=97, head_plus=1),
    "document": Look((20, 20, 20, 20), 10, 10, "맑은 고딕", 11.5, "맑은 고딕", 11, "맑은 고딕",
                     line=160, level_step_em=1.0),
}


PLAN_BULLETS = {1: "❍", 2: "-", 3: "·", 4: "·", 5: "·", 6: "·", 7: "·", 8: "·"}
# 절 아래와 이름표 항목(일시·장소…)의 1단계: 한 단계 들여 쓴 작은 동그라미
DETAIL_BULLET = "◦"
# ❍ ◦ 는 휴먼명조에 없는 글자라 한글이 아무 글꼴로나 바꿔 그린다. 폭이 흔들려 내어쓰기가 어긋나지 않게
# 한글에 늘 있는 함초롬바탕으로 정해 쓴다(폭은 글꼴 파일에서 잰 값).
SYMBOL_FONT = "함초롬바탕"
SYMBOL_WIDTH = {"❍": 0.97, "◦": 0.97}
# 계획안 제목 위·아래 띠: (왼쪽 짧은 띠, 나머지)
TITLE_BAR_TOP = ("#000000", "#006DDB")
TITLE_BAR_BOTTOM = ("#EA0000", "#000000")


def bullet_lead(marker: str, font: str) -> tuple[str, float]:
    """글머리 뒤 띄움 글과 글머리+띄움 폭(em). ◦ 는 글자 안 여백이 넓어 띄우지 않는다."""
    if not marker:
        return "", 0.0
    if marker in SYMBOL_WIDTH:
        gap = "" if marker == DETAIL_BULLET else " "
        return gap, SYMBOL_WIDTH[marker] + text_width_em(gap, font)
    return " ", text_width_em(marker + " ", font)


# ---------------------------------------------------------------- 입력 검사

def _str(value: Any, label: str, limit: int = MAX_TEXT, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, (str, int, float)):
        raise ComposeError(f"{label}: 글(문자열)이어야 합니다.")
    text = ESCAPED_NL_RE.sub("\n", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    if len(text) > limit:
        raise ComposeError(f"{label}: 너무 깁니다({len(text)} > {limit}자).")
    if required and not text.strip():
        raise ComposeError(f"{label}: 비어 있습니다.")
    return text


def _bool(value: Any, label: str, default: bool = False) -> bool:
    got = read_bool(value, default)
    if got is None:
        raise ComposeError(f"{label}: true 또는 false여야 합니다.")
    return got


def _cell(value: Any, label: str) -> dict[str, Any]:
    if isinstance(value, dict):
        out = {"text": _tidy_markdown(_str(value.get("text"), label, 1000))}
        for k in ("colspan", "rowspan"):
            v = value.get(k, 1)
            if not isinstance(v, int) or not 1 <= v <= MAX_COLS * 20:
                raise ComposeError(f"{label}.{k}: 1 이상의 정수여야 합니다.")
            out[k] = v
        out["bold"] = _bool(value.get("bold"), f"{label}.bold")
        if value.get("align") not in (None, "left", "center", "right"):
            raise ComposeError(f"{label}.align: left/center/right 중 하나여야 합니다.")
        out["align"] = value.get("align")
        fill = value.get("fill")
        if fill is True:
            fill = LABEL_FILL
        if fill not in (None, False, "") and not (isinstance(fill, str) and COLOR_RE.fullmatch(fill)):
            raise ComposeError(f"{label}.fill: '#RRGGBB' 색이거나 true여야 합니다.")
        out["fill"] = fill or None
        # 글자 크기·색: 엔진이 만드는 머리 표에서 쓰는 값(받은 값도 다시 짤 때 그대로). 받은 값도 모양을 검사한다
        # (4차 보안 검수 R8 때 확인: 숫자가 아닌 크기는 서버 오류가 됐고, 아무 글이나 글자색으로 서식 파일에 들어갔다).
        pt, color = value.get("pt"), value.get("color")
        if pt is not None:
            if isinstance(pt, bool) or not isinstance(pt, (int, float)) or not 6 <= pt <= 40:
                raise ComposeError(f"{label}.pt: 6~40 사이 숫자여야 합니다.")
            out["pt"] = pt
        if color is not None:
            if not (isinstance(color, str) and COLOR_RE.fullmatch(color)):
                raise ComposeError(f"{label}.color: '#RRGGBB' 색이어야 합니다.")
            out["color"] = color
        return out
    return {"text": _tidy_markdown(_str(value, label, 1000)), "colspan": 1, "rowspan": 1, "bold": False, "align": None, "fill": None}


MERGE_LEFT, MERGE_UP = "<", "^"


def _merge_marks(grid: list[list[dict]]) -> list[list[dict]]:
    """칸 합치기 표시: 칸 글이 '<'면 왼쪽 칸과, '^'면 위 칸과 합친다(표를 글 칸만으로 받을 때).

    표시가 있으면 행마다 모든 칸(합쳐질 칸 포함)을 적었다고 보고, 목록 순서 = 열 위치로 읽는다.
    예) ["합계", "<", "<", "610,000", ""] → '합계'가 세 칸을 차지한다.
    """
    marks = (MERGE_LEFT, MERGE_UP)
    if not any(cell["text"].strip() in marks for row in grid for cell in row):
        return grid
    anchor: dict[tuple[int, int], tuple[int, int]] = {}
    for r, row in enumerate(grid):
        for c, cell in enumerate(row):
            mark = cell["text"].strip()
            if mark == MERGE_LEFT and (r, c - 1) in anchor:
                anchor[(r, c)] = anchor[(r, c - 1)]
            elif mark == MERGE_UP and (r - 1, c) in anchor:
                anchor[(r, c)] = anchor[(r - 1, c)]
            else:
                anchor[(r, c)] = (r, c)   # 맨 왼쪽 '<'·맨 위 '^'는 그냥 글로 둔다
    for (r, c), (ar, ac) in anchor.items():
        cell = grid[ar][ac]
        cell["colspan"] = max(cell["colspan"], c - ac + 1)
        cell["rowspan"] = max(cell["rowspan"], r - ar + 1)
    return [[cell for c, cell in enumerate(row) if anchor[(r, c)] == (r, c)] for r, row in enumerate(grid)]


def _tidy_markdown(text: str) -> str:
    """줄마다 문단을 나누기 전에: 여러 줄에 걸친 **굵게**를 줄마다의 굵게로 바꾸고, 줄 앞의 '## '를 지운다."""
    if "\n" in text and "**" in text:
        text = MULTILINE_BOLD_RE.sub(
            lambda m: "\n".join(f"**{line}**" if line.strip() else line for line in m[1].split("\n")), text)
    return MARKDOWN_HEAD_RE.sub("", text)


def _block(raw: Any, where: str, warnings: list[str]) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"type": "text", "text": raw}
    if not isinstance(raw, dict):
        raise ComposeError(f"{where}: 객체여야 합니다.")
    kind = raw.get("type", "text")
    if kind not in BLOCK_TYPES:
        raise ComposeError(f"{where}.type: {', '.join(BLOCK_TYPES)} 중 하나여야 합니다(받은 값: {kind}).")
    b: dict[str, Any] = {"type": kind}
    if kind in ("item", "text", "note", "chapter", "section", "box", "heading"):
        text = raw.get("text")
        if text in (None, ""):
            # Gemini가 글을 type 이름 칸({"type":"note","note":"…"})이나 content에 넣기도 한다(실제 12-05)
            text = next((raw[k] for k in (kind, "content", "value", "body") if isinstance(raw.get(k), str) and raw[k].strip()), text)
        b["text"] = _tidy_markdown(_str(text, f"{where}.text"))
    if kind == "heading":
        level = raw.get("level", 1)
        if isinstance(level, bool) or not isinstance(level, int) or level not in (1, 2):
            raise ComposeError(f"{where}.level: 1 또는 2여야 합니다.")
        b["level"] = level
    if kind in ("chapter", "section"):
        # 장 이름을 label(또는 title)에, 내용을 text에 넣어 보내기도 한다 → _unfold_headings가 나눈다
        name = raw.get("label") or raw.get("title")
        b["label"] = _str(name, f"{where}.label", 60).strip().rstrip(":：").strip() or None
        if not b["text"].strip() and not b["label"]:
            raise ComposeError(f"{where}.text: 비어 있습니다.")
    if kind == "item":
        raw_label = raw.get("label")
        if isinstance(raw_label, int) or (isinstance(raw_label, str) and raw_label.strip().isdigit()):
            # level 자리에 label을 쓴 것({"label": 2}, Gemini 실제 12-05): 단계로 읽는다
            raw = {**raw, "label": None, "level": raw.get("level", int(str(raw_label).strip()))}
        level = raw.get("level", 1)
        if isinstance(level, str) and level.isdigit():
            level = int(level)
        if not isinstance(level, int) or not 1 <= level <= MAX_LEVEL:
            raise ComposeError(f"{where}.level: 1~{MAX_LEVEL} 정수여야 합니다.")
        b["level"] = level
        b["label"] = _str(raw.get("label"), f"{where}.label", 30).strip().rstrip(":：").strip() or None
        marker = raw.get("marker")
        b["marker"] = None if marker is None else _str(marker, f"{where}.marker", 6)
    if kind == "note":
        level = raw.get("level")
        b["level"] = level if isinstance(level, int) and 1 <= level <= MAX_LEVEL else None
    if kind == "text":
        align = raw.get("align", "justify")
        if align not in ("left", "center", "right", "justify"):
            raise ComposeError(f"{where}.align: left/center/right/justify 중 하나여야 합니다.")
        b["align"] = align
        b["bold"] = _bool(raw.get("bold"), f"{where}.bold")
        size = raw.get("size", "normal")
        b["size"] = size if size in ("small", "normal", "large", "xlarge") else "normal"
    if kind == "table":
        head = raw.get("head") or []
        rows = raw.get("rows") or []
        if not isinstance(head, list) or not isinstance(rows, list):
            raise ComposeError(f"{where}: head와 rows는 목록이어야 합니다.")
        if not head and not rows:
            raise ComposeError(f"{where}: 표에 내용이 없습니다.")
        if len(rows) > MAX_ROWS:
            raise ComposeError(f"{where}.rows: {MAX_ROWS}행까지입니다.")
        # 칸 수는 표를 놓기 전에 막는다(칸 수만 개를 받으면 빈칸 채우기가 메모리를 다 쓴다, 보안 검수 2026-12-07)
        for label, row in [(f"{where}.head", head)] + [(f"{where}.rows[{r}]", row) for r, row in enumerate(rows)]:
            if isinstance(row, list) and len(row) > MAX_COLS:
                raise ComposeError(f"{label}: 한 줄의 칸은 {MAX_COLS}개까지입니다.")
        b["head"] = [_cell(c, f"{where}.head[{i}]") for i, c in enumerate(head)]
        b["rows"] = []
        for r, row in enumerate(rows):
            if not isinstance(row, list):
                raise ComposeError(f"{where}.rows[{r}]: 목록이어야 합니다.")
            b["rows"].append([_cell(c, f"{where}.rows[{r}][{i}]") for i, c in enumerate(row)])
        _tidy_won_cells(b["head"], b["rows"])
        grid = _merge_marks(([b["head"]] if b["head"] else []) + b["rows"])
        if b["head"]:
            b["head"], b["rows"] = grid[0], grid[1:]
        else:
            b["rows"] = grid
        widths = raw.get("widths")
        if widths is not None:
            # true·Infinity도 숫자로 읽혀 지나갔고, Infinity는 열 너비 계산에서 서버 오류가 됐다
            if not isinstance(widths, list) or not all(
                    isinstance(w, (int, float)) and not isinstance(w, bool) and 0 < w <= 1_000_000 for w in widths):
                raise ComposeError(f"{where}.widths: 양수(1,000,000 이하) 목록이어야 합니다.")
        b["widths"] = widths
        # 표 제목을 text나 title에 넣어 보내기도 한다(Gemini 실제 12-05) → 버리지 않고 표 제목으로
        cap = next((raw[k] for k in ("caption", "title", "text") if isinstance(raw.get(k), str) and raw[k].strip()), None)
        b["caption"] = _str(cap, f"{where}.caption", 200).strip() or None
    return b


def _tidy_won_cells(head: list[dict], rows: list[list[dict]]) -> None:
    """표 칸의 '금100,000원(금일십만원)' → '금100,000원'. 머리 칸이 '…(원)'인 열은 숫자만('100,000')."""
    won_cols = {i for i, c in enumerate(head) if WON_HEAD_RE.search(c["text"])}
    for row in rows:
        for i, cell in enumerate(row):
            text = WON_READING_RE.sub(r"\1원", cell["text"])
            m = WON_CELL_RE.match(text) if i in won_cols else None
            cell["text"] = m[1] if m else text


def _attach_key(name: str) -> str:
    name = COPIES_RE.sub("", " ".join(name.split())).strip().rstrip(".").strip()
    return name.replace(" ", "")


def _unfold_headings(blocks: list[dict], attachments: list[dict], warnings: list[str]) -> tuple[list[dict], list[str]]:
    """장·절(chapter·section)을 '이름표: 내용' 줄처럼 보낸 것(label='목적', text='학생들의 …')을 계획안 짜임으로 편다.
    장 이름은 장 상자로, 내용은 그 아래 ○ 항목으로. 일시·장소·대상은 '개요' 장 아래 이름표 항목으로.
    붙임은 본문에서 빼서 붙임 줄로(attachments로도 왔으면 그냥 뺀다). 돌려주는 것: (블록, 새 붙임 이름)."""
    have = {_attach_key(a["name"]) for a in attachments}
    out: list[dict] = []
    new_attach: list[str] = []
    in_fields = False
    unfolded = 0
    for b in blocks:
        if b["type"] not in ("chapter", "section"):
            out.append(b)
            in_fields = False
            continue
        text = HEADING_NO_RE.sub("", b["text"], count=1).strip()
        name, body = b.get("label"), text
        if not name:
            m = HEADING_PAIR_RE.match(text)
            name, body = (m[1].strip(), m[2].strip()) if m else (text, "")
        name = HEADING_NO_RE.sub("", name, count=1).strip()
        if ATTACH_NAME_RE.match(name) and not body:
            m = TYPED_ATTACH_RE.match(name)          # '붙임 1. 참가 신청서 1부.'
            body = m.group(1) if m else ""
        if (ATTACH_NAME_RE.match(name) and (body or have)) or (have and _attach_key(body or name) in have):
            if not have and body:
                new_attach += _split_attachments(body)
            continue
        if not body or body == name:
            out.append({"type": b["type"], "text": name})
            in_fields = False
            continue
        unfolded += 1
        lines = [x.strip() for x in body.split("\n") if x.strip()]
        if FIELD_NAME_RE.match(name):
            if not in_fields and (not out or out[-1]["type"] not in ("chapter", "section")):
                out.append({"type": b["type"], "text": "개요"})
            out.append({"type": "item", "level": 1, "text": " ".join(lines), "label": name, "marker": None})
            in_fields = True
            continue
        out.append({"type": b["type"], "text": name})
        out += [{"type": "item", "level": 1, "text": x, "label": None, "marker": None} for x in lines]
        in_fields = False
    if unfolded:
        warnings.append(f"장 제목에 들어온 내용 {unfolded}개를 장 이름과 ○ 항목으로 나눴습니다.")
    return out, new_attach


def validate_params(args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """compose_hwpx 입력 → (정리된 값, 경고). 잘못되면 ComposeError."""
    warnings: list[str] = []
    document = args.get("kind") == "document"
    blocks_raw = args.get("blocks")
    if isinstance(blocks_raw, str):
        import json
        try:
            blocks_raw = json.loads(blocks_raw)
        except ValueError:
            raise ComposeError("blocks: 블록 목록(JSON 배열)이어야 합니다.") from None
    if not isinstance(blocks_raw, list) or not blocks_raw:
        raise ComposeError("blocks: 블록이 한 개 이상 있어야 합니다.")
    attach_raw = args.get("attachments") or []
    if isinstance(attach_raw, str):
        import json
        try:
            attach_raw = json.loads(attach_raw)
        except ValueError:
            attach_raw = [attach_raw]
    if not isinstance(attach_raw, list) or len(attach_raw) > MAX_ATTACH:
        raise ComposeError(f"attachments: {MAX_ATTACH}개까지의 목록이어야 합니다.")
    total_blocks = len(blocks_raw)
    blocks = [_block(b, f"blocks[{i}]", warnings) for i, b in enumerate(blocks_raw)]
    attachments = []
    for i, a in enumerate(attach_raw):
        if isinstance(a, str):
            a = {"name": a}
        if not isinstance(a, dict):
            raise ComposeError(f"attachments[{i}]: 이름(글) 또는 {{name, blocks}} 객체여야 합니다.")
        name = _str(a.get("name"), f"attachments[{i}].name", 120, required=True).strip()
        page_blocks = a.get("blocks") or []
        if not isinstance(page_blocks, list):
            raise ComposeError(f"attachments[{i}].blocks: 목록이어야 합니다.")
        total_blocks += len(page_blocks)
        attachments.append({
            "name": name,
            "blocks": [_block(b, f"attachments[{i}].blocks[{j}]", warnings) for j, b in enumerate(page_blocks)],
        })
    if total_blocks > MAX_BLOCKS:
        raise ComposeError(f"블록이 너무 많습니다({total_blocks} > {MAX_BLOCKS}).")
    if document:
        from mcp_server.document_style import normalize_blocks
        blocks = normalize_blocks(blocks, warnings)
        for attachment in attachments:
            attachment["blocks"] = normalize_blocks(attachment["blocks"], warnings)
        moved = []
    else:
        if any(b["type"] == "heading" for b in blocks + [b for a in attachments for b in a["blocks"]]):
            raise ComposeError("heading은 일반 문서용 블록입니다. create_hwpx로 만드세요.")
        blocks, moved = _unfold_headings(blocks, attachments, warnings)
    attachments += [{"name": n, "blocks": []} for n in moved]
    if not blocks:
        raise ComposeError("blocks: 본문이 비었습니다(붙임만 있음).")
    # 계획안은 기본으로 '끝.'을 붙이지 않는다.
    end_mark = _bool(args.get("end_mark"), "end_mark", default=False)
    # AI가 붙임 줄을 본문 글로 쓰면 붙임 줄(번호 정렬)로 옮긴다. '붙임 없음'은 붙임이 아니다.
    last = blocks[-1] if blocks and blocks[-1]["type"] in ("text", "item") else None
    last_text = " ".join(x for x in (last.get("label"), last.get("text")) if x) if last else ""   # label에 넣기도 함
    typed = TYPED_ATTACH_RE.match(END_MARK_RE.sub("", last_text).rstrip()) if last and len(blocks) > 1 else None
    if typed and attachments:
        blocks.pop()                        # attachments로도 주고 글로도 썼다: 붙임 줄이 두 번 나오지 않게
    elif typed and not NO_ATTACH_RE.fullmatch(typed.group(1)):
        attachments = [{"name": n, "blocks": []} for n in _split_attachments(typed.group(1))]
        blocks.pop()
    if end_mark:
        # AI가 '끝.'을 직접 쓰면 서버가 붙인 것과 겹쳐 '끝.  끝.'이 된다. 마지막 글과 붙임 이름에서 지운다.
        texts = [b for b in blocks if b.get("text")]
        if texts:
            texts[-1]["text"] = END_MARK_RE.sub("", texts[-1]["text"]).rstrip()
            if not texts[-1]["text"] and texts[-1]["type"] in ("text", "item"):
                blocks.remove(texts[-1])
        for a in attachments:
            a["name"] = END_MARK_RE.sub("", a["name"]).rstrip()
    params = {
        "kind": "document" if document else "compose",
        "title": _str(args.get("title"), "title", 200, required=document).strip(),
        "org": _str(args.get("org"), "org", 100).strip(),
        "end_mark": end_mark,
        "blocks": blocks,
        "attachments": attachments,
    }
    return params, warnings


# ---------------------------------------------------------------- 본문 짜기

def _el(tag: str, **attrib: Any) -> etree._Element:
    return etree.Element(HP + tag, {k: str(v) for k, v in attrib.items()})


def _sub(parent: etree._Element, tag: str, **attrib: Any) -> etree._Element:
    e = _el(tag, **attrib)
    parent.append(e)
    return e


def _runs_from_text(text: str, normal: int, bold: int) -> list[tuple[str, int]]:
    """**굵게** 표시를 굵은 글자로. 나머지 별표는 그대로 둔다."""
    out: list[tuple[str, int]] = []
    pos = 0
    for m in BOLD_RE.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], normal))
        out.append((m.group(1), bold))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], normal))
    return out or [("", normal)]


def _plain(text: str) -> str:
    return BOLD_RE.sub(r"\1", text)


@dataclass
class Builder:
    look: Look
    styles: StyleSheet
    paragraphs: list[etree._Element] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    _pid: int = 0
    _tid: int = 0
    _pending_break: bool = False
    cells_left: int = MAX_DOC_CELLS     # 문서 전체 예산(R8): 표는 칸을 만들기 전에, 문단은 만들 때마다 뺀다
    lines_left: int = MAX_DOC_LINES
    looks: set = field(default_factory=set)

    def spend(self, cells: int = 0, lines: int = 0) -> None:
        """문서 전체의 표 칸·줄 예산에서 뺀다. 모자라면 더 만들지 않고 멈춘다."""
        self.cells_left -= cells
        self.lines_left -= lines
        if self.cells_left < 0:
            raise ComposeError(f"표 칸이 너무 많습니다(문서 전체 {MAX_DOC_CELLS}칸까지, 빈칸 포함). "
                               "표를 줄이거나 문서를 나누어 만든다.")
        if self.lines_left < 0:
            raise ComposeError(f"줄이 너무 많습니다(문서 전체 {MAX_DOC_LINES}줄까지, 표 칸 안 줄 포함). "
                               "글을 줄이거나 문서를 나누어 만든다.")

    @property
    def text_width(self) -> int:
        return self.look.text_width

    # --- 기본 서식 ---
    def ch(self, pt: float | None = None, bold: bool = False, color: str = "#000000", face: str | None = None) -> int:
        return self.styles.char(face or self.look.body_font, pt or self.look.body_pt, bold=bold, color=color,
                                ratio=self.look.ratio)

    def text_em(self, em_width: float) -> int:
        """본문 글 폭(em)을 HWPUNIT으로(장평 반영). 내어쓰기 폭에 쓴다."""
        return int(round(em_width * self.em() * self.look.ratio / 100))

    def em(self, pt: float | None = None) -> int:
        return int(round((pt or self.look.body_pt) * 100))

    def next_pid(self) -> str:
        self._pid += 1
        return str(self._pid)

    def next_tid(self) -> str:
        self._tid += 1
        return str(1000 + self._tid)

    def paragraph(self, runs: list[tuple[str, int]], para_id: int) -> etree._Element:
        self.spend(lines=1)
        p = _el("p",id=self.next_pid(), paraPrIDRef=para_id, styleIDRef=0,
                pageBreak=1 if self._pending_break else 0, columnBreak=0, merged=0)
        self._pending_break = False
        for text, cid in runs:
            run = _sub(p, "run", charPrIDRef=cid)
            t = _sub(run, "t")
            t.text = text
        self.paragraphs.append(p)
        return p

    def page_break(self) -> None:
        self._pending_break = True

    def space_after_float(self, gap: int) -> None:
        """바로 앞이 띄운 표(쪽에서 나뉘는 긴 표)면 표 아래 여백을 gap으로 넓힌다.
        띄운 표 아래 글은 문단 위 간격이 먹히지 않아, 장 머리·붙임 줄·맺음 글이 표에 붙어 버린다."""
        if not self.paragraphs:
            return
        for tbl in self.paragraphs[-1].iter(HP + "tbl"):
            pos, margin = tbl.find(HP + "pos"), tbl.find(HP + "outMargin")
            if pos is not None and margin is not None and pos.get("treatAsChar") == "0":
                # 글자처럼 놓인 표는 그 줄의 줄 간격(글자 크기의 60%)만큼 아래가 더 뜬다: 띄운 표도 같게
                gap += int(self.look.body_pt * (self.look.line - 100))
                margin.set("bottom", str(max(int(margin.get("bottom") or 0), gap)))
            break

    # --- 항목(번호·글머리표, 내어쓰기) ---
    def item(self, text: str, level: int, marker: str, label: str | None, label_width: float,
             keep_next: bool = False, shift: int = 0) -> etree._Element:
        """shift: 한 단계 더 들여 쓸 단계 수(계획안 절 아래 ◦ 항목)."""
        look = self.look
        start_em = look.level_base_em + (level - 1 + shift) * look.level_step_em
        gap, lead_em = bullet_lead(marker, look.body_font)
        body = text
        if label:
            label = _spread_label(label, label_width, look.body_font)
            body = f"{label}: {text}" if text else (label if label.endswith(".") else f"{label}:")
        em = self.em()
        para = self.styles.para(left=int(start_em * em), intent=-self.text_em(lead_em),
                                line=look.line, keep_next=keep_next)
        normal, bold = self.ch(), self.ch(bold=True)
        if marker in SYMBOL_WIDTH:
            lead_runs = [(marker, self.styles.char(SYMBOL_FONT, look.body_pt, ratio=look.ratio))] + (
                [(gap, normal)] if gap else [])
        else:
            lead_runs = [(marker + gap, normal)] if marker else []
        return self.paragraph(lead_runs + _runs_from_text(body, normal, bold), para)

    # --- 표 ---
    def table(self, head: list[dict], rows: list[list[dict]], widths: list | None,
              caption: str | None, indent_em: float = 0.0) -> etree._Element:
        look = self.look
        # 바로 앞도 표면(장·절 머리 상자 말고) 표 제목(또는 표)이 앞 표에 붙지 않게 띄운다
        after_table = bool(self.paragraphs) and self.paragraphs[-1] is getattr(self, "_last_table_p", None)
        gap = TABLE_GAP if after_table else 0
        if gap:
            self.space_after_float(gap)
        if caption:
            self.paragraph([(caption, self.ch(bold=True))],
                           self.styles.para(align="LEFT", left=int(indent_em * self.em()), line=look.line,
                                            keep_next=True, prev=gap))
            gap = 0
        grid_rows = ([head] if head else []) + rows
        header_rows = 1 if head else 0
        placed, ncols = _place_cells(grid_rows)
        if ncols > MAX_COLS:
            raise ComposeError(f"표 칸이 너무 많습니다({ncols} > {MAX_COLS}).")
        # 빈칸 채움까지 센 칸 수와 칸 안 줄 수, 표를 담는 바깥 문단 하나를 칸을 만들기 전에 뺀다
        # (5차 보안 검수 2-C: 바깥 문단을 세지 않아 한 칸 표 400개가 10,400문단을 만들었다)
        self.spend(len(placed), sum((c["text"] or "").count("\n") + 1 for c in placed) + 1)
        self.looks.update(k for k in ((c.get("fill"), c.get("pt"), c.get("color")) for c in placed) if any(k))
        if len(self.looks) > MAX_DOC_LOOKS:
            raise ComposeError(f"표 칸의 바탕색·글자색·글자 크기가 너무 여러 가지입니다({MAX_DOC_LOOKS}가지까지).")
        nrows = len(grid_rows)
        total_w = self.text_width - int(indent_em * self.em())
        # 한 줄 흐름도([1단계 | ▶ | 2단계 …]): 화살표 칸은 좁게, 선 없이
        arrows = {c["col"] for c in placed if _is_arrow(c["text"])} if nrows == 1 and not header_rows else set()
        flow = len(arrows) > 0 and ncols >= 3
        pt = look.table_pt
        margin_lr, margin_tb = 425, 170
        # 머리행 있는 표는 「구분 | 내용」 두 칸 표(신청서·지원서)만 이름 칸을 본다
        label_cols = (_label_columns(placed, ncols) if not header_rows else
                      _label_columns([c for c in placed if c["row"] >= header_rows], ncols) if ncols == 2 else set())
        col_w = _column_widths(placed, ncols, total_w, widths, look.table_font, arrows if flow else set(),
                               em=int(pt * 100), pad=2 * margin_lr, label_cols=label_cols, header_rows=header_rows)
        line_h = int(pt * (look.cell_line + 5))      # 칸 글 줄 간격 + 조금. 크게 잡으면 긴 칸 위아래가 빈다
        # 행 높이: 셀 글 줄 수로 추정(한글은 자동으로 늘리지만 미리보기 도구는 아니다)
        fill_in = header_rows and nrows > 2 and any(
            not any(_plain(c["text"] or "").strip() for c in placed if c["col"] == col and c["row"] >= header_rows)
            for col in range(ncols))        # 받아 적는 표(서명부·회신서: 빈 열이 있다)는 줄을 넉넉하게
        row_h = [max(look.row_min, FILL_IN_ROW_H if fill_in else 0,
                     int(pt * 100 * 1.45 + 2 * margin_tb + 240))] * nrows
        for cell in placed:
            if cell["rowspan"] != 1:
                continue
            w = sum(col_w[cell["col"]:cell["col"] + cell["colspan"]]) - 2 * margin_lr
            lines = 0
            cpt = cell.get("pt") or (pt + look.head_plus if cell["row"] < header_rows else pt)
            for part in (cell["text"] or " ").split("\n"):
                lines += max(1, math.ceil(text_width_em(_plain(part), look.table_font) * cpt * look.table_ratio
                                          / max(w, 1000)))
            row_h[cell["row"]] = max(row_h[cell["row"]], int(lines * line_h * cpt / pt) + 2 * margin_tb + 240)

        outer = ("SOLID", 0.4, "#000000")
        inner = ("SOLID", 0.12, "#000000")
        double = ("DOUBLE_SLIM", 0.5, "#000000") if look.head_double else inner
        head_fill = look.head_fill or HEAD_FILL

        tbl_bf = self.styles.border() if flow else self.styles.border(outer, outer, outer, outer)
        indent = int(indent_em * self.em())
        # 긴 표는 글자처럼 취급하지 않는다: 한글은 글자처럼 취급한 표를 쪽에서 나누지 못해
        # 다음 쪽으로 통째로 넘기고(앞 쪽이 빔) 쪽 아래로 넘친 줄을 잘라 버린다.
        # 사진 표는 사진과 설명이 갈라지지 않게 쪽보다 길 때만 띄운다.
        photo = any(PHOTO_RE.search(c["text"]) for c in placed)
        floating = sum(row_h) > (PHOTO_FLOAT_MIN_H if photo else FLOAT_MIN_H)
        p = _el("p", id=self.next_pid(), paraPrIDRef=self.styles.para(
            align="LEFT", left=0 if floating else indent, line=look.line, prev=gap),
            styleIDRef=0, pageBreak=1 if self._pending_break else 0, columnBreak=0, merged=0)
        self._pending_break = False
        self._last_table_p = p
        run = _sub(p, "run", charPrIDRef=self.ch())
        tbl = _sub(run, "tbl", id=self.next_tid(), zOrder=self._tid, numberingType="TABLE",
                   textWrap="TOP_AND_BOTTOM", textFlow="BOTH_SIDES", lock=0, dropcapstyle="None",
                   pageBreak="CELL", repeatHeader=1 if header_rows else 0, rowCnt=nrows, colCnt=ncols,
                   cellSpacing=0, borderFillIDRef=tbl_bf, noAdjust=0)
        _sub(tbl, "sz", width=sum(col_w), widthRelTo="ABSOLUTE", height=sum(row_h), heightRelTo="ABSOLUTE", protect=0)
        _sub(tbl, "pos", treatAsChar=0 if floating else 1, affectLSpacing=0, flowWithText=1, allowOverlap=0,
             holdAnchorAndSO=0, vertRelTo="PARA", horzRelTo="COLUMN", vertAlign="TOP", horzAlign="LEFT",
             vertOffset=0, horzOffset=indent if floating else 0)
        # 띄운 표 아래 글은 표 바로 밑에 붙는다(문단 위 간격이 먹히지 않음): 바깥 여백으로 띄운다
        _sub(tbl, "outMargin", left=0, right=0, top=0, bottom=FLOAT_GAP if floating else 0)
        _sub(tbl, "inMargin", left=margin_lr, right=margin_lr, top=margin_tb, bottom=margin_tb)

        col_align = _column_aligns(placed, ncols, header_rows, {c + 1 for c in label_cols}, look.table_font)
        # 머리행 있는 표의 첫 열이 줄 이름(사전 홍보·총괄·상장 용지…)이면 굵게, 가운데
        first_bold = bool(header_rows) and ncols >= 3 and 0 not in label_cols and _names_column(placed, header_rows)
        by_row: dict[int, list[dict]] = {}
        for cell in placed:
            by_row.setdefault(cell["row"], []).append(cell)
        total_rows = {r for r, cells in by_row.items() if r >= header_rows and any(
            c["col"] == 0 and _plain(c["text"]).replace(" ", "").strip() in TOTAL_WORDS for c in cells)}
        shaded = _shaded_cells(placed, nrows, ncols, header_rows)
        for r in range(nrows):
            tr = _sub(tbl, "tr")
            for cell in sorted(by_row.get(r, []), key=lambda c: c["col"]):
                c0, c1 = cell["col"], cell["col"] + cell["colspan"]
                r0, r1 = r, r + cell["rowspan"]
                is_head = r < header_rows
                left = outer if c0 == 0 else inner
                right = outer if c1 >= ncols else inner
                top = outer if r0 == 0 else (double if header_rows and r0 == header_rows else inner)
                bottom = outer if r1 >= nrows else (double if header_rows and r1 == header_rows else inner)
                fill = head_fill if is_head else None
                text = cell["text"]
                plain = _plain(text).strip()
                is_total = plain.replace(" ", "") in TOTAL_WORDS
                is_label = c0 in label_cols and cell["colspan"] == 1
                is_name = first_bold and c0 == 0 and not is_head
                if cell["align"]:
                    align = cell["align"].upper()
                elif is_head or is_total or is_label or is_name or ((r, c0) in shaded and nrows * ncols > 1):
                    align = "CENTER"
                elif cell["colspan"] == 1:
                    align = col_align[c0]
                else:     # 합친 칸: 짧으면 가운데
                    align = "CENTER" if _short(plain, look.table_font) else "LEFT"
                if (r in total_rows or is_label or (r, c0) in shaded) and not is_head:
                    fill = LABEL_FILL
                if flow:
                    if c0 in arrows:
                        left = right = top = bottom = None
                        fill = None
                    else:
                        left = right = top = bottom = outer
                        fill = FLOW_FILL
                if cell.get("fill"):
                    fill = cell["fill"]
                tc = _sub(tr, "tc", name="", header=1 if is_head else 0, hasMargin=0, protect=0, editable=0,
                          dirty=0, borderFillIDRef=self.styles.border(left, right, top, bottom, fill))
                sub = _sub(tc, "subList", id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="CENTER",
                           linkListIDRef=0, linkListNextIDRef=0, textWidth=0, textHeight=0, hasTextRef=0, hasNumRef=0)
                bold = (is_head or cell["bold"] or is_total or is_label or is_name or r in total_rows
                        or (flow and c0 not in arrows))
                cpt = cell.get("pt") or (pt + look.head_plus if is_head else pt)
                color = cell.get("color") or "#000000"
                cid = self.styles.char(look.table_font, cpt, bold=bold, color=color, ratio=look.table_ratio)
                cid_b = self.styles.char(look.table_font, cpt, bold=True, color=color, ratio=look.table_ratio)
                pid = self.styles.para(align=align, line=look.cell_line, word_break=True)   # 좁은 칸은 어절 단위로
                for part in (text.split("\n") if text else [""]):
                    cp = _sub(sub, "p", id=self.next_pid(), paraPrIDRef=pid, styleIDRef=0, pageBreak=0,
                              columnBreak=0, merged=0)
                    for seg, c in _runs_from_text(part, cid, cid_b):
                        rr = _sub(cp, "run", charPrIDRef=c)
                        _sub(rr, "t").text = seg
                _sub(tc, "cellAddr", colAddr=c0, rowAddr=r0)
                _sub(tc, "cellSpan", colSpan=cell["colspan"], rowSpan=cell["rowspan"])
                _sub(tc, "cellSz", width=sum(col_w[c0:c1]), height=sum(row_h[r0:r1]))
                _sub(tc, "cellMargin", left=margin_lr, right=margin_lr, top=margin_tb, bottom=margin_tb)
        _sub(run, "t")
        self.paragraphs.append(p)
        return p

    # --- 상자 제목(표 한 줄) ---
    def box(self, cells: list[tuple[str, int, str | None, int, str]], height: int,
            borders: list[tuple], prev: int = 0, next_: int = 0, pad: int = 567) -> etree._Element:
        """cells: (글, 너비, 채움색, 글자모양id, 정렬). borders: 칸마다 (왼, 오, 위, 아래). pad: 왼쪽 정렬 칸 왼쪽 여백."""
        self.spend(len(cells), sum(str(c[0]).count("\n") + 1 for c in cells) + 1)     # 바깥 문단도(5차 2-C)
        p = _el("p",id=self.next_pid(), paraPrIDRef=self.styles.para(
            align="LEFT", prev=prev, next_=next_, line=self.look.line, keep_next=True),
            styleIDRef=0, pageBreak=1 if self._pending_break else 0, columnBreak=0, merged=0)
        self._pending_break = False
        run = _sub(p, "run", charPrIDRef=self.ch())
        width = sum(c[1] for c in cells)
        tbl = _sub(run, "tbl", id=self.next_tid(), zOrder=self._tid, numberingType="TABLE",
                   textWrap="TOP_AND_BOTTOM", textFlow="BOTH_SIDES", lock=0, dropcapstyle="None",
                   pageBreak="NONE", repeatHeader=0, rowCnt=1, colCnt=len(cells), cellSpacing=0,
                   borderFillIDRef=self.styles.border(), noAdjust=0)
        _sub(tbl, "sz", width=width, widthRelTo="ABSOLUTE", height=height, heightRelTo="ABSOLUTE", protect=0)
        _sub(tbl, "pos", treatAsChar=1, affectLSpacing=0, flowWithText=1, allowOverlap=0, holdAnchorAndSO=0,
             vertRelTo="PARA", horzRelTo="COLUMN", vertAlign="TOP", horzAlign="LEFT", vertOffset=0, horzOffset=0)
        _sub(tbl, "outMargin", left=0, right=0, top=0, bottom=0)
        _sub(tbl, "inMargin", left=425, right=425, top=0, bottom=0)
        tr = _sub(tbl, "tr")
        for i, ((text, w, fill, cid, align), (bl, br, bt, bb)) in enumerate(zip(cells, borders)):
            tc = _sub(tr, "tc", name="", header=0, hasMargin=1, protect=0, editable=0, dirty=0,
                      borderFillIDRef=self.styles.border(bl, br, bt, bb, fill))
            sub = _sub(tc, "subList", id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="CENTER",
                       linkListIDRef=0, linkListNextIDRef=0, textWidth=0, textHeight=0, hasTextRef=0, hasNumRef=0)
            for part in str(text).split("\n"):
                cp = _sub(sub, "p", id=self.next_pid(), paraPrIDRef=self.styles.para(align=align, line=120,
                                                                                     word_break=True),
                          styleIDRef=0, pageBreak=0, columnBreak=0, merged=0)
                _sub(_sub(cp, "run", charPrIDRef=cid), "t").text = part
            _sub(tc, "cellAddr", colAddr=i, rowAddr=0)
            _sub(tc, "cellSpan", colSpan=1, rowSpan=1)
            _sub(tc, "cellSz", width=w, height=height)
            _sub(tc, "cellMargin", left=pad if align == "LEFT" else 141, right=141, top=0, bottom=0)
        _sub(run, "t")
        self.paragraphs.append(p)
        return p

    # --- 계획안 제목(위·아래 색 띠 사이) ---
    def title_bar(self, title: str, cid: int, pt: float, next_: int = 300, top: int = 0) -> etree._Element:
        """3줄 2칸 표: [짧은 띠 | 긴 띠] / [제목(두 칸 합침)] / [짧은 띠 | 긴 띠]. 띠는 칸 바탕색(1.5mm)."""
        self.spend(5, 6)        # 칸 5개, 칸마다 문단 하나와 바깥 문단 하나(5차 2-C: 세지 않았다)
        look = self.look
        total = self.text_width
        w = [int(total * 0.16), total - int(total * 0.16)]
        strip_h, title_h = 425, int(pt * 100 * 1.5)
        # 두 줄 제목: 칸 높이를 줄 수만큼 잡는다(한 줄 높이로 두면 첫 줄이 위 띠를 덮는다)
        need = (text_width_em(title, look.title_font) + len(title) * TITLE_SPACING / 100) * pt * 100
        lines = max(1, math.ceil(need / (total - 2 * 283)))
        if lines > 1:
            title_h = int(lines * pt * 120 + pt * 70)
        tiny = self.styles.char(look.body_font, 1)
        p = _el("p", id=self.next_pid(), paraPrIDRef=self.styles.para(
            align="CENTER", next_=next_, line=look.line, keep_next=True),
            styleIDRef=0, pageBreak=1 if self._pending_break else 0, columnBreak=0, merged=0)
        self._pending_break = False
        run = _sub(p, "run", charPrIDRef=self.ch())
        tbl = _sub(run, "tbl", id=self.next_tid(), zOrder=self._tid, numberingType="TABLE",
                   textWrap="TOP_AND_BOTTOM", textFlow="BOTH_SIDES", lock=0, dropcapstyle="None",
                   pageBreak="NONE", repeatHeader=0, rowCnt=3, colCnt=2, cellSpacing=0,
                   borderFillIDRef=self.styles.border(), noAdjust=0)
        _sub(tbl, "sz", width=total, widthRelTo="ABSOLUTE", height=2 * strip_h + title_h, heightRelTo="ABSOLUTE",
             protect=0)
        _sub(tbl, "pos", treatAsChar=1, affectLSpacing=0, flowWithText=1, allowOverlap=0, holdAnchorAndSO=0,
             vertRelTo="PARA", horzRelTo="COLUMN", vertAlign="TOP", horzAlign="LEFT", vertOffset=0, horzOffset=0)
        _sub(tbl, "outMargin", left=0, right=0, top=top, bottom=0)
        _sub(tbl, "inMargin", left=0, right=0, top=0, bottom=0)

        def cell(tr, row, col, span, width, height, text, char_id, fill, line):
            tc = _sub(tr, "tc", name="", header=0, hasMargin=1, protect=0, editable=0, dirty=0,
                      borderFillIDRef=self.styles.border(fill=fill))
            sub = _sub(tc, "subList", id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="CENTER",
                       linkListIDRef=0, linkListNextIDRef=0, textWidth=0, textHeight=0, hasTextRef=0, hasNumRef=0)
            cp = _sub(sub, "p", id=self.next_pid(), paraPrIDRef=self.styles.para(align="CENTER", line=line,
                                                                                 word_break=True),
                      styleIDRef=0, pageBreak=0, columnBreak=0, merged=0)
            _sub(_sub(cp, "run", charPrIDRef=char_id), "t").text = text
            _sub(tc, "cellAddr", colAddr=col, rowAddr=row)
            _sub(tc, "cellSpan", colSpan=span, rowSpan=1)
            _sub(tc, "cellSz", width=width, height=height)
            _sub(tc, "cellMargin", left=0 if not text else 283, right=0 if not text else 283, top=0, bottom=0)

        for row, colors in ((0, TITLE_BAR_TOP), (1, None), (2, TITLE_BAR_BOTTOM)):
            tr = _sub(tbl, "tr")
            if colors is None:
                cell(tr, row, 0, 2, total, title_h, title, cid, None, 120)
            else:
                for col in (0, 1):
                    cell(tr, row, col, 1, w[col], strip_h, "", tiny, colors[col], 100)
        _sub(run, "t")
        self.paragraphs.append(p)
        return p


def _place_cells(grid_rows: list[list[dict]]) -> tuple[list[dict], int]:
    """칸 합치기를 반영해 각 칸의 (행, 열)을 정한다."""
    occupied: set[tuple[int, int]] = set()
    placed: list[dict] = []
    ncols = 0
    nrows = len(grid_rows)
    for r, row in enumerate(grid_rows):
        c = 0
        for cell in row:
            while (r, c) in occupied:
                c += 1
            rs = min(cell["rowspan"], nrows - r)
            cs = cell["colspan"]
            if c + cs > MAX_COLS:    # 어차피 너무 넓은 표: 좌표를 만들기 전에 멈춘다
                raise ComposeError(f"표 칸이 너무 많습니다({c + cs} > {MAX_COLS}).")
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r + dr, c + dc))
            placed.append({**cell, "row": r, "col": c, "rowspan": rs})
            c += cs
            ncols = max(ncols, c)
        while (r, c) in occupied:
            c += 1
        ncols = max(ncols, c)
    # 모자란 칸은 빈칸으로 채운다(한글은 구멍 난 표를 싫어한다)
    for r in range(nrows):
        for c in range(ncols):
            if (r, c) not in occupied:
                placed.append({"text": "", "colspan": 1, "rowspan": 1, "bold": False, "align": None, "row": r, "col": c})
                occupied.add((r, c))
    return placed, ncols


LONG_COL_EM = 12.0      # 이보다 긴 글이 있는 열은 줄을 바꿔 써도 되는 '긴 글 열'
LABEL_COL_SHARE = 0.165     # 이름 칸 열의 폭(표 폭에서 차지하는 몫). [이름|값|이름|값] 표
LABEL_COL_SHARE_2 = 0.19    # [이름|값] 두 칸 표


def _column_widths(placed: list[dict], ncols: int, total: int, widths: list | None, font: str,
                   narrow: set[int] = frozenset(), em: int = 1150, pad: int = 850,
                   label_cols: set[int] = frozenset(), header_rows: int = 0) -> list[int]:
    """열 너비. 받은 비율이 있으면 그대로. 없으면 열마다 가장 긴 줄이 한 줄에 들어가는 폭(본래 폭)을 재고,
    - 이름 칸 열(성명·연락처…)은 표 폭의 6분의 1쯤으로 좁게 잡고, 번호 열(연번 1 2 3…)은 본래 폭 그대로 둔다
    - 나머지 열이 모두 들어가면 남는 폭을 본래 폭에 비례해 나눈다. 빈 열(받아 적는 칸)은 좁아지지 않게
      다른 열만큼 쳐 주고, 모두 빈 열이면(서명부) 똑같이 나눈다
    - 안 들어가면 짧은 열(날짜·이름·금액)은 본래 폭을 지키고 긴 글 열이 남은 폭을 나눠 줄을 바꾼다
      (비례로만 나누면 긴 열이 폭을 다 가져가 '6. 16.(수) 15:40~17:40' 같은 짧은 칸이 두 줄이 된다).
    narrow 열(흐름도 화살표)은 좁게. em = 글자 크기(HWPUNIT), pad = 칸 왼쪽+오른쪽 여백."""
    if widths and len(widths) >= ncols:
        ratios = [float(w) for w in widths[:ncols]]
        s = sum(ratios) or 1
        out = [int(total * r / s) for r in ratios]
        out[-1] += total - sum(out)
        return out
    need = [0.0] * ncols
    for cell in placed:
        if cell["colspan"] != 1:
            continue
        longest = max((text_width_em(_plain(p), font) for p in (cell["text"] or "").split("\n")), default=0)
        need[cell["col"]] = max(need[cell["col"]], min(longest, 40.0))
    need = [1.6 if c in narrow else max(n, 2.5) + 0.8 for c, n in enumerate(need)]   # +0.8em: 글꼴 폭 어림 오차
    natural = [int(n * em) + (0 if c in narrow else pad) for c, n in enumerate(need)]

    def body(c: int) -> list[str]:
        return [_plain(x["text"] or "").strip() for x in placed
                if x["col"] == c and x["colspan"] == 1 and x["row"] >= header_rows]

    fixed: dict[int, int] = {}
    share = int(total * (LABEL_COL_SHARE_2 if ncols == 2 else LABEL_COL_SHARE))
    for c in label_cols:
        fixed[c] = min(max(natural[c] + em, share), int(total * 0.3))
    if header_rows and ncols >= 3 and 0 not in fixed:
        nums = body(0)
        if len(nums) >= 2 and all(re.fullmatch(r"\d{1,3}", n) for n in nums):
            fixed[0] = natural[0]
    free = [c for c in range(ncols) if c not in fixed]
    rest = total - sum(fixed.values())
    if not free or rest < len(free) * (3 * em + pad):
        fixed, free, rest = {}, list(range(ncols)), total
    out = [fixed.get(c, 0) for c in range(ncols)]
    free_sum = sum(natural[c] for c in free)
    if free_sum <= rest:
        blank = [c for c in free if c not in narrow and not any(body(c))]
        if blank and len(blank) == len(free):
            for c in free:
                out[c] = rest // len(free)
        else:
            weight = {c: natural[c] for c in free}
            for c in blank:
                weight[c] = max(weight[c], free_sum // len(free))
            extra, weight_sum = rest - free_sum, sum(weight.values())
            for c in free:
                out[c] = natural[c] + int(extra * weight[c] / weight_sum)
    else:
        long_cols = [c for c in free if need[c] > LONG_COL_EM]
        room = rest - sum(natural[c] for c in free if c not in long_cols)
        if long_cols and room >= len(long_cols) * (6 * em + pad):
            # 긴 열이 여럿이면 덜 긴 열(질문·항목)은 한 줄에 두고 가장 긴 열(답·설명)만 줄을 바꾼다.
            # 단, 남은 긴 열이 본래 폭의 6할은 받아야 한다(두 줄 안팎). 아니면 본래 폭에 비례해 나눈다
            keep: list[int] = []
            for c in sorted(long_cols, key=lambda c: natural[c]):
                others = [x for x in long_cols if x != c and x not in keep]
                left = room - sum(natural[k] for k in keep) - natural[c]
                if others and left >= 0.6 * sum(natural[x] for x in others):
                    keep.append(c)
            flex = [c for c in long_cols if c not in keep]
            flex_room = room - sum(natural[k] for k in keep)
            flex_sum = sum(natural[c] for c in flex)
            for c in free:
                out[c] = int(flex_room * natural[c] / flex_sum) if c in flex else natural[c]
        else:
            for c in free:
                out[c] = int(rest * natural[c] / free_sum)
    out[free[-1]] += total - sum(out)
    return out


TOTAL_WORDS = ("합계", "계", "소계", "총계", "합")


def _is_label(text: str) -> bool:
    """「항목 | 내용」 표의 항목 이름 같은 짧은 글('일 시', '탐구 계획\n(5줄 안팎)'). 숫자·날짜 값은 아님."""
    parts = [re.sub(r"\s", "", _plain(p)) for p in text.split("\n") if p.strip()]
    if not parts or len(parts) > 2 or sum(map(len, parts)) > 16:
        return False
    return all(1 <= len(p) <= 10 for p in parts) and not NUMERIC_RE.match(parts[0]) and not re.search(r"\d{2}", parts[0])


def _label_columns(placed: list[dict], ncols: int) -> set[int]:
    """머리행 없는 표에서 항목 이름 열(바탕색·굵게). 그 열의 칸이 모두 짧은 이름이고,
    오른쪽 열은 이름 열이 아닐 때(값 칸)만. 예) [일시 | 2027. 3. 5.], [성명 | | 생년월일 | ]"""
    def labels(c):
        cells = [x for x in placed if x["col"] == c and x["colspan"] == 1]
        return bool(cells) and all(_is_label(x["text"]) for x in cells)
    if ncols < 2:
        return set()
    out = set()
    for c in range(ncols - 1):
        if labels(c) and not labels(c + 1) and (c - 1) not in out:
            out.add(c)
    return out


ARROWS = set("▶▷→⇒➡►>")
PHOTO_RE = re.compile(r"\[\s*사\s*진")


def _shaded_cells(placed: list[dict], nrows: int, ncols: int, header_rows: int) -> set[tuple[int, int]]:
    """머리행 없는 표에서 바탕색을 줄 칸: 1×1 상자(요약·안내), 한 줄 흐름도(▶ 사이 단계 칸),
    사진 칸 위아래의 설명 줄."""
    if header_rows:
        return set()
    if nrows == 1 and ncols == 1:
        return {(0, 0)}
    out: set[tuple[int, int]] = set()
    if nrows == 1 and any(_is_arrow(c["text"]) for c in placed):
        return {(c["row"], c["col"]) for c in placed if not _is_arrow(c["text"]) and c["text"].strip()}
    rows: dict[int, list[dict]] = {}
    for c in placed:
        rows.setdefault(c["row"], []).append(c)
    photo = {r for r, cells in rows.items() if any(PHOTO_RE.search(c["text"]) for c in cells)}
    for r, cells in rows.items():
        if r not in photo and (r - 1 in photo or r + 1 in photo) and all(
                c["text"].strip() and _is_label(c["text"]) for c in cells):
            out |= {(r, c["col"]) for c in cells}
    return out


def _is_arrow(text: str) -> bool:
    t = _plain(text or "").strip()
    return t != "" and t in ARROWS


# 날짜·시각 칸: '5. 3.(월)~5. 7.(금)', '13:40~14:00', '2027. 5. 26.(수)'
DATEISH_RE = re.compile(r"^(?=.*\d)[\d\s.:~∼\-–()월화수목금토일·,]+$")
SHORT_CELL_EM = 8.0


def _short(text: str, font: str) -> bool:
    return max((text_width_em(line.strip(), font) for line in text.split("\n")), default=0) <= SHORT_CELL_EM


def _column_aligns(placed: list[dict], ncols: int, header_rows: int, value_cols: set[int], font: str) -> dict[int, str]:
    """열마다 정렬을 한 번에 정한다(칸마다 정하면 한 열 안에서 가운데·왼쪽이 섞인다).
    숫자 열: 쉼표가 있거나 5자리 이상이면 오른쪽, 아니면 가운데 / 날짜·시각 열, 모든 칸이 짧은 열: 가운데 /
    「항목 | 내용」의 내용 열과 긴 글 열: 왼쪽."""
    out: dict[int, str] = {}
    for c in range(ncols):
        cells = [x for x in placed if x["col"] == c and x["row"] >= header_rows and x["colspan"] == 1]
        texts = [_plain(x["text"]).strip() for x in cells if _plain(x["text"]).strip()]
        texts = [t for t in texts if t.replace(" ", "") not in TOTAL_WORDS]
        if texts and all(NUMERIC_RE.match(t) for t in texts):
            out[c] = "RIGHT" if any("," in t or len(re.sub(r"\D", "", t)) >= 5 for t in texts) else "CENTER"
        elif c in value_cols:
            out[c] = "LEFT"
        elif all(DATEISH_RE.match(line.strip()) for t in texts for line in t.split("\n") if line.strip()):
            out[c] = "CENTER"
        elif all(_short(t, font) for t in texts):
            out[c] = "CENTER"
        else:
            out[c] = "LEFT"
    return out


def _names_column(placed: list[dict], header_rows: int) -> bool:
    """첫 열 칸이 모두 짧은 이름(사전 홍보, 상장 용지, 총괄)인가. 번호·날짜·시각 열은 아님.
    줄이 하나뿐인 표(신청서·동의서 기재란)나 '[학생 성명]' 같은 빈칸이 있는 열은 이름 열이 아니다."""
    cells = [x for x in placed if x["col"] == 0 and x["row"] >= header_rows and x["colspan"] == 1
             and _plain(x["text"]).strip() and _plain(x["text"]).replace(" ", "").strip() not in TOTAL_WORDS]
    return len(cells) >= 2 and all(
        _is_label(x["text"]) and not DATEISH_RE.match(_plain(x["text"]).strip())
        and not BLANK_CELL_RE.search(_plain(x["text"])) for x in cells)


BLANK_CELL_RE = re.compile(r"\[[^\]]*\]|○○")


def _split_attachments(text: str) -> list[str]:
    """'1. 참가 신청서 1부. 2. 계획서 1부.' → 이름 목록. 번호는 1부터 차례로, 앞 이름이 'N부.' 등으로 끝날 때만 나눈다
    (날짜 '2028. 3. 2.' 안의 숫자에서 잘리지 않게)."""
    text = " ".join(text.split())
    if not text.startswith("1. "):
        return [text]
    cuts, n = [], 1
    for m in ITEM_NO_RE.finditer(text):
        if int(m.group(1)) == n and (n == 1 or COPIES_RE.search(text[: m.start()].rstrip())):
            cuts.append((m.start(), m.end()))
            n += 1
    names = [text[e: cuts[i + 1][0] if i + 1 < len(cuts) else len(text)].strip() for i, (_, e) in enumerate(cuts)]
    return [x for x in names if x] or [text]


def _attachment_line(name: str) -> str:
    name = name.strip().rstrip(".").strip()
    if not COPIES_RE.search(name):
        name += " 1부"
    return name + "."


LABEL_MAX_EM = 6.0


def _spread_label(label: str, width_em: float, font: str) -> str:
    """이름표를 글자 사이 띄움으로 폭 width_em에 맞춘다: '일시' → '일     시', '행사명' → '행 사 명'.
    띄움(반 글자)은 글자 사이에 똑같이 나눈다(남는 반 칸은 버림). 이미 띄운 것·한 글자는 그대로."""
    if " " in label or len(label) < 2 or not width_em:
        return label
    halves = int(round((width_em - text_width_em(label, font)) / text_width_em(" ", font)))
    per_gap = halves // (len(label) - 1) if halves > 0 else 0
    # 반 글자 둘은 전각 빈칸 하나로: 양쪽 정렬한 줄에서 보통 빈칸은 늘어나 '근      거'처럼 벌어진다
    return ("　" * (per_gap // 2) + " " * (per_gap % 2)).join(label) if per_gap else label


def _label_widths(blocks: list[dict], font: str, min_em: float = 0.0) -> list[float]:
    """연달아 나오는 같은 단계 항목들의 이름표(label) 폭(em)을 맞춘다(일    시 / 행 사 명 / 주요 내용).
    폭은 네 글자 이하 이름표 가운데 가장 넓은 것(띄어 쓴 '주요 내용'도 셈). 세 글자 넘는 이름표가 있으면
    적어도 min_em(계획안은 네 글자 폭: '사 업 명', '기    간').
    다섯 글자 넘는 이름표('동의서 제출')는 폭에 넣지 않고 그대로 둔다: 넣으면 '일          시'처럼 너무 벌어진다."""
    widths = [0.0] * len(blocks)
    run: list[int] = []

    def flush():
        names = [blocks[i]["label"] for i in run if len(blocks[i]["label"].replace(" ", "")) <= 4]
        w = max((text_width_em(n, font) for n in names), default=0.0)
        if w > 2.0:
            w = max(w, min_em)
        w = min(w, LABEL_MAX_EM)
        for i in run:
            widths[i] = w
        run.clear()

    prev_level = None
    for i, b in enumerate(blocks):
        if b["type"] == "item" and b.get("label"):
            if prev_level is not None and b["level"] != prev_level:
                flush()
            run.append(i)
            prev_level = b["level"]
        elif b["type"] == "item" and b["level"] <= (prev_level or 0):
            flush()
            prev_level = None
        elif b["type"] in ("chapter", "section"):
            flush()
            prev_level = None
    flush()
    return widths


def _detail_items(blocks: list[dict]) -> list[bool]:
    """계획안에서 ◦(한 단계 들여 쓴 작은 동그라미)로 쓸 항목·※: 절 아래 것, 그리고 이름표 항목(일시·장소…)이
    있는 장 바로 아래 것. 장 밖(장 없는 계획안)과 이름표 없는 장(목적·기대 효과)은 ❍."""
    flags = [False] * len(blocks)
    seg: list[int] = []
    mode = ""

    def flush() -> None:
        if mode == "section" or (mode == "chapter" and any(
                blocks[i]["type"] == "item" and blocks[i]["level"] == 1 and blocks[i].get("label") for i in seg)):
            for i in seg:
                flags[i] = True
        seg.clear()

    for i, b in enumerate(blocks):
        if b["type"] in ("chapter", "section"):
            flush()
            mode = b["type"]
        elif b["type"] in ("item", "note"):
            seg.append(i)
    flush()
    return flags


CHAPTER_PT = 17            # 장 번호(Ⅰ) 글자 크기
CHAPTER_NO_EM = 1.9        # 장 번호 칸 너비(번호가 길면 넓힌다)
CHAPTER_TITLE_PTS = (20, 19, 18, 17, 16)   # 장 이름 글자 크기: 한 줄에 안 들어가면 조금씩 줄인다


def _roman(number: int) -> str:
    """장 번호. 10까지는 한 글자짜리(Ⅰ~Ⅹ), 그 뒤는 글꼴에 없을 수 있어 로마자로 쓴다(XI, XII …)."""
    if number <= len(ROMAN):
        return ROMAN[number - 1]
    out = ""
    for value, sign in ((400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        out += sign * (number // value)
        number %= value
    return out


def _chapter_no_width(num: str) -> int:
    """장 번호 칸 너비. 굵은 명조 로마자의 폭(I 0.4em, 나머지 0.8em)에 칸 좌우 여백을 더해 한 줄에 들게 한다."""
    need = sum(0.4 if ch == "I" else 0.8 for ch in num) if len(num) > 1 else 0
    return int(max(CHAPTER_NO_EM, need + 0.3) * CHAPTER_PT * 100)


def _chapter_title_pt(bd: Builder, title: str, chapter_no: int) -> int | None:
    """장 이름이 장 상자에 한 줄로 들어가는 글자 크기. 어떤 크기로도 안 들어가면(문장이 통째로 온 것) None."""
    look = bd.look
    spaced = " ".join(title) if len(title) <= 3 else title
    room = look.text_width - _chapter_no_width(_roman(chapter_no)) - 567 - 567 - 425
    need = text_width_em(spaced, look.title_font)
    return next((pt for pt in CHAPTER_TITLE_PTS if need * pt * 100 <= room), None)


def _chapter_head(bd: Builder, chapter_no: int, title: str, title_pt: int = CHAPTER_TITLE_PTS[0]) -> None:
    """계획안 장 머리: [Ⅰ](파란 칸, 흰 굵은 명조 숫자) 틈 [목 적](아주 옅은 파랑 칸). 둘 다 가는 검은 테두리."""
    look = bd.look
    pt = CHAPTER_PT
    num = _roman(chapter_no)
    w_num, w_gap = _chapter_no_width(num), 567
    # 명조: 헤드라인 글꼴의 Ⅰ Ⅱ 는 막대처럼 보인다
    cid_num = bd.styles.char(look.body_font, pt, bold=True, color="#FFFFFF")
    cid_title = bd.styles.char(look.title_font, title_pt)
    spaced = " ".join(title) if len(title) <= 3 else title
    line = ("SOLID", 0.12, "#000000")
    bd.space_after_float(1400)
    bd.box([(num, w_num, CHAPTER_NO_FILL, cid_num, "CENTER"),
            ("", w_gap, None, cid_title, "CENTER"),
            (spaced, look.text_width - w_num - w_gap, CHAPTER_FILL, cid_title, "LEFT")],
           height=2950,
           borders=[(line, line, line, line), (None, None, None, None), (line, line, line, line)],
           prev=1400 if bd.paragraphs else 0, next_=500)


def _section_head(bd: Builder, section_no: int, title: str) -> None:
    """계획안 절 머리: [1](짙은 남색 칸, 흰 굵은 숫자) 옆에 절 이름, 그 아래 밑줄(글 폭의 4할 이상)."""
    look = bd.look
    pt = 17
    w_num = int(2.18 * pt * 100)
    w_title = max(int(look.text_width * 0.38), int((text_width_em(title, look.title_font) + 2) * pt * 100))
    w_title = min(w_title, look.text_width - w_num)
    cid_num = bd.styles.char(look.title_font, pt, bold=True, color="#FFFFFF", shadow=True)
    cid_title = bd.styles.char(look.title_font, pt)
    bd.space_after_float(900)
    bd.box([(str(section_no), w_num, SECTION_NO_FILL, cid_num, "CENTER"), (title, w_title, None, cid_title, "LEFT")],
           height=int(pt * 100 * 1.6),
           borders=[(None, None, None, None), (None, None, None, ("SOLID", 0.4, "#333333"))],
           prev=900 if bd.paragraphs else 0, next_=300, pad=850)


def _render_blocks(bd: Builder, blocks: list[dict]) -> None:
    if bd.look is LOOKS["document"]:
        from mcp_server.document_style import render_blocks
        return render_blocks(bd, blocks)
    look = bd.look
    # 이름표의 폭을 맞춘다('일    시:').
    label_w = _label_widths(blocks, look.body_font, 4.0)
    detail = _detail_items(blocks)
    chapter_no = 0
    section_no = 0
    last_item_level = 0
    stripped = 0

    def plan_marker(level: int, i: int) -> str:
        return DETAIL_BULLET if detail[i] and level == 1 else PLAN_BULLETS[level]
    for i, b in enumerate(blocks):
        kind = b["type"]
        if kind == "pagebreak":
            bd.page_break()
            continue
        if kind == "blank":
            bd.paragraph([("", bd.ch())], bd.styles.para(line=look.line))
            continue
        if kind == "chapter":
            title = _plain(b["text"]).strip()
            title_pt = _chapter_title_pt(bd, title, chapter_no + 1)
            if title_pt is None:
                # 장 이름 자리에 문장이 통째로 왔다(상자 밖으로 넘친다): 장으로 세지 않고 본문 문단으로
                bd.warnings.append(f"{i + 1}번째 블록: 장 이름이 너무 길어 장 머리 대신 본문 문단으로 넣었습니다.")
                bd.space_after_float(600)
                bd.paragraph([(title, bd.ch())],
                             bd.styles.para(align="JUSTIFY", line=look.line, prev=600, next_=200,
                                            left=int(look.level_base_em * bd.em()) if chapter_no else 0))
                continue
            chapter_no += 1
            section_no = 0
            last_item_level = 0
            _chapter_head(bd, chapter_no, title, title_pt)
            continue
        if kind == "section":
            section_no += 1
            last_item_level = 0
            title = _plain(b["text"]).strip()
            _section_head(bd, section_no, title)
            continue
        if kind == "item":
            level = b["level"]
            if level > last_item_level + 1:
                bd.warnings.append(f"{i + 1}번째 블록: 단계가 {last_item_level}에서 {level}로 건너뛰어 {last_item_level + 1}로 맞췄습니다.")
                level = last_item_level + 1
            last_item_level = level
            text = b["text"]
            new = LEADING_MARKER_RE.sub("", text, count=1)
            if new != text and b["marker"] is None:
                stripped += 1
                text = new
            if b["marker"] is not None:
                marker = b["marker"].strip()
            else:
                marker = plan_marker(level, i)
            bd.item(text.strip(), level, marker, b.get("label"), label_w[i], shift=1 if detail[i] else 0)
            continue
        if kind == "note":
            level = b["level"] or max(last_item_level, 1)
            em = bd.em()
            start = look.level_base_em + (level - 1 + (1 if detail[i] else 0)) * look.level_step_em
            if last_item_level:     # 앞 항목의 글 시작 자리에 ※를 맞춘다
                mark_em = bullet_lead(plan_marker(level, i), look.body_font)[1]
                start += mark_em * look.ratio / 100
            lead = "※ "
            text = LEADING_MARKER_RE.sub("", b["text"], count=1).strip() if b["text"].lstrip().startswith("※") else b["text"].strip()
            pt = look.body_pt - 1
            normal, bold = bd.ch(pt=pt), bd.ch(pt=pt, bold=True)
            lead_w = int(text_width_em(lead, look.body_font) * pt * look.ratio)
            bd.paragraph([(lead, normal)] + _runs_from_text(text, normal, bold),
                         bd.styles.para(left=int(start * em), intent=-lead_w, line=look.line))
            continue
        if kind == "text":
            size = {"small": -1, "normal": 0, "large": 2, "xlarge": 5}[b["size"]]
            pt = look.body_pt + size
            normal, bold = bd.ch(pt=pt, bold=b["bold"]), bd.ch(pt=pt, bold=True)
            # 계획안 장 안의 문단은 ❍ 글머리와 같은 곳에서 시작한다
            left = int(look.level_base_em * bd.em()) if (
                    chapter_no and b["align"] in ("left", "justify")) else 0
            parts = b["text"].split("\n") or [""]
            # 표 바로 아래 가운데·오른쪽 줄(날짜·서명)은 표에 붙지 않게 띄운다
            prev = 500 if (b["align"] in ("center", "right") and i and blocks[i - 1]["type"] == "table") else 0
            for k, part in enumerate(parts):
                bd.paragraph(_runs_from_text(part, normal, bold),
                             bd.styles.para(align=b["align"].upper(), left=left, line=look.line,
                                            prev=prev if k == 0 else 0,
                                            word_break=b["align"] in ("center", "right")))
            continue
        if kind == "box":
            lines = b["text"].split("\n")
            while lines and not lines[-1].strip():
                lines.pop()
            if not lines:
                continue
            if len(lines) == 1:
                cell = {"text": lines[0].strip(), "colspan": 1, "rowspan": 1, "bold": True, "align": "center", "fill": LABEL_FILL}
            else:
                first = lines[0].strip()
                head = first if first.startswith("**") else f"**{first}**"
                cell = {"text": "\n".join([head] + lines[1:]), "colspan": 1, "rowspan": 1, "bold": False,
                        "align": "left", "fill": LABEL_FILL}
            bd.table([], [[cell]], None, None,
                     indent_em=look.level_base_em if chapter_no else 0.0)
            continue
        if kind == "table":
            indent = 0.0
            if last_item_level or chapter_no:
                indent = look.level_base_em      # 계획안 표는 단계와 관계없이 글머리 자리에서 시작
            bd.table(b["head"], b["rows"], b["widths"], b["caption"], indent_em=min(indent, 4.0))
            continue
    if stripped:
        bd.warnings.append(f"항목 {stripped}개에 직접 쓴 번호·글머리표를 지웠습니다(서버가 자동으로 붙임).")


def _append_end_mark(bd: Builder) -> None:
    """마지막 글 문단 끝에 두 칸 띄우고 '끝.'. 마지막이 표면 표 아래 왼쪽에 '끝.'."""
    if not bd.paragraphs:
        return
    last = bd.paragraphs[-1]
    if last.find(f".//{HP}tbl") is not None:
        bd.paragraph([("끝.", bd.ch())], bd.styles.para(align="LEFT", line=bd.look.line))
        return
    runs = last.findall(HP + "run")
    cid = runs[-1].get("charPrIDRef") if runs else str(bd.ch())
    run = _sub(last, "run", charPrIDRef=cid)
    _sub(run, "t").text = "  끝."


def _attachment_lines(bd: Builder, names: list[str], end_mark: bool) -> None:
    look = bd.look
    head = "붙임  "
    head_em = text_width_em(head, look.body_font)
    normal = bd.ch(bold=True)      # 계획안 붙임 줄은 굵게(본문과 갈라 보이게)
    gap = 1200
    lines = [_attachment_line(n) for n in names]
    bd.space_after_float(gap)
    for i, line in enumerate(lines):
        tail = "  끝." if end_mark and i == len(lines) - 1 else ""
        if len(lines) == 1:
            bd.paragraph([(head, normal), (line + tail, normal)],
                         bd.styles.para(intent=-bd.text_em(head_em), line=look.line, prev=gap))
            continue
        num = f"{i + 1}. "
        num_em = text_width_em(num, look.body_font)
        if i == 0:
            bd.paragraph([(head, normal), (num + line + tail, normal)],
                         bd.styles.para(intent=-bd.text_em(head_em + num_em), line=look.line, prev=gap))
        else:
            bd.paragraph([(num + line + tail, normal)],
                         bd.styles.para(left=bd.text_em(head_em), intent=-bd.text_em(num_em), line=look.line))


TITLE_SPACING = -6      # 제목 자간(%)
TITLE_TOP_GAP = 1400    # 계획안 첫 쪽: 제목 띠 위 띄움(5mm)
ATTACH_TITLE_PT = 17    # 붙임 쪽 서식 제목 글자 크기
FILL_IN_ROW_H = 2500    # 받아 적는 표(서명부)의 한 줄 높이(약 9mm)
FLOAT_MIN_H = 25000     # 이보다 높은(약 9cm, 쪽의 3분의 1) 표는 쪽에서 나뉠 수 있게 띄운다
PHOTO_FLOAT_MIN_H = 60000   # 사진 표는 쪽 글 높이(약 75000)에 가까울 때만 띄운다
FLOAT_GAP = 850        # 띄운 표와 그 아래 글 사이(3mm)
TABLE_GAP = 800        # 표 바로 다음 표(또는 표 제목)와 앞 표 사이


def _title_pt(title: str, look: Look, base: float, least: float = 18) -> float:
    """제목 상자 글자 크기: base(자간 -6%)로 한 줄에 안 들어가면 least까지 줄인다.
    least로도 안 들어갈 만큼 길면 base 그대로 두 줄로 쓴다(작은 글자 두 줄보다 낫다)."""
    per_pt = (text_width_em(title, look.title_font) + len(title) * TITLE_SPACING / 100) * 100
    if per_pt <= 0:
        return base
    fit = int((look.text_width - 2 * 425) / per_pt)
    return base if fit < least else min(base, fit)


def build_section(params: dict[str, Any]) -> tuple[bytes, bytes, dict[str, Any]]:
    """(header.xml, section0.xml, 보고). params는 validate_params를 거친 값."""
    document = params.get("kind") == "document"
    look = LOOKS["document" if document else "plan"]
    styles = StyleSheet(BASE_CONTENTS / "header.xml")
    styles.nonlatin_break = "KEEP_WORD"      # 글자 단위 줄 나눔
    bd = Builder(look, styles)

    # ---- 머리 ----
    if params["title"]:
        if document:
            from mcp_server.document_style import render_title
            render_title(bd, params["title"])
        else:
            pt = _title_pt(params["title"], look, 22)
            bd.title_bar(params["title"], styles.char(look.title_font, pt, spacing=TITLE_SPACING), pt,
                         top=TITLE_TOP_GAP)
    if params["org"]:
        bd.paragraph([(params["org"], bd.ch())],
                     styles.para(align="RIGHT", line=look.line, next_=600))

    # 가운데·오른쪽 맺음 글이 본문 끝에 있으면 붙임 줄은 그 앞에 둔다.
    blocks = params["blocks"]
    cut = len(blocks)
    if params["attachments"]:
        while cut > 0 and (blocks[cut - 1]["type"] == "blank" or (
                blocks[cut - 1]["type"] == "text" and blocks[cut - 1]["align"] in ("center", "right"))):
            cut -= 1
        if cut == 0 or not any(b["type"] == "text" for b in blocks[cut:]):
            cut = len(blocks)

    body_start = len(bd.paragraphs)
    _render_blocks(bd, blocks[:cut])
    if len(bd.paragraphs) == body_start:
        raise ComposeError("본문이 비어 있습니다.")

    names = [a["name"] for a in params["attachments"]]
    if names:
        _attachment_lines(bd, names, params["end_mark"])
    elif params["end_mark"]:
        _append_end_mark(bd)
    if cut < len(blocks):
        _render_blocks(bd, blocks[cut:])

    # ---- 붙임 쪽 ----
    pages = 0
    for n, att in enumerate(params["attachments"], start=1):
        if not att["blocks"]:
            continue
        pages += 1
        bd.page_break()
        # 첫 줄: '[붙임 1] 회의 안건지'(왼쪽, 굵게). 그 아래 서식 제목(가운데, 크게) → 내용
        tag = "[붙임]" if len(params["attachments"]) == 1 else f"[붙임 {n}]"   # 본문 붙임 줄 번호와 같게
        name = COPIES_RE.sub("", att["name"]).strip()
        att_blocks = att["blocks"]
        head = att_blocks[0]
        first = re.sub(r"\s", "", _plain(str(head.get("text") or "")))
        named = bool(first) and re.sub(r"\s", "", name) in first
        title = None
        if head["type"] == "text" and "\n" not in head["text"] and 0 < len(first) <= 40 and (
                named or (head["align"] == "center" and (head["bold"] or head["size"] in ("large", "xlarge")))):
            # 첫 블록이 서식 제목(이름을 다시 쓴 짧은 문단, 가운데 굵은 한 줄)이면 그 글을 제목으로 쓴다
            title, att_blocks = _plain(head["text"]).strip(), att_blocks[1:]
        elif head["type"] == "table" and not head["head"] and not any(
                PHOTO_RE.search(c["text"] or "") for row in head["rows"] for c in row):
            # 제목 없이 바로 서식 표(머리행 없는 [이름 | 값] 표)면 붙임 이름을 제목으로.
            # 일정표·명단(머리행 있는 표)·사진 표·글로 시작하는 붙임은 첫 줄 이름만으로 충분하다
            title = name
        lead = att_blocks[0] if att_blocks else None
        if lead is not None and lead["type"] == "table" and lead.get("caption"):
            # 첫 표의 제목이 붙임 이름(또는 서식 제목)과 같으면 두 번 찍지 않는다: 가운데 서식 제목 하나로
            cap = re.sub(r"\s", "", _plain(lead["caption"]))
            known = [re.sub(r"\s", "", t) for t in (name, title or "") if t]
            if cap and any(cap in k or k in cap for k in known if k):
                title = title or _plain(lead["caption"]).strip()
                att_blocks = [{**lead, "caption": None}] + att_blocks[1:]
        bd.paragraph([(f"{tag} {name}", bd.ch(bold=True))],
                     styles.para(align="LEFT", line=look.line, next_=0 if title else 300, keep_next=True))
        if title:
            spaced = bool(att_blocks) and att_blocks[0]["type"] == "blank"
            bd.paragraph([(title, bd.ch(pt=ATTACH_TITLE_PT, bold=True))],
                         styles.para(align="CENTER", prev=100, next_=0 if spaced else 600, line=look.line,
                                     keep_next=True, word_break=True))
        _render_blocks(bd, att_blocks)

    section = _section_xml(bd, look)
    report = {
        "paragraphs": len(bd.paragraphs),
        "tables": sum(1 for p in bd.paragraphs for _ in p.iter(HP + "tbl")),
        "attachment_pages": pages,
        "warnings": bd.warnings,
    }
    return styles.to_bytes(), section, report


def _section_xml(bd: Builder, look: Look) -> bytes:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=True)
    tree = etree.parse(str(BASE_CONTENTS / "section0.xml"), parser)
    root = tree.getroot()
    first = root.find(HP + "p")
    sec_run = first.find(HP + "run")
    for p in list(root):
        root.remove(p)
    left, right, top, bottom = look.margins_mm
    margin = sec_run.find(f".//{HP}pagePr/{HP}margin")
    margin.set("left", str(int(left * MM)))
    margin.set("right", str(int(right * MM)))
    margin.set("top", str(int(top * MM)))
    margin.set("bottom", str(int(bottom * MM)))
    margin.set("header", str(int(look.header_mm * MM)))
    margin.set("footer", str(int(look.footer_mm * MM)))
    sec_run.set("charPrIDRef", "0")
    if look.page_number:
        ctrl = _sub(sec_run, "ctrl")
        _sub(ctrl, "pageNum", pos="BOTTOM_CENTER", formatType="DIGIT", sideChar="-")
    head = bd.paragraphs[0]
    head.insert(0, sec_run)
    for p in bd.paragraphs:
        root.append(p)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")

