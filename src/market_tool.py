"""Tool 2 `analyze_bid_market_stats` (SPEC §2.3 Tool 2, §2.6 2단). 온톨로지 DB 에서 값만 꺼내고 계산은 Python 이 한다.

- 고정 통계: src/awards.py 의 fixed_stats (Tool 4 와 같은 함수).
- 유찰률: 재공고로 확인한 유찰만 센 **하한값**이다. 사업(notice_group) 단위.
- 조립식 통계: 지표 × 필터 × 묶기 화이트리스트. 사업 단위로 세고, 모든 값에 표본 수 n 을 붙인다.
  목록 밖 값은 INVALID_INPUT 이 아니라 OUT_OF_SCOPE 경고와 지원 목록을 준다.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from src import schemas as s
from src.awards import BASIS_NOTE, fixed_stats
from src.engine import market_stats as ms
from src.market import MarketStore, months_before
from src.ontology_db import OntologyDB

METRICS = ("failed_ratio_pct", "single_bid_ratio_pct", "avg_competitors", "median_award_rate_pct",
           "rule_hit_ratio_pct")  # fmt: skip
FILTERS = ("agency_code", "region", "agency_type", "field_keyword", "period", "budget_band", "contract_method")
GROUPS = ("month", "agency", "field")
BUDGET_BANDS = {"<1억": (0, 100_000_000), "1-3억": (100_000_000, 300_000_000),
                "3-10억": (300_000_000, 1_000_000_000), "≥10억": (1_000_000_000, None)}  # fmt: skip
BAND_ALIASES = {"under_100m": "<1억", "100m_300m": "1-3억", "300m_1b": "3-10억", "over_1b": "≥10억",
                "1–3억": "1-3억", "3–10억": "3-10억", ">=10억": "≥10억"}  # fmt: skip
AGENCY_TYPES = ("central", "local", "public_corp", "other")
CONTRACT_METHODS = ("negotiation", "lowest_price", "qualification", "unknown")
# 분야 검색어 → 품목군 (고정 사전, 위에서부터 첫 일치)
FIELD_WORDS = (
    ("ai", re.compile(r"인공\s*지능|(?<![A-Za-z])AI(?![A-Za-z])|머신\s*러닝|딥\s*러닝|LLM|생성형", re.I)),
    ("data", re.compile(r"데이터|빅\s*데이터|DB\s*구축", re.I)),
    ("sw", re.compile(r"소프트웨어|(?<![A-Za-z])S/?W(?![A-Za-z])|정보\s*시스템|시스템|플랫폼|홈페이지|정보화|유지\s*관리", re.I)),
)
GROUP_NAMES = {"ai": "AI", "data": "데이터", "sw": "소프트웨어"}
MAX_ROWS = 24
MIN_CELL = 5  # 조립식 통계에서 값을 보여 줄 최소 표본 수 (n < 5 면 null)
FAILED_NOTE = (
    " 유찰률(failed_ratio_pct)은 결과를 아는 사업(처음부터 수의계약으로 낙찰된 사업 제외) 중 한 번이라도 유찰된 사업의 비율입니다. "
    "사업(재공고 묶음)마다 한 번 셉니다."
)
SCOPE_NOTE = "보유 데이터 범위 밖입니다(v1: AI·데이터·SW 용역, 2024-01~2026-11-30 스냅샷)."
RULE_HIT_PENDING = "rule_hit_ratio_pct 는 진단 규칙의 2차 검증 뒤에 제공합니다(준비 중). 값을 계산하지 않았습니다."


def field_group(keyword: str) -> str | None:
    for group, rx in FIELD_WORDS:
        if rx.search(keyword):
            return group
    return None


def _round(value: Decimal | None) -> float | None:
    return None if value is None else float(ms.round2(value))


class MarketTool:
    def __init__(self, db: OntologyDB, store: MarketStore, query: Any = None) -> None:
        self.db, self.store = db, store
        self.query = query  # Tool 8 의 QueryTool (compact 프로필의 ai_sql)
        self.agencies = {r["agency_code"] for r in db.rows("SELECT agency_code FROM obj_agency")}

    # ── 사업 단위 행 ──

    def _groups(self, where: list[str], params: list[Any]) -> list[dict[str, Any]]:
        """필터를 통과한 사업마다 (묶기 키, 유찰 여부, 마지막 낙찰의 참가 수, 낙찰률).

        12/7 원인 분석·외부 점검: 유찰률 분모가 도구마다 달랐다(여기는 결과 모름·처음부터 수의계약인 사업까지 넣은 하한 32%,
        경쟁 전망 '전체'는 결과 아는 경쟁입찰 사업 50.4%). 이제 모든 사업 통계의 분모는 하나다:
        결과를 아는(낙찰 또는 유찰) 사업 중 처음부터 수의계약으로 낙찰된 사업을 뺀 것."""
        where = [*where, "g.outcome IN ('AWARDED', 'FAILED')", "NOT (coalesce(pv.all_private, false) AND NOT g.had_failed)"]
        sql = f"""
            WITH aw AS (
              SELECT n.notice_group, a.participants, a.award_rate_pct,
                     coalesce(strftime(a.opened_at, '%Y-%m-%d %H:%M:%S'), '') || a.award_id AS ord
              FROM obj_award_result a JOIN link_resulted_in r ON r.to_id = a.award_id
              JOIN obj_notice n ON n.notice_no = r.from_id
              WHERE a.status = 'AWARDED' AND NOT a.private_contract),
            p AS (SELECT notice_group, arg_max(participants, ord) AS participants FROM aw
                  WHERE participants IS NOT NULL GROUP BY 1),
            rt AS (SELECT notice_group, arg_max(award_rate_pct, ord) AS rate FROM aw
                   WHERE award_rate_pct IS NOT NULL AND award_rate_pct <= 100 GROUP BY 1),
            pv AS (SELECT n.notice_group, bool_and(a.private_contract) AS all_private FROM obj_award_result a
                   JOIN link_resulted_in r ON r.to_id = a.award_id JOIN obj_notice n ON n.notice_no = r.from_id
                   WHERE a.status = 'AWARDED' GROUP BY 1),
            sw AS (SELECT DISTINCT n.notice_group FROM obj_award_result a JOIN link_resulted_in r ON r.to_id = a.award_id
                   JOIN obj_notice n ON n.notice_no = r.from_id WHERE a.after_competition)
            SELECT g.notice_group, strftime(g.first_notice_date, '%Y-%m') AS month, g.agency_code,
                   coalesce(g.item_group, 'other') AS field, g.had_failed, p.participants, rt.rate,
                   (sw.notice_group IS NOT NULL) AS switched
            FROM v_notice_group g JOIN v_agency ag ON ag.agency_code = g.agency_code
            JOIN v_notice ln ON ln.notice_no = g.last_notice_no
            LEFT JOIN p ON p.notice_group = g.notice_group LEFT JOIN rt ON rt.notice_group = g.notice_group
            LEFT JOIN sw ON sw.notice_group = g.notice_group LEFT JOIN pv ON pv.notice_group = g.notice_group
            {"WHERE " + " AND ".join(where) if where else ""}
            ORDER BY g.notice_group"""
        return self.db.rows(sql, params)

    def _filters(
        self, params: s.MarketStatsInput, warnings: list[s.ToolWarning]
    ) -> tuple[list[str], list[Any], dict[str, Any]]:
        where, values, applied = [], [], {}
        raw = dict(params.filters)
        if params.agency_code:
            raw.setdefault("agency_code", params.agency_code)
        if params.category_keyword:
            raw.setdefault("field_keyword", params.category_keyword)
        unknown = sorted(set(raw) - set(FILTERS))
        if unknown:
            warnings.append(self._scope(f"지원하지 않는 필터 {unknown}를 쓰지 않았습니다. 지원 목록: {list(FILTERS)}"))
        start, end = months_before(self.store.as_of, params.lookback_months), self.store.as_of
        period = raw.get("period")
        if isinstance(period, dict) and re.fullmatch(r"\d{4}-\d{2}", str(period.get("from", ""))) and \
                re.fullmatch(r"\d{4}-\d{2}", str(period.get("to", ""))) and period["from"] <= period["to"]:  # fmt: skip
            where.append("strftime(g.first_notice_date, '%Y-%m') BETWEEN ? AND ?")
            values += [period["from"], period["to"]]
            applied["period"] = {"from": period["from"], "to": period["to"]}
        else:
            if period is not None:
                warnings.append(self._scope("period 는 {from: 'YYYY-MM', to: 'YYYY-MM'} 형식이어야 해서 쓰지 않았습니다."))
            where.append("ln.notice_date > ? AND ln.notice_date <= ?")
            values += [start, end]
            applied["lookback_months"] = params.lookback_months
        checks = {
            "agency_code": (lambda v: v in self.agencies, "g.agency_code = ?", lambda v: v),
            "region": (lambda v: bool(v), "ag.region = ?", lambda v: v),
            "agency_type": (lambda v: v in AGENCY_TYPES, "ag.agency_type = ?", lambda v: v),
            "contract_method": (lambda v: v in CONTRACT_METHODS, "ln.contract_method = ?", lambda v: v),
        }
        for name, (ok, sql, convert) in checks.items():
            if name in raw:
                value = raw[name]
                if isinstance(value, str) and ok(value):
                    where.append(sql)
                    values.append(convert(value))
                    applied[name] = value
                else:
                    warnings.append(self._scope(f"{name} 값을 알 수 없어 쓰지 않았습니다."))
        if "field_keyword" in raw:
            group = field_group(str(raw["field_keyword"]))
            if group:
                where.append("g.item_group = ?")
                values.append(group)
                applied["field_keyword"] = group
            else:
                warnings.append(self._scope(f"분야 검색어가 AI·데이터·SW 묶음에 없어 쓰지 않았습니다. {SCOPE_NOTE}"))
        if "budget_band" in raw:
            band = BAND_ALIASES.get(str(raw["budget_band"]), str(raw["budget_band"]))
            if band in BUDGET_BANDS:
                lo, hi = BUDGET_BANDS[band]
                where.append("g.budget_krw >= ?" + ("" if hi is None else " AND g.budget_krw < ?"))
                values += [lo] + ([] if hi is None else [hi])
                applied["budget_band"] = band
            else:
                warnings.append(self._scope(f"budget_band 는 {list(BUDGET_BANDS)} 중 하나여야 합니다."))
        return where, values, applied

    @staticmethod
    def _scope(message: str) -> s.ToolWarning:
        return s.ToolWarning(code="OUT_OF_SCOPE", message=message)

    # ── 계산 ──

    @staticmethod
    def _value(metric: str, rows: list[dict[str, Any]]) -> tuple[Decimal | None, int]:
        if metric == "failed_ratio_pct":
            return ms.ratio_pct(sum(bool(r["had_failed"]) for r in rows), len(rows)), len(rows)
        if metric in ("single_bid_ratio_pct", "avg_competitors"):
            counts = [r["participants"] for r in rows if r["participants"] is not None]
            if metric == "avg_competitors":
                return ms.mean(counts), len(counts)
            return ms.ratio_pct(sum(c == 1 for c in counts), len(counts)), len(counts)
        rates = [Decimal(str(r["rate"])) for r in rows if r["rate"] is not None]
        quarters = ms.quartiles(rates)
        return (quarters[1] if quarters else None), len(rates)

    def _cubes(
        self, params: s.MarketStatsInput, rows: list[dict[str, Any]], applied: dict[str, Any],
        warnings: list[s.ToolWarning],
    ) -> list[s.Cube]:  # fmt: skip
        metrics = list(dict.fromkeys(params.metrics))
        unknown = [m for m in metrics if m not in METRICS]
        if unknown:
            warnings.append(self._scope(f"지원하지 않는 지표 {unknown}는 계산하지 않았습니다. 지원 목록: {list(METRICS)}"))
        group_by = params.group_by
        if group_by is not None and group_by not in GROUPS:
            warnings.append(self._scope(f"group_by 는 {list(GROUPS)} 중 하나여야 해서 묶지 않았습니다."))
            group_by = None
        cubes, small = [], False
        for metric in [m for m in metrics if m in METRICS]:
            if metric == "rule_hit_ratio_pct":
                warnings.append(self._scope(RULE_HIT_PENDING))
                cubes.append(s.Cube(metric=metric, filters_applied=applied, rows=[]))
                continue
            buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for row in rows:
                buckets[row[group_by] if group_by else "전체"].append(row)
            out = []
            for key, items in buckets.items():
                value, n = self._value(metric, items)
                if n < MIN_CELL:
                    small, value = True, None
                out.append(s.CubeRow(group=str(key), value=_round(value), n=n))
            out.sort(key=lambda r: (-r.n, r.group))
            cubes.append(s.Cube(metric=metric, filters_applied=applied, rows=out[:MAX_ROWS]))
        if small:
            warnings.append(s.ToolWarning(code="LOW_SAMPLE", message="표본이 5건보다 적은 칸은 값을 비웠습니다."))
        return cubes

    def at(self, as_of: date) -> MarketTool:
        """기준일을 바꾼 사본. 공고 시점 기준 통계에 쓴다(12/3)."""
        other = copy.copy(self)
        other.store = self.store.at(as_of)
        return other

    def run(self, params: s.MarketStatsInput) -> tuple[s.MarketStatsOutput | s.ToolError, list[s.ToolWarning]]:
        warnings: list[s.ToolWarning] = []
        if params.agency_code and params.agency_code not in self.agencies:
            return s.ToolError(code="NOT_FOUND", message="스냅샷에 없는 기관코드입니다."), []
        group = field_group(params.category_keyword) if params.category_keyword else None
        if params.category_keyword and group is None and not params.agency_code:
            return s.ToolError(code="NOT_FOUND", message=f"분야 검색어를 AI·데이터·SW 묶음에 맞추지 못했습니다. {SCOPE_NOTE}"), [
                self._scope(SCOPE_NOTE)]  # fmt: skip
        ai_query = None
        if params.ai_sql:
            if self.query is None:
                warnings.append(self._scope("ai_sql(읽기 전용 쿼리)은 준비 중이라 실행하지 않았습니다."))
            else:
                # Tool 8 과 같은 검사와 출력. 결과는 고정 통계와 섞지 않는다
                ai_query, more = self.query.execute(params.ai_sql)
                warnings += more
                if isinstance(ai_query, s.ToolError):
                    return ai_query, warnings
        awards = self.store.select(params.agency_code, group, params.lookback_months)
        # 고정 통계의 유찰률은 기관·분야와 기간만 쓴다. 조립식 필터는 cube 에만 적용한다
        base = self._filters(params.model_copy(update={"filters": {}}), [])
        base_rows = self._groups(base[0], base[1])
        # 17차: 참가 수·낙찰률은 낙찰 기록(개찰일 기준, 공고 단위)에서, 유찰률은 사업 묶음(첫 공고일 기준)에서 세어
        # '낙찰 사업 42개'가 '결과 아는 사업 39개'보다 많았다. 참가 수·낙찰률도 같은 사업 묶음의 마지막 경쟁 낙찰에서 센다
        from src.awards import Award

        same = [Award(notice_no=r["notice_group"], notice_group=r["notice_group"], participants=r["participants"],
                      rate=None if r["rate"] is None else Decimal(str(r["rate"])).normalize(), private=False, after_competition=False)
                for r in base_rows if r["participants"] is not None or r["rate"] is not None]
        fields, fixed_warnings = fixed_stats(same + [a for a in awards if a.private or a.after_competition])
        warnings += fixed_warnings
        failed, n_failed = self._value("failed_ratio_pct", base_rows)
        # 12/8 4차 점검: '표본 0건'(참가 수) 경고 옆에 유찰률 100%(1/1)가 나와 유찰률 표본까지 0건처럼 읽혔다.
        # 유찰률은 결과 아는 사업 수가 표본이므로 그 수를 따로 밝힌다
        if failed is not None and ms.low_sample(n_failed):
            warnings.append(s.ToolWarning(code="LOW_SAMPLE", message=f"유찰률은 결과를 아는 사업 {n_failed}건으로 센 값이라 참고하기 어렵습니다."))
        where, values, applied = self._filters(params, warnings)
        rows = self._groups(where, values) if params.metrics else []
        ref = f"Agency:{params.agency_code}" if params.agency_code else (f"ItemGroup:{group}" if group else None)
        # 12/7 꼬리물기 9차: 화면 표(유찰된 사업 중 비율, src/figures.py)와 data.market(경쟁 낙찰 전체 중 비율)이 달랐다(16.67% 대 25.0%).
        # 유찰률을 계산한 사업 수가 있으면 같은 분모로 맞춘다
        # 12/7 원인 분석: 수의 전환은 낙찰일 기준 낙찰 목록에서, 유찰률은 첫 공고일 기준 사업 묶음에서 따로 세어
        # '유찰 뒤 수의계약 5개 > 유찰 4개'(법무부)가 나왔다. 이제 유찰률과 같은 사업 묶음에서, 유찰된 사업 중 수의로 간 것만 센다
        if n_failed:
            moved = sum(bool(r["had_failed"]) and bool(r["switched"]) for r in base_rows)
            fields = fields | {"switched_to_private": moved, "switched_to_private_ratio_pct": round(100 * moved / n_failed, 2)}
        out = s.MarketStatsOutput(
            **{"$ref": ref},
            **fields | {"basis_note": BASIS_NOTE + FAILED_NOTE},
            failed_ratio_pct=_round(failed),
            failed_sample_size=n_failed,
            cube=self._cubes(params, rows, applied, warnings) if params.metrics else [],
            ai_query=ai_query,
        )
        return out, warnings
