"""경쟁 전망의 핵심 수치 비교와 글자 막대 그래프 (12/3 KIM: 수치와 시각자료를 앞에).

LLM 없이 코드가 만든다. 같은 입력이면 같은 글이 나온다(결과 해시 유지).
"""

from __future__ import annotations

from typing import Any

MIN_N = 5  # 이보다 표본이 적으면 비교 문장에서 뺀다
BAR = 20  # 막대 최대 칸 수


def overall(baselines: dict[str, Any]) -> dict[str, float | int | None]:
    """기준선의 넓은 층(금액대 × 낙찰방법)을 사업 수로 가중 평균한 전체 값."""
    rows = list((baselines.get("coarse") or {}).values())
    total = sum(r["projects"] for r in rows)
    if not total:
        return {}

    def avg(key: str) -> float | None:
        have = [r for r in rows if r.get(key) is not None]
        n = sum(r["projects"] for r in have)
        return round(sum(r[key] * r["projects"] for r in have) / n, 4 if key.endswith("rate") else 2) if n else None

    failed = sum(r["failed"] for r in rows) if all("failed" in r for r in rows) else None
    return ({"failed": failed} if failed is not None else {}) | {"projects": total, "failed_rate": avg("failed_rate"), "private_switch_rate": avg("private_switch_rate"),
            "avg_participants": avg("avg_participants")} | (
        {"participants_n": n} if (n := sum(r.get("participants_n") or 0 for r in rows)) else {})


def _pct(v: float | None) -> float | None:
    return None if v is None else round(v * 100, 1)


def key_figures(market: Any, peer: Any, whole: dict[str, Any], peer_failed: int | None = None) -> list[dict[str, Any]]:
    """유찰률, 평균 참가 업체 수, 유찰 뒤 수의계약 전환율을 해당 기관·유사 공고·전체로.

    유찰률에는 유찰 사업 수(count)도 단다(12/6 KIM 기획서: '26,994개 중 N개'). 해당 기관은 백분율(소수 둘째 자리)×표본에서 되살린 값이다.
    """
    mine_failed = (round(float(market.failed_ratio_pct) * market.failed_sample_size / 100)
                   if market and market.failed_ratio_pct is not None and market.failed_sample_size else None)
    rows = [
        ("failed_rate", "유찰률(결과 아는 사업 중 한 번이라도 유찰)", "%",
         (market.failed_ratio_pct, market.failed_sample_size, mine_failed) if market else None,
         (_pct(peer.failed_rate), peer.projects, peer_failed) if peer else None,
         (_pct(whole.get("failed_rate")), whole.get("projects"), whole.get("failed")) if whole else None),
        ("avg_participants", "평균 참가 업체 수(낙찰된 경쟁입찰)", "곳",
         (market.avg_competitors, market.sample_size) if market else None,
         # 12/6 꼬리물기: 참가 수 표본은 사업 수가 아니라 참가 수를 센 낙찰 사업 수다
         (peer.avg_participants, getattr(peer, "participants_n", None) or peer.projects, None,
          getattr(peer, "median_participants", None)) if peer else None,
         (whole.get("avg_participants"), whole.get("participants_n") or whole.get("projects")) if whole else None),
        ("private_switch_rate", "유찰 뒤 수의계약으로 간 사업(전체 사업 중)", "%",
         # 12/7 꼬리물기 7차: 해당 기관만 '낙찰로 끝난 사업'이 분모라 유사 공고·전체('사업' 전체)와 견줄 수 없었다. 같은 분모(그 기간 사업 수)로 맞춘다
         ((round(min(100.0, 100 * market.switched_to_private / market.failed_sample_size), 2), market.failed_sample_size)
          if market.failed_sample_size else (market.switched_to_private_ratio_pct, market.sample_size + market.switched_to_private))
         if market else None,
         (_pct(peer.private_switch_rate), peer.projects) if peer else None,
         (_pct(whole.get("private_switch_rate")), whole.get("projects")) if whole else None),
    ]
    out = []
    for metric, label, unit, *cells in rows:
        values = [{"scope": scope, "value": cell[0], "n": cell[1]} | ({"count": cell[2]} if len(cell) > 2 and cell[2] is not None else {})
                  | ({"median": cell[3]} if len(cell) > 3 and cell[3] is not None else {})
                  for scope, cell in zip(("해당 기관", "유사 공고", "전체"), cells, strict=True)
                  if cell is not None and cell[0] is not None]  # fmt: skip
        if values:
            out.append({"metric": metric, "label": label, "unit": unit, "values": values})
    return out


# 지표·범위별 분모 이름(사업 = 재공고 묶음 하나, 공고 = 공고 한 건)
DENOMINATOR = {
    ("failed_rate", "*"): "사업",
    ("avg_participants", "*"): "낙찰 사업",
    ("private_switch_rate", "*"): "사업",
}
# 등급(5분위) → 기관들 사이 위치
_POSITION = ("하위 20%", "하위 20~40%", "가운데 40~60%", "상위 20~40%", "상위 20%")


def chart_text(figures: list[dict[str, Any]]) -> str | None:
    """지표마다 같은 눈금의 글자 막대. 막대를 앞에 둬 줄이 맞는다(예: '  ▇▇▇▇ 44.07% 해당 기관 (n=59)')."""
    lines = []
    for f in figures:
        top = max(v["value"] for v in f["values"]) or 1
        lines.append(f["label"])
        for v in f["values"]:
            bar = "▇" * max(1, round(v["value"] / top * BAR)) if v["value"] else "·"
            # 12/7 KIM(설명은 짧게, 숫자 옆에 무엇의 값인지만): 분모를 '사업 N개'처럼 단위와 함께 괄호 하나로 적는다
            base = DENOMINATOR.get((f["metric"], v["scope"]), DENOMINATOR.get((f["metric"], "*"), "사업"))
            few = ", 표본 적음" if v["n"] is not None and v["n"] < MIN_N else ""
            n = f" ({base} {v['n']:,}개{few})" if v["n"] is not None else ""
            if v.get("median") is not None and v["n"] is not None:  # 12/6 기획서 시나리오 1: 평균만 있고 중앙값이 화면에 없었다
                n = f" ({base} {v['n']:,}개, 중앙값 {v['median']:g}{f['unit']})"
            if v.get("count") is not None and v["n"] is not None:
                n = f" ({base} {v['n']:,}개 중 {v['count']:,}개{few})"
            lines.append(f"  {bar} {v['value']:g}{f['unit']} {v['scope']}{n}")
    return "\n".join(lines) or None


def summary(figures: list[dict[str, Any]]) -> str | None:
    """해당 기관을 유사 공고와 비교한 한 줄. 차이가 10% 안이면 '비슷', 해당 기관 표본이 적으면 뺀다."""
    # (주어, 클 때, 작을 때). 끝맺음: 높고/높습니다
    words = {"failed_rate": ("유찰률은", "높", "낮"), "avg_participants": ("평균 참가 업체 수는", "많", "적"),
             "private_switch_rate": ("유찰 뒤 수의계약으로 간 사업 비율(전체 사업 중)은", "높", "낮")}  # fmt: skip
    parts: list[tuple[str, str, str]] = []
    for f in figures:
        got = {v["scope"]: v for v in f["values"]}
        mine, peer = got.get("해당 기관"), got.get("유사 공고")
        if not mine or not peer or (mine["n"] is not None and mine["n"] < MIN_N) or not peer["value"]:
            continue
        subject, up, down = words[f["metric"]]
        ratio = mine["value"] / peer["value"]
        stem = "비슷하" if 0.9 <= ratio <= 1.1 else (up if ratio > 1 else down)
        parts.append((subject, stem, f"{mine['value']:g}{f['unit']} 대 {peer['value']:g}{f['unit']}"))
    if not parts:
        return None
    said = [f"{s} {stem}고({nums})" for s, stem, nums in parts[:-1]]
    s, stem, nums = parts[-1]
    end = "비슷합니다" if stem == "비슷하" else f"{stem}습니다"
    said.append(f"{s} {end}({nums})")
    return "유사 공고와 비교하면 해당 기관의 " + ", ".join(said) + "."


# ── 5단계 등급 (12/3 KIM: 줄글 대신 한눈에 보이는 등급) ──

LEVELS = ("매우 낮음", "낮음", "보통", "높음", "매우 높음")
UNKNOWN = "판단 불가"
GRADE_MIN_N = 10  # 기관 값으로 등급을 매기려면 이만큼 표본이 있어야 한다. 모자라면 유사 공고 값으로


def quintiles(values: list[float]) -> list[float]:
    """20·40·60·80번째 백분위(가장 가까운 순위, 결정적)."""
    xs = sorted(values)
    if len(xs) < 5:
        return []
    return [xs[min(len(xs) - 1, max(0, round(q * len(xs)) - 1))] for q in (0.2, 0.4, 0.6, 0.8)]


def level(value: float | None, cuts: list[float]) -> str:
    if value is None or len(cuts) != 4:
        return UNKNOWN
    return LEVELS[sum(value > c for c in cuts)]


def grades(figures: list[dict[str, Any]], cutoffs: dict[str, dict[str, Any]], peer_first: bool = False,
           unknown_heavy: bool = False) -> list[dict[str, Any]]:
    """경쟁 강도(평균 참가 업체 수)와 유찰 위험(유찰률)을 기관별 분포의 5분위로 등급을 매긴다.

    해당 기관 표본이 GRADE_MIN_N 이상이면 기관 값, 아니면 유사 공고 값을 같은 기준표로 매긴다.
    """
    names = {"avg_participants": "경쟁 강도", "failed_rate": "유찰 위험"}
    out = []
    for metric, name in names.items():
        cut = cutoffs.get(metric) or {}
        f = next((f for f in figures if f["metric"] == metric), None)
        got = {v["scope"]: v for v in (f["values"] if f else [])}
        pick = got.get("해당 기관")
        why = "small"
        # 12/7 꼬리물기 6차: 322억 공고가 중앙값 4.3억인 기관 값으로 '낮음'이 나왔다(유사 공고 유찰률 59.5%).
        # 본 공고 금액이 그 기관 공고와 크게 다르면 금액대가 같은 유사 공고 값으로 매긴다
        if peer_first and got.get("유사 공고") and got["유사 공고"]["n"]:
            pick, why = None, peer_first if isinstance(peer_first, str) else "scale"
        # 12/7 꼬리물기 7차: 결과 모름이 90%인 기관도 유찰률(모름은 유찰로 세지 않은 하한)로 '매우 낮음'을 매겼다
        elif unknown_heavy and metric == "failed_rate" and got.get("유사 공고") and got["유사 공고"]["n"]:
            pick, why = None, "unknown"
        if not pick or pick["n"] is None or pick["n"] < GRADE_MIN_N:
            pick = got.get("유사 공고")
        if pick is not None and unknown_heavy and metric == "failed_rate" and pick["scope"] == "해당 기관":
            pick = None  # 비교할 유사 공고가 없으면 등급을 매기지 않는다
        if pick is None:
            out.append({"name": name, "level": UNKNOWN, "scope": None, "value": None, "unit": f["unit"] if f else "",
                        "n": None, "cutoffs": cut.get("cuts", []), "rule": cut.get("rule", ""),
                        "why": "unknown" if unknown_heavy and metric == "failed_rate" else None})
            continue
        row = {"name": name, "level": level(pick["value"], cut.get("cuts", [])), "scope": pick["scope"],
               "value": pick["value"], "unit": f["unit"], "n": pick["n"], "cutoffs": cut.get("cuts", []),
               "rule": cut.get("rule", ""), "why": why if pick["scope"] == "유사 공고" else None}
        # 17차: 감리 공고에서 해당 기관 유찰률 100%(3개 중 3개)인데 유사 공고 값으로 '매우 낮음'만 보여 정반대 신호가 됐다.
        # 유사 공고 값으로 매겨도 해당 기관 값이 있으면 그 값과 등급을 같은 줄에 함께 적는다
        own = got.get("해당 기관")
        if pick["scope"] == "유사 공고" and own and own.get("n") and own.get("value") is not None and not (unknown_heavy and metric == "failed_rate"):
            row["agency"] = {"value": own["value"], "n": own["n"], "level": level(own["value"], cut.get("cuts", []))}
        out.append(row)
    return out


def grade_table(rows: list[dict[str, Any]]) -> str | None:
    """등급 한 줄씩: '경쟁 강도  ●●○○○ 낮음  (해당 기관 평균 2.14곳, n=14)'."""
    lines = []
    for g in rows:
        if g["level"] == UNKNOWN:
            lines.append(f"{g['name']}  ○○○○○ {UNKNOWN} " + ("(해당 기관 공고 절반 넘게 결과를 몰라 매기지 않음)" if g.get("why") == "unknown" else "(표본 부족)"))
            continue
        k = LEVELS.index(g["level"]) + 1
        # 12/7 꼬리물기 5차: 평균 4.13곳이 전체 5.98곳보다 적은데 '높음'이라 반대로 읽혔다. 등급은 기관들 사이 위치라 그 위치를 붙인다
        # 12/8 16차: 유사 공고 값 4.93곳이 전체 평균 6곳보다 적은데 '높음'이라 방향이 어긋나 보였다. 유사 공고 값도 같은 기준표 위치를 적는다
        pos = _POSITION[k - 1]
        lines.append(f"{g['name']}  {'●' * k}{'○' * (5 - k)} {g['level']}  ({g['scope']} {g['value']:g}{g['unit']}"
                     + f", 기관들 중 {pos}" + (f", 표본 {g['n']:,}" if g["scope"] == "유사 공고" else "") + ")"
                     # 12/6 꼬리물기 3차: 기관 유찰률 16.67%인데 '매우 높음'이라 헷갈렸다(유사 공고 값으로 매긴 등급)
                     + ((" ※ 본 공고 금액이 해당 기관 공고 대부분과 크게 달라 유사 공고(금액 구간·낙찰방법·기관 유형이 같은 묶음) 값으로 매김" if g.get("why") == "scale"
                         else " ※ 감리·컨설팅 공고라 기관 전체 공고(주로 구축·운영) 대신 감리·컨설팅 유사 공고 값으로 매김" if g.get("why") == "side"
                         else " ※ 해당 기관 공고의 절반 넘게 결과를 몰라 유사 공고 값으로 매김" if g.get("why") == "unknown"
                         else " ※ 해당 기관 표본이 적어 유사 공고 값으로 매김") if g["scope"] == "유사 공고" else "")
                     + (f" · 해당 기관 값은 {g['agency']['value']:g}{g['unit']}(n={g['agency']['n']}, 그 값으로는 {g['agency']['level']})"
                        if g.get("agency") and g["agency"]["level"] != g["level"] else ""))
    return "\n".join(lines) or None
