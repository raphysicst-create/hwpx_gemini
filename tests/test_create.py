"""일반 문서 세 종류의 구조·모양·링크 재생성과 양식 보존 고치기를 확인한다.

검증: py -3 tests/test_create.py (네트워크 없음, 로컬 시험 서버만 사용)
"""

from helpers import ROOT, call, check, finish, local_path, request, section_xml, start_server

import base64  # noqa: E402
import io  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402

from lxml import etree  # noqa: E402
from mcp_server import tools  # noqa: E402

import validate as validate_mod  # noqa: E402

port = start_server()
TEMP = ROOT / ".tmp" / "test_create"
TEMP.mkdir(parents=True, exist_ok=True)
SAMPLES = [
    ("현장체험학습 안내 가정통신문", "체험학습 안내", "현장체험학습을 다음과 같이 안내합니다.",
     "편한 신발과 물을 준비해 주세요.", "체험 장소"),
    ("학부모 상담 주간 안내문", "상담 신청 안내", "가정과 학교가 함께 학생의 성장을 살피는 상담 주간입니다.",
     "희망하는 상담 시간을 적어 주세요.", "상담 장소"),
    ("과학실 안전 수칙 한 장", "실험 전 확인", "모두의 안전을 위해 다음 수칙을 지켜 주세요.",
     "실험 전에 보안경을 착용합니다.", "실험 장소"),
]


def validate_bytes(data: bytes, name: str) -> bool:
    path = TEMP / name
    path.write_bytes(data)
    return validate_mod.validate(str(path)) == []


def blocks(heading: str, text: str, item: str, place: str) -> list[dict]:
    return [{"type": "heading", "level": 1, "text": heading},
            {"type": "text", "text": text},
            {"type": "item", "level": 1, "label": "일자", "text": "[실시 일자]"},
            {"type": "item", "level": 2, "text": item},
            {"type": "item", "level": 3, "text": "[준비물]"},
            {"type": "note", "text": "변경 사항은 별도로 안내합니다."},
            {"type": "table", "head": ["항목", "안내"], "rows": [[place, "[장소]"], ["문의", "[연락처]"]]}]


for number, (title, heading, text, item, place) in enumerate(SAMPLES):
    err, made = call(port, "create_hwpx", {"title": title, "org": "[학교 이름]",
                                         "blocks": blocks(heading, text, item, place), "return_base64": True})
    check(f"document {number}: create succeeds", not err, str(made)[:300])
    if err:
        continue
    data = base64.b64decode(made["hwpx_base64"])
    xml = section_xml(data)
    root = etree.fromstring(xml.encode())
    ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
    written = "".join(root.xpath(".//hp:t/text()", namespaces=ns))
    check(f"document {number}: validate PASS", validate_bytes(data, f"created_{number}.hwpx"))
    check(f"document {number}: title and body", title in written and text in written)
    check(f"document {number}: no automatic plan headings", "Ⅰ" not in xml and "목 적" not in xml)
    check(f"document {number}: plain title, no page number band",
          len(root.xpath(".//hp:tbl", namespaces=ns)) == 1 and not root.xpath(".//hp:pageNum", namespaces=ns))
    check(f"document {number}: ordinary bullets", all(marker in written for marker in ("○", "-", "·")))
    check(f"document {number}: blanks and lifetime", "[실시 일자]" in made.get("blanks", []) and made.get("link_open_for"))
    err, read = call(port, "read_hwpx", {"hwpx_link": made["download_url"]})
    check(f"document {number}: extracted text has no plan headings",
          not err and title in read["text"] and "Ⅰ" not in read["text"] and "목 적" not in read["text"], str(read)[:250])
    status, _, downloaded = request(port, "GET", local_path(made["download_url"]))
    check(f"document {number}: download 200 validates", status == 200 and validate_bytes(downloaded, f"download_{number}.hwpx"))
    err, edited = call(port, "edit_hwpx", {"hwpx_link": made["download_url"],
                                         "replacements": {"[실시 일자]": "3월 25일"}})
    check(f"document {number}: edit succeeds and keeps structure",
          not err and edited["validate"]["status"] == "PASS" and edited["page_guard"]["status"] == "PASS", str(edited)[:250])
    if not err:
        status, _, changed = request(port, "GET", local_path(edited["download_url"]))
        xml = section_xml(changed) if status == 200 else ""
        check(f"document {number}: edited link has new date", "3월 25일" in xml and "[실시 일자]" not in xml)

err, made = call(port, "create_hwpx", {"title": "안내", "blocks": [
    {"type": "chapter", "text": "목적"}, {"type": "section", "text": "안내 사항"},
    {"type": "box", "text": "핵심 안내"}, {"type": "text", "text": "내용"}], "return_base64": True})
check("old heading kinds: reported as ordinary headings", not err and any(
    "heading 소제목" in note for note in made.get("notes", [])), str(made)[:250])
if not err:
    xml = section_xml(base64.b64decode(made["hwpx_base64"]))
    check("old heading kinds: no Roman labels or boxes", "Ⅰ" not in xml and "<hp:tbl" not in xml and "목적" in xml)

err, merged = call(port, "create_hwpx", {"title": "붙임 포함 안내", "blocks": [
    {"type": "table", "head": ["항목", "내용", "비고"],
     "rows": [["안내", "<", "[실시 일자]"], ["^", "^", "확인"]]}],
    "attachments": [{"name": "신청서", "blocks": [{"type": "heading", "level": 2, "text": "신청 내용"},
                    {"type": "text", "text": "[학생 이름]"}]}], "return_base64": True})
check("merges and attachment: ordinary document validates",
      not err and validate_bytes(base64.b64decode(merged["hwpx_base64"]), "merged.hwpx"), str(merged)[:250])
check("default document filename", tools.download_filename({"kind": "document", "title": ""}) == "문서.hwpx")
err, result = call(port, "create_hwpx", {"blocks": [{"type": "text", "text": "내용"}]})
check("title required", err and "title" in str(result), str(result)[:150])

def created_text(tool: str, title: str, blocks: list[dict]) -> tuple[str, dict | str]:
    """만든 문서의 글(문단마다 한 줄)과 결과. 만들지 못하면 글은 빈 글."""
    err, made = call(port, tool, {"title": title, "blocks": blocks, "return_base64": True})
    if err:
        return "", made
    err, read = call(port, "read_hwpx", {"hwpx_base64": made["hwpx_base64"]})
    return ("" if err else read["text"]), made


# 음수 부호는 글머리표가 아니다(글머리표만 지운다)
MINUS = ["-5℃ 이하에서 보관", "-10% 할인", "–3점 감점", "- 준비물 확인", "-준비물 나눠 주기", "-3월 25일 운영", "– 2027. 3. 25. 발표", "-2027. 3. 26. 정리",
         "-1. 첫째 할 일", "-2) 둘째 할 일", "-3.5점 감점"]
KEPT = ["-5℃ 이하에서 보관", "-10% 할인", "–3점 감점", "-3.5점 감점"]
CUT = ["준비물 확인", "준비물 나눠 주기", "3월 25일 운영", "2027. 3. 25. 발표", "2027. 3. 26. 정리", "1. 첫째 할 일", "2) 둘째 할 일"]
for tool, marker in (("create_hwpx", "○"), ("compose_hwpx", "❍")):
    text, made = created_text(tool, "보관 방법", [{"type": "item", "level": 1, "text": line} for line in MINUS])
    lines = [line.removeprefix(marker).strip() for line in text.splitlines()]
    check(f"{tool}: minus signs stay, typed bullets go", all(x in lines for x in KEPT + CUT), str(made)[:200] + text)

# 물음표·#·별표가 든 보통 글은 거부하지 않는다
for label, block, expected in (
        ("question marks", {"type": "text", "text": "정말 가능할까?? 함께 생각해요"}, ["정말 가능할까?? 함께 생각해요"]),
        ("number sign", {"type": "text", "text": "# 1반 준비물"}, ["# 1반 준비물"]),
        ("lone stars", {"type": "text", "text": "A**B 형식"}, ["A**B 형식"]),
        ("Markdown heading mark is dropped", {"type": "text", "text": "## 준비물\n물과 모자"}, ["준비물", "물과 모자"]),
        ("bold over two lines", {"type": "text", "text": "**첫째 줄\n둘째 줄** 보통"}, ["첫째 줄", "둘째 줄 보통"]),
        ("table cell", {"type": "table", "head": ["항목", "수"], "rows": [["인원", "??"], ["**가\n나**", "1"]]}, ["??"])):
    text, made = created_text("create_hwpx", "글자 시험", [block])
    check(f"ordinary text accepted: {label}", all(line in text.splitlines() for line in expected), str(made)[:200] + text)
    check(f"no leftover bold marks: {label}", "**" not in text or label == "lone stars", text)
for label, line in (("broken encoding", "??? ????? ??"), ("only question marks", "?????"), ("Markdown table", "| 가 | 나 |\n| --- | --- |")):
    text, made = created_text("create_hwpx", "글자 시험", [{"type": "text", "text": line}])
    check(f"junk still refused: {label}", not text and "구조 검사" in str(made), str(made)[:200])
started = time.process_time()
for line in ("?" * 400_000, "**가" * 200_000, "?? " * 1 + " " * 400_000 + "가", "# " * 200_000):
    for _, pattern in validate_mod.BODY_JUNK:
        pattern.search(line)
check("junk patterns stay fast on long lines", time.process_time() - started < 2)

# 학교장 줄은 학교가 보내는 글에만
for title, line in (("동호회 정기 모임 안내", "토요일에 만납니다."), ("아파트 단수 안내", "물을 미리 받아 두세요."),
                    ("독서 노트", "신청 방법을 읽고 느낀 점"), ("제품 보증 신청", "구매 날짜를 적어 주세요.")):
    text, made = created_text("create_hwpx", title, [{"type": "text", "text": line}])
    check(f"no principal line: {title}", bool(text) and "장" not in text.splitlines()[-1], text)
for title, line, principal in (("체험학습 안내", "한빛초등학교에서 알립니다.", "한빛초등학교장"), ("상담 안내", "학부모님께 알립니다.", "[학교명]장")):
    text, made = created_text("create_hwpx", title, [{"type": "text", "text": line}])
    check(f"principal line with a note: {principal}", text.endswith(principal)
          and any(principal in note for note in made.get("notes", [])), str(made)[:200])
finish()
