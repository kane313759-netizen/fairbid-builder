"""이음매 검사: 한 응답 안에서 서로 다른 자료가 같은 사실을 다르게 말하면 한쪽을 고르지 않고 둘 다 적는다.

12/6 꼬리물기 1~3차에서 가장 많이 반복된 결함은 '같은 공고에 대해 자료끼리 다른 말'이었다
(나라장터 공고 항목 vs 첨부 요약, 공고 항목 vs 계약현황, 첨부 요약 vs 금액 기준 계산). 그때마다 한 곳씩 고치던 것을
여기 한곳에 모은다. 공고 정보를 보여 주는 모든 도구(공고 찾기·경쟁 전망·이의 사례·실행 패키지)가 이 줄을 같이 쓴다.

규칙마다 (어느 자료, 어느 자료, 어떻게 다른지)만 적고, 어느 쪽이 맞는지는 판단하지 않는다(공고 원문 확인으로 넘긴다).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

PREFIX = "※ 자료끼리 다름: "


def _g(notice: Any, key: str) -> Any:
    return notice.get(key) if isinstance(notice, dict) else getattr(notice, key, None)


def _fact(facts: list[str], head: str) -> str:
    return next((f.split(": ", 1)[1] for f in facts if f.startswith(head + ": ")), "")


def _day(text: Any) -> date | None:
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", str(text or ""))
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def consortium_vs_contract(notice: Any, facts: list[str]) -> str | None:
    """공고 항목은 공동수급 불허인데 계약은 여러 회사 공동계약."""
    c = _g(notice, "contract") or {}
    members = [m for m in (c.get("members") or []) if m.get("name")]
    if "불허" in str(_g(notice, "consortium") or "") and len(members) > 1 and (
            c.get("joint") or any(m.get("kind") == "공동" for m in members)):
        return f"공고 항목은 공동수급 불허인데 계약현황에는 {len(members)}개사 공동계약으로 기록됨(공고 원문·계약 내용 확인 필요)"
    return None


def industry_vs_quals(notice: Any, facts: list[str]) -> str | None:
    """나라장터 항목은 업종 제한 없음인데 첨부 참가자격에 업종 코드가 있음(12/6 꼬리물기 3차 B1.9)."""
    codes = re.findall(r"\((\d{4})\)", _fact(facts, "참가자격"))
    if _g(notice, "industry_limited") is False and codes:
        return f"나라장터 항목은 업종 제한 없음인데 첨부 참가자격에는 업종 코드({', '.join(dict.fromkeys(codes))})가 있음(공고 원문 확인 필요)"
    return None


def size_vs_amount(notice: Any, facts: list[str], scale: list[str]) -> str | None:
    """첨부의 기업 규모와, 금액으로 계산한 대기업 참여 하한이 서로 다른 말(12/6 꼬리물기 3차 A1.8·C2.3·C2.8)."""
    size = _fact(facts, "기업 규모")
    said = next((x for x in scale if x.startswith("대기업 참여")), "")
    if not size or not said:
        return None
    small_only = re.search(r"중소기업|소기업|소상공인", size) and not re.search(r"대기업|중견", size)
    # 17차: 20~40억('중견기업이 된 지 5년 안 된 곳만')도 대기업·중견 일부가 들어오는 금액인데 '중소기업만'과 대조하지 않았다
    big_ok = "대기업도" in said or "대기업·중견기업은 참여 가능" in said or "5년 안 된 곳만" in said
    big_no = "참여할 수 없는 금액" in said and "8천억" not in said
    mid_no = "중견" in size and re.search(r"제한|불가", size)
    if (small_only and big_ok) or ("대기업 참여 가능" in size and big_no) or (mid_no and big_ok and "5년 안 된" not in said):
        return (f"첨부 요약은 ‘{size}’인데 금액 기준 계산은 ‘{said.split(': ', 1)[-1][:40]}…’입니다. "
                "중소기업 한정 공고, 대기업 참여 제한 예외 인정 사업, 부가세 포함 금액 기준 등으로 달라질 수 있어 공고 원문 확인 필요")
    return None


def urgent_vs_kind(notice: Any, facts: list[str]) -> str | None:
    """첨부는 긴급 공고인데 나라장터 항목에는 긴급 표시가 없음."""
    flags = " ".join(f for f in facts if f.startswith("첨부에 있음"))
    if "긴급 공고" in flags and not _g(notice, "urgent") and "(나라장터 공고 항목에는 긴급 표시가 없음" not in flags:
        return "첨부에는 긴급 공고 문구가 있는데 나라장터 공고 항목에는 긴급 표시가 없음(공고 원문 확인 필요)"
    return None


def award_vs_contract(notice: Any, facts: list[str]) -> str | None:
    """낙찰 금액·개찰일과 계약현황의 금액·계약일이 크게 다름(12/6 꼬리물기 3차 A2.2·B2.1)."""
    c = _g(notice, "contract") or {}
    award = _g(notice, "award_amount_krw")
    total = c.get("total_krw") or c.get("this_krw")
    out = []
    if award and total and total < award * 0.98:
        out.append(f"계약금액({total:,}원)이 낙찰금액({award:,}원)보다 작음")
    opened, signed = _day(_g(notice, "opened_at") or _g(notice, "open_date")), _day(c.get("first_date"))
    if opened and signed and (signed - opened).days > 120:
        out.append(f"계약일({signed})이 개찰({opened})보다 {(signed - opened).days}일 뒤")
    if not out:
        return None
    return ", ".join(out) + "(연차별 계약·계약 변경이 섞였을 수 있음. 계약현황 원문 확인 필요)"


def method_vs_eval(notice: Any, facts: list[str]) -> str | None:
    """17차: 나라장터 항목은 수의계약(수의시담)인데 첨부 요약은 협상 평가(기술:가격)로 적혀 있어도 표시하지 않았다."""
    method = " ".join(str(_g(notice, k) or "") for k in ("competition", "contract_method", "award_method"))
    ev = _fact(facts, "평가")
    if "수의" in method and "협상" not in method and ev and "협상" in ev:
        return (f"나라장터 항목은 수의계약인데 첨부는 협상 평가({ev})로 적혀 있음"
                "(재공고 뒤 수의시담으로 바뀌며 앞 공고 첨부를 그대로 쓴 경우 등. 공고 원문 확인 필요)")
    return None


def limited_vs_quals(notice: Any, facts: list[str]) -> str | None:
    """17차: 나라장터 항목은 제한경쟁(업종·참가 제한 있음)인데 첨부 요약은 '제한 문구 없음'이라 서로 어긋나 보였다
    (파트너 인증·엔지니어링사업자·측량업처럼 요약이 잡지 못한 자격)."""
    quals = _fact(facts, "참가자격")
    limited = _g(notice, "industry_limited") is True or _g(notice, "participation_limited") is True         or "제한" in str(_g(notice, "competition") or "")
    if limited and quals.startswith("업종·지역·실적 제한 문구 없음"):
        return ("나라장터 항목은 제한경쟁(업종·참가 제한 있음)인데 첨부 요약은 자격 제한 문구를 찾지 못함"
                "(요약이 못 읽은 자격일 수 있음. question 에 '참가 자격'을 넣어 구절을 확인하거나 공고 원문 확인 필요)")
    return None


RULES = (consortium_vs_contract, industry_vs_quals, urgent_vs_kind, award_vs_contract, method_vs_eval, limited_vs_quals)


def seam_lines(notice: Any, scale: list[str] | None = None) -> list[str]:
    """공고 한 건에 대해 자료끼리 다른 곳. 없으면 빈 목록."""
    if notice is None:
        return []
    facts = list(_g(notice, "attachment_facts") or [])
    found = [rule(notice, facts) for rule in RULES]
    found.append(size_vs_amount(notice, facts, scale or []))
    return [PREFIX + x for x in found if x]
