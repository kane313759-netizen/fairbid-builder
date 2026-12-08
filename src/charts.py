"""리포트용 인라인 SVG 막대 차트 (SPEC §10.2). 서버가 계산한 값만 쓰고, 같은 입력이면 바이트까지 같다.

외부 스크립트, 난수, 현재 시각을 쓰지 않는다. 좌표는 정수로 반올림한다. 표본이 5건보다 적으면 차트 대신
"표본 부족"을 보여 준다.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from html import escape

MIN_SAMPLE = 5
WIDTH, HEIGHT = 560, 220
LEFT, RIGHT, TOP, BOTTOM = 40, 16, 44, 44  # TOP: 가장 긴 막대의 숫자가 제목과 겹치지 않게
BAR, MARK = "#4a6fa5", "#c8553d"


def too_small(title: str, n: int) -> str:
    return f'<p class="chart-empty"><b>{escape(title)}</b>: 표본 부족(n={n}). 차트를 그리지 않았습니다.</p>'


def bar_chart(
    title: str,
    labels: Sequence[str],
    counts: Sequence[int],
    marked: Sequence[bool] = (),
    caption: str = "",
) -> str:
    """막대 차트. marked 가 True 인 막대는 다른 색으로 칠한다(예: 낙찰률 사분위 범위)."""
    n = sum(counts)
    if n < MIN_SAMPLE:
        return too_small(title, n)
    top = max(counts)
    inner_w, inner_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    step = inner_w / len(counts)
    width = max(4, round(step * 0.7))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(title)}">',
        f'<text x="{LEFT}" y="16" font-size="13" font-weight="bold">{escape(title)} (n={n})</text>',
        f'<line x1="{LEFT}" y1="{TOP + inner_h}" x2="{WIDTH - RIGHT}" y2="{TOP + inner_h}" stroke="#888"/>',
    ]
    for i, (label, count) in enumerate(zip(labels, counts, strict=True)):
        h = round(inner_h * count / top)
        x = round(LEFT + step * i + (step - width) / 2)
        y = TOP + inner_h - h
        color = MARK if i < len(marked) and marked[i] else BAR
        center = round(LEFT + step * i + step / 2)
        parts += [
            f'<rect x="{x}" y="{y}" width="{width}" height="{h}" fill="{color}"/>',
            f'<text x="{center}" y="{y - 4}" font-size="11" text-anchor="middle">{count}</text>',
            f'<text x="{center}" y="{TOP + inner_h + 16}" font-size="11" text-anchor="middle">{escape(label)}</text>',
        ]
    if caption:
        parts.append(f'<text x="{LEFT}" y="{HEIGHT - 6}" font-size="11" fill="#555">{escape(caption)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def pct_chart(title: str, labels: Sequence[str], values: Sequence[float | None], ns: Sequence[int],
              caption: str = "") -> str:  # fmt: skip
    """비율(%) 막대 차트. 표본이 5개보다 적은 막대는 그리지 않고 '표본 부족'이라고 쓴다."""
    if all(v is None for v in values):
        return f'<p class="chart-empty"><b>{escape(title)}</b>: 모든 항목이 표본 부족이라 차트를 그리지 않았습니다.</p>'
    inner_w, inner_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    step = inner_w / len(values)
    width = max(4, round(step * 0.5))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(title)}">',
        f'<text x="{LEFT}" y="16" font-size="13" font-weight="bold">{escape(title)}</text>',
        f'<line x1="{LEFT}" y1="{TOP + inner_h}" x2="{WIDTH - RIGHT}" y2="{TOP + inner_h}" stroke="#888"/>',
    ]
    for i, (label, value, n) in enumerate(zip(labels, values, ns, strict=True)):
        center = round(LEFT + step * i + step / 2)
        if value is None:
            parts.append(f'<text x="{center}" y="{TOP + inner_h - 6}" font-size="11" text-anchor="middle" '
                         f'fill="#555">표본 부족</text>')  # fmt: skip
        else:
            h = round(inner_h * min(value, 100) / 100)
            x = round(LEFT + step * i + (step - width) / 2)
            parts += [
                f'<rect x="{x}" y="{TOP + inner_h - h}" width="{width}" height="{h}" fill="{BAR}"/>',
                f'<text x="{center}" y="{TOP + inner_h - h - 4}" font-size="11" text-anchor="middle">{value}%</text>',
            ]
        parts.append(f'<text x="{center}" y="{TOP + inner_h + 16}" font-size="11" text-anchor="middle">'
                     f'{escape(label)} (n={n})</text>')  # fmt: skip
    if caption:
        parts.append(f'<text x="{LEFT}" y="{HEIGHT - 6}" font-size="11" fill="#555">{escape(caption)}</text>')
    parts.append("</svg>")
    return "".join(parts)


PARTICIPANT_BINS = (("1", 1, 1), ("2", 2, 2), ("3", 3, 3), ("4", 4, 4), ("5", 5, 5), ("6–8", 6, 8), ("9+", 9, 10**9))
RATE_BINS = (("80 미만", Decimal(0), Decimal(80)), ("80–85", Decimal(80), Decimal(85)),
             ("85–90", Decimal(85), Decimal(90)), ("90–95", Decimal(90), Decimal(95)),
             ("95–100", Decimal(95), Decimal("100.0001")))  # fmt: skip


def participants_chart(counts: Sequence[int], single_pct: float | None) -> str:
    bins = [sum(lo <= c <= hi for c in counts) for _, lo, hi in PARTICIPANT_BINS]
    caption = f"참가 1곳 비율 {single_pct}%. 수의계약은 뺐습니다." if single_pct is not None else ""
    return bar_chart("참가업체 수 분포", [b[0] for b in PARTICIPANT_BINS], bins, [True], caption)


def rate_chart(rates: Sequence[Decimal], band: tuple[float, float] | None) -> str:
    bins = [sum(lo <= r < hi for r in rates) for _, lo, hi in RATE_BINS]
    marked = [bool(band) and lo < Decimal(str(band[1])) and Decimal(str(band[0])) < hi for _, lo, hi in RATE_BINS]
    caption = f"색이 다른 막대: 사분위 범위 {band[0]}–{band[1]}%를 포함. 투찰 권유가 아닙니다." if band else ""
    return bar_chart("낙찰률(%) 분포", [b[0] for b in RATE_BINS], bins, marked, caption)
