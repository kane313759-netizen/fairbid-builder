"""Tool 5 법령 검색 (LEGAL_BASIS §5, SPEC §16.3). 결정적이며 검색과 판정에 LLM·임베딩을 쓰지 않는다.

색인은 scripts/build_law_index.py 가 만들고, 서버는 읽기만 한다.
- 조문(law·admrul)과 해석례(case)는 색인을 따로 둔다. 폐지된 고시(superseded)는 색인에 없다.
- 형태소 분석기의 버전, 모델, 고정 질의의 토큰 해시가 config 와 다르면 시작하지 않는다.
  kiwipiepy 0.25.1 에는 num_threads 인자가 없어 단일 스레드인 num_workers=0 을 쓴다.
  기본 모델 파일에 든 언어 모델은 cong 하나다(형태소의 품사를 고르는 데만 쓰인다).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import warnings
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import kiwipiepy
import kiwipiepy_model
import yaml
from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi

from src import schemas as s

K1, B = 1.2, 0.75
# 아래 값과 근거 기준(min_evidence)은 두 번째 개발용 질문(tests/gold/law_queries_dev2.yaml)으로만 정했다.
# 가장 점수가 높은 조합이 아니라 주변 값에서도 결과가 비슷한 조합을 골랐다.
TITLE_WEIGHT = Decimal("0.25")
BIGRAM_WEIGHT = Decimal("0.25")
UNIT_WEIGHT = Decimal("0.6")  # 조각이 속한 조(예규는 번호) 전체의 본문 점수
OTHER_REGIME = Decimal("0.7")  # 질문이 국가·지방 중 한쪽을 말하면 다른 쪽 조문의 점수에 곱한다
EVIDENCE_TOP = 3  # 근거가 있는지는 top_k 와 관계없이 상위 3개로 정한다
MODEL_TYPE = "cong"
TAGS = frozenset({"NNG", "NNP", "NR", "SL", "SN", "XR", "VV", "VA"})
STOPWORDS = frozenset({"경우", "다음", "각", "호", "항", "조"})
PROBES = (
    "단일실적 금액을 사업비보다 크게 요구해도 되나요",
    "소프트웨어 진흥법 제50조에 따른 과업심의위원회",
    "추정가격 2억3천만원 미만인 용역의 입찰참가자격 제한",
)
MAX_SUPPORT = 3
_Q4 = Decimal("0.0001")


class IndexMismatch(RuntimeError):
    """색인과 실행 환경이 다르다. 서버를 시작하지 않는다."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def quantize(value: float | Decimal) -> Decimal:
    number = value if isinstance(value, Decimal) else Decimal(repr(float(value)))
    return number.quantize(_Q4, rounding=ROUND_HALF_UP)


class Tokenizer:
    def __init__(self) -> None:
        with warnings.catch_warnings():  # num_workers=0 의 뜻이 바뀌었다는 안내(0.21부터 단일 스레드)
            warnings.simplefilter("ignore", DeprecationWarning)
            self._kiwi = Kiwi(num_workers=0, model_type=MODEL_TYPE)

    def pairs(self, text: str) -> list[tuple[str, str]]:
        """(형태, 품사). 불규칙 활용 표시(VV-I 등)는 뗀다."""
        tokens = self._kiwi.tokenize(unicodedata.normalize("NFC", text))
        out = []
        for token in tokens:
            tag, form = token.tag.split("-")[0], token.form.lower()
            if tag in TAGS and form not in STOPWORDS:
                out.append((form, tag))
        return out

    def morphs(self, text: str) -> list[str]:
        return [form for form, _ in self.pairs(text)]

    def fingerprint(self) -> dict[str, Any]:
        probes = [self.pairs(q) for q in PROBES]
        return {
            "kiwipiepy": kiwipiepy.__version__,
            "kiwipiepy_model": kiwipiepy_model.__version__,
            "num_workers": 0,
            "model_type": MODEL_TYPE,
            "probe_sha256": sha256(json.dumps(probes, ensure_ascii=False).encode("utf-8")),
        }


def bigrams(text: str) -> list[str]:
    flat = re.sub(r"\s+", "", unicodedata.normalize("NFC", text)).lower()
    return [flat[i : i + 2] for i in range(len(flat) - 1)]


def searchable(chunk: dict[str, Any]) -> str:
    """색인할 글. 조문은 법령명과 조 제목, 해석례는 제목을 함께 넣는다."""
    if chunk["doc_kind"] == "case":
        return f"{chunk['title']}\n{chunk['text']}"
    return f"{chunk['law_name']} {chunk['article_label']}\n{chunk['text']}"


def title_text(chunk: dict[str, Any]) -> str:
    """조 제목에서 '제25조', '제2항' 같은 번호를 뺀 것. 해석례는 사건 제목."""
    label = chunk["title"] if chunk["doc_kind"] == "case" else chunk["article_label"]
    return re.sub(r"제\d+[조항호장절](?:의\d+)?", " ", label)


def unit_key(chunk: dict[str, Any]) -> tuple[Any, ...]:
    """조각이 속한 조. 조 번호가 없는 예규는 chunk_id 앞부분(절 아래 번호까지), 해석례는 사건."""
    if chunk["doc_kind"] == "case":
        return (_interp_id(chunk),)
    if chunk.get("article") is not None:
        return (chunk["source_id"], chunk["article"], chunk.get("article_sub") or 0)
    parts = chunk["chunk_id"].split(":")
    return tuple(parts[: 4 if len(parts) > 4 else max(2, len(parts) - 1)])


# "청구"(시청구…)와 "전자정부"는 기관을 뜻하지 않는다
_LOCAL = re.compile(r"지방자치단체|지방\s*계약|지자체|[시군구도]청(?!구)|우리\s*시|우리\s*군")
_NATIONAL = re.compile(
    r"국가기관|국가\s*계약|중앙관서|국가\s*(?:용역|물품|공사)\s*계약|(?<!전자)(?<!전자 )정부"
)


def asked_regime(query: str) -> str | None:
    """질문이 국가와 지방 중 한쪽만 말하면 그쪽. 둘 다이거나 없으면 None."""
    local, national = bool(_LOCAL.search(query)), bool(_NATIONAL.search(query))
    if local == national:
        return None
    return "local" if local else "national"


class Synonyms:
    """질의에 현장 표현(field)이 있으면 법령 용어(legal)를 덧붙인다."""

    def __init__(self, pairs: Iterable[tuple[str, str]] = ()) -> None:
        self.pairs = [(re.sub(r"\s+", "", field), legal) for field, legal in pairs]

    @classmethod
    def load(cls, path: Path, *, allow_candidate: bool = False) -> Synonyms:
        """승인 전(candidate) 사전은 측정할 때만 쓴다."""
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data["status"] != "approved" and not allow_candidate:
            return cls()
        return cls((p["field"], p["legal"]) for p in data["pairs"])

    def expand(self, query: str) -> str:
        flat = re.sub(r"\s+", "", query)
        added = [legal for field, legal in self.pairs if field in flat]
        return " ".join([query, *dict.fromkeys(t for t in added if t not in query)])


@dataclass(frozen=True)
class Scored:
    chunk: dict[str, Any]
    raw: Decimal
    words: frozenset[str]
    body: Decimal  # 본문 형태소 점수


@dataclass(frozen=True)
class Tokens:
    body: list[str]
    title: list[str]


def tokens_of(tokenizer: Tokenizer, chunk: dict[str, Any]) -> Tokens:
    return Tokens(tokenizer.morphs(searchable(chunk)), tokenizer.morphs(title_text(chunk)))


class Index:
    """본문 형태소, 조 제목 형태소, 문자 2-gram BM25 를 합친 색인 하나."""

    def __init__(self, chunks: Sequence[dict[str, Any]], tokens: Sequence[Tokens]) -> None:
        assert len(chunks) == len(tokens)
        self.chunks = list(chunks)
        self._words = [frozenset(t.body) for t in tokens]
        self._df = Counter(word for words in self._words for word in words)
        grams = [bigrams(searchable(c)) for c in chunks]
        self._body = BM25Okapi([t.body for t in tokens], k1=K1, b=B)
        together: dict[tuple[Any, ...], list[str]] = {}
        for chunk, token in zip(chunks, tokens, strict=True):
            together.setdefault(unit_key(chunk), []).extend(token.body)
        # BM25 의 단어 순서가 조각 순서에 따라 바뀌지 않게 정렬한다
        order = {key: n for n, key in enumerate(sorted(together))}
        self._unit_of = [order[unit_key(chunk)] for chunk in chunks]
        self._unit = BM25Okapi([sorted(together[key]) for key in order], k1=K1, b=B)
        self._title = BM25Okapi([t.title or ["∅"] for t in tokens], k1=K1, b=B)
        self._gram = BM25Okapi(grams, k1=K1, b=B)

    def _weight(self, word: str) -> float:
        """드문 말일수록 크다. 색인에 없는 말이 가장 크다."""
        df = self._df.get(word, 0)
        return math.log(1 + (len(self.chunks) - df + 0.5) / (df + 0.5))

    def evidence(self, tokens: Iterable[str], found: Sequence[Scored]) -> Decimal:
        """겹친 비율 × 세기. 둘 다 높아야 근거가 있다고 본다.

        - 비율: 질의 낱말(드문 말에 더 큰 가중치) 중 한 조각에 나온 비율. 조각들 중 가장 큰 값.
        - 세기: 가장 높은 본문 점수를 질의 낱말의 전체 가중치로 나눈 값.
        긴 조각에 흔한 낱말이 흩어져 있으면 비율은 높아도 세기는 낮다.
        """
        words = sorted(set(tokens))
        total = sum(self._weight(w) for w in words)
        if not total or not found:
            return Decimal(0)
        share = max(sum(self._weight(w) for w in words if w in r.words) / total for r in found)
        strength = float(max(r.body for r in found)) / total
        return quantize(share * strength)

    def search(
        self,
        text: str,
        tokens: Sequence[str],
        sources: Iterable[str] = (),
        regime: str | None = None,
    ) -> list[Scored]:
        """점수가 0보다 큰 조각을 raw 내림차순, chunk_id 오름차순으로 돌려준다."""
        wanted = frozenset(sources)
        unique = sorted(set(tokens))
        grams = sorted(set(bigrams(text)))
        other = {"local": "national", "national": "local"}.get(regime or "")
        unit_scores = [quantize(score) for score in self._unit.get_scores(unique)]
        rows = zip(
            self.chunks,
            self._words,
            self._body.get_scores(unique),
            self._title.get_scores(unique),
            self._gram.get_scores(grams),
            self._unit_of,
            strict=True,
        )
        found = []
        for chunk, words, body, title, gram, unit in rows:
            if wanted and chunk["source_id"] not in wanted:
                continue
            main = quantize(body)
            raw = main + TITLE_WEIGHT * quantize(title) + BIGRAM_WEIGHT * quantize(gram)
            raw += UNIT_WEIGHT * unit_scores[unit]
            if other and chunk.get("regime") == other:
                raw *= OTHER_REGIME
            raw = quantize(raw)
            if raw > 0:
                found.append(Scored(chunk, raw, words, main))
        return sorted(found, key=lambda r: (-r.raw, r.chunk["chunk_id"]))


def _interp_id(chunk: dict[str, Any]) -> str:
    return chunk["chunk_id"].rsplit(":", 1)[0]


class LawSearch:
    def __init__(
        self,
        tokenizer: Tokenizer,
        laws: Index,
        cases: Index,
        min_evidence: Decimal,
        synonyms: Synonyms,
    ) -> None:
        self.tokenizer, self.laws, self.cases = tokenizer, laws, cases
        self.min_evidence, self.synonyms = min_evidence, synonyms

    def rank(self, query: str, sources: Iterable[str] = ()) -> tuple[list[Scored], str, Decimal]:
        """(조문 순위, 확장한 질의, 상위 조각의 근거 점수)."""
        text = self.synonyms.expand(query)
        tokens = self.tokenizer.morphs(text)
        ranked = self.laws.search(text, tokens, sources, asked_regime(query))
        # 비율과 가중치는 사용자가 쓴 말로만 계산한다. 동의어는 세기(본문 점수)에만 영향을 줄 수 있다.
        own = self.tokenizer.morphs(query)
        return ranked, text, self.laws.evidence(own, ranked[:EVIDENCE_TOP])

    def search(self, params: s.LawSearchInput) -> tuple[s.LawSearchOutput, list[s.ToolWarning]]:
        ranked, text, evidence = self.rank(params.query, params.source_ids)
        top = ranked[: params.top_k]
        if not top or evidence < self.min_evidence:
            warning = s.ToolWarning(code="NO_EVIDENCE", message="근거 조문을 찾지 못했습니다.")
            return s.LawSearchOutput(results=[], no_evidence=True), [warning]
        results = [
            s.LawResult.model_validate(
                {
                    "$ref": f"LawArticle:{r.chunk['chunk_id']}",
                    **{k: r.chunk[k] for k in ("chunk_id", "law_name", "article_label")},
                    **{k: r.chunk[k] for k in ("text", "effective_date", "url")},
                    "score": float(r.raw),
                }
            )
            for r in top
        ]
        return (
            s.LawSearchOutput(
                results=results, supporting_results=self._support(text), no_evidence=False
            ),
            [],
        )

    def _support(self, text: str) -> list[s.SupportingResult]:
        out: dict[str, s.SupportingResult] = {}
        for r in self.cases.search(text, self.tokenizer.morphs(text)):
            key = _interp_id(r.chunk)
            if key in out:
                continue
            out[key] = s.SupportingResult.model_validate(
                {
                    "$ref": f"Interpretation:{key}",
                    "interp_id": key,
                    **{k: r.chunk[k] for k in ("kind", "title", "decided_at", "url")},
                    "linked_articles": r.chunk["linked_articles"],
                }
            )
            if len(out) == MAX_SUPPORT:
                break
        return list(out.values())


# ── 색인 파일 ─────────────────────────────────────────────────


def read_corpus(corpus: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """코퍼스를 manifest 와 대조하고 (조문, 해석례)로 나눈다. 폐지된 고시는 뺀다."""
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    laws, cases = [], []
    for name, info in sorted(manifest["files"].items()):
        data = (corpus / name).read_bytes()
        if sha256(data) != info["sha256"]:
            raise IndexMismatch(f"코퍼스 파일이 manifest 와 다릅니다: {name}")
        for line in data.decode("utf-8").splitlines():
            chunk = json.loads(line)
            if not chunk.get("superseded"):
                (cases if chunk["doc_kind"] == "case" else laws).append(chunk)
    return (
        sorted(laws, key=lambda c: c["chunk_id"]),
        sorted(cases, key=lambda c: c["chunk_id"]),
    )


def load(corpus: Path, index_dir: Path, synonyms_path: Path) -> LawSearch:
    """색인을 검사한 뒤 연다. 하나라도 다르면 IndexMismatch."""
    config = json.loads((index_dir / "config.json").read_text(encoding="utf-8"))
    tokenizer = Tokenizer()
    if config["tokenizer"] != tokenizer.fingerprint():
        raise IndexMismatch("형태소 분석기가 색인을 만들 때와 다릅니다")
    checks = {
        "manifest_sha256": corpus / "manifest.json",
        "synonyms_sha256": synonyms_path,
        "tokens_sha256": index_dir / "tokens.jsonl",
    }
    for key, path in checks.items():
        # 저장소의 글 파일은 줄바꿈이 바뀔 수 있어 LF 로 맞춰 비교한다
        if config[key] != sha256(path.read_bytes().replace(b"\r\n", b"\n")):
            raise IndexMismatch(f"색인을 만든 뒤 파일이 바뀌었습니다: {path.name}")
    if config["bm25"] != bm25_config():
        raise IndexMismatch("BM25 설정이 색인을 만들 때와 다릅니다")
    laws, cases = read_corpus(corpus)
    tokens: dict[str, Tokens] = {}
    for line in (index_dir / "tokens.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        tokens[row["chunk_id"]] = Tokens(row["body"], row["title"])
    if tokens.keys() != {c["chunk_id"] for c in laws + cases}:
        raise IndexMismatch("색인과 코퍼스의 조각이 다릅니다")
    return LawSearch(
        tokenizer,
        Index(laws, [tokens[c["chunk_id"]] for c in laws]),
        Index(cases, [tokens[c["chunk_id"]] for c in cases]),
        Decimal(config["min_evidence"]),
        Synonyms.load(synonyms_path),
    )


def bm25_config() -> dict[str, Any]:
    return {
        "k1": K1,
        "b": B,
        "title_weight": str(TITLE_WEIGHT),
        "bigram_weight": str(BIGRAM_WEIGHT),
        "unit_weight": str(UNIT_WEIGHT),
        "other_regime": str(OTHER_REGIME),
        "evidence_top": EVIDENCE_TOP,
    }
