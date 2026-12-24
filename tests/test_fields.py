"""누름틀(이름 붙은 빈칸) 찾기·채우기 시험: 이름·안내문, 글자 모양, 채움 표시, 표 칸 예산, 링크 재생성, 못 채우는 꼴.

검증: python tests/test_fields.py (네트워크 없음, 로컬 시험 서버만 사용)
"""

from helpers import call, check, finish, local_path, request, start_server

import base64  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

from lxml import etree  # noqa: E402

from hwpx_samples import HP, b64, make_field, paragraph, put_field, rebuild, runs, sections, text_of  # noqa: E402

import hwpx_fields  # noqa: E402

port = start_server()
SECTION = "Contents/section0.xml"
err, made = call(port, "create_hwpx", {"title": "누름틀 시험", "return_base64": True, "blocks": [
    {"type": "text", "text": "제목: 가가가 끝"}, {"type": "text", "text": "**안내** 나나나 끝"},
    {"type": "text", "text": "본문 다다다"}, {"type": "text", "text": "라라라 / 마마마"},
    {"type": "text", "text": "바바바 / 사사사"},
    {"type": "table", "head": ["성명", "소속"], "rows": [["아아아", "자자자"]]}]})
check("sample created", not err, str(made)[:200])
base = base64.b64decode(made["hwpx_base64"])
bold = runs(paragraph(sections(base)[SECTION], "안내 나나나"))[0][0]
normal = runs(paragraph(sections(base)[SECTION], "안내 나나나"))[1][0]


def fields_into(root):
    put_field(root, "가가가", 101, "제목", "제목을 넣으세요")                              # 빈 누름틀(안내문은 매개변수에만)
    put_field(root, "나나나", 102, "", "일시를 입력하세요", shown=True, guide_style=bold)    # 이름 없이 안내문만, 화면에 보임
    put_field(root, "다다다", 103, "본문", "본문을 넣으세요", shown=True, guide_style=bold)
    put_field(root, "라라라", 104, "담당자", "이름", shown=True, guide_style=bold)
    put_field(root, "마마마", 105, "담당자", "이름", shown=True, guide_style=bold)
    put_field(root, "바바바", 106, "", "내용", shown=True, guide_style=bold)
    put_field(root, "사사사", 107, "", "내용", shown=True, guide_style=bold)
    put_field(root, "아아아", 108, "성명", dirty=None)
    put_field(root, "자자자", 109, "소속")


form = rebuild(base, fields_into)
source = {"hwpx_base64": b64(form)}
FILL = [{"name": "제목", "text": "과학 탐구 발표대회 운영 계획 알림"}, {"name": "일시를 입력하세요", "text": "3월 25일 오후 2시"},
        {"name": "본문", "text": "첫째 줄입니다\n둘째 줄입니다"}, {"name": "담당자", "text": "김하나"},
        {"name": "내용#2", "text": "둘째 내용"}, {"name": "성명", "text": "이두리"}]


def fill(fields, way=None, **extra):
    err, res = call(port, "edit_hwpx", {**(way or source), "fields": fields, "return_base64": True, **extra})
    root = None if err else sections(base64.b64decode(res["hwpx_base64"]))[SECTION]
    return err, res, root


def begin(root, number):
    return next(f for f in root.iter(HP + "fieldBegin") if f.get("id") == str(number))


# ---------------------------------------------------------------- 목록
for tool in ("slots_hwpx",):
    err, res = call(port, tool, source)
    names = [f["name"] for f in res.get("fields", [])] if not err else []
    check(f"{tool}: lists fields in order", names == [
        "제목", "일시를 입력하세요", "본문", "담당자#1", "담당자#2", "내용#1", "내용#2", "성명", "소속"], str(res)[:400])
    check(f"{tool}: tells how to fill", "fields=" in res.get("fields_usage", ""))
    check(f"{tool}: empty fields, guide shown apart", not any(f["filled"] or "text" in f for f in res["fields"])
          and res["fields"][0].get("guide") == "제목을 넣으세요")
err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(base)})
check("document without fields has no fields entry", not err and "fields" not in res)
err, res = call(port, "read_hwpx", source)
check("read_hwpx does not list fields", not err and "fields" not in res and "slots_hwpx" in res["to_fill_blanks"], str(res)[:200])

# ---------------------------------------------------------------- 채우기
err, res, root = fill(FILL)
check("fill: ok and structure PASS", not err and res["validate"]["status"] == "PASS" and res["page_guard"]["status"] == "PASS"
      and res["edit"]["fields_filled"] == 7, str(res)[:400])
if root is not None:
    check("fill: text around the field stays", text_of(paragraph(root, "제목: ")) == "제목: 과학 탐구 발표대회 운영 계획 알림 끝")
    check("fill: value uses the look before the field, not the guide look",
          runs(paragraph(root, "3월 25일")) == [(bold, "안내"), (normal, " 3월 25일 오후 2시 끝")],
          str(runs(paragraph(root, "3월 25일"))))
    check("fill: line break stays in one paragraph", len(list(paragraph(root, "첫째 줄입니다").iter(HP + "lineBreak"))) == 1
          and text_of(paragraph(root, "첫째 줄입니다")) == "본문 첫째 줄입니다둘째 줄입니다")
    check("fill: same name fills every field", text_of(paragraph(root, "김하나")) == "김하나 / 김하나")
    check("fill: numbered name fills one field", text_of(paragraph(root, "둘째 내용")) == "내용 / 둘째 내용")
    check("fill: only filled fields are marked", [begin(root, n).get("dirty") for n in range(101, 110)]
          == ["1", "1", "1", "1", "1", "0", "1", "1", "0"])
    check("fill: field marks stay paired", len(list(root.iter(HP + "fieldBegin"))) == len(list(root.iter(HP + "fieldEnd"))) == 9)
    again = {"hwpx_base64": res["hwpx_base64"]}
    err, listed = call(port, "slots_hwpx", again)
    check("filled field with two lines reads as two words", not err and listed["fields"][2].get("text") == "첫째 줄입니다 둘째 줄입니다")
    first = listed["fields"][0] if not err else {}
    check("filled field shows its text", first.get("filled") is True and first.get("text") == FILL[0]["text"], str(first))
    err, res, root = fill([{"name": "제목", "text": "새 제목"}, {"name": "본문", "text": ""}], again)
    check("refill replaces, empty text clears", not err and text_of(paragraph(root, "제목: ")) == "제목: 새 제목 끝"
          and "첫째 줄" not in text_of(root) and not list(root.iter(HP + "lineBreak")), str(res)[:300])
err, res, root = fill({"제목": "이름과 글의 객체도 받음"})
check("fill: object form", not err and "이름과 글의 객체도 받음" in text_of(root), str(res)[:200])
err, res, root = fill([{"name": "본문", "text": "본문을 넣으세요"}])
check("fill: text equal to the guide still counts as filled", not err and begin(root, 103).get("dirty") == "1", str(res)[:200])
err, res, root = fill([{"name": "본문", "text": ""}, {"name": "제목", "text": "제목 글"}])
check("fill: empty text leaves an unfilled guide alone", not err and begin(root, 103).get("dirty") == "0"
      and res["edit"]["fields_filled"] == 1 and "본문을 넣으세요" in text_of(root), str(res)[:200])
err, res = call(port, "edit_hwpx", {**source, "slot_changes": [{"slot": "field:제목", "text": "자리로 채움"}], "return_base64": True})
check("slot_changes accepts field:<name>", not err and res["edit"]["fields_filled"] == 1, str(res)[:200])
err, res = call(port, "edit_hwpx", {**source, "changes": [{"old": "일시를 입력하세요", "new": "3월 25일"}], "return_base64": True})
root = None if err else sections(base64.b64decode(res["hwpx_base64"]))[SECTION]
check("changes on guide text marks the field and drops the guide look", not err and begin(root, 102).get("dirty") == "1"
      and runs(paragraph(root, "3월 25일")) == [(bold, "안내"), (normal, " 3월 25일 끝")], str(res)[:200])

# ---------------------------------------------------------------- 표 칸 예산
long = "아주 긴 이름을 표 칸 안에 넣어 봅니다 " * 12
err, res, _ = fill([{"name": "성명", "text": long}])
check("budget: field in a table cell", err and "예산" in str(res) and "성명" in str(res), str(res)[:300])
err, res, _ = fill([{"name": "성명", "text": long}], allow_over_budget=True)
check("budget: allowed when asked", not err and res["validate"]["status"] == "PASS", str(res)[:200])
err, res, _ = fill([{"name": "본문", "text": long}])
check("budget: field outside tables has no limit", not err and res["page_guard"]["status"] == "PASS", str(res)[:300])

# ---------------------------------------------------------------- 거부와 안내
for label, fields, needles in (
        ("unknown name lists real names", [{"name": "없는칸", "text": "값"}], ("없는칸", "제목", "본문")),
        ("same guide needs a number", [{"name": "내용", "text": "값"}], ("내용#1", "내용#2")),
        ("same field twice", [{"name": "담당자", "text": "값"}, {"name": "담당자#1", "text": "값"}], ("두 번", "담당자#1")),
        ("name repeated", [{"name": "제목", "text": "값"}, {"name": "제목", "text": "값"}], ("중복",)),
        ("missing text", [{"name": "제목"}], ("name·text",)),
        ("empty name", [{"name": " ", "text": "값"}], ("이름",)),
        ("not a list", "제목", ("fields",)),
        ("not text", [{"name": "제목", "text": 3}], ("문자열",)),
        ("24 letters without a space", [{"name": "제목", "text": "가" * 30}], ("띄어쓰기",))):
    err, res, _ = fill(fields)
    check(f"refuse: {label}", err and all(n in str(res) for n in needles), str(res)[:300])
err, res, _ = fill([{"name": "제목", "text": "값"}], {"hwpx_base64": b64(base)})
check("refuse: document without fields", err and "누름틀이 없습니다" in str(res), str(res)[:200])


def broken(root):
    fields_into(root)
    for end in [e for e in root.iter(HP + "fieldEnd") if e.get("beginIDRef") == "101"]:
        end.getparent().remove(end)                                                    # 끝 없는 누름틀
    table = paragraph(root, "성명").iterancestors(HP + "tbl").__next__()
    holder = table.getparent()                                                         # 표를 품은 누름틀
    start, stop = make_field(120, "표칸")
    holder.insert(0, start)
    holder.append(stop)


err, res = call(port, "slots_hwpx", {"hwpx_base64": b64(rebuild(base, broken))})
blocked = {f["name"]: f.get("blocked") for f in res.get("fields", [])} if not err else {}
check("broken: unpaired and table-holding fields are shown as blocked",
      bool(blocked.get("제목")) and bool(blocked.get("표칸")) and not blocked.get("본문"), str(blocked))
err, res, _ = fill([{"name": "제목", "text": "값"}], {"hwpx_base64": b64(rebuild(base, broken))})
check("broken: filling an unpaired field is refused", err and "끝 표시가 없는" in str(res), str(res)[:200])
err, res, root = fill([{"name": "본문", "text": "값"}], {"hwpx_base64": b64(rebuild(base, broken))})
check("broken: other fields can still be filled", not err and "본문 값" in text_of(root), str(res)[:200])


# ---------------------------------------------------------------- 문단 여럿에 걸친 누름틀
def spanning(root):
    first, last = paragraph(root, "가가가"), paragraph(root, "다다다")
    start, stop = make_field(130, "긴 글")
    first.find(HP + "run").insert(0, start)
    last.findall(HP + "run")[-1].append(stop)


err, res, root = fill([{"name": "긴 글", "text": "한 줄"}], {"hwpx_base64": b64(rebuild(base, spanning))})
check("spanning: filled, paragraphs kept", not err and res["page_guard"]["status"] == "PASS" and "한 줄" in text_of(root)
      and "가가가" not in text_of(root) and "다다다" not in text_of(root), str(res)[:300])

# ---------------------------------------------------------------- 내려받기 링크로 다시 만들어도 같다(로컬 폴더 길)
with tempfile.TemporaryDirectory() as folder:
    (Path(folder) / "양식.hwpx").write_bytes(form)
    os.environ["HWPX_FILES_DIR"] = folder
    try:
        err, res = call(port, "edit_hwpx", {"hwpx_path": "양식.hwpx", "fields": FILL, "return_base64": True})
        check("link: edit by path gives a link", not err and "download_url" in res, str(res)[:200])
        if not err:
            status, _, data = request(port, "GET", local_path(res["download_url"]))
            check("link: rebuilt document is the same", status == 200 and etree.tostring(sections(data)[SECTION])
                  == etree.tostring(sections(base64.b64decode(res["hwpx_base64"]))[SECTION]), str(status))
    finally:
        del os.environ["HWPX_FILES_DIR"]

# ---------------------------------------------------------------- 누름틀이 아주 많아도 시간이 문서 길이에 비례한다
root = etree.Element("root")
run = etree.SubElement(etree.SubElement(root, HP + "p"), HP + "run")
for n in range(60_000):                                       # 끝이 없는 누름틀 6만 개
    run.append(make_field(n, "이름", "안내")[0])
    etree.SubElement(run, HP + "t").text = "글"
started = time.process_time()
listed, hidden = hwpx_fields.describe_fields(root, 500)
spent = time.process_time() - started
check("60,000 unpaired fields stay fast", spent < 8 and len(listed) == 500 and hidden == 59_500 and all("blocked" in f for f in listed), f"{spent:.1f}s")

finish()
