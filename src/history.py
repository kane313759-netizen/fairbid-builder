"""Tool 6 `analyze_clause_history` (SPEC §2.3 Tool 6). 비슷한 문구가 쓰인 과거 사업과 기관 이력.

- 비슷함: 공백을 뺀 글자 3-gram 의 Jaccard 0.6 이상(src/clause_index.py). 실행할 때 색인으로 계산한다.
- 세는 단위는 사업(notice_group)이고, 질의한 조항이 속한 사업은 뺀다.
- 다른 공고의 문구 원문은 보여 주지 않는다(조항 본문을 서버에 두지 않음, 12/2 결정).
- 함께 나타난 비율일 뿐 원인을 뜻하지 않는다는 문장을 항상 넣는다.
"""

from __future__ import annotations

from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from src import schemas as s
from src import clause_index as ci
from src.engine.rule_engine import RuleBook
from src.market import months_before
from src.market_tool import RULE_HIT_PENDING, MarketTool

MIN_SAMPLE = 5
CAUSE_NOTE = "함께 나타난 비율일 뿐 원인을 뜻하지 않습니다."
NOT_INDEXED = (
    "이력 비교 대상 문구가 아닙니다. 지금은 자격요건이나 신호어가 있는 조항만 색인하고, "
    "위험 규칙에 걸린 조항은 규칙 2차 검증 뒤에 추가합니다."
)
HIDDEN_TEXT = "(조항 본문은 서버에 두지 않습니다)"
OUTCOME = {"AWARDED": "awarded", "FAILED": "failed", "UNKNOWN": "unknown"}


def _pct(value: float | None) -> str:
    return "표본 부족" if value is None else f"{value}%"


def _num(value: float | None) -> str:
    return "표본 부족" if value is None else f"{value}곳"


class HistoryTool:
    def __init__(self, market: MarketTool, book: RuleBook) -> None:
        self.market, self.db, self.book = market, market.db, book

    # ── 공통 ──

    def _window(self, months: int) -> list[Any]:
        return [months_before(self.market.store.as_of, months), self.market.store.as_of]

    def _summary(self, where: list[str], params: list[Any], months: int) -> tuple[list[dict[str, Any]], Any, Any]:
        rows = self.market._groups(["ln.notice_date > ? AND ln.notice_date <= ?", *where],
                                   self._window(months) + params)  # fmt: skip
        failed, n_failed = self.market._value("failed_ratio_pct", rows)
        avg, n_avg = self.market._value("avg_competitors", rows)
        to_float = lambda v, n: None if v is None or n < MIN_SAMPLE else float(v.quantize(Decimal("0.01"), ROUND_HALF_UP))  # noqa: E731
        return rows, to_float(failed, n_failed), to_float(avg, n_avg)

    def _baseline(self, group: str, months: int) -> s.HistoryBaseline:
        rows, failed, avg = self._summary(["g.item_group = ?"], [group], months)
        return s.HistoryBaseline(item_group=group, failed_ratio_pct=failed, avg_participants=avg, n=len(rows))

    # ── 문구 ──

    def _clause(self, params: s.ClauseHistoryInput) -> tuple[list[int] | None, str, set[str], str | None]:
        """(3-gram, 보여 줄 문구, 질의 조항이 속한 사업, 질의 조항의 품목군)."""
        if params.clause_id:
            row = self.db.rows("SELECT text_hash FROM obj_clause WHERE clause_id = ?", [params.clause_id])
            if not row:
                return None, HIDDEN_TEXT, set(), None
            grams = [r["gram"] for r in self.db.rows(
                "SELECT gram FROM clause_gram WHERE text_hash = ? ORDER BY gram", [row[0]["text_hash"]])]  # fmt: skip
            owners = self.db.rows(
                """SELECT DISTINCT n.notice_group, n.item_group FROM link_contains c
                   JOIN link_has_document h ON h.to_id = c.from_id JOIN obj_notice n ON n.notice_no = h.from_id
                   WHERE c.to_id = ? ORDER BY 1""", [params.clause_id])  # fmt: skip
            groups = Counter(o["item_group"] for o in owners if o["item_group"])
            item = min(groups.items(), key=lambda kv: (-kv[1], kv[0]))[0] if groups else None
            return grams, HIDDEN_TEXT, {o["notice_group"] for o in owners}, item
        text = params.clause_text or ""
        if not ci.eligible_text(text, self.book):
            return None, ci.norm(text)[:500], set(), None
        return ci.grams(ci.norm(text)), ci.norm(text)[:500], set(), None

    def _similar(self, grams: list[int]) -> dict[str, Decimal]:
        """{text_hash: Jaccard}. 소수 넷째 자리로 반올림한 값으로 비교한다."""
        rows = self.db.rows(
            """WITH q AS (SELECT unnest(?::UINTEGER[]) AS gram),
               hit AS (SELECT g.text_hash, count(*) AS k FROM clause_gram g JOIN q USING (gram) GROUP BY 1)
               SELECT hit.text_hash, hit.k, t.n_grams FROM hit JOIN clause_text t USING (text_hash)
               ORDER BY hit.text_hash""", [grams])  # fmt: skip
        out = {}
        for r in rows:
            value = (Decimal(r["k"]) / Decimal(len(grams) + r["n_grams"] - r["k"])).quantize(Decimal("0.0001"), ROUND_HALF_UP)
            if value >= Decimal(str(ci.THRESHOLD)):
                out[r["text_hash"]] = value
        return out

    def similar_groups(
        self, grams: list[int], own: set[str], months: int
    ) -> tuple[dict[str, tuple[Decimal, str, str]], Counter[str]]:
        """({사업: (유사도, 가장 유사 공고, 공고명)}, 유사 공고의 분야 수). 질의 조항의 사업은 뺀다."""
        sims = self._similar(grams)
        start, end = self._window(months)
        hits = self.db.rows(
            """SELECT cl.text_hash, n.notice_no, n.notice_group, n.title, n.item_group FROM obj_clause cl
               JOIN link_contains c ON c.to_id = cl.clause_id JOIN link_has_document h ON h.to_id = c.from_id
               JOIN obj_notice n ON n.notice_no = h.from_id
               WHERE list_contains(?, cl.text_hash) AND n.stage = 'bid' AND n.notice_date > ? AND n.notice_date <= ?
               ORDER BY n.notice_no""", [sorted(sims), start, end])  # fmt: skip
        best: dict[str, tuple[Decimal, str, str]] = {}
        items: Counter[str] = Counter()
        for h in hits:
            if h["notice_group"] in own:
                continue
            key = (sims[h["text_hash"]], h["notice_no"], h["title"])
            current = best.get(h["notice_group"])
            if current is None or (-key[0], key[1]) < (-current[0], current[1]):
                best[h["notice_group"]] = key
            if h["item_group"]:
                items[h["item_group"]] += 1
        return best, items

    def outcomes(self, groups: list[str]) -> dict[str, str]:
        if not groups:
            return {}
        return {r["notice_group"]: r["outcome"] for r in self.db.rows(
            "SELECT notice_group, outcome FROM v_notice_group WHERE list_contains(?, notice_group)", [groups])}  # fmt: skip

    def failed_ratio(self, groups: list[str]) -> tuple[float | None, int]:
        """사업 목록의 유찰률(하한값). 표본이 5개보다 적으면 값은 None."""
        if not groups:
            return None, 0
        rows = self.market._groups(["list_contains(?, g.notice_group)"], [groups])
        value, n = self.market._value("failed_ratio_pct", rows)
        return (None if value is None or n < MIN_SAMPLE else float(value.quantize(Decimal("0.01"), ROUND_HALF_UP))), n

    def notice_history(self, notice_no: str, months: int = 12, limit: int = 10) -> tuple[list[dict[str, Any]], list[str]]:
        """공고의 색인 조항마다 비슷한 문구가 쓰인 사업과 결과. (조항별 행, 모든 비슷한 사업)."""
        clauses = self.db.rows(
            """SELECT cl.clause_id, cl.section_label, cl.doc_kind, cl.text_hash, n.notice_group FROM obj_clause cl
               JOIN link_contains c ON c.to_id = cl.clause_id JOIN link_has_document h ON h.to_id = c.from_id
               JOIN obj_notice n ON n.notice_no = h.from_id WHERE n.notice_no = ? ORDER BY cl.clause_id""",
            [notice_no])  # fmt: skip
        out, union, seen = [], set(), set()
        for c in clauses:
            if c["text_hash"] in seen or len(out) >= limit:
                continue
            seen.add(c["text_hash"])
            grams = [r["gram"] for r in self.db.rows(
                "SELECT gram FROM clause_gram WHERE text_hash = ? ORDER BY gram", [c["text_hash"]])]  # fmt: skip
            best, _ = self.similar_groups(grams, {c["notice_group"]}, months)
            status = Counter(OUTCOME[v] for v in self.outcomes(sorted(best)).values())
            out.append({"clause_id": c["clause_id"], "section_label": c["section_label"], "doc_kind": c["doc_kind"],
                        "similar": len(best),
                        "failed": status["failed"], "awarded": status["awarded"], "unknown": status["unknown"]})  # fmt: skip
            union |= set(best)
        return out, sorted(union)

    def clause_mode(self, params: s.ClauseHistoryInput) -> tuple[s.ClauseHistoryOutput, list[s.ToolWarning]]:
        grams, shown, own, item = self._clause(params)
        empty = {"failed": 0, "awarded": 0, "unknown": 0}
        if grams is None:
            baseline = self._baseline(item or "sw", params.lookback_months)
            return s.ClauseHistoryOutput(
                query_clause=s.QueryClause(clause_id=params.clause_id, norm_text=shown), similar_count=0,
                outcomes=s.HistoryOutcomes(**empty), avg_participants=None, baseline=baseline,
                statement=NOT_INDEXED,
            ), []  # fmt: skip
        best, items = self.similar_groups(grams, own, params.lookback_months)
        groups = sorted(best)
        rows = self.market._groups(["list_contains(?, g.notice_group)"], [groups]) if groups else []
        outcome = {r["notice_group"]: r for r in rows}
        status = self.outcomes(groups)
        counts = Counter(OUTCOME[v] for v in status.values())
        avg, n_avg = self.market._value("avg_competitors", list(outcome.values()))
        warnings = []
        if len(groups) < MIN_SAMPLE or n_avg < MIN_SAMPLE:
            warnings.append(s.ToolWarning(code="LOW_SAMPLE", message="비슷한 문구가 쓰인 사업이 5개보다 적어 평균을 비웠습니다."))
        group = item or (min(items.items(), key=lambda kv: (-kv[1], kv[0]))[0] if items else "sw")
        baseline = self._baseline(group, params.lookback_months)
        examples = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[1][1]))[:5]
        average = None if avg is None or n_avg < MIN_SAMPLE else float(avg.quantize(Decimal("0.01"), ROUND_HALF_UP))
        statement = (
            f"최근 {params.lookback_months}개월에 비슷한 문구(3-gram 유사도 {ci.THRESHOLD} 이상)가 쓰인 사업 "
            f"{len(groups)}개 중 유찰(하한값) {counts['failed']}개, 낙찰 {counts['awarded']}개, "
            f"결과 미확인 {counts['unknown']}개입니다. 평균 참가는 {_num(average)}이고, 같은 기간 같은 분야 사업의 "
            f"유찰률은 {_pct(baseline.failed_ratio_pct)}입니다(경쟁 전망의 ‘전체’는 자료 전체 기간·전 분야 사업이라 값이 다릅니다). {CAUSE_NOTE}"
        )
        return s.ClauseHistoryOutput(
            query_clause=s.QueryClause(clause_id=params.clause_id, norm_text=shown),
            similar_count=len(groups),
            outcomes=s.HistoryOutcomes(failed=counts["failed"], awarded=counts["awarded"], unknown=counts["unknown"]),
            avg_participants=average, baseline=baseline,
            examples=[s.HistoryExample(**{"$ref": f"Notice:{no}"}, notice_no=no, title=title, similarity=float(sim),
                                       outcome=OUTCOME[status[g]]) for g, (sim, no, title) in examples],
            statement=statement,
        ), warnings  # fmt: skip

    # ── 기관 ──

    def agency_mode(self, params: s.ClauseHistoryInput) -> tuple[s.AgencyHistoryOutput | s.ToolError, list[s.ToolWarning]]:
        found = self.db.rows("SELECT name FROM obj_agency WHERE agency_code = ?", [params.agency_code])
        if not found:
            return s.ToolError(code="NOT_FOUND", message="스냅샷에 없는 기관코드입니다."), []
        rows, failed, avg = self._summary(["g.agency_code = ?"], [params.agency_code], params.lookback_months)
        warnings = [s.ToolWarning(code="OUT_OF_SCOPE", message=RULE_HIT_PENDING.replace("rule_hit_ratio_pct", "patterns"))]
        if len(rows) < MIN_SAMPLE:
            warnings.append(s.ToolWarning(code="LOW_SAMPLE", message="해당 기관의 사업이 5개보다 적어 비율을 비웠습니다."))
        groups = Counter(r["field"] for r in rows if r["field"] != "other")
        item = min(groups.items(), key=lambda kv: (-kv[1], kv[0]))[0] if groups else "sw"
        baseline = self._baseline(item, params.lookback_months)
        name = found[0]["name"]
        statement = (
            f"{name}의 최근 {params.lookback_months}개월 사업 {len(rows)}개: 평균 참가 {_num(avg)}, "
            f"유찰률 {_pct(failed)}. 같은 분야({item}) 전체는 유찰률 {_pct(baseline.failed_ratio_pct)}, "
            f"평균 참가 {_num(baseline.avg_participants)}입니다. 위험 규칙 적중 패턴은 규칙 2차 검증 뒤에 제공합니다. {CAUSE_NOTE}"
        )
        return s.AgencyHistoryOutput(
            agency=s.AgencyRef(**{"$ref": f"Agency:{params.agency_code}"}, name=name), notice_count=len(rows),
            patterns=[], agency_stats=s.AgencyStats(avg_participants=avg, failed_ratio_pct=failed),
            baseline=baseline, statement=statement,
        ), warnings  # fmt: skip

    def run(self, params: s.ClauseHistoryInput) -> tuple[Any, list[s.ToolWarning]]:
        return self.agency_mode(params) if params.mode == "agency" else self.clause_mode(params)
