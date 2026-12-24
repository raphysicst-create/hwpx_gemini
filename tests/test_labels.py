"""이름표가 붙은 빈칸('성명' 옆 칸, '성명: ____', '신청인     (인)') 찾기·채우기 시험.

검증: python tests/test_labels.py (네트워크 없음, 로컬 시험 서버만 사용)
"""

from helpers import call, check, finish, local_path, request, start_server

import base64  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

from lxml import etree  # noqa: E402

from hwpx_samples import HP, b64, paragraph, put_field, rebuild, runs, sections, text_of  # noqa: E402

import hwpx_labels  # noqa: E402
import page_guard  # noqa: E402

port = start_server()
SECTION = "Contents/section0.xml"


def text(line: str) -> dict:
    return {"type": "text", "text": line}


def table(head: list[str], *rows: list[str]) -> dict:
    return {"type": "table", "head": head, "rows": list(rows)}


def make(*blocks: dict) -> bytes:
    err, made = call(port, "create_hwpx", {"title": "신청서", "return_base64": True, "blocks": list(blocks)})
    if err:
        raise SystemExit(f"표본을 만들지 못함: {made}")
    return base64.b64decode(made["hwpx_base64"])


def names(data: bytes) -> list[str]:
    err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(data)})
    return [str(res)] if err else [f["name"] for f in res.get("fields", [])]


def fill(data: bytes, values: dict[str, str] | list, **extra) -> tuple[bool, object, etree._Element | None]:
    err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(data), "fields": values, "return_base64": True, **extra})
    return err, res, None if err else sections(base64.b64decode(res["hwpx_base64"]))[SECTION]


def grid(root: etree._Element, number: int) -> dict[tuple[int, int], str]:
    out = {}
    for cell in list(root.iter(HP + "tbl"))[number].iter(HP + "tc"):
        addr = cell.find(HP + "cellAddr")
        out[int(addr.get("rowAddr")), int(addr.get("colAddr"))] = text_of(cell)
    return out


def passed(res: object) -> bool:
    return isinstance(res, dict) and res["validate"]["status"] == "PASS" and res["page_guard"]["status"] == "PASS"


# ---------------------------------------------------------------- 표: 이름표 찾기
form = make(
    text("1. 학생 정보"),
    table(["신청자", "성    명", "", "생년월일", "       년      월      일"], ["^", "학교", "", "학년 반", ""],
          ["보호자", "성명", "", "관계", ""], ["^", "연락처", "   -       -     ", "<", "<"], ["신청 사유:", "", "<", "<", "<"]),
    text("2. 참가 명단"),
    table(["번호", "성명", "학교", "비고"], ["1", "", "", ""], ["2", "", "", ""]),
    text("3. 필요한 수량"),
    table(["구분", "1학년", "2학년"], ["남", "", ""], ["여", "", ""]),
    text("2027년      월      일"), text("신청인:                    (인)"),
    text("담임 확인: ______________   연락처: ______________"))
found = names(form)
check("table: names are as short as possible and unique", found == [
    "신청자 성명", "생년월일", "신청자 학교", "학년 반", "보호자 성명", "관계", "보호자 연락처", "신청 사유",
    "참가 명단 성명#1", "참가 명단 학교#1", "비고#1", "참가 명단 성명#2", "참가 명단 학교#2", "비고#2",
    "남 1학년", "남 2학년", "여 1학년", "여 2학년", "날짜", "신청인", "담임 확인", "연락처#1"], str(found))
err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(form)})
entry = {f["name"]: f for f in res["fields"]} if not err else {}
check("listing: slot, room and shape", entry["신청자 성명"]["slot"] == "cell:0:0:2" and entry["신청자 성명"]["max_chars"] >= 5
      and entry["생년월일"].get("shape") == "년 월 일" and "shape" not in entry["관계"] and "slot" in res["fields_usage"], str(entry)[:400])
check("slots: an empty cell has the room of the cell, not 0",
      all(s["max_chars"] > 0 for s in res["slots"] if s.get("empty")) and any(s.get("empty") for s in res["slots"]))

# ---------------------------------------------------------------- 표: 채우기
values = {"신청자 성명": "김하나", "생년월일": "2014년 5월 6일", "보호자 성명": "김두리", "보호자 연락처": "010-0000-0000",
          "신청사유": "별을 좋아합니다.", "참가 명단 성명#2": "박세찬", "여 2학년": "3명", "날짜": "2027년 3월 5일",
          "신청인": "김두리", "담임 확인": "이네찬"}
err, res, root = fill(form, values)
check("fill: ok, structure and pages PASS", not err and passed(res) and res["edit"]["fields_filled"] == 10
      and res["edit"]["cells_updated"] == 0, str(res)[:400])
if root is not None:
    person, roster, count = grid(root, 0), grid(root, 1), grid(root, 2)
    check("fill: every value is in its own cell", (person[0, 2], person[0, 4], person[2, 2], person[3, 2], person[4, 1])
          == ("김하나", "2014년 5월 6일", "김두리", "010-0000-0000", "별을 좋아합니다."), str(person))
    check("fill: other blanks stay blank", person[1, 2] == person[1, 4] == person[2, 4] == "" and roster[1, 1] == "")
    check("fill: second roster row and matrix cell", roster[2, 1] == "박세찬" and count[2, 2] == "3명" and count[1, 1] == "")
    body = text_of(root)
    check("fill: lines", "2027년 3월 5일" in body and "담임 확인: 이네찬   연락처: ______________" in body, body[-200:])
    seal = text_of(paragraph(root, "신청인:"))
    check("fill: the seal mark keeps its place", seal.startswith("신청인: 김두리 ") and seal.endswith("(인)")
          and hwpx_labels.half_width(seal) == hwpx_labels.half_width("신청인:                    (인)"), repr(seal))
    check("filled blanks leave the list", "신청자 성명" not in names(base64.b64decode(res["hwpx_base64"])))
err, res, root = fill(form, {"학년 반": "", "관계": "모"})
check("fill: empty text leaves the blank", not err and res["edit"]["fields_filled"] == 1 and grid(root, 0)[1, 4] == "")

# ---------------------------------------------------------------- 마음대로 고르지 않는다
for label, args, needles in (
        ("same label in several places", {"성명": "김하나"}, ("'신청자 성명'", "'보호자 성명'", "되물으세요")),
        ("one of them has no longer name", {"연락처": "1"}, ("'보호자 연락처'", "'연락처#1'")),
        ("unknown name shows the names", {"취미": "독서"}, ("'취미'", "'신청자 성명'", "changes")),
        ("same blank twice", [{"name": "관계", "text": "모"}, {"name": "보호자 관계", "text": "부"}], ("두 번", "관계")),
        ("too long for the cell", {"관계": "아주 긴 설명을 " * 20}, ("'관계' 칸", "예산")),
        ("too many lines for the cell", {"신청 사유": "\n".join("가나다라마")}, ("'신청 사유' 칸", "줄 수 초과")),
        ("line break in a line", {"신청인": "김\n두리"}, ("줄바꿈",)),
        ("too long for the line", {"신청인": "아주 긴 이름을 " * 20}, ("예산", "줄 글자 수 초과")),
        ("24 letters without a space", {"신청 사유": "가" * 30}, ("띄어쓰기",))):
    err, res, _ = fill(form, args)
    check(f"refuse: {label}", err and all(n in str(res) for n in needles), str(res)[:400])
err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(form), "fields": {"관계": "모"},
                                   "slot_changes": [{"slot": "cell:0:2:4", "text": "부"}]})
check("refuse: same cell by name and by slot", err and "함께" in str(res), str(res)[:200])
err, res, root = fill(form, {"보호자 관계": "모", "학생 정보 신청자 성명": "김하나"})
check("longer names than listed are accepted", not err and grid(root, 0)[2, 4] == "모" and grid(root, 0)[0, 2] == "김하나", str(res)[:300])

# ---------------------------------------------------------------- 조금 채운 뒤 이어서 채워도 이름이 흔들리지 않는다
err, res, root = fill(form, {"신청자 성명": "김하나", "생년월일": "2014년 5월 6일", "참가 명단 성명#1": "박세찬", "남 1학년": "3명",
                             "담임 확인": "이네찬", "신청인": "김두리"})
half = b"" if err else base64.b64decode(res["hwpx_base64"])
left = names(half)
check("partly filled: the other names stay", not err and left == [
    n for n in found if n not in ("신청자 성명", "생년월일", "참가 명단 성명#1", "남 1학년", "담임 확인", "신청인")], str(left))
err, res, root = fill(half, {"참가 명단 성명#2": "최다섯", "남 2학년": "4명", "연락처#1": "02-000-0000"})
check("partly filled: second row, same row and same line", not err and passed(res) and grid(root, 1)[2, 1] == "최다섯"
      and grid(root, 2)[1, 2] == "4명" and "담임 확인: 이네찬   연락처: 02-000-0000" in text_of(root), str(res)[:300])
err, res, _ = fill(half, {"성명": "이두리"})
check("partly filled: a bare name does not slip into the other cell", err and "'신청자 성명'(이미 글 있음)" in str(res)
      and "'보호자 성명'" in str(res), str(res)[:300])
err, res, _ = fill(half, {"신청자 성명": "이두리"})
check("partly filled: a filled cell is not overwritten", err and "이미 글이 있습니다" in str(res) and "changes" in str(res), str(res)[:300])
two = make(text("1. 학생"), table(["성명", ""], ["반", ""]), text("2. 보호자"), table(["성명", ""], ["관계", ""]), text("서명"),
           text("확인자: ________ (인)"), text("확인자: ________ (인)"), text("대표          (인)"))
err, res, root = fill(two, {"학생 성명": "김하나", "반": "2반", "확인자#1": "이두리", "대표": "박세찬"})
check("seal without a colon: value sits next to the mark", not err and passed(res) and "대표   박세찬 (인)" in text_of(root),
      str(res)[:200] + str(root is not None and text_of(root)))
check("filled table and line still count", not err and names(base64.b64decode(res["hwpx_base64"])) == ["보호자 성명", "관계", "확인자#2"],
      str(names(base64.b64decode(res["hwpx_base64"])) if not err else res))

# ---------------------------------------------------------------- 긴 빈 명단은 목록만 줄인다
long = make(table(["번호", "성명", "학교", "비고"], *([str(n), "", "", ""] for n in range(1, 61))))
err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(long)})
check("long roster: the list is cut and says so", not err and len(res["fields"]) == 150 and "30개는" in res["fields_usage"], str(res)[:200])
err, res, root = fill(long, {"성명#60": "김하나"})
check("long roster: names past the cut still work", not err and grid(root, 0)[60, 1] == "김하나", str(res)[:200])

# ---------------------------------------------------------------- 표의 여러 짜임
for label, blocks, expected in (
        ("label above", [table(["신청 사유", "바라는 점"], ["", ""])], ["신청 사유", "바라는 점"]),
        ("two-row header", [table(["번호", "보호자", "<"], ["^", "성명", "연락처"], ["1", "", ""])], ["성명", "연락처"]),
        ("partly filled roster keeps the header names", [table(["성명", "학교"], ["김하나", "한빛초"], ["", ""])], ["성명#2", "학교#2"]),
        ("item | content", [table(["구분", "내용"], ["일시", ""], ["장소", ""])], ["일시", "장소"]),
        ("side title over small boxes", [table(["결재", "담당", "교감"], ["^", "", ""])], ["담당", "교감"]),
        ("side title over one box", [table(["결재", "담당"], ["^", ""])], ["담당"]),
        ("section rows in one table", [table(["학생 정보", "<"], ["성명", ""], ["보호자 정보", "<"], ["성명", ""])],
         ["학생 정보 성명", "보호자 정보 성명"]),
        ("captions tell tables apart", [text("1. 학생"), table(["성명", ""], ["반", ""]), text("2. 보호자"), table(["성명", ""], ["관계", ""])],
         ["학생 성명", "반", "보호자 성명", "관계"]),
        ("photo box is not a second name cell", [table(["성명", "", ""], ["학교", "", "^"], ["주소", "", "^"])], ["성명", "학교", "주소"]),
        ("two boxes after one label", [table(["성명", "", ""], ["학교", "한빛초", "6학년"])], ["성명#1", "성명#2"]),
        ("numbers and long notes are not labels", [table(["1", ""], ["이 칸에는 신청하게 된 까닭을 되도록 자세하게 여러 줄로 적어 주시기 바랍니다", ""])], []),
        ("a full column does not become the row name", [table(["구분", "1학년", "2학년"], ["남", "3명", ""], ["여", "2명", ""])],
         ["남 2학년", "여 2학년"]),
        ("bare numbers do not hide the row name", [table(["구분", "1학년", "2학년"], ["남", "3", ""], ["여", "2", ""])],
         ["남 2학년", "여 2학년"]),
        ("a named row is called by its name", [table(["번호", "성명", "학교"], ["1", "김하나", ""], ["2", "이두리", ""])],
         ["김하나 학교", "이두리 학교"]),
        ("only the last column is empty", [table(["번호", "성명", "학교", "비고"], ["1", "김하나", "한빛초", ""], ["2", "이두리", "새싹초", ""])],
         ["김하나 비고", "이두리 비고"]),
        ("the sum row is not the name of a middle column", [table(["항목", "산출 내역", "금액"], ["재료", "2개", "2,000원"], ["합계", "", "2,000원"])],
         ["합계 산출 내역"]),
        ("rows named by their first cell", [table(["학생 1", "성명", ""], ["학생 2", "성명", ""])], ["학생 1 성명", "학생 2 성명"]),
        ("pairs, one left", [table(["성명", "김하나", "학년", "2학년"], ["학교", "한빛초", "생년월일", ""])], ["생년월일"]),
        ("two item | content pairs", [table(["항목", "내용", "항목", "내용"], ["일시", "", "장소", ""])], ["일시", "장소"]),
        ("filled table", [table(["성명", "소속"], ["김하나", "한빛초"])], []),
        ("seal in a cell", [table(["신청인", "              (인)"], ["확인", ""])], ["신청인", "확인"])):
    got = names(make(*blocks))
    check(f"shape: {label}", got == expected, str(got))
err, res, root = fill(make(table(["신청인", "              (인)"], ["확인", ""])), {"신청인": "김하나"})
check("seal in a cell: the mark stays", not err and passed(res) and grid(root, 0)[0, 1].split() == ["김하나", "(인)"], str(res)[:300])

# ---------------------------------------------------------------- 줄: 빈자리로 볼 것과 보지 않을 것
for line, expected in (
        ("성명:          (인)", ["성명"]), ("성 명 :            연락처 :           ", ["성명", "연락처"]),
        ("○ 소    속: ____________", ["소속"]), ("신청인            (서명 또는 인)", ["신청인"]),
        ("작성일:    년    월    일", ["작성일"]), ("보호자 성명 ____________ (인)   연락처 ____________", ["보호자 성명", "연락처"]),
        ("이름:      학    번:     ", ["이름", "학번"]), ("위와 같이 신청합니다. 신청인:         (인)", ["신청인"]),
        ("성명:\t연락처:\t", ["성명", "연락처"]), ("가. 일시: 3월 5일   나. 장소:          ", ["장소"]), ("일시:", ["일시"]),
        ("성별: 남   반: ____   번호: ____", ["반", "번호"]), ("성별: 남            성    명: ____", ["성명"]),
        ("10:30 시작", []), ("시간: 10:30~11:30", []), ("성명: 김하나", []), ("다음과 같이 신청합니다:", []),
        ("학교 ____학년 ____반", []), ("년 월 일", []), ("https://example.com", []), ("준비물(개인): 물, 모자", [])):
    got = [spot.label for spot in hwpx_labels.find_spots(line) if not spot.filled]
    check(f"line: {line.strip()[:30]!r}", got == expected, str(got))
data = make(text("준비물:"), {"type": "item", "level": 1, "text": "필기구"}, text("장소:"), text("끝인사"))
check("line: a heading over a list is not a blank", names(data) == ["장소"], str(names(data)))

# ---------------------------------------------------------------- 줄: 글자 모양, 탭, 여러 조각
data = make(text("**성명:** 가가가 (인)"), text("**주소:**나나나"))
bold, normal = (runs(paragraph(sections(data)[SECTION], "성명:"))[n][0] for n in (0, 1))


def spaced(root):
    for node in root.iter(HP + "t"):
        if "가가가" in (node.text or ""):
            node.text = " "
            run = node.getparent()
            mark = etree.Element(HP + "run", charPrIDRef=run.get("charPrIDRef"))
            etree.SubElement(mark, HP + "t").text = " (인)"
            line = etree.Element(HP + "run", charPrIDRef=bold)                    # 밑줄처럼 모양이 다른 빈자리
            etree.SubElement(line, HP + "t").text = " " * 20
            run.addnext(mark)
            run.addnext(line)
        elif "나나나" in (node.text or ""):
            node.text = None
            etree.SubElement(node, HP + "tab").tail = ""


err, res, root = fill(rebuild(data, spaced), {"성명": "김하나", "주소": "한빛시"})
check("styles: value goes into the widest blank piece", not err and passed(res) and runs(paragraph(root, "성명:")) == [
    (bold, "성명:"), (normal, " "), (bold, "김하나" + " " * 14), (normal, " (인)")], str(res)[:300] + str(root is not None and runs(paragraph(root, "성명:"))))
check("styles: tab after the label stays", not err and text_of(paragraph(root, "주소:")) == "주소: 한빛시"
      and len(list(paragraph(root, "주소:").iter(HP + "tab"))) == 1, str(root is not None and text_of(paragraph(root, "주소:"))))


# ---------------------------------------------------------------- 높은 칸에는 여러 줄, 누름틀과 같은 이름
def tall(root):
    for cell in root.iter(HP + "tc"):
        cell.find(HP + "cellSz").set("height", "20000")
    put_field(root, "가가가", 7, "성명")


data = rebuild(make(text("누름틀: 가가가"), table(["성명", ""], ["사유", ""])), tall)
check("fields and labels together", names(data) == ["성명", "성명(칸)", "사유"], str(names(data)))
err, res, root = fill(data, {"성명": "김하나", "성명(칸)": "이두리", "사유": "첫째 줄\n둘째 줄"})
cell = None if err else next(c for c in root.iter(HP + "tc") if "첫째 줄" in text_of(c))
check("fields and labels: each goes to its own place", not err and passed(res) and "누름틀: 김하나" in text_of(root)
      and grid(root, 0)[0, 1] == "이두리" and res["edit"]["fields_filled"] == 3, str(res)[:300])
check("tall cell: lines are kept in one paragraph", cell is not None and len(list(cell.iter(HP + "lineBreak"))) == 1
      and len(list(cell.iter(HP + "p"))) == 1)
err, res, root = fill(form, {"신청인": "김하나"}, changes=[{"old": "신청인", "new": "지원자"}])
check("with changes: the blank is still found", not err and passed(res) and text_of(paragraph(root, "지원자")).startswith("지원자: 김하나 "),
      str(res)[:300])

# ---------------------------------------------------------------- 내려받기 링크로 다시 만들어도, 이어서 고쳐도 같다
with tempfile.TemporaryDirectory() as folder:
    (Path(folder) / "신청서.hwpx").write_bytes(form)
    os.environ["HWPX_FILES_DIR"] = folder
    try:
        err, res = call(port, "edit_hwpx", {"hwpx_path": "신청서.hwpx", "fields": values, "return_base64": True})
        check("link: given", not err and "download_url" in res, str(res)[:200])
        if not err:
            status, _, again = request(port, "GET", local_path(res["download_url"]))
            check("link: rebuilt document is the same", status == 200 and etree.tostring(sections(again)[SECTION])
                  == etree.tostring(sections(base64.b64decode(res["hwpx_base64"]))[SECTION]), str(status))
            err, more = call(port, "edit_hwpx", {"hwpx_link": res["download_url"], "fields": {"관계": "모"}, "return_base64": True})
            check("link: more blanks later", not err and grid(sections(base64.b64decode(more["hwpx_base64"]))[SECTION], 0)[2, 4] == "모",
                  str(more)[:200])
            status, _, again = request(port, "GET", local_path(more["download_url"])) if not err else (0, {}, b"")
            check("link: chained document downloads", status == 200 and grid(sections(again)[SECTION], 0)[0, 2] == "김하나", str(status))
    finally:
        del os.environ["HWPX_FILES_DIR"]


# ---------------------------------------------------------------- 큰 문서·이상한 문서에서도 시간이 묶여 있다
def body(lines: list[str]) -> etree._Element:
    root = etree.Element("{http://www.hancom.co.kr/hwpml/2011/section}sec")
    for line in lines:
        etree.SubElement(etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run"), HP + "t").text = line
    return root


def tables(count: int, rows: int, cols: int, span: int = 1) -> etree._Element:
    root = body([])
    for _ in range(count):
        tbl = etree.SubElement(etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run"), HP + "tbl")
        for r in range(rows):
            tr = etree.SubElement(tbl, HP + "tr")
            for c in range(cols):
                tc = etree.SubElement(tr, HP + "tc")
                run = etree.SubElement(etree.SubElement(etree.SubElement(tc, HP + "subList"), HP + "p"), HP + "run")
                etree.SubElement(run, HP + "t").text = "성명" if not r else ""
                etree.SubElement(tc, HP + "cellAddr", colAddr=str(c * span), rowAddr=str(r * span))
                etree.SubElement(tc, HP + "cellSpan", colSpan=str(span), rowSpan=str(span))
    return root


def nested(depth: int, cells: int) -> etree._Element:
    """한 줄 표의 첫 칸에 또 표가 든 것을 depth겹."""
    root = tables(1, 1, cells)
    for _ in range(depth - 1):
        outer = tables(1, 1, cells)
        outer.find(".//" + HP + "tc/" + HP + "subList").append(root[0])
        root = outer
    return root


for label, root in (("spaces", body(["가" + " " * 998 + "나"] * 1500)), ("colons", body([":" * 1000] * 160)),
                    ("labels", body(["가: " * 333] * 160)), ("open brackets", body(["( " * 500] * 160)),
                    ("underscores", body(["_" * 499 + "가" + "_" * 499] * 1500)), ("blank lines", body(["성명:      (인)"] * 10000)),
                    ("roster", tables(1, 2500, 5)), ("wide row", tables(1, 2, 6000)),
                    ("many tables", tables(2000, 2, 2))):
    started = time.process_time()
    blanks = hwpx_labels.collect_blanks(root, set())
    room = page_guard.BlankRoom({})
    for p in root.iterchildren(HP + "p"):
        room.line(p)
    spent = time.process_time() - started
    check(f"speed: {label}", spent < 6, f"{spent:.1f}s, {len(blanks)}")
    print(f"INFO {label}: {spent:.2f}s, {len(blanks)} blanks")
    check(f"speed: {label}: names are unique", len({b.name for b in blanks}) == len(blanks))
for label, root in (("colons", body([":" * 1000] * 1500)), ("labels", body(["가: " * 333] * 1500)),
                    ("open brackets", body(["( " * 500] * 1500)), ("huge spans", tables(300, 2, 2, 20000)),
                    ("tables in tables", nested(40, 40)),
                    ("long text", body(["가" * 5000] * 300)), ("many elements", tables(1, 1, 300_000).find(".//" + HP + "tr")),
                    ("overlapping cells", tables(300, 2, 2, 100))):
    started, refused = time.process_time(), False
    try:
        hwpx_labels.check_size(root, None)
    except hwpx_labels.ScanLimit:
        refused = True
    spent = time.process_time() - started
    check(f"limit: {label}: stops at once and says so", refused and spent < 1, f"{refused}, {spent:.1f}s")

finish()
