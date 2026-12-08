"""계약 방법 안내: 법령 원문으로 확인한 조달 규칙(data/guidelines/procurement_rules.json)에서 금액·기관에 맞는 줄만 고른다.

규칙 문장은 고정된 표에서 그대로 꺼내고 조문·시행일을 붙인다(12/4 KIM: "제 기억이라 확인 필요"로 끝나지 않게).
유사 공고의 실제 계약방법 분포는 동결 공고 목록(11/30)에서 센다. 결정적이며 LLM 을 쓰지 않는다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "data/guidelines/procurement_rules.json"
NOTICE_AMOUNT = 230_000_000
CLOUD_WORDS = re.compile(r"클라우드|SaaS|IaaS|PaaS|LLM|API|생성형|챗GPT|ChatGPT|GPT|구독|AI\s*서비스|업무\s*비서", re.I)
SW_WORDS = re.compile(r"소프트웨어|SW|S/W|시스템|플랫폼|개발|구축|고도화|유지\s*(관리|보수)|AI|인공지능|데이터|클라우드|LLM|API", re.I)
LOCAL_WORDS = re.compile(r"(시|군|구|도)청|지자체|지방자치단체|광역시|특별시|[가-힣○△□◇]{1,4}(시|군|구)\b|(?:시장|군수|구청장)(?:은|이|과|의)?\s|지방계약법|교육청")
GUIDE_NOTE = "법령 원문(법제처)에서 확인한 조문입니다. 실제 계약 전 기관 계약 담당의 내부 기준(공공기관 규정 등)도 함께 봅니다."


@lru_cache(maxsize=1)
def rules() -> tuple[dict[str, Any], ...]:
    return tuple(json.loads(RULES.read_text(encoding="utf-8"))["rules"])


def regime_of(agency_type: str | None, text: str | None = None) -> str:
    if agency_type == "local":
        return "local"
    if agency_type in ("central", "public_corp", "other"):
        return "national"
    return "local" if text and LOCAL_WORDS.search(text) else "national"


def _cite(r: dict[str, Any]) -> str:
    short = {"국가를 당사자로 하는 계약에 관한 법률 시행령": "국가계약법 시행령",
             "지방자치단체를 당사자로 하는 계약에 관한 법률 시행령": "지방계약법 시행령",
             "소프트웨어 진흥법": "SW진흥법",
             "국가를 당사자로 하는 계약에 관한 법률 등의 재정경제부장관이 정하는 고시금액": "국가계약법 고시금액 고시", "클라우드컴퓨팅 발전 및 이용자 보호에 관한 법률": "클라우드컴퓨팅법",
             "지방자치단체 입찰시 낙찰자 결정기준": "지자체 낙찰자 결정기준(행안부 예규)"}
    law = short.get(r["law"], r["law"])
    return f"{law} {r['article']} (시행 {r['effective']})"


def guide(budget_krw: int | None, regime: str, sw: bool = True, cloud: bool = False, nego: bool = False) -> list[dict[str, str]]:
    """금액·기관 구분에 맞는 규칙. 금액이 없으면 금액 조건이 없는 규칙만."""
    out = []
    for r in rules():
        if regime not in r["regimes"] or r.get("detail"):
            continue
        if r.get("sw") and not sw or r.get("cloud") and not cloud or r.get("nego") and not nego:
            continue
        lo, hi = r.get("min_krw"), r.get("max_krw")
        if (lo or hi) and budget_krw is None:
            continue
        if budget_krw is not None and ((lo and budget_krw < lo) or (hi and budget_krw > hi)):
            continue
        if r["id"] == "notice_amount" and budget_krw is not None and not (100_000_000 <= budget_krw < NOTICE_AMOUNT * 2):
            continue
        out.append({"id": r["id"], "text": r["text"], "cite": _cite(r), "quote": r["quote"]})
    return out


def similar_contracts(records: dict[str, dict[str, Any]], budget_krw: int | None, cloud: bool) -> dict[str, Any] | None:
    """비슷한 AI·클라우드(또는 같은 금액대) 공고의 실제 계약방법 분포. 표본 10건 미만이면 None."""
    from src.display import _CATALOG
    from src.normalize import notice_budget, parse_krw

    lo, hi = (budget_krw // 2, budget_krw * 2) if budget_krw else (None, None)
    methods: Counter[str] = Counter()
    budgets = []
    for rec in records.values():
        title = rec.get("bidNtceNm") or ""
        if cloud and not CLOUD_WORDS.search(title):
            continue
        # 17차: 디지털서비스 카탈로그 등록 공고(실제 발주가 아니라 등록·한도액)가 섞여 '수의계약 58%'·중앙값이 등록 한도액으로 나왔다
        if _CATALOG.search(title):
            continue
        amount = notice_budget(rec)
        if lo is not None and (amount is None or not lo <= amount <= hi):
            continue
        methods[(rec.get("cntrctCnclsMthdNm") or "미상").strip() or "미상"] += 1
        if amount:
            budgets.append(amount)
    n = sum(methods.values())
    if n < 10:
        return None
    return {"n": n, "methods": [[m, c] for m, c in methods.most_common(4)], "median_krw": int(median(budgets)) if budgets else None,
            "scope": ("AI·클라우드 서비스 제목" if cloud else "AI·데이터·SW 용역") + (" · 추정가격 ±2배" if lo else "") + " · 카탈로그 등록 공고 뺌"}
