"""Tool 2 의 낙찰 표본을 나누고 고정 통계를 낸다 (SPEC §2.3 Tool 2, 12/2 에 정한 표본 기준).

- 경쟁 지표(평균 참가 수, 참가 1곳 비율, 등급)는 수의계약을 뺀 낙찰로 계산한다.
- 낙찰률 지표는 그중 낙찰률이 있는 낙찰로만 계산한다. 협상계약은 대부분 낙찰률이 없다.
- 경쟁 공고 뒤에 수의계약으로 낙찰된 사업은 원래 경쟁의 참가 수를 알 수 없어 따로 센다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from src import schemas as s
from src.engine import market_stats as ms
from src.engine.notice_context import is_private_contract

BASIS_NOTE = (
    "낙찰된 건만 집계했고, 낙찰 없이 끝난 유찰 공고는 들어 있지 않습니다. "
    "참가업체 수와 등급은 수의계약을 뺀 값입니다. 수의계약의 업체 1곳은 '단독입찰'이 아닙니다. "
    "경쟁입찰 공고 뒤에 수의계약으로 낙찰된 건(switched_to_private)은 원래 경쟁의 참가업체 수를 "
    "알 수 없어 참가업체 수와 등급에 넣지 않았습니다. 그래서 실제로는 등급보다 경쟁이 "
    "적었을 수 있습니다. 단독입찰 비율(single_bid_ratio_pct)은 경쟁입찰로 낙찰된 건 중 참가 1곳인 비율입니다. "
    "협상계약 등은 한 곳만 들어오면 대개 유찰되므로 이 값은 구조적으로 0%에 가깝고, 0%가 '한 곳만 들어온 적이 "
    "없다'는 뜻은 아닙니다. 한 곳만 들어온 경우는 유찰률과 유찰 뒤 수의계약 전환율에 나타납니다. 낙찰률은 값이 있는 낙찰로만 계산했고, 100%를 넘는 값은 오류인지 "
    "확인하지 못해 뺐습니다(rates_over_100_excluded). 협상계약은 대부분 낙찰률이 "
    "없으므로 협상계약의 투찰 참고값으로 쓰지 마세요."
)


@dataclass(frozen=True)
class Award:
    notice_no: str  # 차수 없는 공고번호
    notice_group: str
    participants: int | None
    rate: Decimal | None
    private: bool
    after_competition: bool  # 같은 사업에 먼저 나온 경쟁 공고가 있는 수의계약


def classify(
    awards: Iterable[Mapping[str, Any]],
    notices: Iterable[Mapping[str, Any]],
    groups: Mapping[str, str],
) -> tuple[list[Award], int]:
    """(낙찰 목록, 공고의 마지막 차수가 없어 나누지 못하고 뺀 낙찰 수).

    notices: 스냅샷의 본공고 (bid_notices.jsonl), groups: {공고번호: 사업}
    """
    each = classify_each(awards, notices, groups)
    kept = [a for a in each if a is not None]
    return sorted(kept, key=lambda a: a.notice_no), len(each) - len(kept)


def classify_each(
    awards: Iterable[Mapping[str, Any]],
    notices: Iterable[Mapping[str, Any]],
    groups: Mapping[str, str],
) -> list[Award | None]:
    """낙찰 하나마다 분류 결과. 공고의 마지막 차수가 없으면 None. 순서는 입력과 같다(온톨로지 빌드용)."""
    latest = {n["bidNtceNo"]: n for n in notices if n["is_latest"]}
    by_group: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for number, notice in latest.items():
        by_group[groups[number]].append(notice)

    def had_competition(notice: Mapping[str, Any], group: str) -> bool:
        return any(
            (other.get("bidNtceDt") or "") < (notice.get("bidNtceDt") or "")
            and not is_private_contract(other)
            for other in by_group[group]
        )

    out: list[Award | None] = []
    for award in awards:
        notice = latest.get(award["bidNtceNo"])
        if notice is None:
            out.append(None)
            continue
        group = award["notice_group"]
        private = is_private_contract(notice)
        out.append(
            Award(
                notice_no=award["bidNtceNo"],
                notice_group=group,
                participants=ms.parse_count(award.get("prtcptCnum")),
                rate=ms.parse_rate(award.get("sucsfbidRate")),
                private=private,
                after_competition=private and had_competition(notice, group),
            )
        )
    return out


def _rounded(value: Decimal | None) -> float | None:
    return None if value is None else float(ms.round2(value))


def fixed_stats(awards: Sequence[Award]) -> tuple[dict[str, Any], list[s.ToolWarning]]:
    """(MarketStatsOutput 의 고정 통계 필드, 경고)."""
    competed = [a for a in awards if not a.private]
    counts = [a.participants for a in competed if a.participants is not None]
    known = [a.rate for a in competed if a.rate is not None]
    rates = [rate for rate in known if rate <= 100]
    switched = len({a.notice_group for a in awards if a.after_competition})
    average = ms.mean(counts)
    single = ms.ratio_pct(sum(c == 1 for c in counts), len(counts))
    quarters = ms.quartiles(rates)
    fields = {
        "sample_size": len(counts),
        "avg_competitors": _rounded(average),
        "single_bid_ratio_pct": _rounded(single),
        "median_award_rate_pct": _rounded(quarters[1]) if quarters else None,
        "award_rate_iqr": (_rounded(quarters[0]), _rounded(quarters[2])) if quarters else None,
        "market_health_grade": ms.health_grade(average, single),
        "rate_sample_size": len(rates),
        "private_contracts_excluded": sum(a.private for a in awards),
        "switched_to_private": switched,
        "switched_to_private_ratio_pct": _rounded(
            ms.ratio_pct(switched, len(competed) + switched)
        ),
        "rates_over_100_excluded": len(known) - len(rates),
        "basis_note": BASIS_NOTE,
    }
    warnings = []
    for size, name in ((len(counts), "참가업체 수와 등급"), (len(rates), "낙찰률")):
        if ms.low_sample(size):
            # 12/6 꼬리물기: 등급은 유사 공고 값으로 매겼는데 이 경고가 등급 전체를 말하는 것처럼 읽혔다
            message = f"해당 기관 조회 기간의 낙찰 기록에서 {name}의 표본이 {size}건이라 그 값은 참고하기 어렵습니다."
            warnings.append(s.ToolWarning(code="LOW_SAMPLE", message=message))
    return fields, warnings
