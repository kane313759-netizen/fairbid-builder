"""조항 → 위험 규칙 '검토 후보'(12/6 KIM 승인: 판정이 아니라 후보로 낮춰 남긴다).

규칙에 걸린 문구를 보여 주되 '위반'·'확정'이라 하지 않는다. 규칙마다 실제 공고로 잰 정확도(맞은 비율)와
표본 수를 붙인다(data/guidelines/validation.yaml, 별도 AI 판정이며 법률 전문가 판정이 아님).
실제 나라장터 공고 첨부에는 정확도 70% 이상인 규칙만 대 본다.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

VALIDATION = Path(__file__).resolve().parents[1] / "data/guidelines/validation.yaml"
NOTICE_MIN_PRECISION = 0.7  # 실제 공고 첨부에 대 볼 규칙의 최소 정확도
MAX_CANDIDATES = 6
MAX_QUOTE = 160


@lru_cache(maxsize=1)
def accuracy() -> dict[str, dict[str, Any]]:
    """규칙 → {precision, sample, candidates}. 파일이 없으면 빈 값."""
    if not VALIDATION.exists():
        return {}
    rules = (yaml.safe_load(VALIDATION.read_text(encoding="utf-8")) or {}).get("rules") or {}
    return {k: {"precision": v.get("precision"), "sample": v.get("sample") or 0, "candidates": v.get("candidates") or 0}
            for k, v in rules.items()}


def notice_rules() -> set[str]:
    """실제 공고 첨부에 대 볼 규칙: 잰 정확도가 70% 이상인 것."""
    return {k for k, v in accuracy().items() if v["precision"] is not None and v["precision"] >= NOTICE_MIN_PRECISION}


def _below_threshold_rule(rule: Any) -> bool:
    return "budget_krw < NOTICE_THRESHOLD_KRW" in str((rule.raw.get("numeric") or {}).get("expr") or "")


def candidates(output: Any, book: Any, only: set[str] | None = None, budget_krw: int | None = None) -> list[dict[str, Any]]:
    """감사 결과(findings + needs_review)에서 문구가 있는 항목을 검토 후보로. 같은 규칙은 한 번만, 정확도 높은 순.

    12/6 기획서 대조: 추정가격 10억 초안에 '고시금액 미만 용역의 실적 제한'이 걸렸다(초안은 공고일이 없어 고시금액을 못 정해
    판단 보류로 남은 것). 금액을 알고 그 금액이 지금까지의 어떤 고시금액보다도 크면 '고시금액 미만' 규칙은 후보에서 뺀다.
    같은 규칙의 '(용역)' 판도 제목에서 괄호를 떼고 한 번만 보인다."""
    rules = {r.rule_id: r for r in getattr(book, "rules", [])}
    titles = {rid: (r.raw.get("title") or rid) for rid, r in rules.items()}
    highest = max((i["krw"] for items in (getattr(book, "threshold", None) or {}).values() for i in items), default=None)
    acc = accuracy()
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    items = list(getattr(output, "findings", []) or []) + list(getattr(output, "needs_review", []) or [])
    for it in items:
        rid = it.rule_id
        quote = getattr(it, "quoted_clause", None)
        title = re.sub(r"\s*\((?:용역|공사|물품)\)$", "", titles.get(rid, rid))
        if budget_krw and highest and budget_krw >= highest and rid in rules and _below_threshold_rule(rules[rid]):
            continue
        # '(해당 문구 없음)'은 걸린 문구가 아니라 판단할 정보가 없다는 뜻이라 후보로 보이지 않는다(점검표에 남는다)
        if title in seen or not quote or "해당 문구 없음" in str(quote) or (only is not None and rid not in only):
            continue
        seen.add(title)
        a = acc.get(rid) or {}
        rows.append({"rule_id": rid, "title": title, "quote": " ".join(str(quote).split())[:MAX_QUOTE],
                     "precision": a.get("precision"), "sample": a.get("sample") or 0})
    rows.sort(key=lambda r: (-(r["precision"] if r["precision"] is not None else -1), r["rule_id"]))
    return rows[:MAX_CANDIDATES]


def accuracy_label(row: dict[str, Any]) -> str:
    p, n = row.get("precision"), row.get("sample") or 0
    if p is None:
        return "정확도 미측정(실제 공고에서 걸린 사례가 적음)"
    return f"실제 공고 {n}건으로 잰 정확도 {round(p * 100)}%" + (" · 낮음, 참고만" if p < 0.5 else "")
