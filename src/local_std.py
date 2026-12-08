"""지방자치단체 예규(장 > 절 > 관 > 1. > 가.) 청킹. 입력은 src.hwpx.read_blocks 결과.

- 본문의 장은 표가 아닌 '제N장 …' 문단에서 시작한다. 표로 된 같은 제목은 장 표지(간지)다.
- 장 표지와 순서(목차), 부칙, 장 끝의 별표·서식은 뺀다. 본문 안의 표는 기준이므로 남긴다.
- 절·관·'1.'·'가.' 는 바로 다음 순서일 때만 제목으로 본다
  ("제5절 제3관 '9' …에 따른다" 같은 참조 문장을 제목으로 보지 않기 위해서다).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.corpus import MAX_CHARS, clean, split_long
from src.hwpx import Block

LETTERS = "가나다라마바사아자차카타파하"
_CHAPTER = re.compile(r"^제(\d+)장(?:의(\d+))?\s*(.*)$")
_SECTION = re.compile(r"^제(\d+)절(?:의(\d+))?\s*(.*)$")
_PART = re.compile(r"^제(\d+)관\s*(.*)$")
_NUMBER = re.compile(r"^(\d{1,2})\.\s*(?!\d)(\S.*)$")
_LETTER = re.compile(rf"^([{LETTERS}])\.\s*\S")
_ADDENDUM = re.compile(r"^부\s*칙")
_ANNEX = re.compile(r"^[<\[【〈]\s*별\s*[표지]")
_ANNEX_TITLE = re.compile(r"^별표와\s*별지\s*서식")


@dataclass
class Unit:
    """번호 항목 하나(또는 장·절 바로 아래의 앞부분)."""

    key: str
    label: str
    blocks: list[str] = field(default_factory=list)


@dataclass
class Split:
    units: list[Unit]
    skipped: dict[str, list[str]]  # 이유별로 뺀 문단


def _key(prefix: str, match: re.Match[str]) -> str:
    return f"{prefix}{match[1]}" + (f"-{match[2]}" if match[2] else "")


def _chapters(blocks: Sequence[Block]) -> tuple[list[list[Block]], dict[str, list[str]]]:
    """장별 문단 묶음(첫 원소가 장 제목)과 뺀 문단."""
    skipped: dict[str, list[str]] = {"front": [], "divider": [], "addendum": [], "annex": []}
    chapters: list[list[Block]] = []
    state = "front"
    for block in blocks:
        first = block.text.split("\n")[0]
        heading = _CHAPTER.match(first)
        if heading and "···" in first:  # 전체 목차
            heading = None
        if state != "addendum" and chapters and not block.has_table and _ADDENDUM.match(first):
            state = "addendum"
        if state == "addendum":
            skipped["addendum"].append(block.text)
        elif heading and block.has_table:
            state = "divider"
            skipped["divider"].append(block.text)
        elif heading and state == "divider":
            state = "body"
            chapters.append([block])
        elif state == "body":
            chapters[-1].append(block)
        else:
            skipped[state].append(block.text)
    return chapters, skipped


def _cut_annex(chapter: list[Block]) -> tuple[list[Block], list[Block]]:
    """장 끝의 별표·서식을 떼어 낸다.

    '별표와 별지서식' 제목이 있으면 거기부터(그 안에서 절 번호가 다시 시작한다),
    없으면 마지막 절 제목 뒤에서 처음 나오는 <별표>·[별지]부터 장 끝까지다.
    """
    for i, block in enumerate(chapter):
        if i and _ANNEX_TITLE.match(block.text):
            return chapter[:i], chapter[i:]
    last = max(
        (i for i, b in enumerate(chapter) if not b.has_table and _SECTION.match(b.text)),
        default=0,
    )
    for i in range(last + 1, len(chapter)):
        if _ANNEX.match(chapter[i].text):
            return chapter[:i], chapter[i:]
    return chapter, []


def split_units(blocks: Sequence[Block]) -> Split:
    chapters, skipped = _chapters(blocks)
    units: list[Unit] = []
    for chapter in chapters:
        body, annex = _cut_annex(chapter)
        skipped["annex"] += [b.text for b in annex]
        head = _CHAPTER.match(body[0].text.split("\n")[0])
        assert head
        chapter_key, chapter_label = _key("c", head), body[0].text.replace("\n", " ")
        units.append(Unit(chapter_key, chapter_label, [body[0].text]))
        key, label = chapter_key, chapter_label
        section_key, section_label = chapter_key, chapter_label
        last_section = last_part = number = 0
        for block in body[1:]:
            title = block.text.replace("\n", " ")
            section = None if block.has_table else _SECTION.match(block.text)
            part = None if block.has_table else _PART.match(block.text)
            item = None if block.has_table else _NUMBER.match(block.text.split("\n")[0])
            if section and int(section[1]) == last_section + 1:
                last_section, last_part, number = last_section + 1, 0, 0
                section_key = key = f"{chapter_key}:{_key('s', section)}"
                section_label = label = f"{chapter_label} > {title}"
                units.append(Unit(key, label, [block.text]))
            elif part and int(part[1]) == last_part + 1:
                last_part, number = last_part + 1, 0
                key = f"{section_key}:k{last_part}"
                label = f"{section_label} > {title}"
                units.append(Unit(key, label, [block.text]))
            elif item and int(item[1]) == number + 1:
                number += 1
                name = item[0] if len(item[0]) <= 60 else f"{number}."
                units.append(Unit(f"{key}:{number}", f"{label} > {name}", [block.text]))
            else:
                units[-1].blocks.append(block.text)
    return Split(units, skipped)


def _letter_groups(blocks: Sequence[str]) -> list[tuple[str | None, list[str]]]:
    groups: list[tuple[str | None, list[str]]] = [(None, [])]
    expected = 0
    for text in blocks:
        match = _LETTER.match(text)
        if match and expected < len(LETTERS) and match[1] == LETTERS[expected]:
            groups.append((match[1], []))
            expected += 1
        groups[-1][1].append(text)
    return [g for g in groups if g[1]]


def chunk_units(base: Mapping[str, Any], split: Split) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def emit(key: str, label: str, raw: str) -> None:
        pieces = split_long(raw)
        for n, piece in enumerate(pieces, 1):
            text = clean(piece)
            if not text:
                continue
            part = n if len(pieces) > 1 else None
            out.append(
                {
                    **base,
                    "chunk_id": f"{base['source_id']}:{key}" + (f":p{part}" if part else ""),
                    "article": None,
                    "article_sub": None,
                    "paragraph": None,
                    "item": None,
                    "part": part,
                    "seq": len(out) + 1,
                    "article_label": label,
                    # 어느 장·절의 기준인지 text 에만 붙인다. raw_text 는 원문 그대로.
                    "text": f"{label}\n{text}",
                    "raw_text": piece,
                }
            )

    for unit in split.units:
        raw = "\n".join(unit.blocks)
        groups = _letter_groups(unit.blocks)
        if len(raw) <= MAX_CHARS or len(groups) < 2:
            emit(unit.key, unit.label, raw)
            continue
        for letter, texts in groups:
            key = f"{unit.key}:{letter}" if letter else unit.key
            label = f"{unit.label} > {letter}." if letter else unit.label
            emit(key, label, "\n".join(texts))
    return out
