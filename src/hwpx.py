"""HWPX 본문 읽기 (표준 라이브러리만, SPEC §16.2).

- 섹션은 content.hpf 의 itemref 순서로 읽는다(파일명 정렬 금지).
- 변경추적에서 삭제된 텍스트는 버린다.
- 표는 칸을 ' | ', 행을 줄바꿈으로 이어 붙인다. 머리말·꼬리말·수식은 읽지 않는다.
"""

from __future__ import annotations

import posixpath
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO

MAX_XML_BYTES = 100 * 1024 * 1024  # 압축 해제 폭탄 방지(섹션 하나의 상한)
_SKIP = {"header", "footer", "equation", "pageNum", "newNum", "linesegarray"}
_SPACE = {"tab", "nbSpace", "fwSpace"}


@dataclass(frozen=True)
class Block:
    """섹션 최상위 문단 하나. has_table 은 문단 안에 표가 있다는 뜻이다."""

    text: str
    has_table: bool


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Renderer:
    def __init__(self) -> None:
        self.deleting = False  # deleteBegin/End 는 문단을 넘을 수 있다

    def _inline(self, node: ET.Element) -> str:
        out = [] if self.deleting else [node.text or ""]
        for child in node:
            name = _local(child.tag)
            if name == "deleteBegin":
                self.deleting = True
            elif name == "deleteEnd":
                self.deleting = False
            elif not self.deleting:
                if name == "lineBreak":
                    out.append("\n")
                elif name in _SPACE:
                    out.append(" ")
                else:
                    out.append(self._inline(child))
            if not self.deleting:
                out.append(child.tail or "")
        return "".join(out)

    def render(self, node: ET.Element) -> str:
        name = _local(node.tag)
        if name in _SKIP:
            return ""
        if name == "t":
            return self._inline(node)
        if name == "tbl":
            rows = []
            for tr in (c for c in node if _local(c.tag) == "tr"):
                cells = [self.render(tc).strip() for tc in tr if _local(tc.tag) == "tc"]
                rows.append(" | ".join(c for c in cells if c))
            return "\n" + "\n".join(r for r in rows if r) + "\n"
        body = "".join(self.render(child) for child in node)
        return body + "\n" if name == "p" else body


def _tidy(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("​", "").replace("﻿", "")
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def section_names(zf: zipfile.ZipFile) -> list[str]:
    hpf_path = "Contents/content.hpf"
    root = ET.fromstring(zf.read(hpf_path))
    hrefs = {e.get("id"): e.get("href") or "" for e in root.iter() if _local(e.tag) == "item"}
    names = set(zf.namelist())
    out = []
    for ref in (e for e in root.iter() if _local(e.tag) == "itemref"):
        href = hrefs.get(ref.get("idref"), "")
        if not posixpath.basename(href).startswith("section"):
            continue
        joined = posixpath.join(posixpath.dirname(hpf_path), href)
        name = href if href in names else joined
        if name not in names:
            raise ValueError(f"content.hpf 의 섹션이 파일에 없습니다: {href}")
        out.append(name)
    return out


def read_blocks(path: Path | IO[bytes]) -> list[Block]:
    blocks = []
    renderer = _Renderer()
    with zipfile.ZipFile(path) as zf:
        for name in section_names(zf):
            if zf.getinfo(name).file_size > MAX_XML_BYTES:
                raise ValueError(f"섹션이 너무 큽니다: {name}")
            for para in ET.fromstring(zf.read(name)):
                if _local(para.tag) != "p":
                    continue
                text = _tidy(renderer.render(para))
                if text:
                    has_table = any(_local(e.tag) == "tbl" for e in para.iter())
                    blocks.append(Block(text, has_table))
    return blocks
