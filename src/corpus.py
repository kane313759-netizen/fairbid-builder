"""법령 코퍼스 파싱·청킹 (LEGAL_BASIS §3). 순수 함수만 두고 파일 입출력은 scripts/build_corpus.py.

raw_text 는 항상 원문의 연속된 부분 문자열(법령 JSON은 항·호·목 원문을 줄바꿈으로 이은 것)이다.
앞에 붙이는 문맥은 text 에만 넣는다.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

MAX_CHARS = 1200
CIRCLED = {chr(0x2460 + i): i + 1 for i in range(20)}

_TAGS = re.compile(r"<[^<>]*(?:개정|신설|삭제|이동|시행)[^<>]*>|\[(?:본조신설|전문개정|종전|제목개정)[^\]]*\]")
_DELETED = re.compile(r"^(?:제\d+조(?:의\d+)?|[①-⑳]|\d+(?:의\d+)?\.)?\s*(?:\([^)]*\))?\s*<?\s*삭제")
_ARTICLE = re.compile(r"^\s*제(\d+)조(?:의(\d+))?\s*(?:\(([^)]*)\))?\s*")


def clean(raw: str) -> str:
    """표시용 text: 개정 이력 태그를 빼고 공백을 정리한다."""
    text = unicodedata.normalize("NFC", _TAGS.sub("", raw))
    return "\n".join(
        line for part in text.split("\n") if (line := re.sub(r"\s+", " ", part).strip())
    )


def as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def is_deleted(raw: str) -> bool:
    return bool(_DELETED.match(raw.strip()))


def first_sentence(text: str) -> str:
    match = re.search(r"다\.(?=\s|$)", text)
    return (text[: match.end()] if match else text)[:200]


@dataclass(frozen=True)
class Item:
    label: str  # "5" 또는 "8의2"
    raw: str


@dataclass(frozen=True)
class Paragraph:
    number: int | None
    head: str
    items: list[Item] = field(default_factory=list)
    joiner: str = "\n"

    @property
    def raw(self) -> str:
        return self.joiner.join(p for p in [self.head, *(i.raw for i in self.items)] if p)


@dataclass(frozen=True)
class Article:
    number: int
    sub: int | None
    title: str
    paragraphs: list[Paragraph]


# ── 법령 (구조화 JSON) ───────────────────────────────────────


def _law_items(value: Any) -> list[Item]:
    items = []
    for ho in as_list(value):
        raw = "\n".join([ho.get("호내용") or "", *_sub_items(ho.get("목"))]).strip()
        label = (ho.get("호번호") or "").strip().rstrip(".")
        branch = (ho.get("호가지번호") or "").strip()
        if branch and "의" not in label:
            label = f"{label}의{branch}"
        if raw:
            items.append(Item(label, raw))
    return items


def _sub_items(value: Any) -> list[str]:
    out = []
    for mok in as_list(value):
        content = mok.get("목내용")
        # 목내용이 중첩 리스트로 오는 경우가 있다.
        while isinstance(content, list):
            content = "\n".join(c if isinstance(c, str) else "\n".join(c) for c in content)
        if content:
            out.append(content)
    return out


def parse_law(payload: Mapping[str, Any]) -> list[Article]:
    law = payload.get("법령", payload)
    articles = []
    for unit in as_list(law["조문"]["조문단위"]):
        if unit.get("조문여부") != "조문":
            continue
        head = (unit.get("조문내용") or "").strip()
        if is_deleted(head):
            continue
        paragraphs = []
        hangs = as_list(unit.get("항"))
        numbered = [h for h in hangs if h.get("항내용")]
        if not numbered:
            # 항이 없는 조: 조문내용 + (번호 없는 항에 담긴) 호
            items = [i for h in hangs for i in _law_items(h.get("호"))]
            paragraphs.append(Paragraph(None, head, items))
        for hang in numbered:
            raw = hang["항내용"].strip()
            number = CIRCLED.get((hang.get("항번호") or raw[:1]).strip()[:1])
            paragraphs.append(Paragraph(number, raw, _law_items(hang.get("호"))))
        sub = (unit.get("조문가지번호") or "").strip()
        articles.append(
            Article(
                int(unit["조문번호"]),
                int(sub) if sub else None,
                (unit.get("조문제목") or "").strip(),
                paragraphs,
            )
        )
    return articles


# ── 행정규칙 (통글) ──────────────────────────────────────────


def _sequential_starts(text: str, marks: Iterable[re.Pattern[str]]) -> list[int]:
    """1, 2, 3 … 순서대로 이어지는 번호의 시작 위치만 찾는다."""
    starts, pos = [], 0
    for mark in marks:
        match = mark.search(text, pos)
        if not match:
            break
        starts.append(match.start())
        pos = match.end()
    return starts


_PARA_MARKS = [re.compile(re.escape(c)) for c in CIRCLED]
# 날짜(2016.12.30.)의 숫자는 건너뛰고, 문장 끝에 붙은 호("…아니된다.1.")는 찾는다.
_ITEM_MARKS = [
    re.compile(rf"(?<![\d(])(?<!\d\.)(?<!\d\. ){n}\.(?!\s*\d)") for n in range(1, 60)
]


def _cut(text: str, starts: list[int]) -> list[str]:
    ends = [*starts[1:], len(text)]
    return [text[a:b] for a, b in zip(starts, ends)]


def split_plain_paragraph(number: int | None, raw: str) -> Paragraph:
    starts = _sequential_starts(raw, _ITEM_MARKS)
    if len(starts) < 2:  # 번호 하나뿐이면 호 목록으로 보지 않는다
        return Paragraph(number, raw, joiner="")
    items = [Item(str(n), part) for n, part in enumerate(_cut(raw, starts), 1)]
    return Paragraph(number, raw[: starts[0]], items, joiner="")


def parse_admrul_article(content: str) -> Article | None:
    """'제5조(제목) ① … ② …' 한 덩어리를 나눈다. 장·절 제목이나 삭제된 조는 None."""
    match = _ARTICLE.match(content)
    if not match or is_deleted(content):
        return None
    body = content[match.end() :]
    starts = _sequential_starts(body, _PARA_MARKS)
    if starts and not body[: starts[0]].strip():
        paragraphs = [
            split_plain_paragraph(n, part) for n, part in enumerate(_cut(body, starts), 1)
        ]
    else:
        paragraphs = [split_plain_paragraph(None, content)]
    sub = match.group(2)
    return Article(
        int(match.group(1)), int(sub) if sub else None, match.group(3) or "", paragraphs
    )


# ── 청크 만들기 ──────────────────────────────────────────────


def split_long(raw: str, limit: int = MAX_CHARS) -> list[str]:
    """limit 를 넘으면 문장 끝('다.')이나 줄바꿈에서 나눈다. 이어 붙이면 원문과 같다."""
    parts, rest = [], raw
    while len(rest) > limit:
        window = rest[:limit]
        cut = max(window.rfind("\n") + 1, window.rfind("다.") + 2 if "다." in window else 0)
        if cut < limit // 3:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:]
    return [*parts, rest] if rest else parts


def chunk_article(base: Mapping[str, Any], art: Article) -> list[dict[str, Any]]:
    """항 단위 청크. 1,200자를 넘는 항은 항 본문 청크와 호 청크로 나눈다."""
    source_id = base["source_id"]
    art_key = f"{art.number}-{art.sub}" if art.sub else str(art.number)
    name = f"제{art.number}조" + (f"의{art.sub}" if art.sub else "")
    title = f"{name}({art.title})" if art.title else name
    out: list[dict[str, Any]] = []

    def emit(para: Paragraph, item: str | None, raw: str, context: str) -> None:
        key = f"{source_id}:{art_key}"
        label = title
        if para.number is not None:
            key += f":{para.number}"
            label += f" 제{para.number}항"
        elif item is not None:
            key += ":0"  # 항이 없는 조의 호: <조>:0:<호>
        if item is not None:
            key += f":{item.replace('의', '-')}"
            label += f" 제{item.split('의')[0]}호" + (
                f"의{item.split('의')[1]}" if "의" in item else ""
            )
        pieces = split_long(raw)
        for n, piece in enumerate(pieces, 1):
            text = clean(piece)
            if not text:
                continue
            part = n if len(pieces) > 1 else None
            out.append(
                {
                    **base,
                    "chunk_id": key + (f":p{part}" if part else ""),
                    "article": art.number,
                    "article_sub": art.sub,
                    "paragraph": para.number,
                    "item": item,
                    "part": part,
                    "article_label": label,
                    "text": f"{context}\n{text}" if context else text,
                    "raw_text": piece,
                }
            )

    for para in art.paragraphs:
        if is_deleted(para.raw):
            continue
        if len(para.raw) <= MAX_CHARS or not para.items:
            emit(para, None, para.raw, "")
            continue
        if para.head.strip():
            emit(para, None, para.head, "")
        context = f"{title} {first_sentence(clean(para.head))}".strip()
        for item in para.items:
            if not is_deleted(item.raw):
                emit(para, item.label, item.raw, context)
    return out


def chunk_plain(base: Mapping[str, Any], raw: str) -> list[dict[str, Any]]:
    """조문 형식이 아닌 고시: 문서 전체를 길이로만 나눈다 (<source_id>:doc[:pN])."""
    pieces = split_long(raw)
    return [
        {
            **base,
            "chunk_id": f"{base['source_id']}:doc" + (f":p{n}" if len(pieces) > 1 else ""),
            "article": None,
            "article_sub": None,
            "paragraph": None,
            "item": None,
            "part": n if len(pieces) > 1 else None,
            "article_label": "본문",
            "text": clean(piece),
            "raw_text": piece,
        }
        for n, piece in enumerate(pieces, 1)
    ]


# ── 해석 자료 (XML) ──────────────────────────────────────────

CASE_FIELDS: dict[str, dict[str, Any]] = {
    "prec": {
        "id": "판례정보일련번호",
        "title": "사건명",
        "date": "선고일자",
        "no": "사건번호",
        "body": ["판시사항", "판결요지", "참조조문", "판례내용"],
    },
    "expc": {
        "id": "법령해석례일련번호",
        "title": "안건명",
        "date": "해석일자",
        "no": "안건번호",
        "body": ["질의요지", "회답", "이유"],
    },
    "ppsCgmExpc": {
        "id": "법령해석일련번호",
        "title": "안건명",
        "date": "해석일자",
        "no": "안건번호",
        "body": ["질의요지", "회답", "이유", "관련법령"],
    },
    "baiPvcs": {
        "id": "감사원사전컨설팅의견서일련번호",
        "title": "의견서명",
        "date": "회답일자",
        "no": "접수번호",
        "body": ["개요", "요지", "판단기준", "검토결과", "종합의견"],
    },
}
_BARE_AMP = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9A-Fa-f]+);)")
_BR = re.compile(r"<br\s*/?>", re.I)


def parse_case(target: str, xml_text: str) -> dict[str, Any]:
    """공통 필드와 본문(body, 빈 문자열일 수 있음)을 꺼낸다."""
    spec = CASE_FIELDS[target]
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        root = ET.fromstring(_BARE_AMP.sub("&amp;", xml_text))

    def get(tag: str) -> str:
        node = root.find(f".//{tag}")
        text = "" if node is None else "\n".join(t for t in node.itertext())
        return _BR.sub("\n", text).strip()

    digits = re.sub(r"\D", "", get(spec["date"]))
    decided = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}" if len(digits) == 8 else None
    sections = [(tag, get(tag)) for tag in spec["body"]]
    return {
        "id": get(spec["id"]),
        "title": get(spec["title"]),
        "decided_at": decided,
        "case_no": get(spec["no"]) or None,
        "body": "\n".join(f"[{tag}]\n{text}" for tag, text in sections if text),
    }


# ── 조문 표기 연결 ───────────────────────────────────────────

_ART = r"제\d+조(?:의\d+)?(?:\s*제\d+항)?(?:\s*제\d+호(?:의\d+)?)?"
_ART_LIST = rf"{_ART}(?:\s*(?:및|,|ㆍ|·|또는|와|과)\s*{_ART})*"
_ONE_ART = re.compile(r"제(\d+)조(?:의(\d+))?(?:\s*제(\d+)항)?")
_SUFFIX = {"시행령": "-DEC", "시행규칙": "-RULE"}


def norm_name(name: str) -> str:
    text = unicodedata.normalize("NFC", name).replace("ㆍ", "·")
    return re.sub(r"\s+", "", re.sub(r"^\(계약예규\)\s*", "", text))


class ArticleLinker:
    """해석 자료의 조문 표기를 (source_id, 조, 조의, 항)으로 푼다."""

    def __init__(self, names: Mapping[str, str]) -> None:
        """names: {정식 제명 또는 약칭: source_id}"""
        self.names = {norm_name(k): v for k, v in names.items()}
        self.sources = set(names.values())
        spaced = sorted(self.names, key=lambda n: (-len(n), n))
        bare = "|".join(r"\s*".join(map(re.escape, n)).replace("·", "[·ㆍ]") for n in spaced)
        self.token = re.compile(
            rf"「(?P<quoted>[^」\n]{{2,80}})」(?:\s*(?P<qkind>시행령|시행규칙))?"
            rf"|(?P<same>(?:같은|동)\s*(?:법률|법)(?:\s*(?P<skind>시행령|시행규칙))?)"
            rf"|(?<![가-힣])(?P<bare>{bare})(?!\s*시행)"
            rf"|(?P<other>[가-힣]+법(?:\s*시행령|\s*시행규칙)?)(?=\s*제\d+조)"
        )
        self.articles = re.compile(rf"\s*(?:\([^)\n]{{1,60}}\)\s*)?({_ART_LIST})")

    def _resolve(self, match: re.Match[str], last: str | None) -> str | None:
        if match["quoted"] is not None:
            return self.names.get(norm_name(match["quoted"] + (match["qkind"] or "")))
        if match["bare"] is not None:
            return self.names.get(norm_name(match["bare"]))
        if match["same"] is not None and last:
            base = re.sub(r"-(?:DEC|RULE)$", "", last)
            source = base + _SUFFIX.get(match["skind"] or "", "")
            return source if source in self.sources else None
        return None

    def find(self, text: str) -> list[tuple[str, int, int | None, int | None]]:
        found = set()
        for line in text.split("\n"):  # 문단을 넘어서는 묶지 않는다
            last: str | None = None
            for match in self.token.finditer(line):
                last = self._resolve(match, last)
                tail = self.articles.match(line, match.end()) if last else None
                if not tail:
                    continue
                for art, sub, para in _ONE_ART.findall(tail.group(1)):
                    found.add(
                        (last, int(art), int(sub) if sub else None, int(para) if para else None)
                    )
        return sorted(found, key=lambda f: (f[0], f[1], f[2] or 0, f[3] or 0))
