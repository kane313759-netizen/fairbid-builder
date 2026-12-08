"""보고서용 막대 차트 PNG (12/6 KIM: 보고서 차트는 이미지로, 세련되게). 외부 라이브러리·글꼴 없이 그린다.

- 숫자는 선(획) 글꼴을 부드럽게(안티에일리어싱) 그린다. 한글은 그리지 않는다: 막대 이름은 보고서의
  그림 설명과 표에 둔다(같은 순서).
- 가로 눈금선, 왼쪽 눈금 숫자, 막대 위 값, 막대 아래 짧은 이름(숫자·Q 만, 예: 24Q1)을 그린다.
- 같은 값이면 같은 바이트가 나온다.
"""

from __future__ import annotations

import math
import struct
import zlib
from functools import lru_cache

Color = tuple[int, int, int]
WHITE: Color = (255, 255, 255)
NAVY: Color = (31, 56, 100)
ACCENT: Color = (46, 95, 152)
SOFT: Color = (163, 177, 198)  # 비교 막대
MUTED: Color = (206, 216, 230)  # 덜 센 구간(기준일이 든 분기)
GRID: Color = (229, 233, 240)
AXIS: Color = (150, 160, 175)
INK: Color = (40, 46, 56)
GRAYTXT: Color = (107, 114, 128)
# 보고서 팔레트와 같은 색(hwpx_writer.PALETTE)
BLUE_C: Color = (37, 99, 235)
TEAL_C: Color = (13, 148, 136)
VIOLET_C: Color = (124, 58, 237)
ORANGE_C: Color = (234, 88, 12)
SLATE_C: Color = (148, 163, 184)
PALETTE = [BLUE_C, TEAL_C, VIOLET_C, ORANGE_C, SLATE_C]

# 선 글꼴: 가로 0~4, 세로 0~6(아래로) 좌표의 꺾은선들
STROKES: dict[str, list[list[tuple[float, float]]]] = {
    "0": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)]],
    "1": [[(0.8, 1.2), (2, 0), (2, 6)], [(0.8, 6), (3.2, 6)]],
    "2": [[(0, 1.2), (1, 0), (3, 0), (4, 1), (4, 2.2), (0, 6), (4, 6)]],
    "3": [[(0, 0), (4, 0), (1.8, 2.6), (3, 2.6), (4, 3.6), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "4": [[(3, 6), (3, 0), (0, 4.2), (4.2, 4.2)]],
    "5": [[(4, 0), (0.3, 0), (0, 2.7), (3, 2.5), (4, 3.5), (4, 5), (3, 6), (0, 6)]],
    "6": [[(3.5, 0), (1.8, 0), (0, 2), (0, 5), (1, 6), (3, 6), (4, 5), (4, 3.6), (3, 2.7), (1, 2.7), (0, 3.4)]],
    "7": [[(0, 0), (4, 0), (1.5, 6)]],
    "8": [[(1, 2.9), (0, 2), (0, 1), (1, 0), (3, 0), (4, 1), (4, 2), (3, 2.9), (1, 2.9), (0, 3.9), (0, 5), (1, 6),
           (3, 6), (4, 5), (4, 3.9), (3, 2.9)]],
    "9": [[(0.5, 6), (2.2, 6), (4, 4), (4, 1), (3, 0), (1, 0), (0, 1), (0, 2.4), (1, 3.3), (3, 3.3), (4, 2.6)]],
    ".": [[(0.6, 5.8), (0.6, 6)]],
    ",": [[(0.7, 5.6), (0.1, 7)]],
    "%": [[(0, 6), (4, 0)], [(0.3, 0.2), (1.3, 0.2), (1.3, 1.7), (0.3, 1.7), (0.3, 0.2)],
          [(2.7, 4.3), (3.7, 4.3), (3.7, 5.8), (2.7, 5.8), (2.7, 4.3)]],
    "-": [[(0.6, 3.4), (3.4, 3.4)]],
    "+": [[(0.6, 3.4), (3.4, 3.4)], [(2, 2), (2, 4.8)]],
    "Q": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(2.6, 4.6), (4.3, 6.4)]],
    " ": [],
}
ADVANCE, STROKE = 5.6, 0.85  # 글자 간격·획 굵기(좌표 단위)
NARROW = {".": 2.6, ",": 2.6, " ": 3.0}  # 좁은 글자의 간격


def _png(width: int, height: int, pixels: bytearray) -> bytes:
    stride = width * 3
    raw = b"".join(b"\x00" + bytes(pixels[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def _seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


@lru_cache(maxsize=256)
def _glyph(ch: str, unit: float) -> tuple[int, int, tuple[float, ...]]:
    """(너비, 높이, 덮임 정도 0~1). unit = 좌표 1당 픽셀."""
    segs = [(line[i], line[i + 1]) for line in STROKES.get(ch, []) for i in range(len(line) - 1)]
    pad = STROKE
    w, h = int(math.ceil((4 + 2 * pad) * unit)), int(math.ceil((7 + 2 * pad) * unit))
    half = STROKE / 2
    cover = []
    for y in range(h):
        for x in range(w):
            gx, gy = (x + 0.5) / unit - pad, (y + 0.5) / unit - pad
            d = min((_seg_dist(gx, gy, a, b) for a, b in segs), default=9.0)
            cover.append(max(0.0, min(1.0, (half - d) * unit + 0.5)))
    return w, h, tuple(cover)


class Canvas:
    def __init__(self, width: int, height: int) -> None:
        self.w, self.h = width, height
        self.px = bytearray(WHITE * (width * height))

    def rect(self, x0: int, y0: int, x1: int, y1: int, color: Color) -> None:
        x0, x1 = max(0, min(x0, x1)), min(self.w, max(x0, x1))
        y0, y1 = max(0, min(y0, y1)), min(self.h, max(y0, y1))
        row = bytes(color) * (x1 - x0)
        for y in range(y0, y1):
            i = (y * self.w + x0) * 3
            self.px[i:i + len(row)] = row

    def text(self, x: int, y: int, s: str, size: int = 22, color: Color = INK) -> None:
        """size = 글자 높이(px). (x, y) 는 글자 왼쪽 위."""
        unit = size / 7
        pad = int(STROKE * unit)
        for ch in s:
            w, h, cover = _glyph(ch, unit)
            for gy in range(h):
                py = y - pad + gy
                if not 0 <= py < self.h:
                    continue
                for gx in range(w):
                    a = cover[gy * w + gx]
                    px = x - pad + gx
                    if a <= 0 or not 0 <= px < self.w:
                        continue
                    i = (py * self.w + px) * 3
                    for k in range(3):
                        self.px[i + k] = int(self.px[i + k] * (1 - a) + color[k] * a + 0.5)
            x += int(round(NARROW.get(ch, ADVANCE) * unit))

    @staticmethod
    def text_width(s: str, size: int = 22) -> int:
        return sum(int(round(NARROW.get(ch, ADVANCE) * size / 7)) for ch in s) - int(round(1.6 * size / 7))

    def png(self) -> bytes:
        return _png(self.w, self.h, self.px)


def fmt(value: float, unit: str) -> str:
    if unit in ("%", "%p"):
        return f"{value:g}%"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:g}"


def _ticks(hi: float) -> list[float]:
    """0부터 hi 를 넘는 첫 눈금까지, 4~6칸이 되는 보기 좋은 간격(1·2·2.5·5×10^k)."""
    if hi <= 0:
        return [0, 1]
    raw = hi / 4
    base = 10 ** math.floor(math.log10(raw))
    step = next(m * base for m in (1, 2, 2.5, 5, 10) if m * base >= raw)
    n = int(math.ceil(hi / step - 1e-9))
    return [round(i * step, 10) for i in range(n + 1)]


def bar_chart(values: list[float], unit: str = "", width: int = 1200, height: int = 460, highlight: int | None = None,
              labels: list[str] | None = None, muted: set[int] | None = None, colors: list[Color] | None = None) -> bytes:
    """세로 막대. 막대 순서는 본문 표의 열 순서와 같다. highlight 번째는 진한 남색(나머지는 연한 회청색),
    muted 는 더 연하게(덜 센 구간). labels 는 막대 아래 짧은 이름(숫자·Q·%·- 만 그려진다)."""
    c = Canvas(width, height)
    n = max(1, len(values))
    ticks = _ticks(max([v for v in values if v > 0] or [1]))
    top_v = ticks[-1]
    tick_size = 18
    tick_labels = [fmt(t, unit) for t in ticks]
    left = 28 + max(c.text_width(t, tick_size) for t in tick_labels)
    right, top, bottom = width - 24, 56, height - (52 if labels else 28)
    span = bottom - top
    for t, label in zip(ticks, tick_labels):
        y = bottom - int(t / top_v * span)
        c.rect(left, y, right, y + 1, GRID if t else AXIS)
        c.text(left - 14 - c.text_width(label, tick_size), y - tick_size // 2, label, tick_size, GRAYTXT)
    slot = (right - left) / n
    bar = max(8, min(int(slot * 0.56), 150))
    value_size = 24 if slot > 90 else 20 if slot > 60 else 16
    for i, v in enumerate(values):
        cx = int(left + slot * i + slot / 2)
        y = bottom - int(max(v, 0) / top_v * span)
        if muted and i in muted:
            color = MUTED
        elif colors:
            color = colors[i % len(colors)]
        elif highlight is None:
            color = ACCENT
        else:
            color = NAVY if i == highlight else SOFT
        c.rect(cx - bar // 2, y, cx + bar // 2, bottom, color)
        label = fmt(v, unit)
        size = value_size
        while c.text_width(label, size) > slot - 4 and size > 12:
            size -= 2
        c.text(cx - c.text_width(label, size) // 2, y - size - 10, label, size, INK if color in (SOFT, MUTED) else color)
        if labels and i < len(labels):
            name = labels[i]
            c.text(cx - c.text_width(name, 16) // 2, bottom + 18, name, 16, GRAYTXT)
    return c.png()
