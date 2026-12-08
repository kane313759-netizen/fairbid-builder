"""규칙 로드·자동 검증·문구 탐지 (LEGAL_BASIS §4). 점수와 출력 형태는 audit.py 가 맡는다.

LLM·난수·현재 시각을 쓰지 않는다. 같은 규칙 파일, 코퍼스, 입력이면 결과가 항상 같다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.engine import conditions
from src.engine.clauses import Clause
from src.engine.money import find_money, format_krw

FORBIDDEN = re.compile(r"위반|위법|불법|불가(?!피)|금지된다")  # SPEC §16.4
CHECKLIST = ("article_addresses_pattern", "scope_matches", "thresholds_correct", "no_overclaim")
CHECK_TYPES = {"presence", "absence", "metadata"}
# 자동 검증 말고 사람이 정한 절차(docs/RULE_VALIDATION.md)로 막힌 사유의 첫머리
GATES = ("교차검토", "정밀도", "보류")
MIN_SAMPLE, MAX_SAMPLE = 10, 50
_ENGINE_FILES = ("clauses", "money", "conditions", "notice_context", "public_agencies", "rule_engine", "audit")

_QUAL_HEADING = re.compile(r"참가\s*자격|입찰\s*자격|자격\s*(?:요건|제한)|(?:응모|제안)\s*자격")
_NOT_QUAL_HEADING = re.compile(r"평가|배점|서식|작성|인력|증빙")
_QUAL_TEXT = re.compile(
    r"(?:있는|보유한?|수행한|완료한|갖춘|필한|소지한)\s*(?:자격을\s*갖춘\s*)?"
    r"(?:업체|자|법인|사업자|기업)(?:로|로서|이어야|여야|에\s*한|만|[.)\]]|$)"
)
# 평가 배점, 증빙 안내, 투입 인력의 경력처럼 참가자격 제한이 아닌 문장
_NOT_QUAL_TEXT = re.compile(
    r"평가|배점|점수|등급|만점|가점|감점|증명서|증빙|제출|합산|서식|기재|인력|기술자|책임자|"
    r"(?<![A-Za-z])PM(?![A-Za-z])|협력|하도급|예시|우대"
)
_VAT_INCLUDED = re.compile(r"(?:VAT|부가\s*(?:가치)?세)\s*(?:를|을)?\s*포함", re.I)
_VAT_EXCLUDED = re.compile(r"(?:VAT|부가\s*(?:가치)?세)\s*(?:를|을|은|는)?\s*(?:별도|제외|미포함)", re.I)
_CUMULATIVE = re.compile(r"누적|누계|합계|총\s*(?:실적|금액|계약)")
_YEARS = re.compile(r"최근\s*(\d{1,2})\s*년")


def engine_sha256() -> str:
    """판정에 영향을 주는 엔진 코드의 해시(줄바꿈은 LF로 통일)."""
    here = Path(__file__).resolve().parent
    paths = [here / f"{name}.py" for name in _ENGINE_FILES] + [here.parent / "normalize.py"]
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode() + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


class RuleError(ValueError):
    """규칙 파일 형식 오류. 빌드를 실패시킨다."""


@dataclass(frozen=True)
class Amount:
    krw: int  # 부가세를 뺀 값
    vat_known: bool
    text: str
    cumulative: bool = False  # 누적·합계 실적 (조문의 '과거 1건' 기준과 다름)


@dataclass(frozen=True)
class Hit:
    clause: Clause
    amount: Amount | None = None
    pair: Clause | None = None


@dataclass
class Rule:
    raw: dict[str, Any]
    sector: str
    any_rx: list[re.Pattern[str]] = field(default_factory=list)
    none_rx: list[re.Pattern[str]] = field(default_factory=list)
    pair_rx: list[re.Pattern[str]] = field(default_factory=list)
    none_bundle_rx: list[re.Pattern[str]] = field(default_factory=list)  # 공고 전체에서 하나라도 맞으면 적용 안 함
    review: dict[str, Any] = field(default_factory=dict)
    validation: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    cited_sha256: str = ""  # 인용 조문의 해시. load_rulebook 이 채운다

    @property
    def rule_id(self) -> str:
        return self.raw["rule_id"]

    @property
    def check_type(self) -> str:
        return self.raw["check_type"]

    @property
    def verified(self) -> bool:
        return not self.problems

    @property
    def content_sha256(self) -> str:
        """예문을 뺀 규칙 내용의 해시. 검토한 뒤 규칙이 바뀌었는지 확인할 때 쓴다."""
        body = {k: v for k, v in self.raw.items() if k != "test_cases"}
        text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def citations(self, regime: str) -> list[dict[str, str]]:
        return self.raw.get("citations_local" if regime == "local" else "citations") or []

    def applies_to(self, regime: str) -> bool:
        return regime in self.raw.get("regimes", ("national", "local"))


# ── 탐지 ─────────────────────────────────────────────────────


def in_qualification(clause: Clause) -> bool:
    """입찰참가자격을 제한하는 문맥인지."""
    if clause.is_table or _NOT_QUAL_TEXT.search(clause.text):
        return False
    if _NOT_QUAL_HEADING.search(clause.heading):
        return False
    return bool(_QUAL_HEADING.search(clause.heading) or _QUAL_TEXT.search(clause.text))


def required_amount(text: str) -> Amount | None:
    """'N원 이상 … 실적'의 금액. 여러 개면 가장 큰 값."""
    best: Amount | None = None
    for money in find_money(text):
        tail = text[money.end : money.end + 25]
        if "이상" not in tail:
            continue
        around = text[max(0, money.start - 60) : money.end + 80]
        if "실적" not in around:
            continue
        included = bool(_VAT_INCLUDED.search(text))
        value = money.krw * 10 // 11 if included else money.krw
        known = included or bool(_VAT_EXCLUDED.search(text))
        if best is None or value > best.krw:
            best = Amount(
                value, known, text[money.start : money.end], bool(_CUMULATIVE.search(text))
            )
    return best


def _matches(rule: Rule, clause: Clause) -> bool:
    detect = rule.raw.get("detect", {})
    if detect.get("context") == "qualification" and not in_qualification(clause):
        return False
    if not any(rx.search(clause.text) for rx in rule.any_rx):
        return False
    return not any(rx.search(clause.text) for rx in rule.none_rx)


def find_hits(rule: Rule, clauses: Sequence[Clause]) -> list[Hit]:
    """presence 규칙의 후보 (금액 조건은 아직 보지 않는다)."""
    wants_amount = rule.raw.get("detect", {}).get("amount", False)
    hits = []
    for clause in clauses:
        if not _matches(rule, clause):
            continue
        amount = required_amount(clause.text) if wants_amount else None
        if wants_amount and amount is None:
            continue
        if not rule.pair_rx:
            hits.append(Hit(clause, amount))
            continue
        pair = next(
            (
                c
                for c in clauses
                if c.doc_id == clause.doc_id
                and c is not clause
                and in_qualification(c)
                and any(rx.search(c.text) for rx in rule.pair_rx)
                and not any(rx.search(c.text) for rx in rule.none_rx)
            ),
            None,
        )
        if pair:
            return [Hit(clause, amount, pair)]  # 묶음 규칙은 문서당이 아니라 묶음당 한 번
    return hits


def is_absent(rule: Rule, clauses: Iterable[Clause]) -> bool:
    # 일부 PDF 는 공백이 NUL 문자라서 공백으로 바꿔 찾는다
    texts = [c.text.replace("\x00", " ") for c in clauses]
    return not any(rx.search(text) for text in texts for rx in rule.any_rx)


def check_numeric(
    rule: Rule, values: Mapping[str, conditions.Value], amount: Amount | None = None
) -> tuple[bool | None, str | None]:
    """(조건 결과, None 일 때의 사유)."""
    numeric = rule.raw.get("numeric")
    if not numeric:
        return True, None
    budget = values.get("budget_krw")
    names = {
        **values,
        "amount_krw": amount.krw if amount else None,
        "third_krw": budget // 3 if budget is not None else None,
    }
    result = conditions.evaluate(numeric["expr"], names)
    if result is None:
        missing = sorted(n for n in conditions.names_in(numeric["expr"]) if names.get(n) is None)
        return None, "판단에 필요한 값이 없음: " + ", ".join(missing)
    if result and amount and amount.cumulative:
        return None, "누적·합계 실적은 조문의 1건 실적 기준과 달라 직접 확인이 필요함"
    limit = names.get(numeric.get("boundary", ""))
    if result and amount and not amount.vat_known and limit and amount.krw * 10 <= limit * 11:
        return None, "부가가치세 포함 여부에 따라 결과가 달라질 수 있음"
    return result, None


def render_rewrite(
    rule: Rule, values: Mapping[str, conditions.Value], clause_text: str = ""
) -> str:
    budget = values.get("budget_krw")
    years = _YEARS.search(clause_text)
    fields = {
        "years_text": f"최근 {years.group(1)}년간 " if years else "",
        "limit_krw_text": format_krw(budget // 3) if budget is not None else "",
        "base_days": values.get("base_days"),
    }
    for template in rule.raw["rewrite_templates"]:
        when = template["when"]
        if when == "default" or conditions.evaluate(when, values):
            return template["text"].format(**fields)
    raise RuleError(f"{rule.rule_id}: 맞는 rewrite_template 이 없음")


# ── 자동 검증 (§4-1) ─────────────────────────────────────────


def _case(raw: str | dict[str, Any]) -> dict[str, Any]:
    return {"text": raw} if isinstance(raw, str) else raw


def _case_clauses(case: Mapping[str, Any]) -> list[Clause]:
    heading = case.get("heading", "")
    return [
        Clause(f"t:0:{n}", "t", n, None, heading, heading, line)
        for n, line in enumerate(case.get("text", "").split("\n"), 1)
    ]


def case_matches(rule: Rule, case: Mapping[str, Any]) -> bool:
    values = case.get("vars", {})
    when = rule.raw.get("applies_when")
    # 예문에 값이 없으면 적용 대상이라고 본다(적용 조건은 예문의 vars 로 따로 시험한다)
    if when and values and conditions.evaluate(when, values) is False:
        return False
    if rule.check_type == "metadata":
        return check_numeric(rule, values)[0] is True
    clauses = _case_clauses(case)
    if rule.check_type == "absence":
        return is_absent(rule, clauses)
    return any(
        check_numeric(rule, values, hit.amount)[0] is True for hit in find_hits(rule, clauses)
    )


def citation_problems(
    citations: Sequence[Mapping[str, str]], chunks: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    problems = []
    for cite in citations:
        chunk = chunks.get(cite["chunk_id"])
        if chunk is None:
            problems.append(f"코퍼스에 없는 조문: {cite['chunk_id']}")
        elif chunk.get("verification") != "VERIFIED_ORIGINAL":
            problems.append(f"원문 확인이 안 된 조문: {cite['chunk_id']}")
        elif not cite.get("quote") or cite["quote"] not in chunk["raw_text"]:
            problems.append(f"원문과 다른 인용: {cite['chunk_id']}")
    return problems


def uses_threshold(rule: Rule) -> bool:
    """고시금액에 따라 판정이나 문구가 달라지는 규칙인지."""
    raw = rule.raw
    exprs = [raw.get("applies_when"), raw.get("confirm_when")]
    exprs.append((raw.get("numeric") or {}).get("expr"))
    exprs += [t["when"] for t in raw["rewrite_templates"] if t["when"] != "default"]
    names = {name for expr in filter(None, exprs) for name in conditions.names_in(expr)}
    return bool(raw.get("threshold_citation")) or bool(
        names & {"NOTICE_THRESHOLD_KRW", "required_days", "base_days"}
    )


def cited_sha256(
    rule: Rule,
    chunks: Mapping[str, Mapping[str, Any]],
    threshold: Mapping[str, Sequence[Mapping[str, Any]]],
) -> str:
    """규칙이 근거로 쓰는 조문의 해시. 조문 원문이나 시행일이 바뀌면 검증을 무효로 한다.

    고시금액을 쓰는 규칙에는 모든 기간의 고시(금액·시행일 포함)도 넣는다.
    관련 없는 법령이 코퍼스에 추가되는 것에는 영향을 받지 않는다.
    """
    cites: list[Mapping[str, Any]] = []
    cites += rule.raw.get("citations") or []
    cites += rule.raw.get("citations_local") or []
    if uses_threshold(rule):
        cites += [{"regime": r, **item} for r, items in threshold.items() for item in items]
    body = []
    for cite in cites:
        chunk = chunks.get(cite["chunk_id"]) or {}
        fields = ("law_name", "article_label", "effective_date", "promulgation", "raw_text")
        body.append({"cite": dict(cite), "chunk": {f: chunk.get(f) for f in fields}})
    texts = sorted(
        json.dumps(b, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for b in body
    )
    return hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()


def verify_rule(
    rule: Rule, chunks: Mapping[str, Mapping[str, Any]], presence_rules: Sequence[Rule] = ()
) -> list[str]:
    raw = rule.raw
    problems = [] if raw.get("citations") else ["인용 조문 없음"]
    problems += citation_problems(raw.get("citations") or [], chunks)
    problems += citation_problems(raw.get("citations_local") or [], chunks)
    cases = raw.get("test_cases") or {}
    for kind, want in (("positive", True), ("negative", False)):
        if not cases.get(kind):
            problems.append(f"{kind} 예문 없음")
        for case in map(_case, cases.get(kind) or []):
            if case_matches(rule, case) is not want:
                problems.append(f"{kind} 예문 실패: {str(case.get('text') or case['vars'])[:50]}")
    # 수정 문구가 다시 규칙에 걸리면 안 된다 (AT-21·35)
    for case in map(_case, cases.get("positive") or []):
        values = case.get("vars", {})
        text = render_rewrite(rule, values, case.get("text", ""))
        fixed = {"text": text, "vars": values, "heading": case.get("heading", "")}
        if rule.check_type == "absence" and case_matches(rule, fixed):
            problems.append("수정 문구를 넣어도 누락으로 판정됨")
        problems += [
            f"수정 문구가 {other.rule_id}에 걸림"
            for other in presence_rules
            if case_matches(other, fixed)
        ]
    return problems


def _stale(record: dict[str, Any], rule: Rule, engine: str, label: str) -> str | None:
    if not record:
        return f"{label} 기록 없음"
    if record.get("content_sha256") != rule.content_sha256:
        return f"{label} 뒤 규칙이 바뀜"
    if record.get("engine_sha256") != engine:
        return f"{label} 뒤 엔진이 바뀜"
    if not rule.cited_sha256 or record.get("cited_sha256") != rule.cited_sha256:
        return f"{label} 뒤 인용 조문이 바뀜"
    return None


def review_problems(rule: Rule, engine: str) -> list[str]:
    """조문 교차검토 (RULE_VALIDATION A)."""
    if stale := _stale(rule.review, rule, engine, "교차검토"):
        return [stale]
    checklist = rule.review.get("checklist") or {}
    failed = [name for name in CHECKLIST if checklist.get(name) is not True]
    return ["교차검토 미통과: " + ", ".join(failed)] if failed else []


def precision_passes(correct: int, sample: int) -> bool:
    """정밀도 90% 이상 (정수로 비교해 반올림하지 않는다)."""
    return MIN_SAMPLE <= sample <= MAX_SAMPLE and correct * 10 >= sample * 9


def validation_problems(rule: Rule, engine: str) -> list[str]:
    """실제 공고 정밀도 (RULE_VALIDATION B). 통과 여부는 저장된 건수로 다시 계산한다."""
    if stale := _stale(rule.validation, rule, engine, "정밀도 측정"):
        return [stale]
    if rule.validation.get("status") == "NOT_MEASURED":
        return ["정밀도 측정 안 함"]
    sample, correct = rule.validation.get("sample", 0), rule.validation.get("correct", 0)
    if sample < MIN_SAMPLE:
        return [f"정밀도 LOW_SAMPLE: 후보 {rule.validation.get('candidates', 0)}건"]
    expected = min(rule.validation.get("candidates", 0), MAX_SAMPLE)
    if sample != expected or not 0 <= correct <= sample:
        return ["정밀도 기록의 건수가 맞지 않음"]
    return [] if precision_passes(correct, sample) else [f"정밀도 미달: {correct}/{sample}"]


# ── 불러오기 ─────────────────────────────────────────────────


def _compile(raw: dict[str, Any], sector: str) -> Rule:
    where = raw.get("rule_id", "?")
    if raw.get("check_type") not in CHECK_TYPES:
        raise RuleError(f"{where}: 알 수 없는 check_type")
    if "status" in raw or "review" in raw:
        raise RuleError(f"{where}: status 와 review 는 규칙 파일에 쓰지 않는다")
    visible = [raw["title"], raw["why_risky"], *(t["text"] for t in raw["rewrite_templates"])]
    for text in visible:
        if FORBIDDEN.search(text):
            raise RuleError(f"{where}: 금지 단정어가 있음: {text[:40]}")
    if raw["rewrite_templates"][-1]["when"] != "default":
        raise RuleError(f"{where}: 마지막 rewrite_template 은 default 여야 한다")
    exprs = [raw.get("applies_when"), raw.get("confirm_when")]
    exprs.append((raw.get("numeric") or {}).get("expr"))
    exprs += [t["when"] for t in raw["rewrite_templates"] if t["when"] != "default"]
    for expr in filter(None, exprs):
        conditions.names_in(expr)  # 문법과 허용 변수 검사
    detect = raw.get("detect") or {}
    if raw["check_type"] != "metadata" and not detect.get("any_regex"):
        raise RuleError(f"{where}: any_regex 가 없음")

    def patterns(key: str) -> list[re.Pattern[str]]:
        return [re.compile(p, re.I) for p in detect.get(key, [])]

    rule = Rule(raw, sector, patterns("any_regex"), patterns("none_regex"), patterns("pair_regex"))
    rule.none_bundle_rx = patterns("none_bundle_regex")
    return rule


@dataclass
class RuleBook:
    version: str
    corpus_version: str
    rules: list[Rule]
    chunks: dict[str, dict[str, Any]]
    threshold: dict[str, list[dict[str, Any]]]
    watchlist: list[tuple[str, re.Pattern[str]]]
    extractors: list[dict[str, Any]]

    def threshold_for(self, regime: str, notice_date: str | None) -> int | None:
        """공고일에 시행 중이던 고시금액. 원문으로 확인한 첫 시행일보다 앞서면 None."""
        item = self.threshold_item(regime, notice_date)
        return item["krw"] if item else None

    def threshold_item(self, regime: str, notice_date: str | None) -> dict[str, Any] | None:
        if not notice_date:
            return None
        items = [i for i in self.threshold.get(regime, ()) if i["effective"] <= notice_date]
        return max(items, key=lambda i: i["effective"], default=None)


def load_chunks(corpus_dir: Path) -> dict[str, dict[str, Any]]:
    """법령·행정규칙 청크만 읽는다(해석 자료 제외)."""
    chunks = {}
    for path in sorted(corpus_dir.glob("*.jsonl")):
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                chunk = json.loads(line)
                if chunk["doc_kind"] == "case":
                    break
                chunks[chunk["chunk_id"]] = chunk
    return chunks


def _records(path: Path, key: str) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8"))[key] or {}


def load_holds(guidelines: Path) -> dict[str, str]:
    """확정 판정을 보류한 규칙과 사유. 파일이 없거나 사유가 없으면 실패한다(보류가 풀리지 않게)."""
    data = yaml.safe_load((guidelines / "holds.yaml").read_text(encoding="utf-8"))
    holds = {rule: (item or {}).get("reason") for rule, item in (data["holds"] or {}).items()}
    if missing := sorted(rule for rule, reason in holds.items() if not reason):
        raise RuleError(f"보류 사유가 없음: {missing}")
    return holds


def waive_gates(book: RuleBook, gates: Sequence[str] = GATES) -> None:
    """측정·시험용: 지정한 절차만 통과한 것으로 둔다(자동 검증 실패는 그대로 남는다)."""
    for rule in book.rules:
        rule.problems = [p for p in rule.problems if not p.startswith(tuple(gates))]


def load_rulebook(guidelines: Path, corpus_dir: Path) -> RuleBook:
    common = yaml.safe_load((guidelines / "rules.yaml").read_text(encoding="utf-8"))
    sector = yaml.safe_load((guidelines / "sectors/sw.yaml").read_text(encoding="utf-8"))
    rules = [_compile(raw, "common") for raw in common["rules"]]
    rules += [_compile(raw, sector["sector"]) for raw in sector["rules"]]
    reviews = _records(guidelines / "reviews.yaml", "reviews")
    validations = _records(guidelines / "validation.yaml", "rules")
    holds = load_holds(guidelines)
    for rule in rules:
        rule.review = reviews.get(rule.rule_id) or {}
        rule.validation = validations.get(rule.rule_id) or {}
    ids = [rule.rule_id for rule in rules]
    if unknown := (set(reviews) | set(validations) | set(holds)) - set(ids):
        raise RuleError(f"검증 기록이나 보류 목록에 있지만 규칙에 없는 ID: {sorted(unknown)}")
    if len(ids) != len(set(ids)):
        raise RuleError("rule_id 가 중복됨")
    chunks = load_chunks(corpus_dir)
    threshold = common["notice_threshold"]
    for regime, items in threshold.items():
        if problems := citation_problems(items, chunks):
            raise RuleError(f"고시금액({regime}) 근거 오류: {problems}")
    presence = [rule for rule in rules if rule.check_type == "presence"]
    engine = engine_sha256()
    for rule in rules:
        rule.cited_sha256 = cited_sha256(rule, chunks, threshold)
        rule.problems = verify_rule(rule, chunks, presence)
        rule.problems += review_problems(rule, engine) + validation_problems(rule, engine)
        if rule.rule_id in holds:
            rule.problems.append(f"보류: {holds[rule.rule_id]}")
    return RuleBook(
        version=common["rules_version"],
        corpus_version=corpus_dir.name,
        rules=sorted(rules, key=lambda r: r.rule_id),
        chunks=chunks,
        threshold=threshold,
        watchlist=[(w["signal"], re.compile(w["regex"])) for w in common["watchlist"]],
        extractors=[
            {**e, "rx": re.compile(e["regex"])} for e in common["requirement_extractors"]
        ],
    )
