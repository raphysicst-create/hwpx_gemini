"""고치기 시험에 쓰는 작은 HWPX 만들기: 도구로 만든 문서의 본문 XML을 시험에 맞게 바꾼다(사용자 표본은 쓰지 않는다)."""

from __future__ import annotations

import base64
import io
import zipfile
from typing import Callable

from lxml import etree

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
SECTION = "Contents/section0.xml"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def sections(data: bytes) -> dict[str, etree._Element]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: etree.fromstring(zf.read(n)) for n in sorted(zf.namelist())
                if n.startswith("Contents/section") and n.endswith(".xml")}


def rebuild(data: bytes, change: Callable[[etree._Element], None], extra: dict[str, bytes] | None = None) -> bytes:
    """첫 구역 XML을 change로 바꾸고 extra 항목을 더한 새 HWPX."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            body = source.read(info)
            if info.filename == SECTION:
                root = etree.fromstring(body)
                change(root)
                body = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(info, body)
        for name, body in (extra or {}).items():
            target.writestr(name, body)
    return out.getvalue()


def text_of(element: etree._Element) -> str:
    return "".join("".join(t.itertext()) for t in element.iter(HP + "t"))


def paragraph(root: etree._Element, needle: str) -> etree._Element:
    """needle이 든 가장 안쪽 문단."""
    return [p for p in root.iter(HP + "p") if needle in text_of(p)][-1]


def runs(p: etree._Element) -> list[tuple[str, str]]:
    """(글자 모양 번호, 글) 목록. 모양이 같은 이웃 run은 잇고 빈 run은 뺀다."""
    out: list[tuple[str, str]] = []
    for run in p.findall(HP + "run"):
        style, text = run.get("charPrIDRef"), "".join("".join(t.itertext()) for t in run.findall(HP + "t"))
        if out and out[-1][0] == style:
            out[-1] = (style, out[-1][1] + text)
        elif text:
            out.append((style, text))
    return out


def make_field(number: int, name: str, guide: str = "", dirty: str | None = "0") -> tuple[etree._Element, etree._Element]:
    """누름틀 시작·끝 요소(hp:ctrl로 싼 것)."""
    begin, end = etree.Element(HP + "ctrl"), etree.Element(HP + "ctrl")
    field = etree.SubElement(begin, HP + "fieldBegin", id=str(number), type="CLICK_HERE", name=name, editable="1")
    if dirty is not None:
        field.set("dirty", dirty)
    params = etree.SubElement(field, HP + "parameters", cnt="1", name="")
    command = f"Clickhere:set:48:Direction:wstring:{len(guide)}:{guide} HelpState:wstring:0:  "
    etree.SubElement(params, HP + "stringParam", name="Command").text = command
    etree.SubElement(end, HP + "fieldEnd", beginIDRef=str(number))
    return begin, end


def put_field(root: etree._Element, marker: str, number: int, name: str, guide: str = "", shown: bool = False,
              guide_style: str = "0", dirty: str | None = "0") -> None:
    """marker 글을 누름틀로 바꾼다. shown이면 한글처럼 안내문을 다른 글자 모양의 run에 둔다."""
    node = next(t for t in root.iter(HP + "t") if marker in (t.text or ""))
    before, after = node.text.split(marker, 1)
    begin, end = make_field(number, name, guide, dirty)
    run = node.getparent()
    node.text = before
    node.addnext(begin)
    tail_run = etree.Element(HP + "run", charPrIDRef=run.get("charPrIDRef"))
    tail_run.append(end)
    etree.SubElement(tail_run, HP + "t").text = after
    run.addnext(tail_run)
    if shown:
        guide_run = etree.Element(HP + "run", charPrIDRef=guide_style)
        etree.SubElement(guide_run, HP + "t").text = guide
        run.addnext(guide_run)
