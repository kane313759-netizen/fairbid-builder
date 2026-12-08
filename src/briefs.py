"""Tool 4: 진단과 경쟁 통계로 발주기관·중소기업용 요약을 만든다 (SPEC §2.3 Tool 4, §11).

모든 문장은 템플릿과 입력값으로 만든다(LLM 없음, 결정적).

12/2 코디네이터 승인:
- 위험 점수가 null(확정할 수 있는 규칙 0개)이거나 평균 참가 수가 없으면 fit_score 와 recommendation 을
  비운다. null 을 0점으로 바꾸지 않는다.
- 체크리스트는 검증을 통과한 규칙에 걸린 것이 없을 때만 PASS 다. 나머지는 CHECK 다.
- 수의계약 전환 경고는 판정과 같은 문장(headline)에 넣고, 점수와 판정에는 넣지 않는다.
- report_url 은 아직 없다(null). ai_flags 의 참고 조문은 Tool 5 를 연결하기 전까지 모두 지운다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from src import schemas as s
from src.audits import AuditStore, Prepared, Presented
from src.engine.money import format_krw
from src.normalize import award_method
from src.engine.rule_engine import FORBIDDEN
from src.baselines import Baselines
from src.engine.rule_engine import find_hits
from src.signals import _View as _ClauseView, signals_from_docs
from src.envelope import canonical
from src.market import PARTIAL_DAY_NOTE, MarketStore
from src.signing import Signer

# 실적 1/3 조건의 층별 위험차(%p). 도구 배지와 같은 값을 쓴다(data/guidelines/signal_stats.json, 12/3 유지관리 층 반영)
_SIGNAL_STATS = Path(__file__).resolve().parents[1] / "data/guidelines/signal_stats.json"
_STATS = json.loads(_SIGNAL_STATS.read_text(encoding="utf-8"))
EXPERIENCE_PP = round(_STATS["experience_one_third"]["risk_diff_pp"])
BRAND_PP = _STATS["brand_named"]["risk_diff_pp"]  # 유지관리 여부까지 같은 층(12/3 KIM)
# 12/5 재구축: 결과 재판정 뒤 다중 비교 보정에서 신호가 아니게 됐다. 신호가 아니면 점수를 깎거나 %p 를 말하지 않는다
BRAND_IS_SIGNAL = bool(_STATS["brand_named"].get("signal"))

LOOKBACK_MONTHS = 12
NO_VERDICT = "'문제없음'이나 '참여 불리'라는 뜻이 아닙니다."
NO_RULES = (
    "검증을 마친 진단 규칙이 아직 적어(핵심 범주 3개 미만) 규격 위험을 점수로 계산하지 않았습니다. "
    f"그래서 적합도 점수와 참여 권고를 내지 않았습니다. {NO_VERDICT}"
)
NO_MARKET = (
    "해당 기관의 비교할 낙찰 기록이 없어 경쟁도를 계산하지 못했습니다. "
    f"그래서 적합도 점수와 참여 권고를 내지 않았습니다. {NO_VERDICT}"
)
LABEL = {"GO": "참여 검토 권장", "CONDITIONAL_GO": "조건부 참여 검토", "NO_GO": "참여 재검토 필요"}
RATE_NOTE = "낙찰률은 과거 유사 공고의 분포이며 투찰 권유가 아닙니다."
NEGOTIATION_NOTE = "협상에 의한 계약은 기술 평가 비중이 커서 낙찰률을 참고하기 어렵습니다."
REVISION_NOTE = (
    "'해결됨'은 수정안을 넣었을 때 같은 규칙에 다시 걸리지 않는다는 뜻일 뿐, "
    "실제로 문제가 없어졌다는 뜻이 아닙니다."
)
FLAG_REFS_REMOVED = "참고 조문 검색(Tool 5)이 아직 준비되지 않아 ai_flags 의 chunk_ids 를 지웠습니다."
# 12/2: 새 규칙 ID(지적 반영판, 3차 규칙)도 원래 항목에 넣는다. EVAL-02(평가 결과 비공개)는 'EVAL-01 외 평가 규칙' 항목이다.
CHECKLIST = (
    ("참가자격 제한", {"QUAL-01", "QUAL-01B", "QUAL-01BS", "QUAL-02", "QUAL-02S", "QUAL-03", "QUAL-04", "QUAL-05",
                  "JOINT-01", "JOINT-02", "JOINT-03"}),
    ("상표·규격 지정", {"BRAND-01"}),
    ("사업기간", {"TIME-02"}),
    ("평가 절차·결과 공개", {"EVAL-02"}),
    ("소프트웨어사업 절차", {"SW-01", "SW-02", "SW-03", "SW-03S", "SW-04"}),
    ("공고기간", {"TIME-01", "TIME-01S", "TIME-01T"}),
    ("평가기준 공개", {"EVAL-01"}),
)
REQUIREMENT_LABEL = {
    "experience_amount": "실적 금액",
    "experience_count": "실적 건수",
    "certification": "인증",
    "headcount": "인력",
    "region": "지역",
    "industry": "업종 등록",
}
SEVERITY_LABEL = {"HIGH": "높음", "MEDIUM": "중간", "LOW": "낮음"}
CATEGORY_LABEL = {
    "EXCESSIVE_QUALIFICATION": "참가자격 제한",
    "BRAND_OR_SPEC_BIAS": "상표·규격 지정",
    "UNREALISTIC_TIMELINE": "기간",
    "AMBIGUOUS_EVALUATION": "평가",
    "SW_PROCEDURE": "소프트웨어사업 절차",
}
GRADE_LEVEL: dict[str, s.Severity] = {"LOW_PARTICIPATION": "HIGH", "NARROW": "MEDIUM", "COMPETITIVE": "LOW"}
GATE_NO_GO = {"EXCESSIVE_QUALIFICATION", "BRAND_OR_SPEC_BIAS"}
ELIGIBILITY_ADVICE = {
    "experience_amount": "단독 참여 요건 미달입니다. 공고문에서 공동수급 허용 여부를 확인하세요.",
    "certification": "필수 요건이면 참여할 수 없고, 가점 항목이면 감점만 됩니다. 공고문의 구분을 확인하세요.",
    "industry": "공고문의 업종 요건을 확인하세요. 공동수급이 허용되면 업종을 갖춘 업체와 함께 참여할 수 있습니다.",
    "region": "공고문의 지역 요건과 본사 소재지를 직접 확인하세요.",
}


# ── 점수와 판정 ──


def competition_penalty(average: float, single_pct: float | None) -> int:
    """SPEC §2.3 Tool 4 의 U자형 감점."""
    if average < 2:
        penalty = 30
    elif average < 3:
        penalty = 10
    elif average <= 6:
        penalty = 0
    elif average <= 8:
        penalty = 10
    else:
        penalty = 20
    return penalty + (10 if single_pct is not None and single_pct >= 30 else 0)


def verdict(
    risk: int | None,
    market: s.MarketStatsOutput | None,
    low_sample: bool,
    findings: list[s.Finding],
    unmet: bool,
) -> tuple[s.FitSnapshot, list[str], str | None]:
    """(점수와 판정, 판정 사유, 판정하지 않은 이유)."""
    if risk is None:
        return s.FitSnapshot(fit_score=None, recommendation=None), [], NO_RULES
    if market is None or market.avg_competitors is None:
        return s.FitSnapshot(fit_score=None, recommendation=None), [], NO_MARKET
    penalty = competition_penalty(market.avg_competitors, market.single_bid_ratio_pct)
    score = max(0, min(100, 100 - penalty - risk * 2 // 5))
    rec = "GO" if score >= 70 else "CONDITIONAL_GO" if score >= 50 else "NO_GO"
    reasons = []
    high = [f for f in findings if f.severity == "HIGH"]
    if any(f.category in GATE_NO_GO for f in high):
        rec = "NO_GO"
        reasons.append("법정 기준을 넘는 자격·규격 제한 소지가 있어 참여가 막히거나 특정 업체에 유리할 수 있습니다.")
    else:
        cap = []
        if high:
            cap.append("심각도 HIGH 판정이 있습니다.")
        if low_sample:
            cap.append("경쟁 통계의 표본이 적습니다.")
        if unmet:
            cap.append("충족하지 못한 자격요건이 있어 공동수급 등이 필요할 수 있습니다.")
        if cap and rec == "GO":
            rec = "CONDITIONAL_GO"
        reasons += [f"최대 조건부 참여 검토: {c}" for c in cap]
    return s.FitSnapshot(fit_score=score, recommendation=rec), reasons, None


# 12/2 KIM 결정(A안): 법령 위험 점수가 없으면 참여 적합도는 데이터 통계로 계산한다(법적 판단 아님).
# 감점 = 경쟁 감점(U자형, 기관 통계가 없으면 유사 공고의 평균 참가 수)
#       + 데이터 신호(실적 금액 요건 ≥ 추정가격의 1/3, docs/analysis/outcomes-2026-12-02.md) 15
#       + 데이터 신호(특정 제품·모델 표기, 같은 분석의 2차 조건) 5
# 유사 공고의 유찰률은 감점하지 않고 보여만 준다(유찰이 많다는 것은 참여자에게는 경쟁이 적다는 뜻이기도 하다).
EXPERIENCE_SIGNAL = 1 / 3
BRAND_SIGNAL = ("제안요청서·과업지시서에 특정 제품·모델 이름이 '동등 이상' 표시 없이 나옵니다. " + (
    f"유사 공고에서 이런 표기가 있으면 유찰이 약 {BRAND_PP:.1f}%p 많았습니다. " if BRAND_IS_SIGNAL
    else "유찰과의 연관은 통계로 뚜렷하지 않습니다. ") + "해당 제품을 공급·지원할 수 있는지 확인하세요.")  # fmt: skip
DATA_NOTE = ("법령 판정이 아니라 유사 공고의 실제 결과(유찰률, 참가 수)와 데이터로 확인된 조건으로 계산한 "
             "통계 기반 적합도입니다. 법령상 문제 여부는 확정 판정(findings)만 보세요.")  # fmt: skip


def experience_ratio(output: s.AuditOutput, budget: int | None) -> float | None:
    values = [r.value for r in output.requirements if r.kind == "experience_amount" and isinstance(r.value, (int, float))]
    return max(values) / budget if values and budget else None


def data_verdict(
    market: s.MarketStatsOutput | None, peer: s.PeerBaseline | None, ratio: float | None,
    low_sample: bool, unmet: bool, found: list[str] | None = None,
) -> tuple[s.FitSnapshot, list[str], str | None]:  # fmt: skip
    """(점수와 판정, 사유, 판정하지 않은 이유). 법령 위험 점수가 없을 때 쓰는 통계 기반 판정."""
    average = market.avg_competitors if market and market.avg_competitors is not None else None
    single = market.single_bid_ratio_pct if market else None
    if average is None and peer is not None:
        average = peer.avg_participants
    if average is None:
        return s.FitSnapshot(fit_score=None, recommendation=None), [], NO_MARKET
    penalty = competition_penalty(average, single)
    reasons = []
    if peer is not None:
        reasons.append(f"유사 공고({peer.group}) {peer.projects}개 사업의 유찰률 {round(peer.failed_rate * 100, 1):g}%"
                       + (f", 평균 참가 {peer.avg_participants}곳" if peer.avg_participants is not None else "") + ".")
    if ratio is not None and ratio >= EXPERIENCE_SIGNAL:
        penalty += 15
        reasons.append(f"실적 금액 요건이 추정가격의 {ratio:.2f}배입니다. 유사 공고에서 이 조건이 있으면 유찰이 약 {EXPERIENCE_PP}%p 많았습니다.")
    if found and "brand_named" in found:
        penalty += 5 if BRAND_IS_SIGNAL else 0
        reasons.append(BRAND_SIGNAL)
    score = max(0, min(100, 100 - penalty))
    rec = "GO" if score >= 70 else "CONDITIONAL_GO" if score >= 50 else "NO_GO"
    cap = (["경쟁 통계의 표본이 적습니다."] if low_sample else []) + (
        ["충족하지 못한 자격요건이 있어 공동수급 등이 필요할 수 있습니다."] if unmet else [])
    if cap and rec == "GO":
        rec = "CONDITIONAL_GO"
    reasons += [f"최대 조건부 참여 검토: {c}" for c in cap]
    return s.FitSnapshot(fit_score=score, recommendation=rec), reasons, None


# 유찰 뒤 수의계약 전환과 연관된 공고 조건. 유찰과 섞이지 않게 **첫 공고가 유찰된 사업만** 분모로 다시 계산했다
# (docs/analysis/outcomes-2026-12-02.md "유찰 사업 안에서 수의 전환", 층별 위험차 %p, 실행 목록 2번).
# 발주자가 정할 수 있는 조건 중 신호 기준을 통과한 것만. 특정 제품 표기·정보통신공사업 요구는 유찰 사업 안에서 차이가 없어 뺐다.
# 12/5: 숫자를 손으로 적어 두었다가 자료 재구축 뒤 낡은 일이 있어(하도급 +20.6 → +2.8), 분석 스크립트가 쓴 파일에서 읽는다
# (scripts/analyze_outcomes.py → data/guidelines/switch_stats.json). 신호인 조건만 보여 준다.
_SWITCH_STATS = Path(__file__).resolve().parents[1] / "data/guidelines/switch_stats.json"


def switch_conditions() -> dict[str, tuple[str, float, float, float, int]]:
    if not _SWITCH_STATS.exists():
        return {}
    data = json.loads(_SWITCH_STATS.read_text(encoding="utf-8"))
    return {k: (v["label"], v["risk_diff_pp"], v["ci_pp"][0], v["ci_pp"][1], v["with_n"])
            for k, v in data.items() if v["signal"] and v["risk_diff_pp"] > 0}


SWITCH_CONDITIONS = switch_conditions()
# 12/6 꼬리물기 3차: 조건 순위의 '하도급 불허 -0.3%p(유찰)'와 어긋나 보였다. 기준이 다름을 문장에 적는다
SWITCH_BASIS = " (유찰 여부가 아니라, 유찰된 사업이 수의계약으로 넘어갔는지를 본 값이라 조건별 유찰 차이와 다를 수 있음)"


def agency_guidance(peer: s.PeerBaseline | None, ratio: float | None, notice_days: int | None,
                    found: list[str] | None = None) -> list[str]:
    """발주자 안내: 유사 공고의 실제 결과와, 경쟁이 잘 된 공고의 조건 기준선 (통계, 법적 판단 아님)."""
    out = []
    if peer is not None:
        out.append(f"[통계] 유사 공고({peer.group}) {peer.projects}개 사업: 유찰률 {round(peer.failed_rate * 100, 1):g}%"
                   + (f", 평균 참가 {peer.avg_participants}곳" if peer.avg_participants is not None else ""))
        if peer.private_switch_rate is not None:
            out.append(f"[통계] 유사 공고 중 유찰된 뒤 수의계약으로 넘어간 사업 {round(peer.private_switch_rate * 100, 1):g}%"
                       "(유찰 뒤 수의계약은 보통 재공고 입찰까지 유찰됐을 때 법령이 허용하는 절차이며, 의도를 뜻하지 않습니다)")
        present = [SWITCH_CONDITIONS[k] for k in SWITCH_CONDITIONS if found and k in found]
        if present:
            out.append("[통계] 이 공고에 있는 조건 중, 유사 공고가 유찰됐을 때 수의계약으로 넘어간 경우가 더 많았던 것: "
                       + ", ".join(f"{name}(+{rd}%p [{lo}~{hi}], 유찰 사업 {n:,}건)" for name, rd, lo, hi, n in present)
                       + SWITCH_BASIS + ". 경쟁을 넓히려면 이 조건이 꼭 필요한지 검토하세요.")
        h = peer.healthy
        if h is not None:
            parts = []
            if h.median_notice_days is not None:
                parts.append(f"공고기간 중앙값 {h.median_notice_days:g}일")
            for label, share in (("실적 금액 요건", h.experience_amount_requirement_share),
                                 ("지역 요건", h.region_requirement_share),
                                 ("인증 요건", h.certification_requirement_share),
                                 ("공동계약 불허", h.joint_contract_ban_share)):
                if share is not None:
                    parts.append(f"{label} {share * 100:.0f}%")
            out.append(f"[통계] 같은 유형에서 3곳 이상 참가해 낙찰된 사업 {h.projects}개의 조건: " + ", ".join(parts))
            if notice_days is not None and h.median_notice_days and notice_days < h.median_notice_days:
                out.append(f"[통계] 이 공고의 공고기간({notice_days}일)은 그 중앙값보다 짧습니다.")
    if ratio is not None and ratio >= EXPERIENCE_SIGNAL:
        out.append(f"[통계] 실적 금액 요건이 추정가격의 {ratio:.2f}배입니다. 유사 공고에서 이 조건이 있으면 유찰이 약 {EXPERIENCE_PP}%p 많았습니다"
                   "(유지관리 여부까지 같은 층, docs/ANALYSIS_PLAN.md 6차, docs/analysis/maintenance-2026-12-03.md).")
    if found and "brand_named" in found:
        out.append("[통계] 제안요청서·과업지시서에 특정 제품·모델 이름이 '동등 이상' 표시 없이 나옵니다. " + (
            f"유사 공고에서 이런 표기가 있으면 유찰이 약 {BRAND_PP:.1f}%p 많았습니다. " if BRAND_IS_SIGNAL
            else "유찰과의 연관은 통계로 뚜렷하지 않습니다. ") + "필요한 성능 기준으로 적고 동등 이상 제품을 허용하는지 검토하세요.")
    return out


def notice_signals(book: Any, docs: Any) -> list[str]:
    """데이터 신호(src/signals.py)와, 분석에서 쓴 공동계약 불허 탐지(JOINT-01 탐지식, 검증 여부와 무관)."""
    found = signals_from_docs(docs)
    # 12/6 꼬리물기 3차: '하도급 사전승인', '하도급을 허용'인 공고에 '하도급 불허'가 붙었다(분석 신호식이 넓다).
    # 안내에는 첨부 요약과 같은 검수한 탐지식으로 다시 확인된 것만 쓴다(통계 표는 그대로)
    if "subcontract_banned" in found:
        from src.facts import subcontract_ban
        from src.signals import _View

        view = _View(docs)
        if not any(subcontract_ban(c.text) for d in view.docs for c in view.clauses.get(d.doc_id, ())):
            found = [f for f in found if f != "subcontract_banned"]
    rule = next((r for r in book.rules if r.rule_id == "JOINT-01"), None)
    if rule is not None:
        view = _ClauseView(docs)
        kinds = rule.raw["doc_kinds"]
        clauses = [c for d in view.docs if d.doc_kind in kinds for c in view.clauses.get(d.doc_id, ())]
        if find_hits(rule, clauses):
            found = sorted({*found, "joint_banned"})
    return found


def opportunity_note(peer: s.PeerBaseline | None, market: s.MarketStatsOutput | None) -> str | None:
    """참여자 안내: 경쟁이 적은 시장은 실제 기회일 수 있다 (통계)."""
    average = market.avg_competitors if market and market.avg_competitors is not None else (peer.avg_participants if peer else None)
    if average is None or average >= 3:
        return None
    text = f"[기회·통계] 유사 공고는 평균 참가 {average}곳으로 경쟁이 적습니다"
    if peer is not None:
        text += f"(유찰 {round(peer.failed_rate * 100, 1):g}%)"
    return text + ". 자격요건을 갖췄다면 경쟁자가 적어 실제 기회일 수 있습니다."


def competition_note(market: s.MarketStatsOutput | None) -> str | None:
    if market is None or not market.switched_to_private:
        return None
    return (
        f"실제 경쟁은 등급보다 적었을 수 있음(경쟁입찰 뒤 수의계약으로 바뀐 사업 {market.switched_to_private}건"
        + (f", 사업 {market.failed_sample_size}개 중 {market.switched_to_private_ratio_pct}%)." if market.failed_sample_size
           else f", {market.switched_to_private_ratio_pct}%).")
    )


# ── 자격요건 비교 ──


def _norm(text: str) -> str:
    return re.sub(r"[\s\-]", "", text).upper()


def eligibility(
    requirements: list[s.RequirementItem], profile: s.CompanyProfile
) -> list[s.EligibilityItem]:
    out = []
    for req in requirements:
        company: Any = None
        status = "UNKNOWN"
        if req.kind == "experience_amount":
            company = profile.max_single_contract_krw
            if company is not None:
                status = "MET" if company >= req.value else "NOT_MET"
            label = f"단일 계약 실적 {format_krw(req.value)} 이상"
        elif req.kind == "certification":
            company = profile.certifications
            if company:
                status = "MET" if any(_norm(req.value) in _norm(c) for c in company) else "NOT_MET"
            label = f"인증: {req.value}"
        elif req.kind == "industry":
            company = profile.industry_codes
            if company:
                status = "MET" if str(req.value) in company else "NOT_MET"
            label = f"업종코드 {req.value}"
        elif req.kind == "region":
            company = profile.hq_region
            label = "지역 요건"
        else:
            label = req.kind
        advice = {
            "MET": "요건을 충족하는 것으로 보입니다. 증빙 서류를 확인하세요.",
            "UNKNOWN": "회사 정보가 없거나 자동으로 비교할 수 없습니다. 공고문에서 직접 확인하세요.",
        }.get(status, ELIGIBILITY_ADVICE.get(req.kind, "공고문에서 요건을 확인하세요."))
        if req.kind == "region":
            advice = ELIGIBILITY_ADVICE["region"]
        out.append(s.EligibilityItem(requirement=label, required=req.value,
                                     company_value=company, status=status, advice=advice))  # fmt: skip
    return out


# ── 요약 ──


def checklist(store: AuditStore, output: s.AuditOutput) -> list[s.ChecklistItem]:
    verified = {r.rule_id for r in store.book.rules if r.verified}
    found = {f.rule_id for f in output.findings}
    review = {r.rule_id for r in output.needs_review}
    items = []
    for name, rules in CHECKLIST:
        if rules & found:
            status = "FAIL"
        elif not rules or rules & review or not rules <= verified:
            status = "CHECK"  # 검증하지 않은 규칙은 걸린 것이 없어도 PASS 가 아니다
        else:
            status = "PASS"
        items.append(s.ChecklistItem(item=name, status=status))
    return items


def _short(text: str, n: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _counts(output: s.AuditOutput) -> str:
    by = Counter(f.category for f in output.findings)
    parts = [f"{CATEGORY_LABEL.get(k, k)} {v}건" for k, v in sorted(by.items())]
    return "확정 판정: " + ", ".join(parts) if parts else "확정 판정 없음"


def score_text(output: s.AuditOutput) -> str:
    if output.risk_score_0_to_100 is None:
        if output.confirmable_rules:
            return (f"위험 점수는 계산하지 않았습니다(검증을 마친 규칙 {output.confirmable_rules}개, "
                    "핵심 범주 3개 미만)")  # fmt: skip
        return "위험 점수는 계산하지 않았습니다(검증을 마친 규칙 없음)"
    return f"위험 점수 {output.risk_score_0_to_100}점({output.risk_level})"


def approval_summary(title: str, record: dict[str, Any] | None, output: s.AuditOutput) -> str:
    """결재용 요약 (§11.4, 고정 순서)."""
    if record:
        budget = record.get("presmptPrce")
        head = f"① 건명: {title} (공고번호 {record['bidNtceNo']}-{record['bidNtceOrd']}"
        head += f", 추정가격 {format_krw(int(float(budget)))})" if budget else ")"
    else:
        head = "① 건명: 공고 전 초안 문서"
    lines = [
        head,
        f"② 점검 결과: {score_text(output)}. {_counts(output)}, 확인 필요 {len(output.needs_review)}건",
    ]
    if output.findings:
        lines.append("③ 주요 수정 사항:")
        for n, f in enumerate(output.findings[:3], 1):
            cite = f"{f.citations[0].law_name} {f.citations[0].article_label}" if f.citations else ""
            lines.append(f"  {n}. {_short(f.quoted_clause)} → {_short(f.suggested_rewrite)} (참고 조문: {cite})")
    else:
        lines.append("③ 주요 수정 사항: 확정된 수정 사항 없음")
    lines.append("④ 유사 공고 이력: 아직 제공하지 않습니다(준비 중).")
    if output.findings:
        opinion = "수정 문구를 검토해 반영한 뒤 공고하는 것을 권고합니다."
    else:
        opinion = "확인 필요 항목을 담당자가 원문으로 확인한 뒤 공고 여부를 정하세요."
    lines += [f"⑤ 조치 의견: {opinion}", "⑥ 확인: 담당 ______  검토 ______  결재 ______",
              "※ 법률 자문이 아닌 참고 정보입니다."]  # fmt: skip
    return "\n".join(lines)


def copy_ready(output: s.AuditOutput) -> str:
    texts = list(dict.fromkeys(f.suggested_rewrite for f in output.findings))
    if not texts:
        return "(확정된 수정 문구 없음)"
    return "\n".join(f"{n}. {t}" for n, t in enumerate(texts, 1))


def flags(
    raw: list[s.AiFlagInput], output: s.AuditOutput
) -> tuple[list[s.AiFlag], list[s.ToolWarning]]:
    """인용 문구가 진단 결과에 있는 것만 남긴다 (§2.5)."""
    texts = [c.text for c in output.clauses_for_review] + [f.quoted_clause for f in output.findings]
    kept, dropped, refs = [], 0, False
    for flag in raw:
        if not any(flag.quoted_clause in t for t in texts):
            dropped += 1
            continue
        refs = refs or bool(flag.chunk_ids)
        kept.append(s.AiFlag(quoted_clause=flag.quoted_clause, concern=flag.concern, category=flag.category))
    warnings = []
    if dropped:
        message = f"인용 문구가 진단한 문서에 없어 AI 추정 플래그 {dropped}개를 뺐습니다."
        warnings.append(s.ToolWarning(code="AI_FLAG_DROPPED", message=message))
    if refs:
        warnings.append(s.ToolWarning(code="AI_FLAG_DROPPED", message=FLAG_REFS_REMOVED))
    return kept, warnings


MAX_BODY = 45_000  # 봉투(meta)를 더해도 50KB 를 넘지 않게 한다 (AT-53)
LONG_TEXT = 200


def _cut(text: str, n: int = LONG_TEXT) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def fit_size(brief: s.AgencyBrief | s.SmeBrief) -> tuple[s.AgencyBrief | s.SmeBrief, list[str]]:
    """응답이 너무 길면 덜 중요한 것부터 줄인다. 점수, 권고, 판정 행의 수는 바꾸지 않는다."""
    data = brief.model_dump(mode="json", by_alias=True)
    cut: list[str] = []
    if len(canonical(data)) <= MAX_BODY:
        return brief, cut
    for row in data.get("before_after_clause_table", []):
        row["before"], row["after"] = _cut(row["before"]), _cut(row["after"])
    for flag in data.get("ai_flags", []):
        flag["quoted_clause"] = _cut(flag["quoted_clause"])
    cut.append("수정 전후 문구와 AI 추정 문구를 200자로 줄임")
    if len(canonical(data)) > MAX_BODY:
        for row in data.get("before_after_clause_table", []):
            row["before"], row["after"] = _cut(row["before"], 60), _cut(row["after"], 60)
        cut.append("수정 전후 문구를 60자로 더 줄임")
    # 수정 전후 표는 요약이다. 전체 확정 판정은 Tool 3 에서 줄이지 않고 준다
    for name in ("risk_warnings", "ai_flags", "eligibility", "key_proposal_points", "before_after_clause_table"):
        before = len(data.get(name, []))
        while data.get(name) and len(canonical(data)) > MAX_BODY:
            data[name].pop()
        if name in data and len(data[name]) < before:
            note = " (전체 확정 판정은 Tool 3 에서 확인)" if name == "before_after_clause_table" else ""
            cut.append(f"{name} {before}개 중 {len(data[name])}개{note}")
    model = s.AgencyBrief if isinstance(brief, s.AgencyBrief) else s.SmeBrief
    return model.model_validate(data), cut


OPINION_TEMPLATE = (
    "[사전규격 의견]\n"
    "1. 대상 문구: {quote}\n"
    "2. 의견: 위 문구는 아래 조문의 기준을 넘을 소지가 있어 확인을 요청드립니다. "
    "예외 사유에 해당하는지는 발주기관에서 원문으로 확인해 주시기 바랍니다.\n"
    "3. 참고 조문: {law} {article} - \"{cite}\"\n"
    "4. 수정 제안: {rewrite}"
)


def opinion_draft(findings: list[s.Finding]) -> str | None:
    """사전규격 단계 공고의 HIGH 판정으로 의견등록 초안을 만든다 (SPEC §16.6). 없으면 None."""
    high = [f for f in findings if f.severity == "HIGH" and f.citations]
    if not high:
        return None
    parts = []
    for f in high[:3]:
        c = f.citations[0]
        parts.append(OPINION_TEMPLATE.format(quote=_cut(f.quoted_clause, 300), law=c.law_name, article=c.article_label,
                                             cite=_cut(c.quote, 200), rewrite=_cut(f.suggested_rewrite, 300)))  # fmt: skip
    return "\n\n".join(parts) + "\n\n※ 참고 정보이며 법률 자문이 아닙니다."


def check_words(data: Any, quoted: str = "") -> None:
    """응답 문장에 단정어가 없어야 한다 (AT-59). 인용한 공고 문구와 법령은 보지 않는다.

    quoted 는 문장 안에 그대로 들어간 공고명이다('불법 주정차 단속 시스템 유지관리' 같은 사업 이름). 그 부분은 빼고 본다."""
    skip = {"quoted_clause", "before", "citations", "requirement", "required", "value", "text",
            "company_value", "copy_ready_rewrites", "approval_summary", "pre_spec_opinion_draft"}  # fmt: skip
    if isinstance(data, dict):
        for key, value in data.items():
            if key not in skip:
                check_words(value, quoted)
    elif isinstance(data, list):
        for value in data:
            check_words(value, quoted)
    elif isinstance(data, str) and FORBIDDEN.search(data.replace(quoted, "") if quoted else data):
        raise ValueError(f"응답 문장에 단정어가 있습니다: {FORBIDDEN.search(data.replace(quoted, '') if quoted else data).group(0)}")


@dataclass
class Composed:
    """Tool 4 응답과 리포트가 함께 쓰는 계산 결과."""

    brief: s.AgencyBrief | s.SmeBrief
    audit: s.AuditOutput
    market: s.MarketStatsOutput | None
    prepared: Prepared


class BriefStore:
    def __init__(
        self,
        audits: AuditStore,
        market: MarketStore,
        signer: Signer | None = None,
        snapshot_id: str = "",
    ) -> None:
        self.audits, self.market = audits, market
        self.signer, self.snapshot_id = signer, snapshot_id
        self.baselines = Baselines()

    def run(self, params: s.BriefInput) -> tuple[s.AgencyBrief | s.SmeBrief | s.ToolError, list[s.ToolWarning]]:
        composed, warnings = self.compose(params)
        return (composed if isinstance(composed, s.ToolError) else composed.brief), warnings

    def _market(
        self, record: dict[str, Any] | None
    ) -> tuple[s.MarketStatsOutput | None, list[s.ToolWarning], dict[str, Any]]:
        if record is None:
            return None, [], {}
        code = record.get("dminsttCd") or record.get("ntceInsttCd")
        params = {"agency_code": code, "lookback_months": LOOKBACK_MONTHS}
        # 12/7: 모든 도구가 같은 기간(동결 기준일까지)으로 기관 통계를 센다(경쟁 전망과 같은 기준)
        stats, warnings = self.market.agency_stats(code, LOOKBACK_MONTHS)
        return (stats if stats.sample_size else None), warnings, params

    def compose(self, params: s.BriefInput) -> tuple[Composed | s.ToolError, list[s.ToolWarning]]:
        audit_params = s.AuditInput(
            notice_no=params.notice_no, doc_url_or_path=params.doc_url_or_path,
            budget_krw=params.budget_krw, duration_days=params.duration_days,
            law_regime=params.law_regime, contract_method=params.contract_method or "unknown",
        )  # fmt: skip
        prepared, warnings = self.audits.prepare(audit_params)
        if isinstance(prepared, s.ToolError):
            return prepared, warnings
        revised = params.assume_revised and params.user_role == "sme"
        if params.assume_revised and not revised:
            message = "assume_revised 는 중소기업용(sme)에서만 써서 무시했습니다."
            warnings.append(s.ToolWarning(code="UNKNOWN_FIELD_IGNORED", message=message))
        result = self.audits.revised(prepared)
        if isinstance(result, s.ToolError):
            return result, warnings
        before, after, revision = result
        output = before.output
        warnings += before.warnings
        if params.audit_id:
            message = "audit_id 캐시를 쓰지 않고 진단을 다시 계산했습니다(결과는 같습니다)."
            if params.audit_id != output.audit_id:
                message = f"입력한 audit_id 가 다시 계산한 진단({output.audit_id})과 달라 다시 계산한 결과를 썼습니다."
            warnings.append(s.ToolWarning(code="REF_MISS", message=message))
        market, market_warnings, market_input = self._market(prepared.record)
        warnings += market_warnings
        low = any(w.code == "LOW_SAMPLE" and "참가업체" in w.message for w in market_warnings)
        flagged, flag_warnings = flags(params.ai_flags, output)
        warnings += flag_warnings
        key = prepared.record and f"{prepared.record['bidNtceNo']}-{prepared.record['bidNtceOrd']}"
        common = {
            "$ref": f"Brief:{params.user_role}|{key or output.audit_id}|rev={int(revised)}",
            "report_url": self._report_url(params.user_role, key, revised),
            "trace": s.BriefTrace(notice_no=key, audit_id=output.audit_id, market_stats_input=market_input),
            "ai_flags": flagged,
            "peer_baseline": self.baselines.lookup(
                prepared.ctx.budget_krw, award_method(prepared.record or {}), prepared.ctx.agency_type,
                (prepared.record or {}).get("bidNtceNm")
            ) if prepared.record else None,
        }
        title = prepared.ctx.title or "공고 전 초안 문서"
        if params.user_role == "agency":
            brief = self._agency(common, title, prepared, output, market)
        else:
            brief = self._sme(common, params, prepared, before, after if revised else None,
                              revision if revised else None, market, low)  # fmt: skip
        check_words(brief.model_dump(mode="json", by_alias=True), prepared.ctx.title or "")
        brief, cut = fit_size(brief)
        if cut:
            message = "응답이 너무 길어 일부를 줄였습니다: " + ", ".join(cut)
            warnings.append(s.ToolWarning(code="RESPONSE_TRUNCATED", message=message))
        return Composed(brief, output, market, prepared), warnings

    def _report_url(self, role: str, notice: str | None, revised: bool) -> str | None:
        """공개 공고만 다시 만들 수 있는 링크를 준다. 초안이나 서명 키가 없으면 None."""
        if self.signer is None or notice is None:
            return None
        params = {"role": role, "notice": notice, "revised": str(int(revised)), "v": self.snapshot_id}
        return self.signer.url(params)

    def _agency(
        self, common: dict[str, Any], title: str, prepared: Prepared,
        output: s.AuditOutput, market: s.MarketStatsOutput | None,
    ) -> s.AgencyBrief:  # fmt: skip
        drivers = []
        if market:
            drivers.append(f"해당 기관의 최근 {LOOKBACK_MONTHS}개월 낙찰 {market.sample_size}건: 평균 참가 "
                           f"{market.avg_competitors}곳, 참가 1곳 비율 {market.single_bid_ratio_pct}%")  # fmt: skip
            if note := competition_note(market):
                drivers.append(note)
        else:
            drivers.append("비교할 낙찰 기록이 없어 경쟁도를 계산하지 않았습니다.")
        high = sum(f.severity == "HIGH" for f in output.findings)
        if high:
            drivers.append(f"참여를 줄일 수 있는 심각도 HIGH 판정 {high}건")
        found = notice_signals(self.audits.book, prepared.docs)
        if (prepared.record or {}).get("cntrctCnclsMthdNm") == "제한경쟁":
            found = sorted({*found, "restricted_competition"})
        drivers += agency_guidance(common.get("peer_baseline"), experience_ratio(output, prepared.ctx.budget_krw),
                                   prepared.ctx.notice_days, found)  # fmt: skip
        drivers.append(PARTIAL_DAY_NOTE)
        level = GRADE_LEVEL[market.market_health_grade] if market else None
        if level and high:
            level = "HIGH"
        summary = f"{title}: {score_text(output)}. {_counts(output)}, 확인 필요 {len(output.needs_review)}건."
        return s.AgencyBrief(
            **common,
            summary=summary,
            failure_risk_assessment=s.FailureRiskAssessment(
                level=level, expected_competitors=market.avg_competitors if market else None, drivers=drivers
            ),
            before_after_clause_table=[
                s.ClauseRewrite(rule_id=f.rule_id, category=f.category, before=f.quoted_clause,
                                after=f.suggested_rewrite, guideline_ref=f.guideline_ref)  # fmt: skip
                for f in output.findings
            ],
            pre_notice_checklist=checklist(self.audits, output),
            approval_summary=approval_summary(title, prepared.record, output),
            copy_ready_rewrites=copy_ready(output),
        )

    def _sme(
        self, common: dict[str, Any], params: s.BriefInput, prepared: Prepared,
        before: Presented, after: Presented | None, revision: Any,
        market: s.MarketStatsOutput | None, low: bool,
    ) -> s.SmeBrief:  # fmt: skip
        output = before.output
        items = eligibility(output.requirements, params.company_profile) if params.company_profile else []
        if params.company_profile:  # 첨부 공고문의 지역·중소기업 요건(12/5, src/eligibility_text.py)
            from src.eligibility_text import OTHER, docs_text, text_eligibility

            found = text_eligibility(docs_text(prepared.docs), params.company_profile, pasted=False)
            if any(f.requirement.startswith("본사") for f in found):
                items = [i for i in items if i.requirement != "지역 요건"]
            # 2차 점검: 엔진 '업종코드 1468'과 문구의 '업종 등록 1468'이 두 줄로 나왔다(미달 항목은 남긴다)
            items = [i for i in items if not (i.requirement.startswith("업종코드") and i.status != "NOT_MET" and any(
                f.requirement.startswith("업종 등록") and str(i.required) in str(f.required).split("·") for f in found))]
            items += found + [OTHER]
        unmet = any(i.status == "NOT_MET" for i in items)
        statistical = output.risk_score_0_to_100 is None
        ratio = experience_ratio(output, prepared.ctx.budget_krw)
        if statistical:
            fit, reasons, why_not = data_verdict(market, common.get("peer_baseline"), ratio, low, unmet,
                                                 notice_signals(self.audits.book, prepared.docs))  # fmt: skip
        else:
            fit, reasons, why_not = verdict(output.risk_score_0_to_100, market, low, output.findings, unmet)
        note = competition_note(market)
        if fit.recommendation:
            kind = "통계 기반 적합도" if statistical else "적합도"
            headline = f"{LABEL[fit.recommendation]}({fit.recommendation}): {kind} {fit.fit_score}점."
            headline += f" {note}" if note else ""
        else:
            headline = "판정하지 않음: " + (why_not or "")
        warnings = reasons + [f"[확정 · {CATEGORY_LABEL.get(f.category, f.category)} · 심각도 "
                              f"{SEVERITY_LABEL.get(f.severity, f.severity)}] {f.rule_id}: {_short(f.why_risky, 120)}"
                              for f in output.findings]  # fmt: skip
        if output.needs_review:
            warnings.append(f"확정되지 않은 확인 필요 항목 {len(output.needs_review)}건이 있습니다.")
        if note:
            warnings.append(note)
        warnings += [RATE_NOTE, PARTIAL_DAY_NOTE]
        if prepared.ctx.is_negotiation:
            warnings.append(NEGOTIATION_NOTE)
        points = [f"자격요건 확인: {i.requirement}" for i in items] or [
            f"자격요건 확인: {REQUIREMENT_LABEL.get(r.kind, r.kind)} ({_short(str(r.value), 40)})" for r in output.requirements
        ]
        if not params.company_profile:
            points.append("회사 정보(company_profile)를 주면 자격요건을 비교해 드립니다.")
        if opportunity := opportunity_note(common.get("peer_baseline"), market):
            points.insert(0, opportunity)
        if not points:
            points.append("공고문과 제안요청서의 자격요건과 평가기준을 확인하세요.")
        snapshots = {}
        if after is not None:
            if after.output.risk_score_0_to_100 is None:
                later, *_ = data_verdict(market, common.get("peer_baseline"),
                                         experience_ratio(after.output, prepared.ctx.budget_krw), low, unmet)  # fmt: skip
            else:
                later, *_ = verdict(after.output.risk_score_0_to_100, market, low, after.output.findings, unmet)
            snapshots = {"before": fit, "after": later}
            warnings.append(
                f"수정안 반영 가정: 해결됨 {', '.join(revision.resolved) or '없음'}, "
                f"남음 {', '.join(revision.remaining) or '없음'}, 새로 걸림 {', '.join(revision.new) or '없음'}. "
                + REVISION_NOTE
            )
        rate = market
        return s.SmeBrief(
            **common,
            headline=headline,
            recommendation=fit.recommendation,
            fit_score=fit.fit_score,
            score_note=why_not or (DATA_NOTE if statistical and fit.recommendation else None),
            eligibility=items,
            key_proposal_points=points,
            risk_warnings=warnings,
            bid_rate_reference=s.BidRateReference(
                band=rate.award_rate_iqr if rate else None,
                median=rate.median_award_rate_pct if rate else None,
                sample_size=rate.rate_sample_size if rate else 0,
                source_scope="agency",
            ),
            # 사전규격 단계 공고만 (본공고는 null). 지금 진단 자료는 본공고뿐이라 실제로는 아직 나오지 않는다
            pre_spec_opinion_draft=opinion_draft(output.findings) if prepared.record and
            str(prepared.record.get("bidNtceNo", "")).startswith("PS-") else None,
            **snapshots,
        )

