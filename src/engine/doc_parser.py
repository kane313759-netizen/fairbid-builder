"""첨부문서 파서 (SPEC §16.2). 바이트를 받아 문단 블록을 돌려준다.

- 형식은 확장자가 아니라 내용(매직 바이트)으로 정한다.
- 예외를 밖으로 던지지 않는다. 읽지 못하면 status="failed" 와 reason 을 준다.
- HWP(구형)는 BodyText 본문을 읽는다. 암호·배포용 문서처럼 본문을 읽을 수 없을 때만
  PrvText(앞부분 미리보기)를 쓰고 partial 로 표시한다. 암호나 DRM 은 풀지 않는다.
- page 는 PDF 만 채운다.
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from src.hwpx import Block, _local, _tidy, read_blocks

PARSER_VERSION = "parser-1"

MAX_SECTION_BYTES = 100 * 1024 * 1024
MAX_PDF_PAGES = 2000
PDF_SECONDS = 150
ZIP_MAX_BYTES = 50 * 1024 * 1024
ZIP_MAX_FILES = 20

Status = Literal["full", "partial", "failed"]
DOC_TYPES = ("hwpx", "hwp", "pdf", "docx")


@dataclass
class ParsedDoc:
    file_type: str  # hwpx | hwpml | hwp | pdf | docx | zip | xlsx | … | unknown
    status: Status
    reason: str | None = None
    blocks: list[tuple[str, int | None, bool]] = field(default_factory=list)  # text, page, 표
    pages: int | None = None

    @property
    def chars(self) -> int:
        return sum(len(b[0]) for b in self.blocks)


class ParseError(Exception):
    """사유 코드를 담는 내부 예외."""


# ── 형식 판별 ────────────────────────────────────────────────


def sniff(data: bytes) -> str:
    head = data[:4096]
    if not data.strip(b"\0"):
        return "empty"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, ValueError, OSError):
            return "broken_zip"
        if "Contents/content.hpf" in names:
            return "hwpx"
        if "word/document.xml" in names:
            return "docx"
        for prefix, kind in (("xl/", "xlsx"), ("ppt/", "pptx")):
            if any(n.startswith(prefix) for n in names):
                return kind
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if b"<HWPML" in head or "<HWPML".encode("utf-16-le") in head:
        return "hwpml"
    return "unknown"


# ── HWP 5 ────────────────────────────────────────────────────

_PARA_HEADER, _PARA_TEXT, _CTRL_HEADER = 66, 67, 71
_ONE_CHAR = {0, 10, 13, *range(24, 32)}  # 나머지 제어 문자는 8글자(16바이트)를 차지한다
_SKIP_CTRL = {b"head", b"foot", b"tcmt"}  # 머리말, 꼬리말, 숨은 설명


def _hwp_text(payload: bytes) -> str:
    units = struct.unpack(f"<{len(payload) // 2}H", payload[: len(payload) // 2 * 2])
    out, i = bytearray(), 0
    while i < len(units):
        code = units[i]
        if code >= 32:
            out += struct.pack("<H", code)
            i += 1
        elif code in _ONE_CHAR:
            if code == 10:
                out += b"\n\0"
            elif code in (24, 30, 31):
                out += b"-\0" if code == 24 else b" \0"
            i += 1
        else:
            if code == 9:
                out += b" \0"
            i += 8
    return out.decode("utf-16-le", errors="replace")


def hwp_section_blocks(data: bytes) -> list[Block]:
    """BodyText 섹션 레코드에서 최상위 문단별 텍스트를 만든다."""
    blocks: list[Block] = []
    texts: list[str] = []
    has_table = False
    skip_level: int | None = None
    pos = 0

    def flush() -> None:
        nonlocal texts, has_table
        text = _tidy("\n".join(texts))
        if text:
            blocks.append(Block(text, has_table))
        texts, has_table = [], False

    while pos + 4 <= len(data):
        (header,) = struct.unpack_from("<I", data, pos)
        pos += 4
        tag, level, size = header & 0x3FF, (header >> 10) & 0x3FF, header >> 20
        if size == 0xFFF:
            if pos + 4 > len(data):
                raise ParseError("HWP_RECORD_TRUNCATED")
            (size,) = struct.unpack_from("<I", data, pos)
            pos += 4
        if pos + size > len(data):
            raise ParseError("HWP_RECORD_TRUNCATED")
        payload = data[pos : pos + size]
        pos += size
        if skip_level is not None:
            if level > skip_level:
                continue
            skip_level = None
        if tag == _PARA_HEADER and level == 0:
            flush()
        elif tag == _PARA_TEXT:
            texts.append(_hwp_text(payload))
        elif tag == _CTRL_HEADER:
            ctrl = payload[:4][::-1]
            if ctrl in _SKIP_CTRL:
                skip_level = level
            elif ctrl == b"tbl ":
                has_table = True
    flush()
    return blocks


def _inflate(raw: bytes) -> bytes:
    engine = zlib.decompressobj(-15)
    data = engine.decompress(raw, MAX_SECTION_BYTES)
    if engine.unconsumed_tail:
        raise ParseError("TOO_LARGE")
    return data


def _parse_ole(data: bytes) -> ParsedDoc:
    import olefile

    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        if not ole.exists("FileHeader"):
            return ParsedDoc("ole_other", "failed", "UNSUPPORTED_FORMAT")
        header = ole.openstream("FileHeader").read()
        if not header.startswith(b"HWP Document File") or len(header) < 40:
            return ParsedDoc("ole_other", "failed", "UNSUPPORTED_FORMAT")
        (flags,) = struct.unpack_from("<I", header, 36)
        reason = None
        if flags & 0b10:
            reason = "HWP_PASSWORD"
        elif flags & 0b100:
            reason = "HWP_DISTRIBUTION"
        elif flags & 0b10000:
            reason = "HWP_DRM"
        if reason is None:
            try:
                names = [
                    entry[1]
                    for entry in ole.listdir()
                    if len(entry) == 2
                    and entry[0] == "BodyText"
                    and re.fullmatch(r"Section\d+", entry[1])
                ]
                blocks: list[Block] = []
                for name in sorted(names, key=lambda n: int(n[7:])):
                    raw = ole.openstream(["BodyText", name]).read()
                    blocks += hwp_section_blocks(_inflate(raw) if flags & 1 else raw)
                if blocks:
                    return ParsedDoc("hwp", "full", None, [(b.text, None, b.has_table) for b in blocks])
                reason = "EMPTY_TEXT"
            except (ParseError, zlib.error, OSError, struct.error) as exc:
                reason = str(exc) if isinstance(exc, ParseError) else "HWP_BODY_BROKEN"
        preview = ""
        if reason in ("HWP_DISTRIBUTION", "HWP_BODY_BROKEN", "HWP_RECORD_TRUNCATED", "TOO_LARGE"):
            if ole.exists("PrvText"):
                preview = _tidy(ole.openstream("PrvText").read().decode("utf-16-le", "replace"))
        if preview:
            return ParsedDoc(
                "hwp", "partial", reason, [(line, None, False) for line in preview.split("\n")]
            )
        return ParsedDoc("hwp", "failed", reason)


# ── XML 계열 ─────────────────────────────────────────────────

_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_BAD_REF = re.compile(r"&#(?:x0*(?:[0-8bcef]|1[0-9a-f])|0*(?:[0-8]|1[124-9]|2\d|3[01]));", re.I)


# 한글이 HWPML 머리에 항상 넣는 선언. 이것만 허용하고 다른 엔티티 선언은 거부한다.
_NBSP_DTD = re.compile(
    rb"<!DOCTYPE\s+HWPML\s*\[\s*<!ENTITY\s+nbsp\s+[\"']&#(?:160|x0*A0);[\"']\s*>\s*\]\s*>", re.I
)


def _xml_root(data: bytes) -> ET.Element:
    data, found = _NBSP_DTD.subn(b"", data, count=1)
    if found:
        data = data.replace(b"&nbsp;", b"&#160;")
    if b"<!ENTITY" in data or "<!ENTITY".encode("utf-16-le") in data:
        raise ParseError("XML_ENTITY")
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):
        encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        text = data.decode(encoding, errors="replace")
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
        return ET.fromstring(_BAD_REF.sub("", _BAD_XML.sub("", text)))


def _parse_hwpml(data: bytes) -> ParsedDoc:
    skip = {"HEADER", "FOOTER", "EQUATION", "SCRIPT", "HIDDENCOMMENT"}

    def render(node: ET.Element) -> str:
        name = _local(node.tag)
        if name in skip:
            return ""
        if name == "CHAR":
            out = [node.text or ""]
            for child in node:
                tag = _local(child.tag)
                if tag == "LINEBREAK":
                    out.append("\n")
                elif tag in ("TAB", "NBSPACE", "FWSPACE"):
                    out.append(" ")
                out.append(child.tail or "")
            return "".join(out)
        if name == "ROW":
            cells = (render(c).strip() for c in node)
            return " | ".join(c for c in cells if c) + "\n"
        body = "".join(render(child) for child in node)
        return f"\n{body}\n" if name in ("P", "TABLE") else body

    blocks = []
    for section in (e for e in _xml_root(data).iter() if _local(e.tag) == "SECTION"):
        for para in (e for e in section if _local(e.tag) == "P"):
            text = _tidy(render(para))
            if text:
                has_table = any(_local(e.tag) == "TABLE" for e in para.iter())
                blocks.append((text, None, has_table))
    return ParsedDoc("hwpml", "full", None, blocks)


def _parse_hwpx(data: bytes) -> ParsedDoc:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        manifest = "META-INF/manifest.xml"
        if manifest in zf.namelist() and b"encryption-data" in zf.read(manifest):
            return ParsedDoc("hwpx", "failed", "HWPX_ENCRYPTED")  # 암호는 풀지 않는다
    blocks = read_blocks(io.BytesIO(data))
    return ParsedDoc("hwpx", "full", None, [(b.text, None, b.has_table) for b in blocks])


def _parse_docx(data: bytes) -> ParsedDoc:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if zf.getinfo("word/document.xml").file_size > MAX_SECTION_BYTES:
            raise ParseError("TOO_LARGE")
        root = _xml_root(zf.read("word/document.xml"))

    def render(node: ET.Element) -> str:
        name = _local(node.tag)
        # 삭제 추적(del, moveFrom)과 글상자의 중복 사본(Fallback)은 읽지 않는다
        if name in ("del", "moveFrom", "Fallback", "instrText"):
            return ""
        if name == "t":
            return node.text or ""
        if name in ("br", "cr"):
            return "\n"
        if name == "tab":
            return " "
        if name == "tr":
            cells = (render(c).strip() for c in node if _local(c.tag) == "tc")
            return " | ".join(c for c in cells if c) + "\n"
        body = "".join(render(child) for child in node)
        return body + "\n" if name == "p" else body

    body = next((e for e in root if _local(e.tag) == "body"), None)
    blocks = []
    for child in body if body is not None else ():
        text = _tidy(render(child))
        if text:
            blocks.append((text, None, _local(child.tag) == "tbl"))
    return ParsedDoc("docx", "full", None, blocks)


# ── PDF ──────────────────────────────────────────────────────


def _parse_pdf(data: bytes) -> ParsedDoc:
    import logging

    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    try:
        reader = PdfReader(io.BytesIO(data))
        # 열람 암호가 없는 문서(권한만 제한)는 보통의 뷰어처럼 빈 암호로 열린다.
        if reader.is_encrypted and not reader.decrypt(""):
            return ParsedDoc("pdf", "failed", "PDF_PASSWORD")
        total = len(reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        return ParsedDoc("pdf", "failed", f"PDF_BROKEN:{type(exc).__name__}")

    started = time.monotonic()
    blocks: list[tuple[str, int | None, bool]] = []
    empty = broken = 0
    reason = None
    for number in range(1, total + 1):
        if number > MAX_PDF_PAGES or time.monotonic() - started > PDF_SECONDS:
            reason = "PDF_LIMIT"
            break
        try:
            text = _tidy(reader.pages[number - 1].extract_text() or "")
        except Exception:  # pypdf 는 깨진 쪽에서 여러 종류의 예외를 낸다
            broken += 1
            continue
        if text:
            blocks.append((text, number, False))
        else:
            empty += 1
    if reason is None and broken:
        reason = f"PDF_PAGES_BROKEN:{broken}"
    # 글자가 없는 쪽(스캔)이 절반을 넘으면 일부만 읽은 것으로 본다
    if reason is None and blocks and empty * 2 > total:
        reason = f"PDF_PAGES_EMPTY:{empty}"
    return ParsedDoc("pdf", "partial" if reason else "full", reason, blocks, total)


# ── 공개 함수 ────────────────────────────────────────────────

_PARSERS: dict[str, Callable[[bytes], ParsedDoc]] = {
    "hwpx": _parse_hwpx,
    "hwpml": _parse_hwpml,
    "ole": _parse_ole,
    "docx": _parse_docx,
    "pdf": _parse_pdf,
}


def parse_document(data: bytes) -> ParsedDoc:
    """문서 하나를 읽는다(압축 파일은 expand_zip 으로 먼저 푼다)."""
    kind = sniff(data)
    if kind == "empty":
        return ParsedDoc("unknown", "failed", "EMPTY_TEXT")
    parser = _PARSERS.get(kind)
    if parser is None:
        return ParsedDoc(kind, "failed", "UNSUPPORTED_FORMAT")
    try:
        doc = parser(data)
    except ParseError as exc:
        return ParsedDoc(kind, "failed", str(exc))
    except Exception as exc:  # 깨진 파일 하나가 전체 실행을 멈추지 않게 한다
        return ParsedDoc(kind, "failed", f"PARSE_ERROR:{type(exc).__name__}")
    if doc.status != "failed" and doc.chars == 0:
        return ParsedDoc(doc.file_type, "failed", "EMPTY_TEXT", pages=doc.pages)
    return doc


def _zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def expand_zip(data: bytes) -> tuple[list[tuple[str, bytes]], str | None]:
    """압축 1단계만 푼다. 상한을 넘거나 읽지 못하면 ([], 사유)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = [
                (name, info)
                for info in zf.infolist()
                if not info.is_dir()
                and (name := _zip_name(info)).lower().endswith(tuple("." + t for t in DOC_TYPES))
            ]
            if not infos:
                return [], "ZIP_NO_DOCUMENT"
            if any(info.flag_bits & 1 for _, info in infos):
                return [], "ZIP_PASSWORD"
            if len(infos) > ZIP_MAX_FILES or sum(i.file_size for _, i in infos) > ZIP_MAX_BYTES:
                return [], "ZIP_LIMIT"
            members, total = [], 0
            for name, info in sorted(infos, key=lambda pair: pair[0]):
                with zf.open(info) as fh:  # 헤더의 크기를 믿지 않고 읽는 양을 제한한다
                    body = fh.read(ZIP_MAX_BYTES - total + 1)
                total += len(body)
                if total > ZIP_MAX_BYTES:
                    return [], "ZIP_LIMIT"
                members.append((name, body))
            return members, None
    except (zipfile.BadZipFile, zlib.error, OSError, ValueError, NotImplementedError, EOFError):
        return [], "ZIP_BROKEN"


def doc_id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# 파일명에서 먼저 찾고, 없으면 첫 부분 텍스트에서 찾는다. 위에서부터 첫 번째 일치.
_KINDS = [
    ("special_terms", re.compile(r"특수\s*조건")),
    ("rfp", re.compile(r"제안\s*요청|(?<![a-z])rfp(?![a-z])", re.I)),
    ("sow", re.compile(r"과업|시방서|규격서|사양서")),
    ("eval_criteria", re.compile(r"평가\s*(?:기준|항목|표|배점)|배점표|심사\s*기준")),
    ("notice", re.compile(r"공고")),
]
_NAME_PREFIX = re.compile(r"^[0-9A-Z]+-\d+_(?:\d+_)?")


def classify(file_name: str, first_text: str = "") -> str:
    """문서 종류(DocKind). 같은 입력이면 항상 같은 값."""
    import unicodedata

    name = _NAME_PREFIX.sub("", unicodedata.normalize("NFC", file_name))
    for target in (name, first_text[:200]):
        for kind, pattern in _KINDS:
            if pattern.search(target):
                return kind
    return "other"
