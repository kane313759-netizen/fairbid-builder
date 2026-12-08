"""유사 공고의 기준선 (scripts/build_baselines.py 가 만든 data/guidelines/baselines.json, 집계값만).

법적 판단이 아니라 실제 결과의 서술 통계다. 같은 층(추정가격 구간 × 낙찰방법 대분류 × 기관 유형)이 없으면
기관 유형을 뺀 넓은 층을 쓰고, 그것도 없으면 None 이다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from src import schemas as s

DEFAULT = Path(__file__).resolve().parents[1] / "data/guidelines/baselines.json"
NOTE = ("유사 공고(같은 금액대·낙찰방법·기관 유형)의 실제 결과입니다. 유찰률은 개찰결과에 유찰로 나왔거나 재공고가 뒤따른 경우만 센 하한값이며, "
        "이 공고의 결과를 예측하거나 법적 판단을 하는 값이 아닙니다.")  # fmt: skip


# 본 사업이 아닌 감리·영향평가·ISMP·ISP·컨설팅(공고명). 기준선을 따로 묶는다(scripts/build_baselines.py)
SIDE = re.compile(r"감리|영향\s*평가|ISMP|정보화\s*전략|ISP(?![A-Za-z])|컨설팅")
SIDE_SQL = r"감리|영향\s*평가|ISMP|정보화\s*전략|ISP([^A-Za-z]|$)|컨설팅"  # 같은 뜻, DuckDB(RE2)용(뒤보기 없음)
KINDS_PATH = Path(__file__).resolve().parents[1] / "data/guidelines/notice_kinds.json"
_KINDS: dict[str, str] | None = None


def notice_kind(title: str | None) -> str | None:
    """공고명의 성격(main 본 사업, side 감리·ISP·컨설팅·영향평가, research, content, data_work, goods, other).
    12/8: 낱말 규칙으로 갈리지 않는 공고명(감리·컨설팅 낱말과 구축·운영 낱말이 함께 있거나 둘 다 없는 5,307개)을
    Claude가 읽고 정해 둔 값(scripts.apply_ai_labels). 목록에 없으면 None(낱말 규칙을 쓴다)."""
    global _KINDS
    if _KINDS is None:
        _KINDS = json.loads(KINDS_PATH.read_text(encoding="utf-8")) if KINDS_PATH.exists() else {}
    return _KINDS.get((title or "").strip())


def is_side(title: str | None) -> bool:
    """감리·영향평가·ISP·컨설팅 공고인가. 정해 둔 성격이 있으면 그것, 없으면 낱말 규칙."""
    kind = notice_kind(title)
    return kind == "side" if kind else bool(SIDE.search(title or ""))


SIDE_NOTE = ("유사 공고(감리·영향평가·ISMP·ISP·컨설팅 공고끼리, 같은 금액대)의 실제 결과입니다. 구축·운영 사업과 섞으면 유찰률이 크게 달라 "
             "따로 묶었습니다. 이 공고의 결과를 예측하거나 법적 판단을 하는 값이 아닙니다.")


def price_band(budget: int | None) -> str | None:
    if budget is None:
        return None
    for limit, name in ((100_000_000, "<1억"), (230_000_000, "1~2.3억"), (1_000_000_000, "2.3~10억")):
        if budget < limit:
            return name
    return "10억+"


class Baselines:
    def __init__(self, path: Path = DEFAULT) -> None:
        self.data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def lookup(self, budget: int | None, award_method: str, agency_type: str | None, title: str | None = None) -> s.PeerBaseline | None:
        band = price_band(budget)
        if band is None or not self.data:
            return None
        if title and is_side(title):
            for key in (f"감리·컨설팅|{band}", "감리·컨설팅|전체"):
                if row := self.data.get("side", {}).get(key):
                    return s.PeerBaseline(group=key.replace("|", " · "), note=SIDE_NOTE, **{k: v for k, v in row.items() if k != "failed"})
        if not award_method:
            return self._any_method(band, agency_type)
        award = "협상" if (award_method or "").startswith("협상") else "기타"
        for scope, key in (("strata", f"{band}|{award}|{agency_type}"), ("coarse", f"{band}|{award}")):
            row = self.data.get(scope, {}).get(key)
            if row:
                # 유찰 건수(failed)는 핵심 수치 카드에만 쓴다(failed_of). 미리 계산한 공고 결과와 모양을 맞추려고 기준선 응답에는 넣지 않는다
                return s.PeerBaseline(group=key.replace("|", " · "), note=NOTE, **{k: v for k, v in row.items() if k != "failed"})
        return None

    def _any_method(self, band: str, agency_type: str | None) -> s.PeerBaseline | None:
        """낙찰방법을 모를 때(사전규격): 협상·기타 두 층을 사업 수로 가중해 합친다.
        12/7 점검: 빈 낙찰방법이 '기타' 층으로 떨어져, '금액대·기관 유형으로 비교'라는 안내와 실제 비교 집단이 달랐다."""
        for scope, tail in (("strata", f"|{agency_type}"), ("coarse", "")):
            rows = [r for a in ("협상", "기타") if (r := self.data.get(scope, {}).get(f"{band}|{a}{tail}"))]
            if not rows:
                continue
            n = sum(r["projects"] for r in rows)
            pn = sum(r.get("participants_n") or 0 for r in rows)

            def mix(field: str, weight: str = "projects") -> float | None:
                have = [r for r in rows if r.get(field) is not None]
                total = sum(r.get(weight) or 0 for r in have)
                return round(sum(r[field] * (r.get(weight) or 0) for r in have) / total, 4) if total else None

            group = f"{band} · 낙찰방법 전체" + (f" · {agency_type}" if tail else "")
            self._mixed = getattr(self, "_mixed", {}) | {group: sum(r.get("failed") or 0 for r in rows)}
            return s.PeerBaseline(group=group, note=NOTE, projects=n, failed_rate=mix("failed_rate") or 0.0,
                                  private_switch_rate=mix("private_switch_rate"),
                                  avg_participants=round(v, 2) if (v := mix("avg_participants", "participants_n")) is not None else None, participants_n=pn or None)
        return None

    def failed_of(self, group: str | None) -> int | None:
        """기준선 묶음(PeerBaseline.group)의 유찰 사업 수."""
        if not group:
            return None
        if group in getattr(self, "_mixed", {}):
            return self._mixed[group]
        key = group.replace(" · ", "|")
        row = self.data.get("strata", {}).get(key) or self.data.get("coarse", {}).get(key) or self.data.get("side", {}).get(key)
        return row.get("failed") if row else None
