"""치환 엔진 시험: 글자 모양 보존, 한 번에 여러 치환, 숫자 토막 보호, 구역이 여럿인 문서.

검증: python tests/test_edit_engine.py (네트워크 없음, 로컬 시험 서버만 사용)
"""

from helpers import call, check, finish, local_path, request, start_server

import base64  # noqa: E402
import random  # noqa: E402
import time  # noqa: E402

from lxml import etree  # noqa: E402

from hwpx_samples import HP, b64, paragraph, rebuild, runs, sections, text_of  # noqa: E402

import edit_hwpx  # noqa: E402

port = start_server()


def create(*lines):
    err, made = call(port, "create_hwpx", {"title": "고치기 시험", "return_base64": True,
                                           "blocks": [{"type": "text", "text": line} for line in lines]})
    check("sample created", not err, str(made)[:200])
    return base64.b64decode(made["hwpx_base64"])


def edit(data, changes, **extra):
    err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(data), "return_base64": True,
                                       "changes": [{"old": old, "new": new} for old, new in changes], **extra})
    return err, res, None if err else base64.b64decode(res["hwpx_base64"])


# ---------------------------------------------------------------- 글자 모양(굵기) 보존
for label, line, old, new, expected in (
        ("normal then bold", "행사는 3월 **25일** 오후에 합니다", "3월 25일", "4월 25일",
         [("n", "행사는 4월 "), ("b", "25일"), ("n", " 오후에 합니다")]),
        ("bold then normal", "**3월** 25일 오후에 합니다", "3월 25일", "3월 26일",
         [("b", "3월"), ("n", " 26일 오후에 합니다")]),
        ("change on both sides", "**3월** 25일 오후에 합니다", "3월 25일", "4월 26일",
         [("b", "4월"), ("n", " 26일 오후에 합니다")]),
        ("different text, halves: the first run", "장소는 시청**각실**입니다", "시청각실", "과학관",
         [("n", "장소는 과학관입니다")]),
        ("different text: the run holding most of it", "장소는 시**청각실**입니다", "시청각실", "과학관",
         [("n", "장소는 "), ("b", "과학관"), ("n", "입니다")]),
        ("change away from bold text", "**중요** 장소는 시청각실입니다", "시청각실", "과학관",
         [("b", "중요"), ("n", " 장소는 과학관입니다")])):
    data = create(line)
    before = runs(paragraph(sections(data)["Contents/section0.xml"], line.replace("**", "")[:4]))
    bold = {style for style, text in before if f"**{text}**" in line}
    err, res, out = edit(data, [(old, new)])
    check(f"runs: {label}: edit ok", not err and res["validate"]["status"] == "PASS"
          and res["page_guard"]["status"] == "PASS", str(res)[:300])
    if out:
        after = runs(paragraph(sections(out)["Contents/section0.xml"], expected[0][1][:4]))
        check(f"runs: {label}: every other letter keeps its look",
              [("b" if style in bold else "n", text) for style, text in after] == expected, str(after))

# ---------------------------------------------------------------- 한 번에 여러 치환
for label, line, changes, expected in (
        ("chain", "3월 준비, 4월 신청, 5월 행사", [("3월", "4월"), ("4월", "5월"), ("5월", "6월")], "4월 준비, 5월 신청, 6월 행사"),
        ("swap", "담당 김하나, 보조 이두리", [("김하나", "이두리"), ("이두리", "김하나")], "담당 이두리, 보조 김하나"),
        ("longer old text wins", "과학 탐구 대회와 과학 탐구", [("과학 탐구", "수학 놀이"), ("과학 탐구 대회", "체육 행사")],
         "체육 행사와 수학 놀이")):
    err, res, out = edit(create(line), changes)
    check(f"one pass: {label}", not err and expected in text_of(sections(out)["Contents/section0.xml"]), str(res)[:300])

# ---------------------------------------------------------------- 숫자 토막
err, res, out = edit(create("5명, 25명, 105명, 5명씩", "예산 1,150,000원 중 150,000원"),
                     [("5명", "7명"), ("150,000원", "160,000원")])
text = "" if err else text_of(sections(out)["Contents/section0.xml"])
check("number: only whole numbers change", "7명, 25명, 105명, 7명씩" in text and "1,150,000원 중 160,000원" in text, text[:200])
notes = " ".join(res.get("notes", [])) if not err else ""
check("number: skipped places are reported", "'25명'" in notes and "'105명'" in notes and "'1,150,000원'" in notes, notes)
err, res, _ = edit(create("2027학년도 계획"), [("27학년도", "28학년도")])
check("number: nothing changed is an error that shows the whole number", err and "'2027학년도'" in str(res)
      and "숫자 전체" in str(res), str(res)[:300])
err, res, out = edit(create("2027학년도 3.25 계획"), [("2027학년도", "2028학년도"), ("25", "26")])
check("number: whole year and day after a dot change", not err
      and "2028학년도 3.26" in text_of(sections(out)["Contents/section0.xml"]), str(res)[:300])

for label, line, changes, expected, noted in (
        ("unit after a decimal", "물 1.2kg, 모래 2kg, 0.5%와 5%", [("2kg", "3kg"), ("5%", "7%")],
         "물 1.2kg, 모래 3kg, 0.5%와 7%", ("'1.2kg'", "'0.5%'")),
        ("whole part of a decimal", "물 약 1.2kg, 약 1 묶음", [("약 1", "약 2")], "물 약 1.2kg, 약 2 묶음", ("'약 1.2'",)),
        ("whole decimal", "물 1.2kg", [("1.2kg", "1.5kg")], "물 1.5kg", ()),
        ("day in a date still changes", "운영 3.25(금)", [("25(금)", "26(토)")], "운영 3.26(토)", ())):
    err, res, out = edit(create(line), changes)
    text, notes = ("", "") if err else (text_of(sections(out)["Contents/section0.xml"]), " ".join(res.get("notes", [])))
    check(f"decimal: {label}", expected in text and all(n in notes for n in noted)
          and bool(noted) == ("더 긴 숫자" in notes), str(res)[:200] + text)
dates = etree.Element("root")                     # 문서를 만들 때는 날짜 표기가 다듬어지므로 엔진에 바로 넣는다
etree.SubElement(etree.SubElement(etree.SubElement(dates, HP + "p"), HP + "run"), HP + "t").text = "2027.3.25까지, 2027.3.25"
edit_hwpx.replace_text(dates, {"25까지": "28까지", "2027.3": "2027.4"})
check("decimal: dates with a year are not decimals", text_of(dates) == "2027.4.28까지, 2027.4.25", text_of(dates))
started = time.process_time()
long = etree.Element("root")
etree.SubElement(etree.SubElement(etree.SubElement(long, HP + "p"), HP + "run"), HP + "t").text = "1." * 300_000 + "2kg"
edit_hwpx.replace_text(long, {"1.": "3."})
check("decimal: long dotted digits stay fast", time.process_time() - started < 8, f"{time.process_time() - started:.1f}s")

# ---------------------------------------------------------------- 무작위 대조: 글은 단순한 한 번 치환과 같고, 안 바뀐 글자는 제 모양
rng = random.Random(20261222)


def simple(line, table):
    """기준 답: 앞에서부터 가장 긴 옛 글을 바꾼다. 숫자 토막은 건너뛴다(쉼표 없는 글만 쓴다)."""
    out, at = [], 0
    while at < len(line):
        for old in sorted(table, key=len, reverse=True):
            end = at + len(old)
            if line.startswith(old, at) and not (old[0].isdigit() and at and line[at - 1].isdigit()) \
                    and not (old[-1].isdigit() and line[end:end + 1].isdigit()):
                out.append((table[old], None))
                at = end
                break
        else:
            out.append((line[at], at))
            at += 1
    return out


wrong = []
for _ in range(3000):
    line = "".join(rng.choice("가나다 12") for _ in range(rng.randint(1, 24)))
    table = {"".join(rng.choice("가나다 12") for _ in range(rng.randint(2, 4))):
             "".join(rng.choice("가나다라 123") for _ in range(rng.randint(0, 5))) for _ in range(rng.randint(1, 4))}
    p = etree.Element(HP + "p")
    styles = []
    while len(styles) < len(line):
        size = rng.randint(1, 6)
        t = etree.SubElement(etree.SubElement(p, HP + "run", charPrIDRef=str(rng.randint(0, 9))), HP + "t")
        t.text = line[len(styles):len(styles) + size]
        styles += [t.getparent().get("charPrIDRef")] * len(t.text)
    root = etree.Element("root")
    root.append(p)
    want = simple(line, table)
    edit_hwpx.replace_text(root, table)
    got = [(ch, style) for style, text in runs(p) for ch in text]
    if "".join(ch for ch, _ in got) != "".join(ch for ch, _ in want):
        wrong.append((line, table, text_of(p)))
        continue
    at = 0
    for ch, source in want:                       # 바뀌지 않은 글자의 모양
        if source is not None and got[at][1] != styles[source]:
            wrong.append((line, table, "모양", at))
            break
        at += len(ch)
check("random 3,000 paragraphs: same text as a plain single pass, untouched letters keep their look", not wrong, str(wrong[:2]))

# ---------------------------------------------------------------- 많은 자리에서도 시간이 묶여 있다
root = etree.Element("root")
p = etree.SubElement(root, HP + "p")
etree.SubElement(etree.SubElement(p, HP + "run"), HP + "t").text = "가11" * 700_000
started = time.process_time()
try:
    edit_hwpx.replace_text(root, {"가11" * n + "가1": "나" for n in range(60)})
    stopped = ""
except SystemExit as exc:
    stopped = str(exc.code)
except Exception as exc:                          # 시험이 멈추지 않고 실패로 적히게
    stopped = repr(exc)
spent = time.process_time() - started
check("huge number of matches stops within the step limit", spent < 10 and "너무 많습니다" in stopped, f"{spent:.1f}s {stopped}")
print(f"INFO huge replace stopped after {spent:.2f}s")

# ---------------------------------------------------------------- 구역이 여럿인 문서
data = create("첫 구역 글입니다", "담당자 김하나")
second = sections(create("둘째 구역 글입니다", "담당자 김하나"))["Contents/section0.xml"]
tenth = sections(create("열째 구역 글입니다"))["Contents/section0.xml"]
data = rebuild(data, lambda root: None, {"Contents/section10.xml": etree.tostring(tenth, encoding="UTF-8"),
                                         "Contents/section1.xml": etree.tostring(second, encoding="UTF-8")})
one = create("첫 구역 글입니다", "담당자 김하나")
_, slots_one = call(port, "slots_hwpx", {"hwpx_base64": b64(one)})
err, slots = call(port, "slots_hwpx", {"hwpx_base64": b64(data)})
check("sections: first section keeps its slot numbers", not err
      and [s for s in slots_one["slots"] if s in slots["slots"]] == slots_one["slots"], str(slots)[:300])
check("sections: sections in number order", [s["preview"] for s in slots["slots"] if "구역 글" in s["preview"]]
      == ["첫 구역 글입니다", "둘째 구역 글입니다", "열째 구역 글입니다"], str(slots)[:300])
err, res, out = edit(data, [("김하나", "이두리"), ("둘째 구역", "두번째 곳"), ("열째 구역", "마지막 곳")])
check("sections: replace reaches every section", not err and res["validate"]["status"] == "PASS"
      and res["page_guard"]["status"] == "PASS" and res["edit"]["text_replacements"] == 4, str(res)[:300])
if out:
    after = sections(out)
    check("sections: each section changed in its own file", "두번째 곳 글" in text_of(after["Contents/section1.xml"])
          and "마지막 곳 글" in text_of(after["Contents/section10.xml"]) and "이두리" in text_of(after["Contents/section0.xml"])
          and "김하나" not in "".join(map(text_of, after.values())))
    check("sections: root tags stay section roots", all(etree.QName(r).localname == "sec" for r in after.values()))
key = next(s["key"] for s in slots["slots"] if s["preview"] == "둘째 구역 글입니다")
err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(data), "slot_changes": [{"slot": key, "text": "둘째 구역 새 글"}],
                                   "return_base64": True})
check("sections: slot in the second section", not err and "둘째 구역 새 글" in text_of(
    sections(base64.b64decode(res["hwpx_base64"]))["Contents/section1.xml"]), str(res)[:300])
err, res = call(port, "edit_hwpx", {"hwpx_base64": b64(data), "slot_changes": [{"slot": key, "text": "예산을 넘는 아주 길고 긴 글입니다"}]})
check("sections: budget is checked in the second section", err and "예산" in str(res), str(res)[:200])

finish()
