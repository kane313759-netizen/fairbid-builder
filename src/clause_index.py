"""유사 문구 색인 (ONTOLOGY §8 5단계, SPEC Tool 6). 빌드와 Tool 6 이 같은 함수를 쓴다. 결정적.

- 색인 대상: 자격요건 추출식이나 watchlist 신호어에 걸린 조항만(12/2 코디네이터 결정).
  규칙 적중 조항은 2차 규칙 검증 뒤에 추가한다.
- 문구 비교: 공백을 뺀 글자 3-gram 의 Jaccard. 3-gram 은 crc32 로 정수로 바꾼다(실행마다 같은 값).
- 본문 텍스트와 머리글은 색인에 저장하지 않는다. text_hash, 3-gram, 문단 번호만 저장한다.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from src.engine.clauses import Clause, split_clauses
from src.engine.rule_engine import RuleBook, in_qualification, required_amount

THRESHOLD = 0.6
CORE = ("notice", "rfp", "sow")


def norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\x00", " "))
    return re.sub(r"\s+", "", text).lower()


def text_hash(normed: str) -> str:
    return hashlib.sha256(normed.encode("utf-8")).hexdigest()[:20]


def grams(normed: str) -> list[int]:
    pieces = {normed[i : i + 3] for i in range(max(1, len(normed) - 2))} if normed else set()
    return sorted({zlib.crc32(p.encode("utf-8")) for p in pieces})


def jaccard(a: Sequence[int], b: Sequence[int]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa or sb else 0.0


@dataclass(frozen=True)
class Indexed:
    clause: Clause
    doc_kind: str
    text_hash: str
    grams: list[int]
    requirements: list[tuple[str, Any]]  # (kind, value). 본문 글은 값으로 넣지 않는다


def signals(text: str, book: RuleBook) -> list[str]:
    return [name for name, rx in book.watchlist if rx.search(text)]


def requirements(clause: Clause, doc_kind: str, book: RuleBook) -> list[tuple[str, Any]]:
    """Tool 3 의 requirements 와 같은 추출식. 금액·업종·인증처럼 정해진 값만 남긴다."""
    if doc_kind not in CORE or not in_qualification(clause):
        return []
    out = []
    for extractor in book.extractors:
        match = extractor["rx"].search(clause.text)
        if not match:
            continue
        if extractor.get("amount"):
            amount = required_amount(clause.text)
            if amount is None:
                continue
            out.append((extractor["kind"], amount.krw))
        else:
            out.append((extractor["kind"], match.groupdict().get("value")))
    return out


def index_document(
    doc_id: str, doc_kind: str, file_type: str, blocks: Sequence[Sequence[Any]], book: RuleBook
) -> list[Indexed]:
    out = []
    for clause in split_clauses(doc_id, blocks, is_pdf=file_type == "pdf"):
        reqs = requirements(clause, doc_kind, book)
        if not reqs and (clause.is_table or not signals(clause.text, book)):
            continue
        normed = norm(clause.text)
        # 머리글도 문서의 글이므로 저장하지 않고 문단 번호만 남긴다(본문은 시연 공고에만, 12/2 결정)
        safe = Clause(clause.clause_id, clause.doc_id, clause.seq, clause.page, "", position(clause), "")
        out.append(Indexed(safe, doc_kind, text_hash(normed), grams(normed), reqs))
    return out


def position(clause: Clause) -> str:
    """'상위 제목 > 하위 제목 > 문단 3' 에서 '문단 3' 만 남긴다."""
    return clause.section_label.rsplit(" > ", 1)[-1]


def eligible_text(text: str, book: RuleBook) -> bool:
    """초안 문구가 색인 대상과 같은 조건(자격요건 추출식 또는 신호어)에 걸리는지."""
    return bool(signals(text, book)) or any(e["rx"].search(text) for e in book.extractors)
