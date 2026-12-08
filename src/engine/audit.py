"""Tool 3: 공고 첨부 전체 진단 (SPEC §2.3 Tool 3, §16.3·§16.4·§16.10). 결정적."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from typing import Any, Literal

from src import schemas as s
from src.engine import conditions
from src.engine.clauses import Clause, split_clauses
from src.engine.notice_context import NoticeContext, base_days, required_days
from src.engine.rule_engine import (
    Hit,
    Rule,
    RuleBook,
    check_numeric,
    find_hits,
    in_qualification,
    is_absent,
    render_rewrite,
    required_amount,
)
from src.normalize import clean_text

KIND_RANK = {k: n for n, k in enumerate(("notice", "rfp", "sow", "eval_criteria", "special_terms", "other"))}
# 공고문 본문에 긴급공고라고 적혀 있으면 기간을 줄인 공고로 본다
_URGENT_TEXT = re.compile(
    r"긴급\s*(?:공고|입찰|발주|계약|으로\s*공고)|재공고\s*(?:입찰|문)"
    r"|(?:입찰|계약)\s*(?:및\s*계약\s*)?방식\s*[:：][^\n]{0,15}긴급"  # "입찰 및 계약방식 : 긴급, 총액"
)
# 공고문 제목의 "공고(긴급)", "[긴급]공고", "(협상-긴급)" 같은 표기. 빈칸 표시 "긴급( )"은 아니다.
_URGENT_LABEL = re.compile(r"[(\[<【〔](?:[^()\[\]\n]{0,20}[\s,·/:：-])?긴급\s*[)\]>】〕]")
# 공고문 파일 이름의 "(협상긴급)", "재공고입찰 공고서", "_재공고" 같은 표기
_URGENT_FILE = re.compile(r"긴급|재\s*공고")
# 국제입찰(정부조달협정 등)은 공고기간 기준이 달라 판단하지 않는다
# "국내/국제입찰 구분" 같은 항목 이름이나 "대상 아님"은 국제입찰 표시가 아니다
_INTERNATIONAL = re.compile(
    r"(?<![/·])국제\s*(?:경쟁\s*)?입찰(?!\s*(?:구분|여부|대상\s*(?:아님|여부|이\s*아)))"
    r"|정부\s*조달\s*협정\s*(?:적용\s*)?대상(?!\s*(?:아님|여부|외|이\s*아))"
)
# 공고문에 적힌 입찰서·제안서 제출 마감일. 연도가 없으면 공고 정보의 마감일 연도로 본다
_DEADLINE_WORD = re.compile(r"(?:입찰서|제안서|투찰|견적서|입찰)[^\n]{0,30}?(?:마감|제출\s*(?:기한|일시|기간|일))|\(\s*마감\s*\)")
_DATE = re.compile(r"(?<!\d)(?:(20\d\d)\s*[./년-]\s*)?(\d{1,2})\s*[./월-]\s*(\d{1,2})(?!\d)")
# 제목이 "제안서 제출" 같은 조항 안의 "제출일시: 2025. 12. 16."
_DEADLINE_HEADING = re.compile(r"제안서|입찰서")
_DEADLINE_SHORT = re.compile(r"(?:제출|마감)\s*(?:일시|기한|일자|일)\s*[:：]")
MAX_LATER_DAYS = 60  # 공고 정보의 마감일보다 이만큼 넘게 늦은 날짜는 마감일로 보지 않는다
_NOTICE_TITLE = re.compile(r"공\s*고|입\s*찰")
_PRIVATE_TEXT = re.compile(r"수의\s*계약\s*안내\s*공고|수의\s*견적\s*(?:서\s*)?(?:\(\s*전자\s*\)\s*)?제출\s*(?:안내\s*)?공고")
# 공고문 본문에 견적 제출 공고라고 분명히 적은 경우 (12/2 TIME-01T 판정에서 놓친 '소액수의 견적', '수의견적(전자)제출')
_PRIVATE_BODY = re.compile(
    r"소액\s*수의\s*(?:계약|견적)|수의\s*견적\s*(?:\(\s*전자\s*\)\s*)?제출|2\s*인\s*이상\s*(?:으로부터\s*)?견적|견적\s*(?:서\s*)?제출\s*안내\s*공고"
)
_TITLE_CHARS = 80  # 제목으로 볼 줄의 최대 길이
_PROJECT_NAME = re.compile(r"(?:용역|사업|과업|건)\s*명\s*[:：]|(?:용역|사업)\s*[(\[<【〔]\s*긴급\s*[)\]>】〕]\s*$")
WEIGHT = {"HIGH": 30, "MEDIUM": 15, "LOW": 5}
MAX_PER_RULE = 2
MAX_REVIEW_CLAUSES = 20
MAX_QUOTE = 400
CORE = ("notice", "rfp", "sow")
ABSENT_QUOTE = "(해당 문구 없음)"
PRE_SPEC_PREFIX = "[사전규격 단계 문서 기준] "

Origin = Literal["bid", "pre_spec"]


@dataclass(frozen=True)
class DocInput:
    doc_id: str
    file_name: str
    doc_kind: str
    file_type: str
    parse_status: str
    reason: str | None = None
    pages: int | None = None
    blocks: Sequence[Sequence[Any]] = field(default_factory=tuple)
    origin: Origin = "bid"


@dataclass
class AuditResult:
    output: s.AuditOutput
    warnings: list[s.ToolWarning]


def _doc_deadline(text: str, closing: date, heading: str | None = None) -> date | None:
    """제출 마감을 말하는 조항에서, 그 말 뒤 60자 안의 날짜 중 공고 정보의 마감일보다 늦은 가장 늦은 날짜 (60일 이내)."""
    best = None
    words = list(_DEADLINE_WORD.finditer(text))
    if heading and _DEADLINE_HEADING.search(heading):
        words += list(_DEADLINE_SHORT.finditer(text))
    for word in words:
        for match in _DATE.finditer(text[word.end() : word.end() + 60]):
            year, month, day = match.groups()
            try:
                found = date(int(year) if year else closing.year, int(month), int(day))
            except ValueError:
                continue
            if not year and found < closing and closing.month == 12:
                try:
                    found = found.replace(year=closing.year + 1)  # 12월 공고의 "1.5" 마감
                except ValueError:
                    continue
            if closing < found and (found - closing).days <= MAX_LATER_DAYS and (best is None or found > best):
                best = found
    return best


def _order(doc: DocInput) -> tuple:
    # 본공고 문서가 사전규격 문서보다 먼저 대표 출처가 된다
    return (doc.origin != "bid", KIND_RANK[doc.doc_kind], doc.doc_id)


def _norm(text: str) -> str:
    """글머리와 공백이 달라도 같은 문구로 본다."""
    text = re.sub(r"^\s*(?:[(\[]?[0-9가-하①-⑳]{1,2}[.)\]]|[^\w가-힣(\[「'\"])\s*", "", text)
    return re.sub(r"[\s.]+", "", text)


class _Audit:
    def __init__(self, book: RuleBook, docs: Sequence[DocInput], ctx: NoticeContext) -> None:
        self.book, self.ctx = book, ctx
        unique = {(doc.origin, doc.doc_id): doc for doc in sorted(docs, key=lambda d: d.file_name, reverse=True)}
        bid_ids = {doc_id for origin, doc_id in unique if origin == "bid"}
        # 본공고와 사전규격에 같은 파일이 있으면 본공고 것만 쓴다
        kept = [d for (origin, doc_id), d in unique.items() if origin == "bid" or doc_id not in bid_ids]
        self.docs = sorted(kept, key=_order)
        self.by_id = {doc.doc_id: doc for doc in self.docs}
        self.clauses: dict[str, list[Clause]] = {
            doc.doc_id: split_clauses(doc.doc_id, doc.blocks, is_pdf=doc.file_type == "pdf")
            for doc in self.docs
            if doc.parse_status != "failed"
        }
        shortened, private, unknown, deadline = self._read_labels()
        notice_days = ctx.notice_days
        if deadline and ctx.notice_date and notice_days is not None:
            # 공고문에 더 늦은 제출 마감일이 있으면 그 날짜로 공고기간을 센다(협상계약의 제안서 마감 등)
            notice_days = (deadline - date.fromisoformat(ctx.notice_date)).days
        self.ctx = ctx = replace(
            ctx,
            period_shortened=ctx.period_shortened or shortened,
            is_private_contract=True if private else ctx.is_private_contract,
            period_unknown=ctx.period_unknown or unknown,
            notice_days=notice_days,
        )
        self.threshold = (
            book.threshold_item(ctx.law_regime, ctx.notice_date) if ctx.regime_certain else None
        )
        threshold = self.threshold["krw"] if self.threshold else None
        self.values: dict[str, conditions.Value] = {
            "budget_krw": ctx.budget_krw,
            "duration_days": ctx.duration_days,
            "notice_days": ctx.notice_days,
            "required_days": required_days(ctx, threshold),
            "base_days": base_days(ctx, threshold),
            "NOTICE_THRESHOLD_KRW": threshold,
            "is_negotiation": ctx.is_negotiation,
            "is_sw_project": ctx.is_sw_project,
            "is_maintenance": ctx.is_maintenance,
            "is_sw_development": ctx.is_sw_development,
        }
        self.audit_id = self._audit_id()
        self.findings: dict[tuple[str, str], dict[str, Any]] = {}
        self.review: dict[tuple[str, str, str], s.NeedsReview] = {}
        self.hit_clauses: set[str] = set()

    def _read_labels(self) -> tuple[bool, bool, str | None, date | None]:
        """본공고 문서의 (긴급·재공고 표시, 수의계약 표시, 공고기간을 판단할 수 없는 사유, 더 늦은 제출 마감일)."""
        shortened = private = international = False
        deadline: date | None = None
        closing = date.fromisoformat(self.ctx.closing_date) if self.ctx.closing_date else None
        for doc in self.docs:
            if doc.origin != "bid":
                continue
            for clause in self.clauses.get(doc.doc_id, ()):
                text = clean_text(clause.text.replace("\x00", " "))  # 일부 PDF 는 공백이 NUL 문자
                shortened = shortened or bool(_URGENT_TEXT.search(text))
                if doc.doc_kind == "notice":
                    international = international or bool(_INTERNATIONAL.search(text))
                    private = private or bool(_PRIVATE_BODY.search(text))
                if doc.doc_kind in ("notice", "rfp"):
                    found = _doc_deadline(text, closing, clause.heading) if closing else None
                    if found and (deadline is None or found > deadline):
                        deadline = found
            if doc.doc_kind != "notice" or doc.parse_status == "failed":
                continue
            shortened = shortened or bool(_URGENT_FILE.search(doc.file_name))
            # PDF 조항은 여러 줄을 합친 것이라 제목 줄은 원래 블록에서 찾는다
            for block in doc.blocks:
                for raw in str(block[0]).replace("\x00", " ").split("\n"):
                    line = clean_text(raw)
                    if len(line) > _TITLE_CHARS:
                        continue
                    if _NOTICE_TITLE.search(line):
                        shortened = shortened or bool(_URGENT_LABEL.search(line))
                        private = private or bool(_PRIVATE_TEXT.search(line))
                    elif _PROJECT_NAME.search(line):
                        # 용역명 줄 끝의 '(긴급)' (공고·입찰이라는 말이 없는 제목 줄)
                        shortened = shortened or bool(_URGENT_LABEL.search(line))
        unknown = "국제입찰은 공고기간 기준이 달라 판단하지 않음" if international else None
        return shortened, private, unknown, deadline

    def _audit_id(self) -> str:
        payload = {
            "context": asdict(self.ctx),
            "docs": [(d.origin, d.doc_id, d.doc_kind, d.parse_status) for d in self.docs],
            "rules_version": self.book.version,
            "corpus_version": self.book.corpus_version,
        }
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return "aud_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    # ── 출처 ──

    def _loc(self, clause: Clause) -> s.SourceLoc:
        doc = self.by_id[clause.doc_id]
        label = clause.section_label
        if doc.origin == "pre_spec":
            label = PRE_SPEC_PREFIX + label
        return s.SourceLoc(
            doc_id=doc.doc_id,
            doc_kind=doc.doc_kind,
            file_name=doc.file_name,
            page=clause.page if doc.file_type == "pdf" else None,
            section_label=label,
        )

    def _root_loc(self, doc: DocInput) -> s.SourceLoc:
        return s.SourceLoc(
            doc_id=doc.doc_id,
            doc_kind=doc.doc_kind,
            file_name=doc.file_name,
            page=None,
            section_label="(문서 전체)",
        )

    # ── 결과 기록 ──

    def _send_to_review(
        self, rule: Rule, reason: str, quote: str | None, sources: list[s.SourceLoc]
    ) -> None:
        key = (rule.rule_id, _norm(quote or ""), reason)
        if key in self.review:
            known = self.review[key].sources
            known.extend(loc for loc in sources if loc not in known)
            return
        self.review[key] = s.NeedsReview(
            rule_id=rule.rule_id,
            category=rule.raw["category"],
            reason=reason,
            quoted_clause=quote[:MAX_QUOTE] if quote else None,
            sources=sources,
        )

    def _blocked(self, rule: Rule) -> str | None:
        """확정 판정(findings)으로 내보낼 수 없는 사유."""
        if not rule.verified:
            return "규칙 검증 미완료: " + "; ".join(rule.problems)
        if not self.ctx.law_binding:
            return "해당 기관에 국가·지방계약 법령이 적용되는지 확인 필요"
        if not rule.citations(self.ctx.law_regime):
            return "지방계약법의 대응 조문이 확인되지 않음"
        if rule.raw.get("state_organ_rule") and not self.ctx.regime_certain:
            return "소프트웨어 진흥법의 국가기관등에 해당하는지 확인 필요"
        if rule.raw.get("amount_rule") and not self.ctx.regime_certain:
            return "기관에 적용되는 계약 법령과 금액 기준 확인 필요"
        if rule.raw.get("certain_regime_only") and not self.ctx.regime_certain:
            return "기관에 적용되는 계약 법령(국가·지방) 확인 필요"
        return None

    def _report(
        self,
        rule: Rule,
        key: str,
        clause_id: str,
        quote: str,
        sources: list[s.SourceLoc],
        edit_id: str | None = None,
    ) -> None:
        """edit_id: 수정안을 반영할 때 바꿀 조항 (revise.py). 없으면 clause_id."""
        if blocked := self._blocked(rule):
            self._send_to_review(rule, blocked, quote, sources)
            return
        found = self.findings.setdefault(
            (rule.rule_id, key),
            {"rule": rule, "clause_id": clause_id, "quote": quote, "sources": [], "edits": []},
        )
        found["edits"].append(edit_id or clause_id)
        found["sources"] += [loc for loc in sources if loc not in found["sources"]]

    # ── 규칙 실행 ──

    def _clauses_for(self, rule: Rule) -> list[Clause]:
        kinds = rule.raw["doc_kinds"]
        return [
            clause
            for doc in self.docs
            if doc.doc_kind in kinds
            for clause in self.clauses.get(doc.doc_id, ())
        ]

    def _presence(self, rule: Rule, suppressed: dict[str, set[str]]) -> None:
        skip = set().union(*(suppressed.get(r, set()) for r in rule.raw.get("suppressed_by", [])))
        clauses = self._clauses_for(rule)
        # 같은 공고의 문서(doc_kinds) 어디에든 이 문구가 있으면 규칙을 적용하지 않는다(예: 불허 사유를 적은 경우)
        if any(rx.search(c.text) for rx in rule.none_bundle_rx for c in clauses):
            return
        for hit in find_hits(rule, clauses):
            if hit.clause.clause_id in skip:
                continue
            result, reason = check_numeric(rule, self.values, hit.amount)
            if result is False:
                continue
            self.hit_clauses.add(hit.clause.clause_id)
            suppressed.setdefault(rule.rule_id, set()).add(hit.clause.clause_id)
            self._record_hit(rule, hit, reason if result is None else None)

    def _record_hit(self, rule: Rule, hit: Hit, reason: str | None) -> None:
        sources = [self._loc(hit.clause)]
        if hit.pair:
            self.hit_clauses.add(hit.pair.clause_id)
            sources.append(self._loc(hit.pair))
        quote = hit.clause.text[:MAX_QUOTE]
        if reason:
            self._send_to_review(rule, reason, quote, sources)
            return
        key = str(hit.amount.krw) if hit.amount else _norm(hit.clause.text)
        edit_id = hit.pair.clause_id if hit.pair else None
        self._report(rule, key, hit.clause.clause_id, quote, sources, edit_id)

    def _absence(self, rule: Rule, applies: bool | None) -> None:
        bid = [doc for doc in self.docs if doc.origin == "bid"]
        clauses = [c for doc in bid for c in self.clauses.get(doc.doc_id, ())]
        if not is_absent(rule, clauses):
            return
        notice = next((doc for doc in bid if doc.doc_kind == "notice"), None)
        reason = None
        if applies is None:
            reason = "적용 대상인지 판단할 정보가 없음"
        elif notice is None:
            reason = "공고문이 없어 누락 여부 확인 불가"
        elif any(doc.doc_kind in CORE and doc.parse_status != "full" for doc in bid):
            reason = "일부 문서를 읽지 못해 누락 여부 확인 불가"
        elif not any(doc.doc_kind in ("rfp", "sow") for doc in bid):
            reason = "본공고의 제안요청서·과업지시서를 확보하지 못해 누락 여부 확인 불가"
        elif (when := rule.raw.get("confirm_when")) and not conditions.evaluate(
            when, self.values
        ):
            reason = rule.raw["confirm_reason"]
        if reason:
            self._send_to_review(rule, reason, ABSENT_QUOTE, [])
            return
        assert notice
        self._report(rule, "absent", f"{notice.doc_id}:root", ABSENT_QUOTE, [self._root_loc(notice)])

    def _metadata(self, rule: Rule) -> None:
        result, _ = check_numeric(rule, self.values)
        notice = next((d for d in self.docs if d.doc_kind == "notice" and d.origin == "bid"), None)
        if result is not True or notice is None:
            return
        quote = (
            f"(공고 정보) 공고일부터 마감일까지 {self.values['notice_days']}일, "
            f"기준 {self.values['required_days']}일"
        )
        self._report(rule, "metadata", f"{notice.doc_id}:root", quote, [self._root_loc(notice)])

    def run(self) -> AuditResult:
        suppressed: dict[str, set[str]] = {}
        # 다른 규칙에 가려질 수 있는 규칙(suppressed_by)은 나중에 실행한다
        ordered = sorted(
            self.book.rules, key=lambda r: (len(r.raw.get("suppressed_by", [])), r.rule_id)
        )
        for rule in ordered:
            if not rule.applies_to(self.ctx.law_regime):
                continue
            skip = rule.raw.get("skip_private_contract")
            if self.ctx.is_private_contract and skip in (True, self.ctx.law_regime):
                continue
            when = rule.raw.get("applies_when")
            applies = conditions.evaluate(when, self.values) if when else True
            if applies is False:
                continue
            if rule.check_type == "absence":
                self._absence(rule, applies)
            elif rule.check_type == "metadata":
                self._metadata(rule)
            elif applies is None:
                clauses = self._clauses_for(rule)
                if any(rx.search(c.text) for rx in rule.none_bundle_rx for c in clauses):
                    continue
                for hit in find_hits(rule, clauses):
                    self.hit_clauses.add(hit.clause.clause_id)
                    self._record_hit(rule, hit, "적용 대상인지 판단할 정보가 없음")
            else:
                self._presence(rule, suppressed)
        return AuditResult(self._output(), self._warnings())

    # ── 출력 ──

    def _citations(self, rule: Rule) -> list[s.Citation]:
        out = []
        cites = list(rule.citations(self.ctx.law_regime))
        if rule.raw.get("threshold_citation") and self.threshold:
            cites.append(self.threshold)  # 공고일에 시행 중이던 고시
        for cite in cites:
            chunk = self.book.chunks[cite["chunk_id"]]
            out.append(
                s.Citation(
                    chunk_id=cite["chunk_id"],
                    law_name=chunk["law_name"],
                    article_label=chunk["article_label"],
                    quote=cite["quote"],
                    effective_date=chunk["effective_date"],
                    url=chunk["url"],
                )
            )
        return out

    def _finding(self, item: dict[str, Any]) -> s.Finding:
        rule: Rule = item["rule"]
        return s.Finding(
            ref=f"Finding:{self.audit_id}:{item['clause_id']}:{rule.rule_id}",
            rule_id=rule.rule_id,
            category=rule.raw["category"],
            primary_source=item["sources"][0],
            sources=item["sources"],
            severity=rule.raw["severity"],
            quoted_clause=item["quote"],
            guideline_ref=rule.rule_id,
            citations=self._citations(rule),
            why_risky=rule.raw["why_risky"],
            suggested_rewrite=render_rewrite(rule, self.values, item["quote"]),
        )

    def _review_clauses(self) -> list[s.ClauseForReview]:
        out, seen = [], set()
        for doc in self.docs:
            for clause in self.clauses.get(doc.doc_id, ()):
                if clause.clause_id in self.hit_clauses or clause.is_table:
                    continue
                signals = [name for name, rx in self.book.watchlist if rx.search(clause.text)]
                key = _norm(clause.text)
                if not signals or key in seen:
                    continue
                seen.add(key)
                page = clause.page if doc.file_type == "pdf" else None
                out.append(
                    s.ClauseForReview(
                        clause_id=clause.clause_id,
                        page=page,
                        text=clause.text[:MAX_QUOTE],
                        signals=signals,
                    )
                )
        out.sort(key=lambda c: (c.page is None, c.page or 0, c.clause_id))
        return out[:MAX_REVIEW_CLAUSES]

    def _requirements(self) -> list[s.RequirementItem]:
        found: dict[tuple[str, str], s.RequirementItem] = {}
        for doc in self.docs:
            if doc.doc_kind not in CORE:
                continue
            for clause in self.clauses.get(doc.doc_id, ()):
                if not in_qualification(clause):
                    continue
                for extractor in self.book.extractors:
                    match = extractor["rx"].search(clause.text)
                    if not match:
                        continue
                    if extractor.get("amount"):
                        amount = required_amount(clause.text)
                        if amount is None:
                            continue
                        value: Any = amount.krw
                    else:
                        value = match.groupdict().get("value") or clause.text[:200]
                    key = (extractor["kind"], _norm(str(value)))
                    item = found.setdefault(
                        key, s.RequirementItem(kind=extractor["kind"], value=value)
                    )
                    loc = self._loc(clause)
                    if loc not in item.sources:
                        item.sources.append(loc)
        return [found[key] for key in sorted(found)]

    def _output(self) -> s.AuditOutput:
        severity_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        items = sorted(
            self.findings.values(),
            key=lambda i: (
                severity_rank[i["rule"].raw["severity"]],
                i["rule"].rule_id,
                KIND_RANK[i["sources"][0].doc_kind],
                i["clause_id"],
            ),
        )
        counts = Counter(item["rule"].rule_id for item in items)
        weights = {item["rule"].rule_id: WEIGHT[item["rule"].raw["severity"]] for item in items}
        score = min(100, sum(weights[r] * min(n, MAX_PER_RULE) for r, n in counts.items()))
        return s.AuditOutput(
            ref=f"Audit:{self.audit_id}",
            audit_id=self.audit_id,
            documents=[
                s.AuditedDocument(
                    ref=f"Document:{doc.doc_id}",
                    doc_kind=doc.doc_kind,
                    parse_status=doc.parse_status,
                    reason=doc.reason,
                )
                for doc in self.docs
            ],
            parsed_pages=sum(d.pages or 0 for d in self.docs if d.parse_status != "failed"),
            risk_score_0_to_100=score,
            risk_level=s.risk_level_from_score(score),
            findings=[self._finding(item) for item in items],
            needs_review=[self.review[key] for key in sorted(self.review)],
            clauses_for_review=self._review_clauses(),
            requirements=self._requirements(),
            parse_warnings=[
                f"{doc.file_name}: {doc.parse_status} ({doc.reason})"
                for doc in self.docs
                if doc.parse_status != "full"
            ],
        )

    def _warnings(self) -> list[s.ToolWarning]:
        out = []

        def warn(code: str, message: str) -> None:
            out.append(s.ToolWarning(code=code, message=message))

        if any(doc.parse_status != "full" for doc in self.docs):
            warn("DOC_PARSE_PARTIAL", "읽지 못했거나 일부만 읽은 첨부가 있습니다.")
        if any(doc.origin == "pre_spec" for doc in self.docs):
            warn(
                "DOC_NOT_COLLECTED",
                "본공고에서 확보하지 못한 문서 대신 사전규격 단계 문서를 함께 진단했습니다. "
                "본공고와 내용이 다를 수 있으며, 누락 여부 판정에는 쓰지 않았습니다.",
            )
        if self.ctx.law_regime == "local":
            warn("LOCAL_LAW_REGIME", "지방자치단체 발주이므로 지방계약법 체계의 규칙과 조문을 적용했습니다.")
        elif self.ctx.agency_type == "public_corp":
            warn(
                "PUBLIC_CORP_RULES",
                "「공기업·준정부기관 계약사무규칙」 적용 대상일 수 있습니다. 특칙이 있으면 "
                "그것이 우선하므로 확인이 필요합니다.",
            )
        elif not self.ctx.regime_certain:
            warn(
                "PUBLIC_CORP_RULES",
                "해당 기관에 적용되는 계약 법령을 확인하지 못해 국가계약법령을 참고 기준으로만 썼습니다. "
                "기관의 계약 규정을 확인해야 합니다.",
            )
        return out


def check_docs(docs: Sequence[DocInput]) -> s.ToolError | None:
    if not docs:
        return s.ToolError(code="NOT_FOUND", message="진단할 첨부 문서가 없습니다.")
    if all(doc.parse_status == "failed" for doc in docs):
        return s.ToolError(code="EMPTY_TEXT", message="텍스트를 읽을 수 있는 첨부 문서가 없습니다.")
    return None


def audit(book: RuleBook, docs: Sequence[DocInput], ctx: NoticeContext) -> AuditResult | s.ToolError:
    """첨부 묶음을 진단한다. 읽을 수 있는 문서가 하나도 없으면 ToolError."""
    return check_docs(docs) or _Audit(book, docs, ctx).run()
