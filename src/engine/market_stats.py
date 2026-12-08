"""Tool 2 통계 계산 (순수 함수, SPEC §2.3 Tool 2·§16.3).

어떤 낙찰을 표본으로 쓸지는 여기서 정하지 않는다. 값은 모두 Decimal 로 계산하고
마지막에만 소수 둘째 자리로 반올림(ROUND_HALF_UP)한다. 등급은 반올림하기 전 값으로 정한다.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from src.schemas import MarketHealthGrade

MIN_SAMPLE = 5  # 이보다 적으면 LOW_SAMPLE
_Q2 = Decimal("0.01")


def round2(value: Decimal) -> Decimal:
    return value.quantize(_Q2, rounding=ROUND_HALF_UP)


def parse_count(value: Any) -> int | None:
    """참가업체 수. 1 이상의 정수가 아니면 None."""
    number = _number(value)
    return int(number) if number is not None and number >= 1 and number % 1 == 0 else None


def parse_rate(value: Any) -> Decimal | None:
    """낙찰률(%). 0보다 크지 않거나 숫자가 아니면 None. 100을 넘는 값도 그대로 둔다."""
    number = _number(value)
    return number if number is not None and number > 0 else None


def _number(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value if value is not None else "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def mean(values: Sequence[int | Decimal]) -> Decimal | None:
    """반올림하지 않은 평균. 값이 없으면 None."""
    if not values:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return sum((Decimal(v) for v in values), Decimal(0)) / len(values)


def ratio_pct(part: int, whole: int) -> Decimal | None:
    if not whole:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return Decimal(part) * 100 / whole


def quartiles(values: Sequence[Decimal]) -> tuple[Decimal, Decimal, Decimal] | None:
    """(q25, 중앙값, q75). statistics.quantiles(n=4, method="inclusive")와 같은 방식이다.

    값이 하나면 셋 다 그 값이다(표준 함수는 파이썬 버전에 따라 오류를 낸다).
    """
    data = sorted(values)
    if not data:
        return None
    last = len(data) - 1

    def cut(i: int) -> Decimal:
        position, rest = divmod(i * last, 4)
        if not rest:
            return data[position]
        return (data[position] * (4 - rest) + data[position + 1] * rest) / 4

    return cut(1), cut(2), cut(3)


def health_grade(average: Decimal | None, single_pct: Decimal | None) -> MarketHealthGrade:
    """SPEC 의 기준값. 표본이 없으면 LOW_PARTICIPATION 이다."""
    if average is None or single_pct is None:
        return "LOW_PARTICIPATION"
    if average < Decimal("2.5") or single_pct >= 30:
        return "LOW_PARTICIPATION"
    if average >= 5 and single_pct < 10:
        return "COMPETITIVE"
    return "NARROW"


def low_sample(size: int) -> bool:
    return size < MIN_SAMPLE
