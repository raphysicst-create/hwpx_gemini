"""읽기는 빈칸을 찾지 않고(답이 짧음), 빈칸 이름은 slots_hwpx가 주며, 아주 큰 문서에서는 멈추고 알리는지 보는 시험.

읽기 답의 고정값(READ_ANSWERS)은 이름 찾기가 없던 d833ba7 판이 같은 문서에 준 답의 길이와 SHA-256이다.
검증: python tests/test_blank_limits.py (네트워크 없음, 로컬 시험 서버만 사용)
"""

from helpers import call, check, finish, start_server

import base64  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import random  # noqa: E402
import time  # noqa: E402

from lxml import etree  # noqa: E402

from hwpx_samples import HP, b64, make_field, paragraph, rebuild, sections, text_of  # noqa: E402

import edit_hwpx  # noqa: E402
import hwpx_labels  # noqa: E402
from mcp_server.tools import ToolError, _call_script  # noqa: E402

SECTION = "Contents/section0.xml"
HINT_KEY = "to_fill_blanks"
FORM = [["성명", "", "학교", ""], ["연락처", "", "학년 반", ""], ["보호자 성명", "", "관계", ""]]
ROSTER = [["번호", "성명", "학교", "비고"]] + [[str(n), "", "", ""] for n in range(1, 31)]
TWO_ROWS = [["구분", "신청 내용", "<"], ["과목", "희망 반", "사유"], ["국어", "", ""], ["수학", "", ""]]
DOCS = {"form": [FORM], "roster": [ROSTER], "many": [FORM] * 10 + [ROSTER] * 5, "two-row header": [TWO_ROWS]}
READ_ANSWERS = {
    "form": (118, "25ed7e42fe3dabd112c2cfa3069797737dc63f4fe94364fde083f2fa53558d1f"),
    "roster": (254, "bf3fe43c143a66047c2ea02f0853eed96a16562f8243b5d61bc9027745af73a2"),
    "many": (1526, "4f169bb4d75992a72e23b1771c1e11a89ff2c0416724394f3ce27c2ad2870128"),
    "two-row header": (120, "c73d71626f241c828959b627ec32ac7f2bd01b2bed7c632fe63cddc9c8ac62cc"),
}
RANDOM_TABLES = 1500
WORDS = ["", "", "", "성명", "학교", "보호자", "번호", "3", "3명", "김하나", "구분", "항목", "내용", "  년  월  일", "연락처"]


def make(port: int, tables: list[list[list[str]]], extra: list[dict] | None = None) -> bytes:
    blocks = [{"type": "table", "head": rows[0], "rows": rows[1:]} for rows in tables] + (extra or [])
    err, made = call(port, "create_hwpx", {"title": "신청서", "return_base64": True, "blocks": blocks})
    if err:
        raise SystemExit(f"표본을 만들지 못함: {made}")
    return base64.b64decode(made["hwpx_base64"])


def answer(result: dict) -> tuple[int, str]:
    text = json.dumps(result, ensure_ascii=False)
    return len(text), hashlib.sha256(text.encode("utf-8")).hexdigest()


def grid(data: bytes, number: int = 0) -> dict[tuple[int, int], str]:
    table = list(sections(data)[SECTION].iter(HP + "tbl"))[number]
    return {(int(c.find(HP + "cellAddr").get("rowAddr")), int(c.find(HP + "cellAddr").get("colAddr"))): text_of(c)
            for c in table.iter(HP + "tc")}


def random_table(rnd: random.Random) -> etree._Element:
    """합친 칸이 섞인 작은 표 하나가 든 본문."""
    root = etree.Element("root")
    table = etree.SubElement(etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run"), HP + "tbl")
    rows, cols, used = rnd.randint(1, 6), rnd.randint(1, 8), set()
    for r in range(rows):
        for c in range(cols):
            if (r, c) in used:
                continue
            h, w = rnd.choice([1, 1, 1, 2]), rnd.choice([1, 1, 1, 2, 3])
            spot = {(y, x) for y in range(r, r + h) for x in range(c, c + w)}
            if r + h > rows or c + w > cols or spot & used:
                h, w, spot = 1, 1, {(r, c)}
            used |= spot
            cell = etree.SubElement(table, HP + "tc")
            run = etree.SubElement(etree.SubElement(etree.SubElement(cell, HP + "subList"), HP + "p"), HP + "run")
            etree.SubElement(run, HP + "t").text = rnd.choice(WORDS)
            etree.SubElement(cell, HP + "cellAddr", colAddr=str(c), rowAddr=str(r))
            etree.SubElement(cell, HP + "cellSpan", colSpan=str(w), rowSpan=str(h))
    return root


def check_reading(port: int) -> None:
    for name, tables in DOCS.items():
        err, res = call(port, "read_hwpx", {"hwpx_base64": b64(make(port, tables))})
        hint = "" if err else res.pop(HINT_KEY, "")
        check(f"read {name}: one short hint", "slots_hwpx" in hint and len(hint) <= 60, str(res)[:200])
        check(f"read {name}: otherwise the same answer as before", not err and answer(res) == READ_ANSWERS[name], str(res)[:200])


def check_two_row_header(port: int) -> None:
    data = make(port, [TWO_ROWS])
    err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(data)})
    names = {f["name"]: f["slot"] for f in res.get("fields", [])} if not err else {}
    check("two-row header: slots gives names", names == {
        "국어 희망 반": "cell:0:2:1", "국어 사유": "cell:0:2:2", "수학 희망 반": "cell:0:3:1", "수학 사유": "cell:0:3:2"}, str(res)[:300])
    err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(data), "fields": {"수학 희망 반": "2반"}, "return_base64": True})
    after = {} if err else grid(base64.b64decode(res["hwpx_base64"]))
    check("two-row header: only the named cell is filled", not err and res["validate"]["status"] == res["page_guard"]["status"] == "PASS"
          and {k: v for k, v in after.items() if v != grid(data)[k]} == {(3, 1): "2반"}, str(res)[:300])


def check_random_tables() -> None:
    rnd, crashed, repeated, blanks = random.Random(20261224), [], 0, 0
    for n in range(RANDOM_TABLES):
        root = random_table(rnd)
        try:
            found = hwpx_labels.collect_blanks(root, set())
        except Exception as exc:
            crashed.append(f"{n}: {type(exc).__name__}")
            continue
        blanks += len(found)
        repeated += len({b.name for b in found}) != len(found)
    check(f"random tables: {RANDOM_TABLES} tables never crash", not crashed, f"{len(crashed)}개, {crashed[:3]}")
    check("random tables: names are unique", repeated == 0 and blanks > RANDOM_TABLES, f"{repeated}, {blanks}")


def check_limits(port: int) -> None:
    """상한을 넘으면 전에 주던 자리는 그대로 주고 이름만 못 만들었다고 알리며, 채우기는 고치지 않고 오류로 끝난다."""
    base = make(port, [FORM], [{"type": "text", "text": "담당자: ________"}, {"type": "text", "text": "가가가"}])

    def big_grid(root: etree._Element) -> None:
        cell = next(root.iter(HP + "tc"))
        cell.find(HP + "cellSpan").set("rowSpan", "300")
        cell.find(HP + "cellSpan").set("colSpan", "300")

    def many_lines(root: etree._Element) -> None:
        last = paragraph(root, "가가가")
        for n in range(400):
            p = etree.Element(HP + "p", id=str(n), paraPrIDRef="0", styleIDRef="0")
            etree.SubElement(etree.SubElement(p, HP + "run", charPrIDRef="0"), HP + "t").text = "나"
            last.addnext(p)

    err, plain = call(port, "slots_hwpx", {"hwpx_base64": b64(base)})
    check("under the limit: names and no notice", not err and plain["fields"] and "fields_not_listed" not in plain, str(plain)[:200])
    def cells(result: dict) -> list[dict]:
        return [slot for slot in result["slots"] if slot["key"].startswith("cell:")]

    line_work = hwpx_labels.MAX_LINE_WORK
    for name, change in (("table cells", big_grid), ("lines", many_lines)):
        hwpx_labels.MAX_LINE_WORK = 400 * hwpx_labels.LINE_BASE if name == "lines" else line_work      # 작은 문서로 상한에 닿게
        source = {"hwpx_base64": b64(rebuild(base, change))}
        err, res = call(port, "slots_hwpx", source)
        check(f"limit {name}: slots stay, names are said to be missing", not err and "fields" not in res
              and "너무 많은" in res.get("fields_not_listed", "") and cells(res) == cells(plain) != [], str(res)[:300])
        err, res = call(port, "edit_hwpx", {**source, "fields": {"성명": "김하나"}, "return_base64": True})
        check(f"limit {name}: filling by name is refused with the same words", err and "너무 많은" in str(res) and "slot_changes" in str(res), str(res)[:300])
    hwpx_labels.MAX_LINE_WORK = line_work
    with_field = {"hwpx_base64": b64(rebuild(base, lambda root: (big_grid(root), [
        paragraph(root, "가가가").find(HP + "run").append(x) for x in make_field(7, "제목")])))}
    for label, change in (("a click field", {"fields": {"제목": "알림"}}), ("a line slot", {"slot_changes": [{"slot": "blank:1:0", "text": "김하나"}]})):
        err, res = call(port, "edit_hwpx", {**with_field, **change, "return_base64": True})
        check(f"limit: {label} is refused too", err and "너무 많은" in str(res), str(res)[:300])
    err, res = call(port, "edit_hwpx", {**with_field, "changes": [{"old": "연락처", "new": "전화"}], "return_base64": True})
    check("limit: ordinary changes still work", not err and "전화" in grid(base64.b64decode(res["hwpx_base64"])).values(), str(res)[:300])


def check_many_names(port: int) -> None:
    """이름을 많이 채워도 칸마다 표 전체를 다시 찾지 않는다(찾는 횟수로 본다). 넣은 자리만 바뀐다."""
    root = sections(make(port, [ROSTER]))[SECTION]
    cells = [edit_hwpx.CellTarget(0, row, col, f"{row}-{col}") for row in range(30, 0, -1) for col in (1, 2, 3)]
    scans, original = [], edit_hwpx.owned_cells
    edit_hwpx.owned_cells = lambda table: scans.append(1) or original(table)
    try:
        changed = edit_hwpx.set_cells(root, iter(cells))
    finally:
        edit_hwpx.owned_cells = original
    table = next(root.iter(HP + "tbl"))
    got = {(int(a.get("rowAddr")), int(a.get("colAddr"))): text_of(cell) for cell in original(table) for a in [cell.find(HP + "cellAddr")]}
    check("many names: the table is scanned once", changed == 90 and len(scans) == 1, f"{changed}, {len(scans)}")
    check("many names: every text is in its own cell", all(got[(r, c)] == (f"{r}-{c}" if c and r else ROSTER[r][c]) for r in range(31) for c in range(4)), str(got)[:300])
    for target in ((0, 99, 0), (9, 0, 0)):
        try:
            edit_hwpx.set_cells(root, [edit_hwpx.CellTarget(*target, "가")])
            check(f"many names: {target} is refused", False)
        except SystemExit as exc:
            check(f"many names: {target} is refused", "찾을 수 없습니다" in str(exc) or "범위 초과" in str(exc), str(exc))


def check_same_name_growth(port: int) -> None:
    """이름이 같은 누름틀이 많으면 글 하나가 모두에 복사된다. 늘어날 양이 상한을 넘으면 고치지 않는다."""
    def add(root: etree._Element) -> None:
        run = paragraph(root, "가가가").find(HP + "run")
        for n in range(100):
            for part in make_field(n + 1, "제목"):
                run.append(part)

    data = {"hwpx_base64": b64(rebuild(make(port, [], [{"type": "text", "text": "가가가"}]), add)), "return_base64": True}
    err, res = call(port, "edit_hwpx", {**data, "fields": {"제목": "가나다라 " * 500}})
    check("same name: too much text is refused", err and "너무 커집니다" in str(res), str(res)[:300])
    err, res = call(port, "edit_hwpx", {**data, "fields": {"제목": "알림"}})
    check("same name: short text fills them all", not err and res["edit"]["fields_filled"] == 100, str(res)[:300])


def check_big_header() -> None:
    header = etree.Element("head")
    for _ in range(hwpx_labels.MAX_NODES):
        etree.SubElement(header, "charPr")
    try:
        hwpx_labels.check_size(etree.Element("root"), header)
        check("limit: a huge header is counted", False)
    except hwpx_labels.ScanLimit:
        check("limit: a huge header is counted", True)


def check_speed() -> None:
    """칸 수·글 조각 수가 늘어도 시간이 제곱으로 늘지 않는다."""
    def row(cells: int) -> etree._Element:
        root = etree.Element("root")
        table = etree.SubElement(etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run"), HP + "tbl")
        for c in range(cells):
            cell = etree.SubElement(table, HP + "tc")
            run = etree.SubElement(etree.SubElement(etree.SubElement(cell, HP + "subList"), HP + "p"), HP + "run")
            etree.SubElement(run, HP + "t").text = "" if c else "성명"
            etree.SubElement(cell, HP + "cellAddr", colAddr=str(c), rowAddr="0")
        return root

    started = time.process_time()
    found = hwpx_labels.collect_blanks(row(20_000), set())
    spent = time.process_time() - started
    check("speed: one long row", len(found) == 19_999 and spent < 6, f"{spent:.1f}s, {len(found)}")


def check_error_words() -> None:
    try:
        _call_script(lambda: {}[object()])
    except ToolError as exc:
        check("unexpected error shows only its kind", "KeyError" in str(exc) and "object at" not in str(exc), str(exc))


def main() -> None:
    port = start_server()
    check_reading(port)
    check_two_row_header(port)
    check_random_tables()
    check_limits(port)
    check_many_names(port)
    check_same_name_growth(port)
    check_big_header()
    check_speed()
    check_error_words()
    finish()


if __name__ == "__main__":
    main()
