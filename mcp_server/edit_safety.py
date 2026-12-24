"""치환할 날짜 칸·뒤따른 단위를 정리하고 새로 생긴 단위 겹침을 경고한다.

검증: .venv/Scripts/python.exe tests/test_round2.py
"""

from __future__ import annotations

from collections import Counter
import re

from mcp_server import tools  # noqa: F401  (scripts/를 sys.path에 넣는다)
from name_clock import check_time  # noqa: E402

DATE_PLACEHOLDER = "[작성 일자]"
DATE_VALUE_RE = re.compile(r"(?:\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.|"
                           r"(?:\d{4}년\s*)?\d{1,2}월\s*\d{1,2}일)")
UNIT_END_RE = re.compile(r"\d+(일|월|년|시|분)$")
# 이어진 숫자는 첫 글자에서만 찾기 시작한다(같은 곳을 찾는다. 긴 숫자 줄에서 시간이 길이의 제곱이 되지 않게)
DOUBLED_UNIT_RE = re.compile(r"(?<!\d)\d++(일|월|년|시|분)\1")
DOUBLED_UNITS = ("일일", "월월", "년년", "시시", "분분")
MAX_UNIT_NOTES = 10


def unit_replacements(text: str, replacements: dict[str, str]) -> dict[str, str]:
    """단위를 포함한 옛 글을 먼저 바꾸고, 단위 없는 나머지 자리도 바꾼다."""
    out = {}
    for old, new in replacements.items():
        match = UNIT_END_RE.search(new)
        extended = old + match[1] if match else old
        if match and extended in text:
            out[extended] = replacements.get(extended, new)
            if text.count(old) == text.count(extended):
                continue  # 단위가 다른 run에 있어도 짧은 옛 글이 먼저 바뀌지 않게 한다.
        out[old] = new
    return out


def budget_replacements(text: str, replacements: dict[str, str]) -> dict[str, str]:
    """독립된 작성 일자 칸에 규격 날짜를 채울 때만 짧은 자리표시 길이를 예산으로 쓰지 않는다."""
    date = replacements.get(DATE_PLACEHOLDER, "")
    standalone = sum(line.strip() == DATE_PLACEHOLDER for line in text.splitlines())
    if standalone and standalone == text.count(DATE_PLACEHOLDER) and DATE_VALUE_RE.fullmatch(date):
        return {old: new for old, new in replacements.items() if old != DATE_PLACEHOLDER}
    return replacements


def date_budget_profile(reference: dict, output: dict) -> dict:
    """표 밖의 작성 일자 한 줄을 규격 날짜로 채운 경우만 비교 예산에 반영한다."""
    current = {slot["key"]: slot for slot in output["slots"]}
    slots = []
    for slot in reference["slots"]:
        after = current.get(slot["key"], {})
        if (slot["kind"] == "paragraph" and not slot.get("meta", {}).get("inside_cell")
                and slot["text_preview"] == DATE_PLACEHOLDER
                and DATE_VALUE_RE.fullmatch(after.get("text_preview", ""))):
            slot = {**slot, "max_chars": max(slot["max_chars"], after["text_len_nospace"])}
        slots.append(slot)
    return {**reference, "slots": slots}


def _doubled_units(text: str) -> Counter[str]:
    """겹친 단위('3일일')와 그 수. 겹친 문단은 같은 줄이 여러 번 나오므로 같은 줄은 한 번만 훑고 수를 곱한다."""
    found: Counter[str] = Counter()
    for line, times in Counter(text.splitlines()).items():
        check_time()
        if any(pair in line for pair in DOUBLED_UNITS):
            for match in DOUBLED_UNIT_RE.finditer(line):
                found[match[0]] += times
    return found


def unit_warnings(original: str, output: str) -> list[str]:
    """원본에 이미 있던 같은 겹침 횟수는 허용한다. 다른 글은 고치지 않는다."""
    return [f"겹친 단위: {text}" for text in _doubled_units(output) - _doubled_units(original)][:MAX_UNIT_NOTES]
