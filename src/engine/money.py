"""한국어 금액 표기를 원 단위 정수로 바꾸는 변환기 (SPEC §16.2, AT-60). 순수 함수."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

_UNITS = {
    "조": 10**12,
    "천억": 10**11,
    "백억": 10**10,
    "십억": 10**9,
    "억": 10**8,
    "천만": 10**7,
    "백만": 10**6,
    "십만": 10**5,
    "만": 10**4,
    "천": 10**3,
    "백": 10**2,
}
_UNIT = "|".join(sorted(_UNITS, key=len, reverse=True))
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_HANGUL_DIGITS = {c: n for n, c in enumerate("영일이삼사오육칠팔구")}
_HANGUL_SMALL = {"십": 10, "백": 100, "천": 1000}

_ARABIC = re.compile(
    rf"(?<![\d.,])(?:(?:{_NUM})\s*(?:{_UNIT})\s*){{1,4}}(?:(?:{_NUM})\s*)?원?"
    rf"|(?<![\d.,])(?:{_NUM})\s*원"
)
_PART = re.compile(rf"({_NUM})\s*({_UNIT})?")
_HANGUL = re.compile(r"(?<![가-힣])(?:일?금\s*)?([일이삼사오육칠팔구십백천만억조]{2,})\s*원")


@dataclass(frozen=True)
class Money:
    start: int
    end: int
    krw: int


def _arabic_value(text: str) -> int | None:
    total = Decimal(0)
    last = None
    for number, unit in _PART.findall(text):
        scale = _UNITS[unit] if unit else 1
        if last is not None and scale >= last:  # '3억 5억'처럼 이어진 두 금액은 하나로 합치지 않는다
            return None
        last = scale
        total += Decimal(number.replace(",", "")) * scale
    value = int(total.quantize(Decimal(1), rounding=ROUND_DOWN))
    return value or None


def _hangul_value(text: str) -> int | None:
    total = section = digit = 0
    for char in text:
        if char in _HANGUL_DIGITS:
            digit = _HANGUL_DIGITS[char]
        elif char in _HANGUL_SMALL:
            section += (digit or 1) * _HANGUL_SMALL[char]
            digit = 0
        else:
            scale = {"만": 10**4, "억": 10**8, "조": 10**12}[char]
            total += (section + digit or 1) * scale
            section = digit = 0
    return total + section + digit or None


def find_money(text: str) -> list[Money]:
    """본문의 금액을 나온 순서대로 찾는다. '원'도 큰 단위(만·억·조)도 없으면 금액으로 보지 않는다."""
    found = []
    for match in _ARABIC.finditer(text):
        raw = match.group().rstrip()
        if not raw.endswith("원") and not re.search(r"[만억조]", raw):
            continue
        # '5만 명', '3만 건'처럼 원이 아닌 단위가 바로 붙으면 제외한다
        if not raw.endswith("원") and re.match(
            r"\s*(?:명|건|개|대|회|시간|㎡|세대|가구|페이지|부|권|행|종)", text[match.end() :]
        ):
            continue
        value = _arabic_value(raw)
        if value:
            found.append(Money(match.start(), match.start() + len(raw), value))
    for match in _HANGUL.finditer(text):
        value = _hangul_value(match.group(1))
        if value and value >= 10_000:
            found.append(Money(match.start(), match.end(), value))
    return sorted(found, key=lambda m: (m.start, m.end))


def parse_money(text: str) -> int | None:
    """금액 하나를 나타내는 문자열의 값. 없으면 None."""
    found = find_money(text)
    return found[0].krw if found else None


def format_krw(value: int) -> str:
    """원 단위 정수를 '1억 2,300만 원' 형태로 쓴다. 만 원 미만이 있으면 그대로 쓴다."""
    if value % 10_000:
        return f"{value:,}원"
    eok, man = divmod(value // 10_000, 10_000)
    parts = ([f"{eok:,}억"] if eok else []) + ([f"{man:,}만"] if man else [])
    return " ".join(parts) + " 원" if parts else "0원"


_BUDGET_WORD = re.compile(r"(?:추정\s*가격|배정\s*예산|사업\s*예산|사업비|사업\s*금액|예산)\s*[:：은는]?\s*(?:약\s*)?")


def budget_from_text(text: str) -> int | None:
    """초안 글에서 '추정가격 9천만원'처럼 예산 낱말 바로 뒤의 금액. 실적 금액 같은 다른 금액은 고르지 않는다(12/5 질문 은행 #22)."""
    for m in _BUDGET_WORD.finditer(text or ""):
        found = find_money(text[m.end() : m.end() + 30])
        if found and found[0].start <= 2:  # 낱말 바로 뒤에 붙은 금액만
            return found[0].krw
    return None

