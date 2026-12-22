"""일반 문서의 날짜·학교장 줄을 보완하고 제목·본문을 상자와 자동 장 번호 없이 그린다.

검증: py -3 tests/test_create.py
표와 문단은 기존 엔진을 써서 같은 구조 검사와 문서 전체 예산을 지킨다.
"""

from __future__ import annotations

import re
from typing import Any

from mcp_server import compose

BULLETS = {1: "○", 2: "-", 3: "·"}
DATE_PLACEHOLDER = "[작성 일자]"
DATE_RE = re.compile(r"\d{4}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}\s*\.?|"
                     r"\d{1,2}\s*월\s*\d{1,2}\s*일|\[[^\[\]]*(?:월|일|일자)[^\[\]]*\]")
PRINCIPAL_WORDS = ("가정통신문", "안내", "알림", "공고", "통지", "신청")
SCHOOL_LETTER_WORDS = ("가정통신문", "학부모")       # 학교 이름이 없어도 학교가 보내는 글로 보는 낱말
SCHOOL_RE = re.compile(r"[가-힣A-Za-z0-9]+(?:초등학교|중학교|고등학교)")
PRINCIPAL_RE = re.compile(r"학교장|교장|(?:초등학교|중학교|고등학교)장|\[학교명\]장")
FOOTER_TAIL_BLOCKS = 3


def block_text(block: dict) -> str:
    """본문·표·꼬리말 판단에 쓰는 표시 글만 모은다."""
    return "\n".join(str(value) for value in (
        block.get("label", ""), block.get("text", ""), block.get("caption", ""),
        *block.get("head", []), *(cell for row in block.get("rows", []) for cell in row)))


def add_footer(params: dict, notes: list[str]) -> dict:
    """검사한 일반 문서 입력에만 날짜·학교장 줄을 한 번 붙인다."""
    blocks = list(params["blocks"])
    body = "\n".join(block_text(block) for block in blocks)
    content = params["title"] + "\n" + body
    tail = "\n".join(block_text(block) for block in blocks[-FOOTER_TAIL_BLOCKS:])
    if not DATE_RE.search(tail):
        blocks.append({"type": "text", "text": DATE_PLACEHOLDER, "align": "center"})
        notes.append("문서 끝에 날짜 줄([작성 일자])을 붙였습니다. 날짜를 말하면 edit_hwpx로 그 칸을 고칩니다.")
    school = SCHOOL_RE.search(content)
    # 동호회·아파트 안내문이나 개인 기록에는 학교장 줄을 붙이지 않는다: 학교 이름이나 학교가 보내는 글이라는 낱말이 있을 때만.
    if (any(word in content for word in PRINCIPAL_WORDS) and not PRINCIPAL_RE.search(body)
            and (school or any(word in content for word in SCHOOL_LETTER_WORDS))):
        principal = (school[0] if school else "[학교명]") + "장"
        blocks.append({"type": "text", "text": principal, "align": "center"})
        notes.append(f"문서 끝에 {principal} 줄을 붙였습니다. 필요 없으면 edit_hwpx로 지웁니다.")
    return {**params, "blocks": blocks}


def normalize_blocks(blocks: list[dict], warnings: list[str]) -> list[dict]:
    """계획서 전용 제목도 일반 소제목으로 바꾸고, 일반 문서의 단계 범위를 확인한다."""
    out = []
    converted = False
    for block in blocks:
        b = dict(block)
        if b["type"] in ("chapter", "section", "box"):
            converted = True
            text = " ".join(x for x in (b.get("label"), b["text"]) if x)
            b = {"type": "heading", "level": 2 if b["type"] == "section" else 1, "text": text}
        if b["type"] == "item" and b["level"] not in BULLETS:
            raise compose.ComposeError("일반 문서의 item.level은 1~3 정수여야 합니다.")
        out.append(b)
    message = "일반 문서의 chapter·section·box 블록은 번호와 상자 없는 heading 소제목으로 바꿨습니다."
    if converted and message not in warnings:
        warnings.append(message)
    return out


def render_title(bd: Any, title: str) -> None:
    """가운데 굵은 제목 한 줄(긴 제목은 자연스럽게 줄을 나눈다)."""
    bd.paragraph([(title, bd.ch(pt=18, bold=True))],
                 bd.styles.para(align="CENTER", line=150, next_=900, keep_next=True, word_break=True))


def render_blocks(bd: Any, blocks: list[dict]) -> None:
    """기존 Builder의 문단·표 기능으로 일반 문서 블록을 그린다."""
    look = bd.look
    for b in blocks:
        kind = b["type"]
        if kind == "pagebreak":
            bd.page_break()
        elif kind == "blank":
            bd.paragraph([("", bd.ch())], bd.styles.para(line=look.line))
        elif kind == "heading":
            bd.space_after_float(600)
            title = " ".join(compose._plain(b["text"]).splitlines())
            bd.paragraph([(title, bd.ch(pt=13 if b["level"] == 1 else 12, bold=True))],
                         bd.styles.para(line=look.line, prev=600, next_=250, keep_next=True))
        elif kind == "item":
            text = compose.LEADING_MARKER_RE.sub("", b["text"], count=1).strip()
            bd.item(text, b["level"], BULLETS[b["level"]], b.get("label"), 0.0)
        elif kind == "note":
            text = b["text"].strip()
            text = text[1:].lstrip() if text.startswith("※") else text
            bd.item(text, b.get("level") or 1, "※", None, 0.0)
        elif kind == "text":
            normal, bold = bd.ch(bold=b["bold"]), bd.ch(bold=True)
            for part in b["text"].split("\n"):
                bd.paragraph(compose._runs_from_text(part, normal, bold),
                             bd.styles.para(align=b["align"].upper(), line=look.line,
                                            word_break=b["align"] in ("center", "right")))
        elif kind == "table":
            bd.table(b["head"], b["rows"], b["widths"], b["caption"])
