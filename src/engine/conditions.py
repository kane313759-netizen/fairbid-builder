"""규칙 YAML 조건식 해석기 (SPEC §3-7). eval 을 쓰지 않는다.

문법: 비교 ("and" 비교)*
  비교 = 이름 연산자 (이름 | 정수 | true | false)   연산자: < <= > >= ==
       | 이름 "is None" | 이름 "is not None"
결과는 True / False / None. 필요한 값이 없으면(None) 판단할 수 없다는 뜻의 None 이다.
단, 다른 조건이 이미 False 이면 전체는 False 다.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Mapping

ALLOWED = frozenset(
    {
        "amount_krw",
        "budget_krw",
        "third_krw",
        "duration_days",
        "notice_days",
        "required_days",
        "base_days",
        "NOTICE_THRESHOLD_KRW",
        "is_negotiation",
        "is_sw_project",
        "is_maintenance",
        "is_sw_development",
    }
)
_OPS = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
}
_NONE = re.compile(r"^(\w+)\s+is\s+(not\s+)?None$")
_COMPARE = re.compile(r"^(\w+)\s*(<=|>=|==|<|>)\s*(\w+)$")

Value = int | bool | None


class ConditionError(ValueError):
    """허용하지 않는 조건식. 빌드를 실패시킨다."""


def _operand(token: str, names: Mapping[str, Value]) -> Value:
    if token.isdigit():
        return int(token)
    if token in ("true", "false"):
        return token == "true"
    if token not in ALLOWED:
        raise ConditionError(f"허용하지 않는 이름: {token}")
    return names.get(token)


def evaluate(expr: str, names: Mapping[str, Value]) -> bool | None:
    results: list[bool | None] = []
    for part in re.split(r"\s+and\s+", expr.strip()):
        if match := _NONE.match(part):
            if match[1] not in ALLOWED:
                raise ConditionError(f"허용하지 않는 이름: {match[1]}")
            missing = names.get(match[1]) is None
            results.append(not missing if match[2] else missing)
        elif match := _COMPARE.match(part):
            left, right = _operand(match[1], names), _operand(match[3], names)
            unknown = left is None or right is None
            results.append(None if unknown else bool(_OPS[match[2]](left, right)))
        else:
            raise ConditionError(f"해석할 수 없는 조건: {part!r}")
    if False in results:
        return False
    return None if None in results else True


def names_in(expr: str) -> set[str]:
    """조건식에 쓰인 변수 이름 (문법 검사도 함께 한다)."""
    evaluate(expr, {})
    return {t for t in re.findall(r"\b\w+\b", expr) if t in ALLOWED}
