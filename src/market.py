"""수요기관 기준 낙찰 통계 (SPEC §2.3 Tool 2 의 기본 통계, Tool 4 가 내부에서 쓴다).

DuckDB 를 쓰기 전까지 낙찰 스냅샷을 메모리에 올려 Python 으로 계산한다. 분위수와 평균은
src/awards.py 의 같은 함수로 계산하므로 Tool 2 를 연결해도 값이 같아야 한다.

- 기간: 스냅샷 기준일(as_of)에서 lookback_months 개월 전 다음 날부터 기준일까지, 개찰일(rlOpengDt) 기준.
- 기관: 수요기관 코드(dminsttCd).
"""

from __future__ import annotations

import calendar
import copy
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from src import schemas as s
from src.awards import Award, classify_each, fixed_stats
from src.ontology_db import OntologyDB

PARTIAL_DAY_NOTE = (
    "기준일(2026-11-30)의 자료는 그날 일부만 수집되어 빠진 공고와 낙찰이 있을 수 있습니다."
)


def months_before(day: date, months: int) -> date:
    """같은 날짜의 months 개월 전. 그 달에 없는 날이면 그 달의 마지막 날."""
    total = day.year * 12 + day.month - 1 - months
    year, month = divmod(total, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


DATA_START = date(2024, 1, 1)  # 낙찰·공고 자료의 시작


def notice_as_of(record: Mapping[str, Any] | None, snapshot_as_of: date) -> date | None:
    """공고가 나오기 전날. 공고 당시 볼 수 있던 통계를 세는 기준일이다(12/3 써 본 평가). 모르면 None."""
    raw = str((record or {}).get("bidNtceDt") or (record or {}).get("rgstDt") or "")[:10]
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    return min(day - timedelta(days=1), snapshot_as_of)


def window_note(as_of: date, lookback_months: int) -> str:
    """공고 시점 기준 통계임을 알리는 문장."""
    start = months_before(as_of, lookback_months)
    note = (f"기관 통계는 이 공고가 나오기 전날({as_of.isoformat()})까지 {lookback_months}개월 자료로 셌습니다"
            "(공고 당시 볼 수 있던 값). 유찰률은 그 기간에 처음 공고된 사업이 나중에 유찰됐는지까지 본 값입니다.")
    if start < DATA_START:
        note += f" 자료가 {DATA_START:%Y-%m}부터라 그 앞 기간은 비어 있어 표본이 적을 수 있습니다."
    return note


class MarketStore:
    """낙찰을 (수요기관, 개찰일, 품목군)으로 찾는다. 서버는 온톨로지 DB 에서, 시험은 build 로 만든다."""

    def __init__(self, entries: Iterable[tuple[str, str, str | None, Award]], as_of: date) -> None:
        self.as_of = as_of
        self.entries = sorted(entries, key=lambda e: (e[3].notice_no, e[0], e[1]))
        self.by_agency: dict[str, list[tuple[str, Award]]] = defaultdict(list)
        for agency, day, _, award in self.entries:
            self.by_agency[agency].append((day, award))

    @classmethod
    def build(
        cls,
        awards: Iterable[Mapping[str, Any]],
        notices: Iterable[Mapping[str, Any]],
        targets: Iterable[Mapping[str, Any]],
        as_of: date,
    ) -> MarketStore:
        awards = list(awards)
        targets = list(targets)
        groups = {t["notice_no"].rsplit("-", 1)[0]: t["notice_group"] for t in targets}
        item = {t["notice_no"].rsplit("-", 1)[0]: t.get("item_group") for t in targets}
        flags = classify_each(awards, notices, groups)
        entries = [(row["dminsttCd"], row["rlOpengDt"][:10], item.get(row["bidNtceNo"]), award)
                   for row, award in zip(awards, flags, strict=True) if award is not None]  # fmt: skip
        return cls(entries, as_of)

    @classmethod
    def from_db(cls, db: OntologyDB, as_of: date) -> MarketStore:
        rows = db.rows(
            """SELECT r.from_id AS notice_no, n.notice_group, i.to_id AS agency_code, n.item_group,
                      a.participants, a.award_rate_pct, a.private_contract, a.after_competition,
                      strftime(a.opened_at, '%Y-%m-%d') AS day
               FROM obj_award_result a JOIN link_resulted_in r ON r.to_id = a.award_id
               JOIN obj_notice n ON n.notice_no = r.from_id JOIN link_issued_by i ON i.from_id = n.notice_no
               WHERE a.status = 'AWARDED' AND a.private_contract IS NOT NULL ORDER BY a.award_id"""
        )
        entries = []
        for r in rows:
            award = Award(
                notice_no=r["notice_no"].rsplit("-", 1)[0], notice_group=r["notice_group"],
                participants=r["participants"],
                rate=None if r["award_rate_pct"] is None else Decimal(str(r["award_rate_pct"])).normalize(),
                private=r["private_contract"], after_competition=r["after_competition"],
            )  # fmt: skip
            entries.append((r["agency_code"], r["day"] or "", r["item_group"], award))
        return cls(entries, as_of)

    def at(self, as_of: date) -> MarketStore:
        """같은 낙찰을 다른 기준일로 보는 사본(목록은 함께 쓴다)."""
        other = copy.copy(self)
        other.as_of = as_of
        return other

    def window(self, lookback_months: int) -> tuple[str, str]:
        return months_before(self.as_of, lookback_months).isoformat(), self.as_of.isoformat()

    def select(
        self, agency_code: str | None = None, item_group: str | None = None, lookback_months: int = 12
    ) -> list[Award]:
        start, end = self.window(lookback_months)
        return [a for agency, day, group, a in self.entries
                if start < day <= end and agency_code in (None, agency) and item_group in (None, group)]  # fmt: skip

    def agency_awards(self, agency_code: str, lookback_months: int = 12) -> list[Award]:
        return self.select(agency_code=agency_code, lookback_months=lookback_months)

    def agency_stats(
        self, agency_code: str, lookback_months: int = 12
    ) -> tuple[s.MarketStatsOutput, list[s.ToolWarning]]:
        fields, warnings = fixed_stats(self.agency_awards(agency_code, lookback_months))
        return s.MarketStatsOutput(**fields), warnings
