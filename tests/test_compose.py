"""계획(안) 만들기: 예시 입력마다 HWPX를 만들고 validate PASS·제목·모양을 본다(서버 없이 tools를 바로 부름)."""

from helpers import check, finish  # helpers가 경로·시험용 비밀 값을 맞춘다

import zipfile  # noqa: E402

from lxml import etree  # noqa: E402

import validate as validate_mod  # noqa: E402

from mcp_server import compose as compose_mod, tools  # noqa: E402
from plan_samples import SAMPLES, SCIENCE_FAIR  # noqa: E402


def built(args):
    params, warnings = tools.compose_params(args)
    with tools.Workdir() as wd:
        path, report = tools.compose_document(wd, params)
        errors = validate_mod.validate(str(path))
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("Contents/section0.xml").decode("utf-8")
        text = tools.document_text(path)
        sums = tools.table_sum_notes(path)
    return errors, xml, text, warnings + report["warnings"], sums


for name, args in SAMPLES.items():
    errors, xml, text, _, _ = built(args)
    check(f"{name}: validate PASS", errors == [], str(errors[:3]))
    check(f"{name}: title on page 1", args["title"] in text.split("\n")[0] or args["title"] in text[:300], text[:120])

errors, xml, text, warnings, sums = built(SCIENCE_FAIR)
paras = text.split("\n")
check("plan: chapter box '목 적' and ❍ item", "목 적" in paras and "❍ 학생의 과학적 사고력과 문제 해결력 신장" in paras, str(paras[:12]))
check("plan: page number", "pageNum" in xml)
check("plan: no '끝.'", "끝." not in text)
check("plan: '<' merged 합계 over 2 columns", 'colSpan="2"' in xml and "&lt;" not in xml)
check("plan: attachment page break", 'pageBreak="1"' in xml)
check("plan: org on the right under the title", "과학교육부" in paras[:4], str(paras[:4]))
check("plan: blanks found", "[장소]" in tools.fixups.find_blanks(text))
check("plan: sums agree (no note)", sums == [], str(sums))

# 장이 11개를 넘어도 번호가 Ⅰ로 돌아가지 않고, 긴 번호도 칸 안에 한 줄로 든다
HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
titles = [f"Ⅰ. 추진 {n}" if n < 3 else f"XI. 추진 {n}" if n == 3 else f"Ⅺ. 추진 {n}" if n == 4 else f"추진 {n}" for n in range(1, 29)]
errors, long_xml, *_ = built({"title": "긴 계획(안)", "blocks": [
    b for t in titles for b in ({"type": "chapter", "text": t}, {"type": "text", "text": "글"})]})
boxes = []
for table in etree.fromstring(long_xml.encode()).iter(HP + "tbl"):
    cells = [("".join(t.text or "" for t in c.iter(HP + "t")), int(c.find(HP + "cellSz").get("width"))) for c in table.iter(HP + "tc")]
    if len(cells) == 3 and cells[2][0].startswith("추진"):
        boxes.append(cells)
numbers = [cells[0][0] for cells in boxes]
check("28 chapters: numbered to the end", errors == [] and "".join(numbers[:10]) == "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ" and numbers[10:]
      == "XI XII XIII XIV XV XVI XVII XVIII XIX XX XXI XXII XXIII XXIV XXV XXVI XXVII XXVIII".split(), str(numbers))
check("28 chapters: typed numbers are removed", [cells[2][0] for cells in boxes] == [f"추진 {n}" for n in range(1, 29)])
check("28 chapters: every box is as wide as the page text", len({sum(w for _, w in cells) for cells in boxes}) == 1)
check("28 chapters: short numbers keep the old width, long ones get more",
      {w for (_, w), *_ in boxes[:10]} == {3229} and boxes[17][0][1] > 4500, str([c[0] for c in boxes]))
check("chapter numbers never repeat", len({compose_mod._roman(n) for n in range(1, 401)}) == 400
      and compose_mod._roman(49) == "XLIX" and compose_mod._roman(388) == "CCCLXXXVIII")

# 합계가 틀리면 알린다
bad_sum = {"title": "예산 계획(안)", "blocks": [{"type": "table", "head": ["품목", "금액(원)"],
           "rows": [["가", "100"], ["나", "200"], ["합계", "999"]]}]}
check("wrong total is noted", any("합계가 맞지 않음" in n for n in built(bad_sum)[4]))

# style 키는 무엇이 와도 계획(안)으로 만든다(다른 문서 꼴은 없다)
e1, x1, *_ = built({**SCIENCE_FAIR, "style": "plan"})
e2, x2, *_ = built({**SCIENCE_FAIR, "style": "something-else"})
check("style key ignored: same document", e1 == e2 == [] and x1 == x2 == xml)

# 틀린 요일은 바로잡고 알린다
fixed = tools.fixups.fix_tree({"t": "2027. 3. 25.(월)"}, None, [])
check("weekday fixed", fixed["t"] == "2027. 3. 25.(목)", str(fixed))

# 입력 상한
try:
    tools.compose_params({"title": "t", "blocks": [{"type": "text", "text": "가"}] * 401})
    check("too many blocks refused", False)
except tools.ToolError as exc:
    check("too many blocks refused", "블록이 너무 많습니다" in str(exc), str(exc))
try:
    tools.compose_params({"title": "t", "blocks": []})
    check("empty blocks refused", False)
except tools.ToolError:
    check("empty blocks refused", True)

finish()
