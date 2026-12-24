"""고치기 입력을 기존 링크 형식으로 합치고 문서의 실제 공백에 맞춘다.

검증: py -3 tests/test_edit_changes.py; py -3 tests/test_security.py
"""

from __future__ import annotations

import re
from typing import Any

from mcp_server.tools import ToolError

from hwpx_labels import BLANK_PREFIX
from hwpx_fields import SLOT_PREFIX  # noqa: E402  (tools가 scripts/를 sys.path에 넣는다)
from name_clock import check_time  # noqa: E402

MAX_SLOT_VALUES = 500
MAX_TEXT_VALUE_CHARS = 5000
MAX_TOTAL_INPUT_CHARS = 200_000
SLOT_KEY_RE = re.compile(r"^(p:\d{1,6}|cell:\d{1,4}:\d{1,4}:\d{1,4}(:0)?|" + BLANK_PREFIX + r"\d{1,6}:\d{1,3}|" + SLOT_PREFIX + r"\S.*)$")
WHITESPACE_RE = re.compile(r"([\s\u3000]+)")
EDIT_GUIDANCE = ("read_hwpx(format=plain)에 나온 글을 그대로 옛 글로 쓰거나 "
                 "slots_hwpx의 자리로 slot_changes를 쓰세요")


def _text(value: Any, label: str, limit: int = MAX_TEXT_VALUE_CHARS) -> str:
    if not isinstance(value, str):
        raise ToolError(f"{label}: 문자열이어야 합니다.")
    if len(value) > limit:
        raise ToolError(f"{label}: 너무 깁니다({len(value)} > {limit}).")
    return value


def _str_map(values: Any, label: str) -> dict[str, str]:
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ToolError(f"{label}: 객체(JSON object)여야 합니다.")
    if len(values) > MAX_SLOT_VALUES:
        raise ToolError(f"{label}: 항목이 너무 많습니다({len(values)} > {MAX_SLOT_VALUES}).")
    return {_text(k, f"{label} 키", 200): _text(v, f"{label}[{k}]") for k, v in values.items()}


def _merge_changes(values: dict[str, str], changes: Any, label: str, key: str, value: str) -> dict[str, str]:
    if changes is None:
        return values
    if not isinstance(changes, list):
        raise ToolError(f"{label}: 배열(JSON array)이어야 합니다.")
    if len(values) + len(changes) > MAX_SLOT_VALUES:
        raise ToolError(f"{label}: 항목이 너무 많습니다(상한 {MAX_SLOT_VALUES}).")
    for item in changes:
        if not isinstance(item, dict) or key not in item or value not in item:
            raise ToolError(f"{label}: 각 항목에 {key}·{value}가 있어야 합니다.")
        old = _text(item[key], f"{label}.{key}", 200)
        new = _text(item[value], f"{label}.{value}")
        if old in values:
            raise ToolError(f"{label}: 같은 키가 중복되었습니다: {old[:40]!r}")
        values[old] = new
    return values


def _field_changes(fields: Any) -> list[dict[str, Any]] | None:
    """빈칸(누름틀·이름표 옆 칸) 채우기 [{name, text}](또는 {이름: 글}) → 자리 고치기 목록."""
    if fields is None:
        return None
    if isinstance(fields, dict):
        fields = [{"name": name, "text": text} for name, text in fields.items()]
    if not isinstance(fields, list):
        raise ToolError("fields: 배열(JSON array)이어야 합니다.")
    out = []
    for item in fields:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or "text" not in item:
            raise ToolError("fields: 각 항목에 name·text가 있어야 합니다.")
        name = " ".join(item["name"].split())
        if not name:
            raise ToolError("fields: 빈칸 이름(name)이 비었습니다.")
        out.append({"slot": SLOT_PREFIX + name, "text": item["text"]})
    return out


def edit_request(raw: dict[str, Any]) -> dict[str, Any]:
    """도구의 배열·객체 또는 옛 링크 입력 → {s, r, o}. 빈칸 채우기는 s에 'field:<이름>'으로 담는다. 합친 뒤에도 기존 상한을 지킨다."""
    slots = _merge_changes(_str_map(raw.get("s"), "slot_values"), raw.get("slot_changes"),
                           "slot_changes", "slot", "text")
    slots = _merge_changes(slots, _field_changes(raw.get("fields")), "fields", "slot", "text")
    repl = _merge_changes(_str_map(raw.get("r"), "replacements"), raw.get("changes"), "changes", "old", "new")
    for key in slots:
        if not SLOT_KEY_RE.fullmatch(key):
            raise ToolError(f"슬롯 키 형식 오류: {key[:40]!r} (예: p:12, cell:0:2:1)")
    if not slots and not repl:
        raise ToolError("changes·fields·slot_changes·replacements·slot_values 중 하나는 비어 있지 않아야 합니다.")
    total = sum(len(k) + len(v) for values in (slots, repl) for k, v in values.items())
    if total > MAX_TOTAL_INPUT_CHARS:
        raise ToolError(f"넣을 글 전체가 너무 깁니다({total} > {MAX_TOTAL_INPUT_CHARS}자).")
    return {"s": slots, "r": repl, "o": bool(raw.get("o", False))}


def resolve_replacements(doc_text: str, replacements: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """정확한 글 우선, 없으면 공백 덩어리만 느슨하게 찾아 첫 실제 글을 키로 쓴다."""
    resolved = {}
    missing = []
    for old, new in replacements.items():
        check_time()
        actual = old
        if old not in doc_text:
            parts = WHITESPACE_RE.split(old)
            # 소유 수량자로 공백 역추적을 막는다. 선두 공백도 한 덩어리당 한 번만 시작한다.
            # 나머지는 이스케이프한 리터럴뿐이며 옛 글은 최대 200자: 문서 길이에 선형이다.
            pattern = "".join(r"[\s\u3000]*+" if i % 2 else re.escape(part) for i, part in enumerate(parts))
            if parts[0] == "":
                pattern = r"(?<![\s\u3000])" + pattern
            match = re.search(pattern, doc_text)
            if match:
                actual = match.group(0)
            elif len(missing) < 10:
                missing.append(old[:40])
        if actual in resolved:
            raise ToolError(f"공백을 맞춘 옛 글 키가 중복되었습니다: {actual[:40]!r}")
        resolved[actual] = new
    return resolved, missing


def not_found_note(missing: list[str]) -> str:
    return "못 찾은 옛 글: " + (", ".join(repr(old) for old in missing) or "없음") + ". " + EDIT_GUIDANCE
