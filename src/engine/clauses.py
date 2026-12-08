"""파서가 저장한 블록을 조항으로 나눈다 (결정적).

- 줄 하나가 조항 하나다. PDF는 문장 중간에서 줄이 바뀌므로 글머리로 시작하지 않는 줄을 앞줄에 잇는다.
- section_label = "상위 제목 > 하위 제목 > 문단 N".
  한글의 자동 번호는 텍스트에 없을 수 있어 번호 없는 짧은 제목도 낱말로 찾는다.
- clause_id = {doc_id}:{page 또는 0}:{seq}. seq 는 문서 전체 순번이다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from src.normalize import clean_text

MAX_CLAUSE = 1500
_MARK = re.compile(
    r"^\s*(?:제\s*\d+\s*[장절조]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]|[IVX]{1,4}\.|\d{1,2}(?:[.\-]\d{1,2})*[.)]|\(\d{1,2}\)|"
    r"[가-하][.)]|[①-⑳]|[□■○●◦◯❍◇◆▶▷※☞•·∙\-–*ㅇoO✓◎▪▫]\s)"
)
_TOP = re.compile(r"^\s*(?:제\s*\d+\s*[장절]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]|[IVX]{1,4}\.|\d{1,2}\.(?!\d)|[□■])\s*\S")
_SUB = re.compile(r"^\s*(?:\d{1,2}[.\-]\d{1,2}|[가-하][.)]|\(\d{1,2}\)|\d{1,2}\)|[○●◦◯❍◇◆▶ㅇ])\s*\S")
_VOCAB = re.compile(
    r"참가\s*자격|입찰\s*자격|자격\s*요건|사업\s*개요|사업\s*기간|입찰\s*(?:방법|방식|일정|보증금|무효|서)|"
    r"계약\s*(?:방법|방식)|예정\s*가격|낙찰자|제안서|제안\s*안내|공동\s*(?:계약|수급|도급)|하도급|"
    r"평가|배점|청렴|기타|유의\s*사항|문의|보안|과업|요구\s*사항|추진|현황|서식|투입\s*인력"
)
_ENDING = re.compile(r"(?:다|함|됨|임|음|것|요|오)[.\s]*$|[;:,]$")


@dataclass(frozen=True)
class Clause:
    clause_id: str
    doc_id: str
    seq: int
    page: int | None
    heading: str  # 이 조항이 속한 제목들 ("상위 > 하위")
    section_label: str
    text: str
    is_table: bool = False


def _join_pdf_lines(lines: Sequence[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if out and not _MARK.match(line) and len(out[-1]) > 25 and not _ENDING.search(out[-1]):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return out


def _pieces(text: str) -> Iterable[str]:
    """너무 긴 조항은 문장 끝에서 나눈다."""
    while len(text) > MAX_CLAUSE:
        cut = text.rfind(". ", 0, MAX_CLAUSE) + 1 or MAX_CLAUSE
        yield text[:cut].strip()
        text = text[cut:].strip()
    if text:
        yield text


def heading_level(line: str, is_table: bool) -> int:
    """1=상위 제목, 2=하위 제목, 0=본문."""
    if is_table or len(line) > 45 or _ENDING.search(line):
        return 0
    if _TOP.match(line):
        return 1
    if len(line) <= 30 and _VOCAB.search(line):
        return 2 if _SUB.match(line) else 0 if _MARK.match(line) else 1
    return 0


def split_clauses(
    doc_id: str, blocks: Iterable[Sequence], *, is_pdf: bool = False
) -> list[Clause]:
    """blocks: (text, page, is_table) 목록."""
    clauses: list[Clause] = []
    top = sub = ""
    para = 0
    for text, page, is_table in blocks:
        lines = [line for raw in text.split("\n") if (line := clean_text(raw))]
        if is_pdf:
            lines = _join_pdf_lines(lines)
        for line in lines:
            level = heading_level(line, is_table)
            if level == 1:
                top, sub, para = line, "", 0
            elif level == 2:
                sub, para = line, 0
            heading = " > ".join(h for h in (top, sub) if h)
            for piece in _pieces(line):
                para += 1
                seq = len(clauses) + 1
                label = f"{heading} > 문단 {para}" if heading else f"문단 {para}"
                clauses.append(
                    Clause(
                        f"{doc_id}:{page or 0}:{seq}",
                        doc_id,
                        seq,
                        page,
                        heading,
                        label,
                        piece,
                        bool(is_table),
                    )
                )
    return clauses
