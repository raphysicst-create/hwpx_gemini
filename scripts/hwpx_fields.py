#!/usr/bin/env python3
"""누름틀(이름이나 안내문이 붙은 빈칸) 찾기와 채우기. 이름표 옆 빈칸(hwpx_labels)의 목록·예산도 함께 낸다.

누름틀은 <hp:fieldBegin type="CLICK_HERE" name="제목">과 짝이 되는 <hp:fieldEnd> 사이의 글이다.
이름이 없으면 안내문("제목을 입력하세요")을 이름으로 쓴다. 이름이 겹치면 '이름#1', '이름#2'로 하나씩 가리킨다.
한글은 채우지 않은 누름틀(dirty="0")의 안내문을 흐리게만 보이고 인쇄하지 않는다. 채우면 dirty="1"로 바꾸고,
안내문에 걸린 글자 모양(빨간 기울임) 대신 누름틀 앞 글의 모양을 쓴다.

검증: python tests/test_fields.py
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from hwpx_labels import SEAL_RE, Blank, LabelIndex, collect_blanks, read_line
from hwpx_slots import _all_text, _normalized_len, _preview, squeeze
from page_guard import (
    BlankRoom,
    _cell_lines,
    _char_heights_by_id,
    _estimated_cell_capacity,
    _first_run_char_height,
)
from name_clock import check_time

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
SLOT_PREFIX = "field:"                 # 고치기 목록("s")에서 누름틀을 가리키는 키의 머리
MAX_LABEL_CHARS = 150
MAX_NAMES_IN_ERROR = 40
MAX_FIELD_GROWTH = 200_000              # 누름틀을 채워 늘어날 글자 수 상한(글 바꾸기 changes의 상한과 같다)
LINE_BREAK_SIZE = 20                    # 줄바꿈 하나는 요소(hp:lineBreak) 하나가 되므로 이만큼으로 센다
DIRECTION_RE = re.compile(r"Direction:wstring:(\d{1,6}):")


def _text_with_breaks(node: etree._Element) -> str:
    return (node.text or "") + "".join(
        ("\n" if child.tag == HP + "lineBreak" else "".join(child.itertext())) + (child.tail or "") for child in node)


@dataclass(eq=False)
class Field:
    label: str                         # 이름, 없으면 안내문
    named: bool                        # name 속성이 있는가
    guide: str
    begin: etree._Element
    home: etree._Element | None        # 누름틀이 든 문단의 부모. 끝도 같은 곳에 있어야 채울 수 있다
    nodes: list[etree._Element] = field(default_factory=list)      # 시작과 끝 사이의 hp:t
    problem: str | None = "끝 표시가 없는 누름틀"
    key: str = ""

    @property
    def text(self) -> str:
        return "".join(map(_text_with_breaks, self.nodes))

    @property
    def filled(self) -> bool:
        text = squeeze(self.text)
        return bool(text) and (self.begin.get("dirty") == "1" or text != squeeze(self.guide))


def _guide(begin: etree._Element) -> str:
    command = ""
    for param in begin.iter(HP + "stringParam"):
        if param.get("name") == "Direction":
            return param.text or ""
        if param.get("name") == "Command":
            command = param.text or ""
    match = DIRECTION_RE.search(command)
    if not match:
        return ""
    raw = command[match.end():].encode("utf-16-le", "replace")      # 길이는 UTF-16 글자 수로 적혀 있다
    return raw[:2 * int(match[1])].decode("utf-16-le", "ignore")


def _ancestor(element: etree._Element, name: str) -> etree._Element | None:
    return next(element.iterancestors(HP + name), None)


def _home(element: etree._Element) -> etree._Element | None:
    paragraph = _ancestor(element, "p")
    return None if paragraph is None else paragraph.getparent()


def collect_fields(root: etree._Element) -> list[Field]:
    """문서 순서대로 모든 누름틀. 누름틀은 겹치지 않으므로 열린 것은 늘 하나만 본다(문서 길이에 비례)."""
    found: list[Field] = []
    current: Field | None = None
    outer: set[etree._Element] = set()          # 지금 누름틀에서 본 hp:t. 그 안에 또 든 hp:t는 바깥 글에 이미 들어 있다
    for element in root.iter(HP + "fieldBegin", HP + "fieldEnd", HP + "t"):
        check_time()
        if element.tag == HP + "fieldBegin":
            if (element.get("type") or "").upper() != "CLICK_HERE":
                continue
            if current is not None:
                current.nodes = []
            name = " ".join((element.get("name") or "").split())
            guide = " ".join(_guide(element).split())
            current = Field((name or guide or "누름틀")[:MAX_LABEL_CHARS], bool(name), guide, element, _home(element))
            found.append(current)
            outer = set()
        elif current is None:
            continue
        elif element.tag == HP + "t":
            if not outer or _ancestor(element, "t") not in outer:
                current.nodes.append(element)
            outer.add(element)
        elif element.get("beginIDRef") == current.begin.get("id"):
            current.problem = None
            if (_home(element) is not current.home or element.getparent() is current.begin.getparent()
                    or any(_home(node) is not current.home for node in current.nodes)):
                current.problem = "안에 표·상자가 들었거나 짜임이 달라 채울 수 없는 누름틀"
                current.nodes = []
            current = None
    if current is not None:
        current.nodes = []
    totals: dict[str, int] = {}
    for item in found:
        totals[squeeze(item.label)] = totals.get(squeeze(item.label), 0) + 1
    seen: dict[str, int] = {}
    for item in found:
        label = squeeze(item.label)
        seen[label] = seen.get(label, 0) + 1
        item.key = item.label if totals[label] == 1 else f"{item.label}#{seen[label]}"
    return found


def resolve_fields(fields: list[Field], values: dict[str, str]) -> list[tuple[Field, str]]:
    """이름 → 글을 실제 누름틀과 짝짓는다. 같은 이름이 여럿이면 모두 채운다(안내문만 같은 것은 하나씩 가리키게 한다)."""
    by_key = {squeeze(item.key): item for item in fields}
    by_label: dict[str, list[Field]] = {}
    for item in fields:
        by_label.setdefault(squeeze(item.label), []).append(item)
    chosen: dict[int, tuple[Field, str]] = {}
    missing: list[str] = []
    for name, text in values.items():
        key = squeeze(name)
        targets = [by_key[key]] if key in by_key else by_label.get(key, [])
        if not targets:
            missing.append(name)
            continue
        if len(targets) > 1 and not all(item.named for item in targets):
            raise SystemExit(f"안내문이 같은 누름틀이 {len(targets)}개입니다: {name[:40]!r}. "
                             f"{targets[0].key!r}부터 {targets[-1].key!r}까지 번호를 붙여 하나씩 고르세요")
        for item in targets:
            check_time()
            if item.problem:
                raise SystemExit(f"{item.problem}: {item.key[:40]!r}")
            if id(item) in chosen:
                raise SystemExit(f"같은 누름틀을 두 번 채우려 합니다: {item.key[:40]!r}")
            chosen[id(item)] = (item, text)
    if missing:
        raise SystemExit(_missing_names(missing, [item.key for item in fields]))
    growth = 0                                  # 이름이 같으면 글이 모두에 복사된다
    for item, text in chosen.values():
        check_time()
        growth += max(len(text) - len(item.text), 0) + LINE_BREAK_SIZE * (text.count("\n") + text.count("\r"))
    if growth > MAX_FIELD_GROWTH:
        raise SystemExit(f"누름틀 {len(chosen)}개를 채우면 글이 너무 커집니다(약 {growth}자 늘어남 > {MAX_FIELD_GROWTH}). 더 짧은 글을 넣으세요")
    return list(chosen.values())


def _missing_names(missing: list[str], known: list[str]) -> str:
    names = ", ".join(repr(name[:40]) for name in known[:MAX_NAMES_IN_ERROR])
    return (f"없는 빈칸 이름: {', '.join(repr(name[:40]) for name in missing[:10])}. "
            + (f"이 문서의 빈칸: {names}. 이미 글이 든 칸은 changes로 바꾸세요" if names else
               "이 문서에는 누름틀이 없습니다(이름표가 붙은 빈칸도 없음)"))


def name_blanks(root: etree._Element, fields: list[Field]) -> list[Blank]:
    return collect_blanks(root, {squeeze(name) for item in fields for name in (item.key, item.label)})


def split_names(root: etree._Element, values: dict[str, str]) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """채울 이름들 → (누름틀 이름: 글, 이름표 빈칸의 자리 키: (이름, 글)). 누름틀이 먼저다."""
    fields = collect_fields(root)
    known = {squeeze(name) for item in fields for name in (item.key, item.label)}
    if all(squeeze(name) in known for name in values):
        return values, {}
    blanks = name_blanks(root, fields)
    index = LabelIndex(blanks)
    in_fields: dict[str, str] = {}
    slots: dict[str, tuple[str, str]] = {}
    missing = []
    for name, text in values.items():
        check_time()
        if squeeze(name) in known:
            in_fields[name] = text
            continue
        blank = index.find(name)
        if blank is None:
            missing.append(name)
        elif blank.slot in slots:
            raise SystemExit(f"같은 빈칸을 두 번 채우려 합니다: {blank.name[:40]!r}")
        else:
            slots[blank.slot] = (blank.name, text)
    if missing:
        raise SystemExit(_missing_names(missing, [item.key for item in fields] + [blank.name for blank in blanks if not blank.filled]))
    return in_fields, slots


def fill_field(item: Field, text: str) -> bool:
    """누름틀 안의 글만 바꾼다. 줄바꿈은 문단을 늘리지 않고 hp:lineBreak로 넣는다. 빈칸에 빈 글이면 안내문을 남긴다(False)."""
    check_time()
    if not text.strip() and not item.filled:
        return False
    if item.nodes:
        target = item.nodes[0]
        for node in item.nodes:
            for child in list(node):
                node.remove(child)
            node.text = ""
    else:
        target = etree.Element(HP + "t")
        parent = item.begin.getparent()
        (parent if parent.tag == HP + "ctrl" else item.begin).addnext(target)
        item.nodes = [target]
    put_lines(target, text)
    return True


def put_lines(target: etree._Element, text: str) -> None:
    """hp:t에 글을 넣는다. 줄바꿈은 문단을 늘리지 않고 hp:lineBreak로 넣는다."""
    first, *rest = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    target.text = first
    for line in rest:
        etree.SubElement(target, HP + "lineBreak").tail = line


def snapshot(fields: list[Field]) -> list[tuple[Field, str, bool]]:
    """고치기 전 누름틀마다 (누름틀, 글, 채워져 있었는가)."""
    out = []
    for item in fields:
        check_time()
        out.append((item, item.text, item.filled))
    return out


def settle(before: list[tuple[Field, str, bool]], filled: list[Field]) -> None:
    """이번에 채웠거나(filled) 치환·자리 고치기로 글이 바뀐 누름틀에 '채움' 표시를 하고, 안내문이었던 글은 누름틀 앞 글의
    모양으로 바꾼다. 안내문과 똑같은 글로 채워도 채운 것이다."""
    direct = set(filled)
    texts: dict[etree._Element, int] = {}       # run → 바로 아래 hp:t의 수(누름틀 여럿이 든 run도 한 번만 센다)
    for item, old, was_filled in before:
        check_time()
        if item.problem or not item.text.strip() or (item.text == old and item not in direct):
            continue
        item.begin.set("dirty", "1")
        source = next(item.begin.iterancestors(HP + "run"), None)
        if was_filled or source is None or source.get("charPrIDRef") is None:
            continue
        for run, own in Counter(node.getparent() for node in item.nodes).items():
            if run is source:
                continue
            if run not in texts:
                texts[run] = len(run.findall(HP + "t"))
            if own == texts[run]:                    # 이 누름틀의 글만 든 run
                run.set("charPrIDRef", source.get("charPrIDRef"))


def cell_budget_errors(targets: list[tuple[Field, str]], header: etree._Element | None) -> list[str]:
    """표 칸 안 누름틀: 채운 뒤 칸 글이 칸 크기를 넘으면 알린다. 표 밖 누름틀은 글이 늘 자리이므로 길이를 막지 않는다."""
    heights = _char_heights_by_id(header)
    cells: dict[etree._Element, list[tuple[Field, str]]] = {}
    for item, text in targets:
        check_time()
        cell = _ancestor(item.begin, "tc")
        if cell is not None:
            cells.setdefault(cell, []).append((item, text))
    errors = []
    for cell, inside in cells.items():
        check_time()
        used = _normalized_len(_all_text(cell))
        after = used + sum(_normalized_len(text) - _normalized_len(item.text) for item, text in inside)
        limit = max(used, _estimated_cell_capacity(cell, _first_run_char_height(cell, heights)))
        if after > limit:
            names = ", ".join(repr(item.key[:40]) for item, _ in inside[:5])
            errors.append(f"누름틀 {names}이 든 칸의 글자 수 초과: max={limit}, input={after}")
    return errors


def _blank_room(blank: Blank, room: BlankRoom) -> int:
    """빈칸에 넣을 수 있는 글자 수(띄어쓰기 뺌)."""
    if blank.spot is None:
        used, total = room.cell(blank.element)
        return total
    hole = read_line(blank.element).text[blank.spot.start:blank.spot.end]
    cell = _ancestor(blank.element, "tc")
    used, total = room.cell(cell) if cell is not None else (_normalized_len(_all_text(blank.element)), room.line(blank.element))
    return max(total - used + _normalized_len(hole), 1)


def lines_over(cell: etree._Element, text: str, heights: dict[str, int]) -> str | None:
    """빈 칸에 여러 줄 글을 넣을 때 칸 높이를 넘으면 그 이유. 한 줄 글은 글자 수로만 본다."""
    if "\n" not in text:
        return None
    width, lines = _cell_lines(cell, _first_run_char_height(cell, heights))
    need = sum(max(-(-_normalized_len(line) // width), 1) for line in text.split("\n"))
    have = max(lines, len(cell.findall(HP + "subList/" + HP + "p")))
    return f"줄 수 초과: max={have}, input={need}" if need > have else None


def describe_blanks(root: etree._Element, header: etree._Element | None, limit: int) -> tuple[list[dict[str, Any]], int]:
    """AI에게 보여 줄 이름표 빈칸 목록(문서 순서)과 limit을 넘어 뺀 수."""
    room = BlankRoom(_char_heights_by_id(header))
    out = []
    blanks = [blank for blank in name_blanks(root, collect_fields(root)) if not blank.filled]
    for blank in blanks[:limit]:
        check_time()
        entry: dict[str, Any] = {"name": blank.name, "filled": False, "slot": blank.slot,
                                 "max_chars": _blank_room(blank, room)}
        if blank.shape:
            entry["shape"] = _preview(SEAL_RE.sub("", blank.shape), 40)
        out.append(entry)
    return out, len(blanks) - len(out)


def describe_fields(root: etree._Element, limit: int) -> tuple[list[dict[str, Any]], int]:
    """AI에게 보여 줄 누름틀 목록(문서 순서)과 limit을 넘어 뺀 수."""
    out = []
    fields = collect_fields(root)
    for item in fields[:limit]:
        check_time()
        entry: dict[str, Any] = {"name": item.key, "filled": item.filled}
        if item.named and item.guide and squeeze(item.guide) != squeeze(item.label):
            entry["guide"] = _preview(item.guide, 80)
        if item.filled:
            entry["text"] = _preview(item.text, 80)
        if item.problem:
            entry["blocked"] = item.problem
        out.append(entry)
    return out, len(fields) - len(out)
