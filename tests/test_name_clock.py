"""이름 찾기·채우기의 시간 상한: 어느 때 시간이 다 되어도 파일을 주지 않고 '너무 커서'라고 말하는지 본다.

진짜 시간을 재지 않는다. 시계를 '몇 번째로 볼 때 시간이 다 되는가'로 바꿔 끼우고, 처음부터 끝까지 모든 자리에서 끊어 본다.
검증: python tests/test_name_clock.py (네트워크 없음)
"""

from helpers import check, finish

import base64  # noqa: E402
import random  # noqa: E402
from collections import Counter  # noqa: E402

from lxml import etree  # noqa: E402

from hwpx_samples import HP, b64, make_field, paragraph, rebuild, sections  # noqa: E402

import hwpx_fields  # noqa: E402
import name_clock  # noqa: E402
from mcp_server import download_link, edit_inputs, edit_safety, file_tools  # noqa: E402
from mcp_server.tools import ToolError  # noqa: E402

CTX = {"base_url": "https://example.test"}
SORRY = "너무 커서"
NOTICE = "표시를 다 하지 못했습니다"


class Clock:
    """left번 볼 때까지는 0초, 그다음부터는 아주 먼 뒤."""
    def __init__(self, left: int) -> None:
        self.left, self.seen = left, 0

    def __call__(self) -> float:
        self.seen += 1
        return 0.0 if self.seen <= self.left else 1e9


def run(left: int, fn) -> tuple[Clock, object]:
    old, name_clock.clock = name_clock.clock, Clock(left)
    try:
        return name_clock.clock, fn()
    except ToolError as exc:
        return name_clock.clock, str(exc)
    finally:
        name_clock.clock = old


def tool(name: str, args: dict):
    return lambda: file_tools.TOOL_FUNCS[name](args, CTX)


def sample() -> bytes:
    rows = [["성명", ""], ["학교", ""]]
    made = file_tools.TOOL_FUNCS["create_hwpx"]({"title": "신청서", "return_base64": True, "blocks": [
        {"type": "table", "head": rows[0], "rows": rows[1:]}, {"type": "text", "text": "가가가"}, {"type": "text", "text": "연락처: ________"}]}, CTX)

    def add(root: etree._Element) -> None:
        for part in make_field(7, "제목", "여기에 제목"):
            paragraph(root, "가가가").find(HP + "run").append(part)
    return rebuild(base64.b64decode(made["hwpx_base64"]), add)


def check_everywhere(label: str, fn, stopped, done, step: int = 1) -> None:
    """시계가 k번째에 끊기는 모든 k(step마다): 끝까지 가면 done, 아니면 stopped여야 한다."""
    clock, result = run(10**9, fn)
    check(f"{label}: works in time", done(result), str(result)[:300])
    bad = []
    for left in range(1, clock.seen, step):              # 첫 번째는 시작 시각을 적는 때
        _, result = run(left, fn)
        if not stopped(result):
            bad.append((left, str(result)[:120]))
    check(f"{label}: stops wherever time runs out ({clock.seen - 1} places)", clock.seen > 20 and not bad, str(bad[:3]))


def check_filling(data: bytes) -> None:
    source = {"hwpx_base64": b64(data)}
    for label, change in (("click field", {"fields": {"제목": "알림"}}), ("label cell", {"fields": {"성명": "김하나"}}),
                          ("label line", {"fields": {"연락처": "010-0000-0000"}}), ("line slot", {"slot_changes": [{"slot": blank_slot(data), "text": "가"}]}),
                          ("fields with changes", {"fields": {"제목": "알림", "성명": "김하나"}, "changes": [{"old": "학교", "new": "소속"}]})):
        check_everywhere(f"fill {label}", tool("edit_hwpx", {**source, **change}),
                         lambda result: isinstance(result, str) and SORRY in result, lambda result: isinstance(result, dict) and "hwpx_base64" in result,
                         step=1 if "changes" in change else 5)


def blank_slot(data: bytes) -> str:
    listed = file_tools.TOOL_FUNCS["slots_hwpx"]({"hwpx_base64": b64(data)}, CTX)["fields"]
    return next(item["slot"] for item in listed if item.get("slot", "").startswith("blank:"))


def check_listing(data: bytes) -> None:
    fn = tool("slots_hwpx", {"hwpx_base64": b64(data)})
    slots = fn()["slots"]
    check_everywhere("list names", fn, lambda result: isinstance(result, dict) and result["slots"] == slots and "fields" not in result
                     and SORRY in result.get("fields_not_listed", ""), lambda result: isinstance(result, dict) and len(result["fields"]) == 4)


def check_link(data: bytes) -> None:
    """링크로 다시 만들 때(내려받기, 링크로 읽기)도 같은 상한이 걸린다."""
    claims = {"p": {"kind": "document", "title": "신청서", "blocks": [{"type": "text", "text": "연락처: ________"}]}}
    first = file_tools.TOOL_FUNCS["create_hwpx"]({key: value for key, value in claims["p"].items() if key != "kind"}, CTX)
    slot = next(item["slot"] for item in file_tools.TOOL_FUNCS["slots_hwpx"]({"hwpx_link": first["download_url"]}, CTX)["fields"])
    made = file_tools.TOOL_FUNCS["edit_hwpx"]({"hwpx_link": first["download_url"], "slot_changes": [{"slot": slot, "text": "가나"}]}, CTX)
    link = {"hwpx_link": made["download_url"]}
    check_everywhere("rebuild from a link", tool("read_hwpx", link), lambda result: isinstance(result, str) and SORRY in result,
                     lambda result: isinstance(result, dict) and "가나" in result["text"])


def check_plain_edits(data: bytes) -> None:
    """이름을 쓰지 않는 고치기는 시간이 다 되어도 예전처럼 고친다. 누름틀 표시를 못 했으면 말한다."""
    fn = tool("edit_hwpx", {"hwpx_base64": b64(data), "changes": [{"old": "학교", "new": "소속"}]})
    whole, results = run(10**9, fn), []
    for left in range(1, whole[0].seen):
        results.append(run(left, fn)[1])
    check("plain edit: never refused", all(isinstance(r, dict) and r["edit"]["text_replacements"] == 1 for r in results) and len(results) > 2, str(results[:1])[:300])
    body = lambda r: [etree.tostring(part) for part in sections(base64.b64decode(r["hwpx_base64"])).values()]
    told = [any(NOTICE in note for note in r["notes"]) for r in results]
    check("plain edit: says when marks were not finished", any(told) and all(t or body(r) == body(whole[1]) for t, r in zip(told, results)), str(told))
    check("plain edit: no such note in time", not any(NOTICE in note for note in whole[1].get("notes", [])), str(whole[1].get("notes")))


def check_shapes() -> None:
    """겹친 hp:t는 바깥 것만 글로 세고, 한 run에 누름틀이 많아도 표시가 앞과 같다."""
    root = etree.Element("root")
    run_ = etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run", charPrIDRef="0")
    begin, inner, end = make_field(1, "제목", "안내")[0], etree.Element(HP + "t"), make_field(1, "제목", "안내")[-1]
    for part in (begin, end):
        etree.SubElement(run_, HP + "run", charPrIDRef="1").append(part)
    run_.insert(1, inner)
    deep = inner
    for _ in range(50):
        deep = etree.SubElement(deep, HP + "t")
    deep.text = "글" * 10
    item = hwpx_fields.collect_fields(root)[0]
    check("nested text is counted once", item.text == "글" * 10 and len(item.nodes) == 1, f"{len(item.text)}, {len(item.nodes)}")
    many = "\n" * 11_000
    try:
        hwpx_fields.resolve_fields([item], {"제목": "가" + many})
        check("line breaks count as growth", False)
    except SystemExit as exc:
        check("line breaks count as growth", "너무 커집니다" in str(exc), str(exc))


def check_stages() -> None:
    """겹친 단위 찾기와 옛 글 찾기도 시계를 본다. 겹친 단위는 줄마다 나눠 훑어도 통째로 훑은 것과 같다."""
    rng, same = random.Random(7), []
    for _ in range(2000):
        a, b = ("".join(rng.choice("12일일월년시분 가\n\u2028") for _ in range(rng.randrange(40))) for _ in "ab")
        whole = [Counter(m[0] for m in edit_safety.DOUBLED_UNIT_RE.finditer(text)) for text in (a * 2, b * 2)]
        same.append(edit_safety.unit_warnings(a * 2, b * 2) == [f"겹친 단위: {t}" for t in whole[1] - whole[0]][:10])
    check("doubled units: same as scanning the whole text", all(same), str(same.count(False)))
    for label, work in (("doubled units", lambda: edit_safety.unit_warnings("가\n나\n다", "라\n마\n바")),
                        ("old text search", lambda: edit_inputs.resolve_replacements("가", {f"나 {n}": "" for n in range(5)}))):
        def stopped() -> str:
            try:
                with name_clock.name_limit(0.0):
                    work()
            except name_clock.NameTimeUp as exc:
                return str(exc.code)
            return "끝까지 감"
        check(f"{label}: looks at the clock inside", SORRY in run(3, stopped)[1])


def main() -> None:
    data = sample()
    assert sections(data) and download_link
    check_filling(data)
    check_listing(data)
    check_link(data)
    check_plain_edits(data)
    check_shapes()
    check_stages()
    finish()


if __name__ == "__main__":
    main()
