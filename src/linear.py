"""제출용 도구 4개 (12/2 KIM 결정): 공고 탐색 → 경쟁 전망 → 사전규격 선례·통계 신호 → 실행 패키지.

기존 도구의 계산을 그대로 쓰고 응답만 바꾼다. 법령 위반 점수나 GO/NO_GO 같은 판정 단어는 내지 않고,
관찰된 수치(표본 수 포함)와 과거 사례만 준다. 입력은 공고번호(notice_no) 또는 붙여 넣은 문구(clause_text)뿐이다.
"""

from __future__ import annotations

import gzip
import json
import re
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from src import schemas as s
from src.baselines import Baselines
from src.linear_models import (  # noqa: F401  (다른 곳에서 linear 로 불러 쓴다)
    AttachPassage, ContractRule, SimilarContracts, AgencyProfile, WinnerRow,
    ActionPack, ActionPackInput, ConditionBadge, MarketOutlook, MarketOutlookInput, Precedent, SpecPrecedents,
    NoticeInfo, SignalEvidence, SpecPrecedentsInput, TypeAcceptance,
)
from src.eligibility_text import OTHER as OTHER_ELIGIBILITY, judge_facts, text_eligibility
from src.engine.money import format_krw
from src.normalize import award_method, clean_text, notice_budget
from src.display import action_pack_text, agency_profile_lines, finish_display, join, notice_block, rank_text, spec_text, stats_basis_line, warning_line
from src.figures import chart_text, grade_table, grades, key_figures, overall, summary
from src.signals import SIGNALS, _BRAND_OK, brand_required, named_products
from src.review_candidates import candidates as review_candidates

ROOT = Path(__file__).resolve().parents[1]
SIGNAL_STATS = ROOT / "data/guidelines/signal_stats.json"
CONDITION_TABLE = ROOT / "data/guidelines/condition_table.json"
# 붙여 넣은 글에서 조건 순위의 어느 줄과 관련 있는지 찾는 낱말(조건 이름, 정규식)
RELATED_WORDS = (
    ("실적 금액 요건 있음", r"실적"),
    ("인증 요건 있음", r"(?<!확)인증(?!명)|ISMS|ISO|(?<![A-Za-z])GS(?![A-Za-z])"),  # 12/7: '직접생산확인증명서'의 '인증'은 아니다
    ("지역 요건 있음", r"소재지|지역\s*제한|지역\s*업체"),
    ("공동계약 불허 문구", r"공동\s*(수급|계약|도급).{0,20}(불허|불가|허용하지|않)"),
    ("공고기간 10일 이하", r"공고\s*기간|제출\s*기간|공고일로부터"),
    ("상주 근무 요구", r"상주"),
    ("하도급 불허", r"하도급"),
    ("투입 인력 경력 요구", r"경력|투입\s*인력[^.\n]{0,20}(?:자격|등급|기술자|이상)"),  # 12/7: '투입인력 중복참여 불가'는 경력 요건이 아니다
    ("업종 등록 2개 이상 요구", r"업종|직접생산"),
    ("정보통신공사업 등록 요구", r"정보통신공사업"),
    ("제한경쟁 (일반경쟁 대비)", r"제한\s*경쟁"),
)
# 첨부를 올리지 않은 공고용으로 미리 계산한 도구 3 결과 (scripts/build_notice_signals.py, 본문 없음)
NOTICE_SIGNALS = ROOT / "data/parsed/precedents/notice_signals.jsonl.gz"
# 같은 이유로 미리 계산한 도구 4 결과(회사 정보 없음, 조항 원문 없음; scripts/build_action_packs.py)
ACTION_PACKS = ROOT / "data/parsed/precedents/action_packs.jsonl.gz"
# 공고별 지역·중소기업 자격 요건(원문 없이 요건만, scripts/build_eligibility_facts.py, 12/5)
ELIGIBILITY_FACTS = ROOT / "data/parsed/precedents/eligibility_facts.json.gz"
PACK_NOTE = ("공고 첨부를 미리 읽어 계산한 결과라 회사 정보(company_profile)는 반영하지 않았습니다. 회사 기준으로 자격요건을 "
             "보려면 공고문의 자격 조항을 draft_text 로 붙여 넣고 company_profile 을 함께 넣습니다.")
# 12/7 꼬리물기 7차: 회사 정보를 넣었는데 '회사 정보 없이 계산'이라고 나와 입력이 반영됐는지 헷갈렸다(지역·기업 규모는 대조함)
PACK_NOTE_PROFILE = ("회사 정보는 첨부에서 읽어 둔 지역·기업 규모 요건과만 대조했습니다. 업종·실적·인증 같은 나머지 자격까지 회사 기준으로 "
                     "보려면 공고문의 자격 조항을 draft_text 로 붙여 넣고 company_profile 을 함께 넣습니다.")
DRAFT_NOTE = "붙여 넣은 초안 한 개만 보았습니다. 공고일을 알 수 없어 공고기간은 초안에 적힌 기간으로만 보았습니다."
PRECEDENTS_PENDING = "비슷한 과거 사전규격 이의 사례 색인이 이 서버에 없습니다."
PRECEDENTS_NOTE = ("AI·데이터·SW 사전규격에 업체가 낸 의견(2023-11~2026-11) 중 본문이 있는 것에서, 같은 유형 안에서 비슷한 문구를 찾았습니다. "
                   "업체·담당자는 가렸고, 수용 여부는 기관 답변 문구로 추정했습니다(분명한 사례를 먼저 보여 줌).")


# ── 계산 ──


_CORP_FORM = re.compile(r"주식회사|유한회사|합자회사|합명회사|사단법인|재단법인|\(\s*(?:주|유|사|재)\s*\)|㈜|㈔|㈕")


def company_key(name: str | None) -> str:
    """같은 업체를 묶는 열쇠: '(주)시스원'·'주식회사 시스원'·'㈜ 시스원' → '시스원'(12/6, 사업자번호를 가려서 이름으로 묶는다)."""
    return re.sub(r"[\s\W_]+", "", _CORP_FORM.sub("", name or "")).lower()


def _days_between(start: Any, end: Any) -> int | None:
    """'2026-11-20 10:00:00' 같은 두 시각 사이의 날 수(날짜만 본다)."""
    from datetime import date

    try:
        return (date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days
    except ValueError:
        return None


def load_stats(path: Path = SIGNAL_STATS) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {k: v for k, v in data.items() if v.get("signal")}


UNKNOWN_AGENCY = "해당 기관코드를 찾지 못했습니다. 공고 찾기(search_notices) 결과의 agency_code 를 넣거나 공고번호로 물어보세요."
PRE_SPEC = ("사전규격 번호입니다. 사전규격 단계의 조건 분석은 문서 조항이 필요합니다. 사전규격 문서의 자격·조건 조항을 "
            "clause_text(조건·이의) 또는 draft_text(의견서·점검표)로 붙여 넣거나, 본공고가 나온 뒤 본공고 번호로 물어보세요. "
            "경쟁 전망(get_market_outlook)은 사전규격 번호로도 볼 수 있습니다.")


def pre_spec_error(out: Any, notice: str | None) -> Any:
    if isinstance(out, s.ToolError) and out.code == "NOT_FOUND" and notice and notice.strip().upper().startswith("PS-"):
        return out.model_copy(update={"message": PRE_SPEC})
    return out


def notice_days_in(text: str) -> int | None:
    """초안의 공고기간(일). '공고일로부터 7일', '공고기간 … (15일)', '2027.1.5 ~ 2027.1.20' 을 읽는다."""
    import re
    from datetime import date

    for m in re.finditer(r"(공고일로부터|공고\s*기간|제출\s*기간)([^\n]{0,60})", text):
        tail = m[2]
        if d := re.search(r"(\d{1,2})\s*일(?![자])", re.sub(r"\d{4}[.\-/년]\s*\d{1,2}[.\-/월]\s*\d{1,2}일?", "", tail)):
            return int(d[1])
        days = re.findall(r"(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})", tail)
        if len(days) >= 2:
            try:
                a, b = (date(int(y), int(mo), int(dd)) for y, mo, dd in days[:2])
            except ValueError:
                continue
            if 0 < (b - a).days < 120:
                return (b - a).days
    return None


def interval(values: list[float], rate: bool) -> tuple[float, float]:
    """95% 구간. 비율(값이 0 또는 100)은 Wilson, 평균은 정규 근사. 결정적."""
    from math import sqrt
    from statistics import fmean, pstdev

    n, z = len(values), 1.96
    if rate:
        ph = sum(v > 0 for v in values) / n
        mid, half = (ph + z * z / (2 * n)) / (1 + z * z / n), z * sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        return round(100 * max(0.0, mid - half), 2), round(100 * min(1.0, mid + half), 2)
    m, half = fmean(values), z * pstdev(values) / sqrt(n)
    return round(max(0.0, m - half), 2), round(m + half, 2)


def maintenance_caveat(v: dict[str, Any]) -> str | None:
    """유지관리 사업 안에서만 본 구간이 0을 포함하면 붙이는 문장."""
    m = v.get("within_maintenance")
    if not m or not (m["ci_pp"][0] <= 0 <= m["ci_pp"][1]):
        return None
    return (f"다만 유지관리 사업 안에서만 보면 {m['risk_diff_pp']:+.1f}%p(95% 구간 {m['ci_pp'][0]:.1f}~{m['ci_pp'][1]:.1f}%p)로 "
            "구간이 0을 포함해, 유지관리 공고에서는 이 연관이 불확실합니다.")


def badges(stats: dict[str, dict[str, Any]], present: dict[str, bool | None],
           maintenance: bool | None = None, evidence: dict[str, list[dict[str, str]]] | None = None) -> list[ConditionBadge]:  # fmt: skip
    out = []
    for key in sorted(stats):
        v = stats[key]
        found = (evidence or {}).get(key, []) if present.get(key) else []
        out.append(ConditionBadge(key=key, label=v["label"], present=present.get(key), outcome=v["outcome"],
                                  with_n=v["with_n"], without_n=v["without_n"], risk_diff_pp=v["risk_diff_pp"],
                                  ci_pp=tuple(v["ci_pp"]), caveat=maintenance_caveat(v) if maintenance else None,
                                  evidence=[SignalEvidence(**e) for e in found]))  # fmt: skip
    return out


def with_brand_note(found: list[ConditionBadge], texts: list[str]) -> list[ConditionBadge]:
    """17차: '특정 제품·모델 표기 없음'인데 글에 제품 이름이 있으면 그 이름과 '없음'으로 센 까닭을 붙인다(src.signals.brand_mention_note)."""
    from src.signals import brand_mention_note

    out = []
    for b in found:
        if b.key == "brand_named" and b.present is False and (note := brand_mention_note(texts)):
            b = b.model_copy(update={"note": note})
        out.append(b)
    return out


def doc_texts(prepared: Any, kinds: tuple[str, ...] = ("rfp", "sow", "notice")) -> list[str]:
    """첨부 문서의 조항 글(제품 이름 안내용)."""
    if prepared is None or isinstance(prepared, s.ToolError) or not getattr(prepared, "docs", None):
        return []
    from src.signals import _View

    view = _View(prepared.docs)
    return [c.text for d in view.docs if d.doc_kind in kinds for c in view.clauses.get(d.doc_id, ())]


def ratio_evidence(output: Any, budget: int | None) -> list[dict[str, str]]:
    """실적 금액 비율을 어떤 값으로 계산했는지(가장 큰 실적 요건 ÷ 추정가격)."""
    values = [r.value for r in output.requirements if r.kind == "experience_amount" and isinstance(r.value, (int, float))]
    if not values or not budget:
        return []
    top = max(values)
    ratio = top / budget
    # 추정가격이 1원처럼 자리표시로 적힌 공고는 비율이 의미가 없어 값만 적는다
    calc = f"{ratio:.2f}배" if ratio < 1000 else "계산하지 않음(추정가격 값이 비정상적으로 작음)"
    return [{"doc_kind": "requirements", "matched": f"실적 {format_krw(int(top))}",
             "excerpt": f"실적 요건 {format_krw(int(top))} ÷ 추정가격 {format_krw(budget)} = {calc}"}]


def text_evidence(text: str, width: int = 30) -> dict[str, list[dict[str, str]]]:
    """붙여 넣은 글에서 특정 제품 표기를 잡은 곳."""
    from src.privacy import mask_text

    m = SIGNALS["brand_named"][0].search(text)
    if not m or not brand_required(text):
        return {}
    lo, hi = max(0, m.start() - width), min(len(text), m.end() + width)
    excerpt = ("…" if lo else "") + " ".join(text[lo:hi].split()) + ("…" if hi < len(text) else "")
    return {"brand_named": [{"doc_kind": "pasted", "matched": m.group(0), "excerpt": mask_text(excerpt)}]}


def load_notice_signals(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}
    rows = (json.loads(line) for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines() if line)
    return {r["notice_no"]: r for r in rows if "error" not in r}


def load_action_packs(path: Path | None) -> dict[str, bytes]:
    """공고번호 → 두 역할 결과(JSON)를 압축한 바이트. 전부 펼쳐 두면 메모리를 많이 써서 압축해 둔다."""
    if path is None or not path.exists():
        return {}
    out = {}
    # 한 줄씩 읽는다: 통째로 풀면 500MB 넘는 글이 한꺼번에 메모리에 올라 2GB 서버에서 멈춘다(12/4)
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            if line.strip():
                row = json.loads(line)
                if row["packs"]:
                    out[row["notice_no"]] = zlib.compress(json.dumps(row["packs"], ensure_ascii=False).encode("utf-8"))
    return out


def _method_label(rec: dict[str, Any]) -> str | None:
    from src.normalize import award_method, clean_text

    api, got = clean_text(rec.get("sucsfbidMthdNm")), award_method(rec)
    return (f"{got} (공고문에서 읽음)" if got != api else api) or None


# 3차 점검: '실적 요건을 두지 않는다', '지역 제한을 두지 않음', '실적 요건: 없음', '수행실적: 해당사항 없음'을 요건으로 읽었다.
# 금액이 함께 적힌 줄('실적 3억 원 이상(건수 제한은 없음)')은 요건이 있는 줄로 둔다
NEGATED = re.compile(r"(?:요건|제한|조건|자격|실적)\s*(?:은|는|이|을|를|:|：)?\s*(?:없음|없다|없습니다|없으며|두지\s*않|요구하지\s*않|미적용|해당\s*(?:사항\s*)?없|불필요)"
                     r"|없음\s*\)?\s*$")
_MONEY = re.compile(r"\d[\d,.]*\s*(?:억|천만|백만|만)\s*원?|\d[\d,]{4,}\s*원")


def negated(line: str) -> bool:
    return bool(NEGATED.search(line)) and not _MONEY.search(line)


def narrowing_notes(text: str, rows: list[Any] | None = None) -> list[str]:
    """붙여 넣은 초안에서 참여할 수 있는 업체를 줄이는 조건(자격 범위). 위반 판정이 아니다.

    12/6 기획서 대조: 맨 위에 '공동수급 불허 → 참여가 줄 수 있습니다'라고 단정하고, 같은 응답 통계는 '보정 뒤 뚜렷하지 않음'이라
    서로 어긋났다. 자격 범위가 좁아진다는 사실만 말하고, 같은 조건의 과거 유찰 통계를 같은 줄에 붙인다."""
    from src.facts import _CONSORTIUM_NO, _REGION, _REGION_CLAUSE, subcontract_ban

    lines = [" ".join(t.split()) for t in text.split("\n") if t.strip()]
    notes = []
    region = any((_REGION_CLAUSE.search(t) or re.search(r"지역\s*제한|관내\s*업체|소재한\s*(?:업체|자)", t)) and not negated(t) for t in lines)
    local_exp = any(re.search(r"실적", t) and _REGION.search(t) for t in lines)
    by_name = {r.name: r for r in rows or []}

    def stat(name: str) -> str:
        r = by_name.get(name)
        if r is None:
            return ""
        if r.clear:
            return f" (과거 통계: 이 조건이 있을 때 유찰 {r.value:+g}%p, 뚜렷함. 연관이며 원인은 아님)"
        return (f" (과거 통계로는 유찰 차이가 뚜렷하지 않음: {r.value:+g}%p [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}]. "
                "자격 범위가 좁아진다는 뜻이고, 유찰이 늘었다는 통계는 아님)")

    if region:
        notes.append("지역 제한: 본점이 그 지역에 있는 업체만 참여할 수 있어 참여 가능 업체 범위가 좁아집니다."
                     + (" 같은 지역 기관 실적까지 요구하면 더 좁아집니다." if local_exp else "") + stat("지역 요건 있음"))
    no_joint = any(_CONSORTIUM_NO.search(t) for t in lines)
    no_sub = any(subcontract_ban(t) for t in lines)
    if no_joint or no_sub:
        which = "공동수급·하도급" if no_joint and no_sub else ("공동수급" if no_joint else "하도급")
        notes.append(f"{which} 불허: 모든 과업을 혼자 수행할 수 있는 업체만 자격이 되어 참여 가능 업체 범위가 좁아집니다. 과업이 여러 분야면 특히 그렇습니다."
                     + stat("공동계약 불허 문구" if no_joint else "하도급 불허"))
    if any(re.search(r"실적", t) and re.search(r"참가\s*자격|자격\s*요건|입찰\s*참가|이상인\s*(?:자|업체)", t) and not negated(t) for t in lines):
        notes.append("수행 실적을 참가 자격으로 걸면 실적이 없는 신규 업체는 자격이 되지 않습니다. 실적은 평가 항목(정량 점수)으로 옮기는 방법도 있습니다."
                     + stat("실적 금액 요건 있음"))
    return notes


def _yn(value: Any) -> bool | None:
    return {"Y": True, "N": False}.get((value or "").strip().upper())


def _draft_experience(output: s.AuditOutput, text: str) -> s.AuditOutput:
    """초안이 '참가자격: … 실적 3억원 이상'처럼 한 줄로 적혀 조항으로 안 나뉘면 실적 금액을 문장에서 읽는다(12/5 질문 은행 #22).

    초안에만 쓴다. 공고 첨부(미리 만든 결과)는 바꾸지 않는다.
    """
    from src.engine.rule_engine import required_amount

    if any(r.kind == "experience_amount" for r in output.requirements):
        return output
    best = None
    for sentence in re.split(r"(?<=[.。\n])", text):
        if "자격" in sentence or "실적" in sentence:
            amount = required_amount(sentence)
            if amount and (best is None or amount.krw > best):
                best = amount.krw
    if best is None:
        return output
    item = s.RequirementItem(kind="experience_amount", value=best)
    return output.model_copy(update={"requirements": [*output.requirements, item]})


def _record_fields(rec: dict[str, Any]) -> dict[str, Any]:
    """공고 원자료 칸(12/4 스냅샷 보강). 값이 없으면 칸을 비운다."""
    from src.normalize import clean_text, parse_krw

    def rate(value: Any) -> float | None:
        try:
            return round(float(str(value).strip()), 3) if str(value or "").strip() else None
        except ValueError:
            return None

    tech, price = rate(rec.get("techAbltEvlRt")), rate(rec.get("bidPrceEvlRt"))
    url = (rec.get("bidNtceDtlUrl") or rec.get("bidNtceUrl") or "").strip()
    return {
        "open_date": (rec.get("opengDt") or "").strip() or None,
        # 블라인드 시험: 답에서 마감 시각·일반/제한경쟁·변경공고가 자주 빠졌다
        "competition": clean_text(rec.get("cntrctCnclsMthdNm")) or None,
        # 블라인드 4차 Q32·Q43: 적격심사·최저가 같은 낙찰 방법을 답이 빠뜨렸다
        "award_method": (clean_text(rec.get("sucsfbidMthdNm")) or "").split("-")[0].strip() or None,
        "notice_kind": clean_text(rec.get("ntceKindNm")) or None,
        "urgent": (rec.get("bidNtceNm") or "").find("긴급") >= 0 or None,
        "consortium": clean_text(rec.get("cmmnSpldmdMethdNm")) or None,
        "industry_limited": _yn(rec.get("indstrytyLmtYn")),
        "participation_limited": _yn(rec.get("bidPrtcptLmtYn")),
        "tech_price_ratio": f"{tech:g} : {price:g}" if tech and price else None,
        "lower_limit_rate_pct": rate(rec.get("sucsfbidLwltRate")) or None,
        "assigned_budget_krw": parse_krw(rec.get("asignBdgtAmt")),
        "detail_url": url if url.startswith("https://") or url.startswith("http://") else None,
    }


# '실적 금액이 추정가격의 1/3 이상', '추정가격 대비 50% 이상', '추정가격의 0.5배 이상' (12/5 품질 시험 O01·O08)
_STATED = re.compile(r"추정\s*가격\s*(?:의|대비)?\s*(?:(\d+)\s*/\s*(\d+)|(\d+(?:\.\d+)?)\s*%|(\d+(?:\.\d+)?)\s*배|(\d)\s*분의\s*(\d))\s*(?:이상|以上)")


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.。\n])", text)


def stated_ratio(text: str) -> float | None:
    """실적 문장에 비율로 적힌 실적 금액 요건(추정가격 대비). 없으면 None. 여럿이면 가장 큰 값."""
    found = []
    for sent in _sentences(text or ""):
        if "실적" not in sent:
            continue
        for m in _STATED.finditer(sent):
            a, b, pct, times, den, num = m.groups()
            if a and b and int(b):
                found.append(int(a) / int(b))
            elif pct:
                found.append(float(pct) / 100)
            elif times:
                found.append(float(times))
            elif den and num and int(den):
                found.append(int(num) / int(den))
    return max(found) if found else None


def amount_ratio(text: str) -> float | None:
    """12/8 16차: 문구에 '실적 1억원'과 '추정가격 1.8억원'이 함께 있어도 1/3 조건을 '알 수 없음'으로 두었다. 둘 다 있으면 나눈다.
    3차 점검: 한 문장에 두 금액이 같이 있으면 예산 금액을 실적 금액으로 골랐고, 배정예산(부가세 포함)을 추정가격처럼 나눴고,
    평가 배점 문장('실적 1억원 이상 5점')도 요건으로 셌다. 실적 낱말 뒤의 첫 금액 중 예산 낱말 바로 뒤가 아닌 것만 쓰고,
    예산 낱말이 추정가격이 아니면 부가세를 뺀 값(10/11)으로 나눈다."""
    from src.engine.money import _BUDGET_WORD, budget_from_text, find_money

    body = text or ""
    budget = budget_from_text(body)
    if not budget:
        return None
    word = next((m.group(0) for m in _BUDGET_WORD.finditer(body) if (f := find_money(body[m.end():m.end() + 30])) and f[0].start <= 2), "")
    if not re.match(r"추정\s*가격", word):
        budget = budget * 10 // 11
    for sent in _sentences(body):
        if "실적" not in sent or re.search(r"배점|\d\s*점(?![검수])|평가\s*항목|가점|감점", sent):
            continue
        spans = [(m.end(), m.end() + 30) for m in _BUDGET_WORD.finditer(sent)]
        start = sent.index("실적")
        for money in find_money(sent):
            if money.start < start or any(a <= money.start <= a + 2 for a, _ in spans):
                continue
            return money.krw / budget
    return None


def stated_evidence(text: str) -> list[dict[str, str]]:
    ratio = stated_ratio(text)
    if ratio is None:
        if (calc := amount_ratio(text)) is not None:
            return [{"doc_kind": "requirements", "matched": "실적 금액", "excerpt": f"글에 적힌 실적 금액 ÷ 추정가격 = {calc:.2f}배"}]
        return []
    m = next(m for sent in _sentences(text) if "실적" in sent for m in _STATED.finditer(sent))
    return [{"doc_kind": "requirements", "matched": m.group(0), "excerpt": f"글에 적힌 실적 금액 비율 {ratio:.2f}배"}]


def text_present(text: str) -> dict[str, bool | None]:
    """붙여 넣은 문구만으로 알 수 있는 조건. 실적 금액 비율은 글에 비율로 적혀 있을 때만 안다(아니면 None)."""
    rx = SIGNALS["brand_named"][0]
    ratio = stated_ratio(text)
    if ratio is None:
        ratio = amount_ratio(text)
    return {"brand_named": brand_required(text),
            "experience_one_third": None if ratio is None else ratio >= 1 / 3}


# 신호 배지 줄(구간·건수 포함)과 같은 내용을 말하는 발주자 안내 줄 (같은 숫자를 두 번 말하지 않는다, 12/3)
_BADGE_LINES = {"experience_one_third": "[통계] 실적 금액 요건이", "brand_named": "[통계] 제안요청서·과업지시서에 특정 제품"}


def guidance_lines(drivers: list[str], shown: list[ConditionBadge]) -> list[str]:
    """발주자 안내 중 통계 줄만. 유사 공고 줄과, 배지로 이미 말한 조건의 줄은 뺀다."""
    skip = ("[통계] 유사 공고(", *(_BADGE_LINES[b.key] for b in shown if b.key in _BADGE_LINES))
    return [d for d in drivers if d.startswith("[통계]") and not d.startswith(skip)]


NO_ATTACH_TEXT = "이 서버에는 첨부 본문이 없어 구절을 찾지 못했습니다. 세부 내용은 나라장터 공고 원문에서 확인하세요."


def scale_apart(budget: int | None, profile: Any) -> bool:
    """본 공고 금액이 해당 기관 공고 추정가격 중앙값의 10배를 넘거나 1/10 아래면 True(12/7 꼬리물기 6차)."""
    q = getattr(profile, "budget_quartiles_krw", None) or []
    if not budget or len(q) < 2 or not q[1]:
        return False
    return budget > q[1] * 10 or budget * 10 < q[1]


def local_nego_days(p: ActionPackInput, text: str) -> int | None:
    """초안이 지자체 협상계약이면 법정 공고기간(지방계약법 시행령 제35조제5항: 1억 미만 10일, 10억 미만 20일, 그 이상 40일).

    국가계약은 기준이 달라 여기서 판단하지 않는다(None). 예산을 모르면 None.
    """
    from src.contract_guide import regime_of
    from src.engine.money import budget_from_text, parse_money

    if not text or regime_of(p.agency_type, text) != "local":
        return None
    if not (p.contract_method == "negotiation" or re.search(r"협상에\s*의한\s*계약|협상\s*계약", text)):
        return None
    budget = p.budget_krw or budget_from_text(text) or parse_money(text)
    if not budget:
        return None
    return 10 if budget < 100_000_000 else 20 if budget < 1_000_000_000 else 40


def ignored_warnings(p: SpecPrecedentsInput | ActionPackInput) -> list[s.ToolWarning]:
    """함께 들어왔지만 쓰지 않은 입력을 알린다(붙여 넣은 문구·초안이 공고번호보다 먼저, 12/3)."""
    if not p._ignored:
        return []
    return [s.ToolWarning(code="INPUT_IGNORED",
                          message=f"함께 넣은 {', '.join(p._ignored)} 는 쓰지 않았습니다. 붙여 넣은 글이 있으면 그 글로 답하고, "
                                  "공고번호로 답할 때 예산·낙찰방법·기관 유형은 공고 정보에서 읽습니다.")]




_CATALOG_TITLE = re.compile(r"^\s*(?:디지털|클라우드\s*융합)\s*서비스\s*[_\-]|카탈로그\s*(?:등록|구매\s*등록)")


def non_competitive(record: dict[str, Any] | None) -> str | None:
    """경쟁 입찰이 아닌 공고면 그 까닭(수의계약, 카탈로그 등록), 아니면 None."""
    if not record:
        return None
    if _CATALOG_TITLE.search(clean_text(record.get("bidNtceNm")) or ""):
        return "카탈로그 등록 공고(실제 발주가 아니라 등록·한도액)"
    method = clean_text(record.get("cntrctCnclsMthdNm")) or ""
    if "수의" in method:
        return f"수의계약({method})"
    return None

def outlook_size(market: Any, peer: Any) -> int:
    """전망의 표본 수. 12/8 4차 점검: 유사 공고 사업 수와 기관 낙찰 건수를 더해 단위가 다른 두 수를 합쳤다.
    기관 값이 있으면 기관의 결과 아는 사업 수(유찰률 분모), 없으면 유사 공고 사업 수 하나만 쓴다."""
    if market is not None:
        return int(market.failed_sample_size or market.sample_size or 0)
    return int(peer.projects) if peer is not None else 0

class LinearTools:
    """RealTools 의 부품(공고, 진단, 시장, 이력, 브리프)을 받아 제출용 도구 4개를 만든다."""

    def __init__(self, audits: Any, market_tool: Any, history: Any, briefs: Any,
                 signals_path: Path | None = NOTICE_SIGNALS, packs_path: Path | None = ACTION_PACKS) -> None:  # fmt: skip
        self.audits, self.market_tool, self.history, self.briefs = audits, market_tool, history, briefs
        self.baselines = Baselines()
        self.stats = load_stats()
        from src.precedents import PrecedentIndex

        self.precedent_index = PrecedentIndex.load()
        self.stored = load_notice_signals(signals_path)
        self.stored_packs = load_action_packs(packs_path)
        self.eligibility_facts = json.loads(gzip.decompress(ELIGIBILITY_FACTS.read_bytes())) if ELIGIBILITY_FACTS.exists() else {}

    def _without_docs(self, notice: str) -> str | None:
        """첨부가 서버에 없는 공고면 공고번호-차수. 첨부가 있으면 None(직접 계산)."""
        found, _ = self.audits._find(notice)
        return None if found is None or found in self.audits.bundles else found

    def _stored(self, notice: str) -> dict[str, Any] | None:
        """첨부가 서버에 없는 공고의 미리 계산한 결과."""
        found = self._without_docs(notice) if self.stored else None
        return self.stored.get(found) if found else None

    def _stored_eligibility(self, pack: ActionPack, p: ActionPackInput) -> ActionPack:
        """미리 계산한 결과(회사 정보 없이 만듦)에 첨부 공고문에서 읽어 둔 지역·중소기업 요건 판정을 붙인다(12/5)."""
        if p.user_role != "sme" or not p.company_profile:
            return pack
        facts = self.eligibility_facts.get(self._without_docs(p.notice_no) or "")
        items = judge_facts(facts, p.company_profile) + [OTHER_ELIGIBILITY]
        return pack.model_copy(update={"eligibility": [*pack.eligibility, *items]})

    def _stored_pack(self, notice: str, role: str) -> ActionPack | None:
        found = self._without_docs(notice) if self.stored_packs else None
        blob = self.stored_packs.get(found) if found else None
        pack = json.loads(zlib.decompress(blob)).get(role) if blob else None
        return ActionPack.model_validate(pack) if pack else None

    def _prepared(self, notice: str) -> Any:
        prepared, _ = self.audits.prepare(s.AuditInput(notice_no=notice))
        return prepared

    def _record(self, notice: str) -> tuple[dict[str, Any], Any] | s.ToolError:
        """(공고 목록의 값, 공고 조건). 첨부가 없어도 된다(경쟁 전망은 목록 값만 쓴다)."""
        from src.engine.notice_context import from_record

        found, _ = self.audits._find(notice)
        if found is None:
            return s.ToolError(code="NOT_FOUND", message=s.NOTICE_NOT_FOUND)
        record = self.audits.records[found]
        return record, from_record(record)

    def _maintenance(self, notice: str) -> bool | None:
        """공고 목록의 제목·분류로 본 유지관리 여부. 알 수 없으면 None."""
        try:
            found = self._record(notice)
        except (KeyError, TypeError):
            return None
        return None if isinstance(found, s.ToolError) else found[1].is_maintenance

    def _notice_present(self, notice: str) -> tuple[dict[str, bool | None], Any, Any]:
        from src.briefs import experience_ratio, notice_signals

        prepared = self._prepared(notice)
        if isinstance(prepared, s.ToolError):
            stored = self._stored(notice)
            return (dict(stored["present"]), None, None) if stored else ({}, prepared, None)
        output, _ = self.audits.run(s.AuditInput(notice_no=notice))
        if isinstance(output, s.ToolError):
            return {}, output, prepared
        found = notice_signals(self.audits.book, prepared.docs)
        ratio = experience_ratio(output, prepared.ctx.budget_krw)
        present = {"brand_named": "brand_named" in found,
                   "experience_one_third": None if ratio is None and prepared.ctx.budget_krw is None else bool(ratio and ratio >= 1 / 3)}
        return present, output, prepared

    def _notice_evidence(self, notice: str, output: Any, prepared: Any) -> dict[str, list[dict[str, str]]]:
        """조건을 잡은 근거. 첨부가 없으면 미리 계산한 근거를 쓴다."""
        from src.signals import evidence_from_docs

        if prepared is None or isinstance(prepared, s.ToolError) or output is None or isinstance(output, s.ToolError):
            stored = self._stored(notice)
            return dict(stored.get("evidence") or {}) if stored else {}
        found = evidence_from_docs(prepared.docs)
        return {"brand_named": found.get("brand_named", []),
                "experience_one_third": ratio_evidence(output, prepared.ctx.budget_krw)}

    def _notice_info(self, notice: str | None) -> NoticeInfo | None:
        """공고 목록의 기본 정보(공고명·기관·마감일 등)."""
        from src.normalize import clean_text, parse_krw

        if not notice:
            return None
        try:
            found = self._record(notice)
        except (KeyError, TypeError):
            return None
        if isinstance(found, s.ToolError):
            return None
        rec, ctx = found
        prefix = "dminstt" if rec.get("dminsttCd") else "ntceInstt"
        before = rec.get("befBidBbancNo")
        rounds = self._past_rounds(rec, ctx.notice_no)
        return NoticeInfo(notice_no=ctx.notice_no, title=ctx.title, agency_name=clean_text(rec.get(f"{prefix}Nm")) or None,
                          agency_type=ctx.agency_type, notice_agency_name=clean_text(rec.get("ntceInsttNm")) or None,
                          notice_date=(rec.get("bidNtceDt") or "")[:10] or None, close_date=rec.get("bidClseDt") or None,
                          budget_krw=notice_budget(rec), contract_method=_method_label(rec),
                          reissue_of=before or self._same_project_before(rounds), **self._attachment(ctx.notice_no, rec, ctx.title),
                          **self._result(ctx.notice_no), **_record_fields(rec),
                          changes=self._changes(rec), past_rounds=rounds,
                          pre_spec=self._pre_spec(rec), notice_days=_days_between(rec.get("bidNtceDt"), rec.get("bidClseDt")))  # fmt: skip

    _CHANGE_FIELDS = (("bidNtceNm", "공고명"), ("bidClseDt", "입찰 마감"), ("opengDt", "개찰"),
                      ("asignBdgtAmt", "배정예산"), ("presmptPrce", "추정가격"))

    def _changes(self, rec: dict[str, Any]) -> list[str]:
        """블라인드 시험 Q17·Q60: 변경공고로 제목·마감이 바뀐 것을 답이 놓쳤다. 같은 공고번호의 앞 차수와 비교한다."""
        from src.normalize import clean_text

        if getattr(self, "_orders", None) is None:
            from collections import defaultdict

            index: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in (getattr(self.audits, "records", None) or {}).values():
                index[r.get("bidNtceNo")].append(r)
            self._orders = index
        orders = sorted(self._orders.get(rec.get("bidNtceNo"), []), key=lambda r: r.get("bidNtceOrd") or "")
        out: list[str] = []
        for before, after in zip(orders, orders[1:]):
            for field, label in self._CHANGE_FIELDS:
                a, b = clean_text(before.get(field)) or "", clean_text(after.get(field)) or ""
                if a and b and a != b:
                    if field in ("asignBdgtAmt", "presmptPrce"):
                        try:
                            a, b = f"{int(float(a)):,}원", f"{int(float(b)):,}원"
                        except ValueError:
                            pass
                    elif field != "bidNtceNm":
                        a, b = a[:16], b[:16]
                    out.append(f"{label} {a} → {b}({after.get('bidNtceOrd')}차)")
        return out[:6]

    _ROUND_NOISE = re.compile(r"\([^)]*\d[^)]*\)|\[[^\]]*\]|(?:20)?\d{2}\s*~\s*(?:20)?\d{2}\s*년?도?|(?:20)?\d{2}\s*년도?|20\d{2}|"
                              r"제?\s*\d+\s*차(?:년도)?|재공고|긴급|변경")

    @classmethod
    def round_key(cls, title: str) -> str:
        """연도·차수·괄호 표기를 뺀 사업명(띄어쓰기·문장부호 무시). 같은 사업의 다른 회차를 묶는다."""
        # 21차 X083: '2025 재정정보보호 통합컨설팅 사업'을 '2026 재정정보보호 통합컨설팅'의 지난 회차로 찾지 못했다. 끝의 사업·용역은 무시한다
        return re.sub(r"(?:사업|용역)+$", "", re.sub(r"[\W_]+", "", cls._ROUND_NOISE.sub("", title or "")))

    _GENERIC = re.compile(r"서울특별시|서울시|광역시|특별자치[시도]|시스템|유지\s*관리|유지\s*보수|운영|위탁|용역|사업|구축|고도화|개발|도입|서비스|통합|기반|및")
    _WORK = (("유지관리", "유지보수", "운영", "위탁"), ("구축", "개발", "고도화", "도입"))

    _KIND = re.compile(r"감리|ISMP|ISP|컨설팅|평가|조사|진단|감사|교육|콘텐츠|견적")

    @classmethod
    def _core(cls, key: str, rec: dict[str, Any]) -> str:
        """일반 낱말과 그 공고의 기관명(수요·공고 기관)을 뺀 핵심 사업명."""
        for name in (rec.get("dminsttNm"), rec.get("ntceInsttNm")):
            name = re.sub(r"\s", "", name or "")
            if len(name) >= 2:
                key = key.replace(name, "")
                short = re.sub(r"(?:특별시|광역시|특별자치시)$", "시", name)
                if short != name:
                    key = key.replace(short, "")
        return cls._GENERIC.sub("", key)

    @classmethod
    def _work(cls, key: str) -> int | None:
        hits = [i for i, words in enumerate(cls._WORK) if any(w in key for w in words)]
        return hits[0] if len(hits) == 1 else None

    _TAG_NOISE = re.compile(r"재공고|긴급|변경|정정|취소|\d+\s*(?:차|단계|년도?|회차)|20\d\d|[^가-힣A-Za-z]")

    @classmethod
    def _tag(cls, title: str | None) -> str:
        """12/7 꼬리물기 11차: '클라우드 네이티브 전환사업(1차)'의 지난 회차로 '…전환사업(국토지리정보원_2단계)'을 붙였다.
        괄호 안의 사업 구분 이름(차수·재공고 표기는 뺌)이 다르면 다른 사업이다."""
        return "".join(cls._TAG_NOISE.sub("", m) for m in re.findall(r"[(\[]([^)\]]*)[)\]]", title or ""))

    @classmethod
    def _year(cls, title: str) -> str | None:
        """공고명에 적힌 사업 연도('2027년', '27년', ''27') → '2027'."""
        # 12/8 4차 점검: 'Windows Server 2022'처럼 '년'이 없는 네 자리 숫자를 연도로 읽었다. '년'이 붙은 것만 본다
        m = re.search(r"(?<![\d~∼-])(20\d{2})\s*년|(?<![\d.~∼-])[’'‘]?(\d{2})\s*년", title)
        if not m:
            return None
        return m.group(1) or f"20{m.group(2)}"

    @classmethod
    def similar_rounds(cls, rec: dict[str, Any], rows: list[tuple[str, dict[str, Any]]], earlier: Any) -> list[dict[str, Any]]:
        """같은 기관이 앞서 낸, 핵심 이름이 거의 같은 공고(이름만 조금 다른 지난 회차 후보). 3년 안.

        조건: 일의 종류(유지관리·운영 / 구축·개발)와 감리·컨설팅 같은 성격 낱말이 같고, 짧은 쪽 핵심 이름의 두 글자 묶음
        80% 이상이 겹치며(다이스 0.4 이상), 추정가격 차이가 2.5배 안. 12/6 전수 표본에서 감리↔구축, 기관명만 겹치는 공고를 걸렀다.
        """
        from src.normalize import parse_krw

        key = cls.round_key(rec.get("bidNtceNm") or "")
        core, work, kind = cls._core(key, rec), cls._work(key), set(cls._KIND.findall(key))
        day = (rec.get("bidNtceDt") or "")[:10]
        if len(core) < 2 or work is None or not day[:4].isdigit():
            return []
        grams = {core[i:i + 2] for i in range(len(core) - 1)}
        start, budget = f"{int(day[:4]) - 3}{day[4:]}", notice_budget(rec)
        out = []
        year = cls._year(rec.get("bidNtceNm") or "")
        for k, r in rows:
            # 17차 X021: '27년 규제정보시스템 운영'을 같은 해 '27년 … AI' 공고의 지난 회차로 이었다. 같은 연도를 단 다른 이름은 동시 진행 사업이다
            if year and cls._year(r.get("bidNtceNm") or "") == year:
                continue
            if k == key or not earlier(r) or (r.get("bidNtceDt") or "")[:10] < start or cls._work(k) != work or set(cls._KIND.findall(k)) != kind:
                continue
            c = cls._core(k, r)
            if len(c) < 2 or cls._tag(r.get("bidNtceNm")) != cls._tag(rec.get("bidNtceNm")):
                continue
            g = {c[i:i + 2] for i in range(len(c) - 1)}
            both = len(grams & g)
            if both / min(len(grams), len(g)) < 0.8 or 2 * both / (len(grams) + len(g)) < 0.4:
                continue
            before = notice_budget(r)
            if budget and before and not 0.4 <= budget / before <= 2.5:
                continue
            out.append(r)
        return out

    def _project_key(self, base_no: str | None) -> str | None:
        """공고번호(차수 없이) → 사업 키(스냅샷 notice_group, 모든 도구가 같은 묶음을 쓴다)."""
        if not base_no or not self.market_tool:
            return None
        if getattr(self, "_projects", None) is None:
            self._projects = {r["notice_no"].rsplit("-", 1)[0]: r["notice_group"] for r in self.market_tool.db.rows(
                "SELECT notice_no, notice_group FROM v_notice WHERE stage = 'bid'")}
        return self._projects.get(base_no)

    def _brand_texts(self, notice: str, prepared: Any) -> list[str]:
        """제품 이름 안내용 첨부 글. 원본 첨부가 없는 서버(VM)에서는 가린 첨부 본문 DB 에서 읽는다(12/8 4차 점검)."""
        texts = doc_texts(prepared)
        if texts or getattr(self, "attach_text", None) is None:
            return texts
        try:
            return [body for kind, _, body in self.attach_text.docs(notice) if kind in ("rfp", "sow", "notice")]
        except Exception:  # 본문 DB 읽기 실패: 안내 없이 둔다
            return []

    @staticmethod
    def _same_project_before(rounds: list[dict[str, Any]]) -> str | None:
        """17차: 나라장터 이전 공고번호 칸이 비었어도 같은 사업(재공고 묶음)의 앞 공고가 있으면 그 번호(재공고 이력 줄과 같은 값).
        낙찰로 끝난 앞 공고는 재공고의 원공고가 아니므로 쓰지 않는다(4차 점검: 병렬 사업 오연결 방지)."""
        same = [r for r in rounds if r.get("same_project") and r.get("result") != "awarded"]
        return same[0]["notice_no"] if same else None

    def _past_rounds(self, rec: dict[str, Any], notice: str) -> list[dict[str, Any]]:
        """같은 기관이 같은 사업명으로 앞서 낸 공고(재공고 포함)와 그 결과. 최근 것부터 6건."""
        from src.normalize import clean_text, parse_krw

        if getattr(self, "_rounds", None) is None:
            from collections import defaultdict

            latest: dict[str, dict[str, Any]] = {}
            for r in (getattr(self.audits, "records", None) or {}).values():
                no = r.get("bidNtceNo")
                if no and (no not in latest or (r.get("bidNtceOrd") or "") > (latest[no].get("bidNtceOrd") or "")):
                    latest[no] = r
            index: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for r in latest.values():
                key = self.round_key(clean_text(r.get("bidNtceNm")) or "")
                agency = r.get("dminsttCd") or r.get("ntceInsttCd")
                if len(key) >= 6 and agency and r.get("ntceKindNm") != "취소공고":
                    index[(agency, key)].append(r)
            self._rounds = index
            by_agency: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
            for (ag, k), rows in index.items():
                by_agency[ag].extend((k, r) for r in rows)
            self._rounds_by_agency = by_agency
        key = self.round_key(clean_text(rec.get("bidNtceNm")) or "")
        agency = rec.get("dminsttCd") or rec.get("ntceInsttCd")
        day = (rec.get("bidNtceDt") or "")[:10]
        out = []

        budget = notice_budget(rec)

        def earlier(r: dict[str, Any]) -> bool:
            # 12/6 꼬리물기: 같은 날 따로 낸 사업1·3·4·5를 지난 회차로 묶었다. 같은 날 공고는 회차가 아니라 다른 분할 사업이다
            if not (r.get("bidNtceNo") != rec.get("bidNtceNo") and (r.get("bidNtceDt") or "")[:10] < day):
                return False
            # 12/7 13차: 추정가격 218억 공고의 지난 회차로 413억·573억 공고(다른 분할 사업)가 묶였다. 2배 넘게 다르면 다른 사업으로 본다
            other = notice_budget(r)
            return not (budget and other and max(budget, other) > 2 * min(budget, other))

        tag = self._tag(rec.get("bidNtceNm"))
        found = [(r, False) for r in self._rounds.get((agency, key), []) if earlier(r) and self._tag(r.get("bidNtceNm")) == tag]
        if not found:
            # 12/6 KIM 첫 Playground 답: '2027년 챗봇 서울톡 시스템 유지관리'의 지난 회차 '2026년 서울시 챗봇 시스템 유지관리'를
            # 이름이 조금 달라 놓쳤다. 정확히 같은 이름이 없을 때만, 일반 낱말·기관명을 뺀 핵심 이름으로 한 번 더 찾는다(확인 필요 표시)
            found = [(r, True) for r in self.similar_rounds({**rec, "bidNtceNm": clean_text(rec.get("bidNtceNm")) or ""}, self._rounds_by_agency.get(agency, []), earlier)]
        here = self._project_key(rec.get("bidNtceNo"))
        # 12/8 18차 재확인: ① 이름이 조금 다른 같은 사업의 앞 공고(재공고 이력에는 있음)가 목록에서 빠졌다.
        # ② 같은 해 재공고만 정확히 같은 이름이라, 이름이 조금 다른 지난해 회차를 찾지 않았다
        have = {r.get("bidNtceNo") for r, _ in found}
        if here:
            same = [r for _, r in self._rounds_by_agency.get(agency, [])
                    if r.get("bidNtceNo") not in have and earlier(r) and self._project_key(r.get("bidNtceNo")) == here]
            found += [(r, False) for r in same]
            have |= {r.get("bidNtceNo") for r in same}
        # 12/8 18차 재확인: 정확히 같은 이름의 지난 회차를 찾으면, 그 회차의 이름이 조금 다른 재공고(같은 사업 묶음)가 빠졌다
        projects = {pk for r, _ in found if (pk := self._project_key(r.get("bidNtceNo"))) and pk != here}
        if projects:
            more = [r for _, r in self._rounds_by_agency.get(agency, [])
                    if r.get("bidNtceNo") not in have and earlier(r) and self._project_key(r.get("bidNtceNo")) in projects]
            found += [(r, False) for r in more]
            have |= {r.get("bidNtceNo") for r in more}
        if found and all(self._project_key(r.get("bidNtceNo")) == here for r, _ in found):
            found += [(r, True) for r in self.similar_rounds({**rec, "bidNtceNm": clean_text(rec.get("bidNtceNm")) or ""},
                                                             self._rounds_by_agency.get(agency, []), earlier)
                      if r.get("bidNtceNo") not in have]
        for r, similar in found:
            no = f"{r.get('bidNtceNo')}-{r.get('bidNtceOrd') or '000'}"
            res = self._result(no)
            out.append({"notice_no": no, "title": clean_text(r.get("bidNtceNm")), "notice_date": (r.get("bidNtceDt") or "")[:10],
                        "budget_krw": notice_budget(r), "competition": clean_text(r.get("cntrctCnclsMthdNm")) or None,
                        "result": res.get("result"), "participants": res.get("participants"), "private_contract": res.get("private_contract"),
                        "winner_name": res.get("winner_name"), "award_amount_krw": res.get("award_amount_krw"),
                        "bids": self.bid_brief(self._bids(no), 4), "bids_total": len(self._bids(no)), "contract": self._contract(no),
                        **({"failed_reason": fr} if res.get("result") == "failed" and (fr := self._failed_reason(no)) else {}),
                        **({"similar_name": True} if similar else {}),
                        **({"project": pk} if (pk := self._project_key(r.get("bidNtceNo"))) else {}),
                        **({"same_project": True} if here and self._project_key(r.get("bidNtceNo")) == here else {})})
        out.sort(key=lambda x: (x["notice_date"], x["notice_no"]), reverse=True)
        # 2차 점검: 6건으로 자른 뒤 회차의 첫 공고를 찾으면, 첫 공고가 잘린 회차의 재공고가 '지난 회차'로 보인다. 자르기 전에 정한다
        first: dict[str, str] = {}
        for r in reversed(out):
            if r.get("project"):
                first.setdefault(r["project"], r["notice_no"])
        for r in out:
            if r.get("project"):
                r["round_first"] = first[r["project"]]
        out = out[:6]
        won = [r for r in out if r.get("result") == "awarded" and r.get("winner_name")]
        if won:
            name = won[0]["winner_name"]
            streak = 0
            for r in won:
                if company_key(r["winner_name"]) != company_key(name):
                    break
                streak += 1
            out[0] = {**out[0], "incumbent": name, "incumbent_streak": streak,
                      "incumbent_agency_wins": self._agency_wins(won[0]["notice_no"], name)}
        return out

    def _pre_spec(self, rec: dict[str, Any]) -> dict[str, Any] | None:
        """이 공고의 사전규격(나라장터 bfSpecRgstNo)과, 그 사전규격에 업체가 낸 의견 중 본문을 모은 것(이의 사례 색인)."""
        if getattr(self, "_specs", None) is None:
            path = Path(__file__).resolve().parents[1] / "data/snapshots/draft/pre_specs.jsonl"
            specs: dict[str, dict[str, Any]] = {}
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    specs[str(row.get("bfSpecRgstNo") or "")] = row
            self._specs = specs
            from collections import defaultdict

            ops: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in (self.precedent_index.rows if self.precedent_index else []):
                for no in r.get("bid_notices") or []:
                    ops[str(no)].append(r)
            self._spec_ops = ops
        no = str(rec.get("bfSpecRgstNo") or "").strip()
        ops = sorted(self._spec_ops.get(rec.get("bidNtceNo") or "", []), key=lambda r: r["key"])
        if not no and not ops:
            return None
        spec = self._specs.get(no) or {}
        count = Counter(r.get("accepted") or "unknown" for r in ops)
        return {"spec_no": no or None, "registered": (spec.get("rgstDt") or "")[:10] or None,
                "opinion_close": (spec.get("opninRgstClseDt") or "")[:10] or None,
                "opinions": len(ops), "accepted": count.get("accepted", 0) + count.get("partial", 0), "rejected": count.get("rejected", 0),
                "examples": [{"types": r.get("types") or [], "accepted": r.get("accepted"), "excerpt": (r.get("excerpt") or "")[:90],
                              "reply": (r.get("reply_gist") or "")[:70]} for r in ops[:3]]}

    def _agency_record(self, notice: str, months: int = 12) -> dict[str, Any] | None:
        """해당 기관 통계(모든 도구와 같은 기간, 동결 기준일까지)와 자주 낙찰한 업체."""
        if not self.market_tool:
            return None
        try:
            found = self._record(notice)
        except (KeyError, TypeError):
            return None
        if isinstance(found, s.ToolError):
            return None
        record, _ = found
        code = record.get("dminsttCd") or record.get("ntceInsttCd")
        if not code:
            return None
        result, _ = self._agency_stats(code, months)
        if isinstance(result, s.ToolError) or not (result.sample_size or result.failed_sample_size):
            return None
        from src.normalize import clean_text

        profile = self._agency_profile(code, months, result)
        name = clean_text(record.get("dminsttNm") if record.get("dminsttCd") else record.get("ntceInsttNm"))
        avg = result.avg_competitors
        from src.market import DATA_START, months_before

        as_of = self.market_tool.store.as_of
        start = months_before(as_of, months)
        # 12/6 꼬리물기: '36개월 22건: 유찰 21.43%'는 낙찰 22건과 유찰 표본(사업 14개)이 섞인 표기였다. 표본을 따로 적는다
        failed_n = result.failed_sample_size or 0
        failed_count = round(float(result.failed_ratio_pct) * failed_n / 100) if result.failed_ratio_pct is not None else None
        return {"name": name, "months": months, "as_of": str(as_of)[:10],
                "data_months": ((as_of.year - DATA_START.year) * 12 + as_of.month - DATA_START.month) if start < DATA_START else None,
                "sample": result.sample_size, "failed_pct": result.failed_ratio_pct,
                "failed_n": failed_n, "failed_count": failed_count,
                "avg_competitors": round(float(getattr(avg, "value", avg)), 2) if avg is not None else None,
                "single_bid_pct": result.single_bid_ratio_pct,
                "top_winners": [(w.name, w.wins) for w in (profile.top_winners if profile else [])[:3]],
                "winners_period": profile.period if profile else None,
                "frequent_bidders": self._agency_bidders(code),
                "notice_agency": self._notice_agency(record),
                "parent": self._parent_stats(name, as_of, months)}

    @staticmethod
    def _notice_agency(record: dict[str, Any]) -> str | None:
        """수요기관과 공고기관이 다르면 공고기관(예: 조달청 대행). 같으면 None."""
        from src.normalize import clean_text

        if record.get("dminsttCd") and record.get("ntceInsttCd") and record["dminsttCd"] != record["ntceInsttCd"]:
            return clean_text(record.get("ntceInsttNm")) or None
        return None

    def _parent_stats(self, name: str | None, day: Any, months: int) -> dict[str, Any] | None:
        """상위 기관(기관명 첫 단어, 예: '법무부 서울출입국.외국인청' → '법무부') 산하 전체의 같은 기간 공고 수와 유찰 비율.
        기관명이 한 단어면 상위 기관이 없다고 본다. 유찰은 재공고로 확인된 건만 센다(하한값)."""
        from src.topic_trend import parent_agency

        tool = self.market_tool
        parent = parent_agency(name or "")
        if getattr(tool, "db", None) is None or not parent or parent == (name or "").strip():
            return None
        # 12/7 15차: 산하 전체 값만 공고 단위 '유찰 공고 비율'(하한값)로 세어, 기관 값(사업 단위 유찰률)과 같은 이름으로 12.5%·28.57%가
        # 함께 나왔다. 기관 통계와 같은 함수(_groups: 결과 아는 사업, 처음부터 수의계약 제외)와 같은 기간으로 센다
        from src.market import months_before

        end = tool.store.as_of
        start = months_before(end, months)
        rows = tool._groups(["ln.notice_date > ? AND ln.notice_date <= ?",
                             "g.agency_code IN (SELECT agency_code FROM obj_agency WHERE name = ? OR name LIKE ?)"],
                            [start, end, parent, parent + " %"])
        if not rows:
            return None
        k, f = len(rows), sum(bool(r["had_failed"]) for r in rows)
        return {"name": parent, "sample": k, "failed_pct": round(100 * f / k, 2), "failed_count": f,
                "units": len({r["agency_code"] for r in rows})}

    BIDDERS = Path(__file__).resolve().parents[1] / "data/parsed/bidders/bidders.jsonl.gz"
    FAILING = Path(__file__).resolve().parents[1] / "data/parsed/failing/failing.jsonl.gz"
    CONTRACTS = Path(__file__).resolve().parents[1] / "data/parsed/contracts/contracts.jsonl.gz"

    def _contract(self, notice: str) -> dict[str, Any] | None:
        """계약(contracted_as, 12/6): 나라장터 계약현황에서 이 공고번호로 맺은 계약. 장기계속은 차수별 계약을 묶는다.
        같은 계약이 계약번호만 달리 두 번 실린 경우가 있어 (계약일·이번 금액·종료일)로 중복을 없앤다."""
        if getattr(self, "_contracts_by", None) is None:
            self._contracts_by = {}
            if self.CONTRACTS.exists():
                for line in gzip.decompress(self.CONTRACTS.read_bytes()).decode("utf-8").splitlines():
                    row = json.loads(line)
                    self._contracts_by[row["notice"]] = row["contracts"]
        rows = self._contracts_by.get(str(notice).split("-")[0]) or []
        if not rows:
            return None
        # 계약참조번호 끝 두 자리는 변경 차수(…00 최초, …01 1차 변경). 같은 계약은 가장 늦은 변경만 남긴다.
        latest: dict[str, dict[str, Any]] = {}
        for c in rows:
            ref = str(c.get("ref_no") or c.get("contract_no") or "")
            base = ref[:-2] if len(ref) > 2 else ref
            if base not in latest or ref > str(latest[base].get("ref_no") or ""):
                latest[base] = c
        items = sorted(latest.values(), key=lambda c: (c.get("date") or "", c.get("ref_no") or ""))
        refs = {str(c.get("ref_no") or "") for c in rows}
        bases_changed = {r[:-2] for r in refs if len(r) > 2 and not r.endswith("00")}
        last = items[-1]
        # 12/6 꼬리물기: 주계약업체가 아닌 도급업체가 '계약 상대'로 나왔다. 주계약업체 먼저, 그다음 지분 순
        members = sorted((last.get("members") or []), key=lambda m: (m.get("role") != "주계약업체", -(m.get("share") or 0)))
        # 3차 점검: 같은 계약은 가장 늦은 변경만 남겨, 최초 계약일 자리에 변경 계약일이 나왔다. 최초 계약일은 모든 줄에서 고른다
        first = min((c.get("date") for c in rows if c.get("date")), default=items[0].get("date"))
        return {"count": len(items), "first_date": first, "last_date": last.get("date"),
                "end": max((c.get("end") or "" for c in items), default="") or None,
                "total_krw": last.get("total_krw") or None, "this_krw": last.get("this_krw") or None,
                "long_term": last.get("long_term"), "method": last.get("method"), "joint": any(c.get("joint") for c in items) or sum((m.get("kind") or "") == "공동" for m in members) >= 2,
                "changed": bool(bases_changed) or any(c.get("changed") for c in items),
                "members": [{k: m.get(k) for k in ("name", "role", "kind", "share")} for m in members][:6]}

    def _failed_reason(self, notice: str) -> str | None:
        """나라장터 개찰결과의 유찰 사유(12/7 꼬리물기 4차: 아무도 안 들어왔는지, 한 곳만 들어왔는지를 답하지 못했다)."""
        if getattr(self, "_failing", None) is None:
            self._failing = {}
            if self.FAILING.exists():
                for line in gzip.decompress(self.FAILING.read_bytes()).decode("utf-8").splitlines():
                    row = json.loads(line)
                    self._failing[row["notice_no"]] = row["rounds"]
        rounds = self._failing.get(notice) or []
        if not rounds:
            return None
        last = rounds[-1]
        gist = {"single": "한 곳만 응찰", "none": "응찰 업체 없음"}.get(last["kind"])
        # 12/8 21차: '무응찰(투찰업체 1곳 미자격)'을 '응찰 업체 없음'으로 풀어 사실과 달랐다. 괄호에 업체 수가 있으면 풀지 않는다
        if gist and re.search(r"\d\s*(?:곳|개|업체|社|사)|미자격|부적격", last.get("reason") or ""):
            gist = None
        text = f"‘{last['reason']}’" + (f"(={gist})" if gist else "")
        if len(rounds) > 1:
            text += f", 재입찰 포함 {len(rounds)}번 유찰"
        return text

    def _bids(self, notice: str) -> list[dict[str, Any]]:
        """투찰 업체(has_bid, 12/6). 첫 분류번호의 마지막 재입찰 차수만, 순위 순. 대표자·사업자번호는 자료에 없다."""
        if getattr(self, "_bidders", None) is None:
            self._bidders = {}
            if self.BIDDERS.exists():
                for line in gzip.decompress(self.BIDDERS.read_bytes()).decode("utf-8").splitlines():
                    row = json.loads(line)
                    self._bidders[row["notice_no"]] = row["bids"]
        rows = self._bidders.get(notice) or []
        if not rows:
            return []
        first = rows[0].get("clsfc", "")
        rows = [r for r in rows if r.get("clsfc", "") == first]
        last = max(r.get("rebid", "") for r in rows)
        return sorted((r for r in rows if r.get("rebid", "") == last), key=lambda r: (r.get("rank") or 9999, r["name"]))

    def _agency_bidders(self, code: str, top: int = 5) -> list[tuple[str, int, int]]:
        """해당 기관 공고(자료 전체 기간)에 자주 들어온 업체: (상호, 투찰한 공고 수, 그중 1순위 수)."""
        if getattr(self, "_agency_notices", None) is None:
            from collections import defaultdict

            index: dict[str, set[str]] = defaultdict(set)
            for r in (getattr(self.audits, "records", None) or {}).values():
                agency = r.get("dminsttCd") or r.get("ntceInsttCd")
                if agency:
                    index[agency].add(f"{r.get('bidNtceNo')}-{r.get('bidNtceOrd') or '000'}")
            self._agency_notices = index
        seen: Counter[str] = Counter()
        first: Counter[str] = Counter()
        label: dict[str, Counter[str]] = {}
        for no in sorted(self._agency_notices.get(code, ())):
            keys = set()
            for b in self._bids(no):
                k = company_key(b["name"])
                label.setdefault(k, Counter())[b["name"]] += 1
                if k and k not in keys:
                    keys.add(k)
                    seen[k] += 1
                    first[k] += b.get("rank") == 1
        best = {k: max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for k, c in label.items()}
        return [(best[k], c, first[k]) for k, c in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))[:top]]

    @staticmethod
    def bid_brief(rows: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
        keep = ("rank", "name", "rate", "tech", "price", "total", "note")
        return [{k: r[k] for k in keep if k in r} for r in rows[:limit]]

    def _agency_wins(self, notice: str, company: str) -> int | None:
        """이 업체가 같은 기관(수요기관 우선) 공고에서 낙찰받은 사업 수(전체 기간)."""
        db = getattr(self.market_tool, "db", None)
        if db is None:
            return None
        rows = db.rows("""SELECT count(DISTINCT n.notice_group) AS k
                          FROM link_issued_by i0
                          JOIN link_issued_by i ON i.to_id = i0.to_id
                          JOIN obj_notice n ON n.notice_no = i.from_id
                          JOIN link_resulted_in r ON r.from_id = n.notice_no
                          JOIN obj_award_result a ON a.award_id = r.to_id AND a.status = 'AWARDED'
                          JOIN link_won_by w ON w.from_id = a.award_id JOIN obj_company c ON c.company_id = w.to_id
                          WHERE i0.from_id = ? GROUP BY c.name""".replace("count(DISTINCT n.notice_group) AS k",
                                                                      "c.name, count(DISTINCT n.notice_group) AS k"), [notice])  # fmt: skip
        key = company_key(company)
        return sum(int(r["k"]) for r in rows if company_key(r["name"]) == key) or None

    def _result(self, notice: str) -> dict[str, Any]:
        """이 공고의 개찰 결과(온톨로지 DB). 여러 건이면 마지막 개찰."""
        db = getattr(self.market_tool, "db", None)
        if db is None:
            return {}
        rows = db.rows("""SELECT a.status, a.participants, a.award_rate_pct, strftime(a.opened_at, '%Y-%m-%d') AS day, a.private_contract,
                                 a.award_amount_krw, c.name AS winner
                          FROM link_resulted_in r JOIN obj_award_result a ON a.award_id = r.to_id
                          LEFT JOIN link_won_by w ON w.from_id = a.award_id LEFT JOIN obj_company c ON c.company_id = w.to_id
                          WHERE r.from_id = ? ORDER BY a.opened_at, a.award_id""", [notice])  # fmt: skip
        if not rows:
            return {"result": "unknown"}
        r = rows[-1]
        rate = None if r["award_rate_pct"] is None else round(float(r["award_rate_pct"]), 3)
        return {"result": "awarded" if r["status"] == "AWARDED" else "failed", "participants": r["participants"],
                "award_rate_pct": rate, "opened_at": r["day"], "private_contract": r["private_contract"],
                "winner_name": r.get("winner"), "award_amount_krw": int(r["award_amount_krw"]) if r.get("award_amount_krw") else None,
                "final_award_date": self._final_award_dates().get(notice) if r["status"] == "AWARDED" else None,
                "bids": self.bid_brief(self._bids(notice), 6), "bids_total": len(self._bids(notice)), "contract": self._contract(notice),
                "failed_reason": self._failed_reason(notice) if r["status"] != "AWARDED" else None}

    def _final_award_dates(self) -> dict[str, str]:
        """공고번호 → 최종낙찰일(나라장터 fnlSucsfDate). 스냅샷 awards.jsonl 에서 한 번만 읽는다."""
        if getattr(self, "_fnl", None) is None:
            path = Path(__file__).resolve().parents[1] / "data/snapshots/draft/awards.jsonl"
            fnl: dict[str, str] = {}
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    day = (row.get("fnlSucsfDate") or "").strip()[:10]
                    no = row.get("bidNtceNo") or ""
                    if day and row.get("bidwinnrNm") and day > fnl.get(no, ""):
                        fnl[no] = day
            self._fnl = fnl
        return self._fnl

    def _winners(self) -> dict[str, list[str]]:
        """공고번호(차수 없이) → 낙찰 업체 이름들(12/7: 공고 표의 낙찰 업체 칸, 업체 이름으로 찾기)."""
        if getattr(self, "_winner_cache", None) is None:
            db = getattr(self.market_tool, "db", None)
            out: dict[str, list[str]] = {}
            if db is not None:
                for r in db.rows("""SELECT a.notice_no, c.name FROM v_award a JOIN link_won_by w ON w.from_id = a.award_id
                                    JOIN obj_company c ON c.company_id = w.to_id ORDER BY a.notice_no, c.name"""):
                    names = out.setdefault(str(r["notice_no"]).rsplit("-", 1)[0], [])
                    if r["name"] and r["name"] not in names:
                        names.append(r["name"])
            self._winner_cache = out
        return self._winner_cache

    def winner_of(self, notice: str) -> str | None:
        names = self._winners().get(notice.rsplit("-", 1)[0] if not notice.startswith("PS-") else notice)
        return ", ".join(names) if names else None

    def won_by(self, company: str) -> set[str]:
        from src.lexicon import company_key

        key = company_key(company)
        return {no for no, names in self._winners().items() if key and any(key in company_key(n) for n in names)}

    def _agency_by_name(self, name: str) -> str | s.ToolError:
        """기관명 → 기관 코드. 같은 이름이 정확히 하나면 그것, 아니면 낙찰 건수가 많은 후보 5곳을 알려 준다."""
        from src.notices import flat

        db = getattr(self.market_tool, "db", None)
        if db is None:
            return s.ToolError(code="NOT_READY", message="기관 자료가 없습니다.")
        from src import lexicon

        all_rows = db.rows("SELECT agency_code, name FROM obj_agency")
        if getattr(self, "_agency_flat", None) is None:
            full = {flat(r["name"] or "") for r in all_rows}
            parts = {flat(" ".join(w[:k])) for r in all_rows for w in [(r["name"] or "").split()] for k in range(1, len(w))}
            self._agency_flat = (full, full | parts)
        full, anywhere = self._agency_flat
        # 12/7 KIM(같은 것을 다르게 부르는 말): '행안부'·'심평원'·'NIA'·'서울시'·'경기도청'·'환경부'(옛 이름)를 정식 이름으로 푼다
        canon = lexicon.agency_candidates(name, full.__contains__, anywhere.__contains__)
        if len(canon) > 1:
            hits = [r for r in all_rows if flat(r["name"] or "") in {flat(c) for c in canon}]
            names = ", ".join(f"{r['name']}({r['agency_code']})" for r in hits)
            return s.ToolError(code="INVALID_INPUT", message=f"'{name}'은(는) 지금 {len(hits)}곳으로 나뉘었습니다: {names}. agency_code 로 하나를 골라 주세요.")
        key = flat(canon[0]) if canon else flat(name)
        rows = [r for r in all_rows if key and key in flat(r["name"] or "")]
        exact = [r for r in rows if flat(r["name"] or "") == key]
        if len(exact) != 1:  # 12/6 꼬리물기 3차: '국립아시아문화전당'이 상위 기관 이름이 붙은 이름과 겹쳐 오류로 끝났다
            exact = [r for r in rows if flat(r["name"] or "").endswith(key)]
        if len(exact) != 1 and rows:
            # 12/7: '국민연금' → 국민연금공단, 국민연금공단(청풍 리조트사무소). 다른 후보가 모두 한 기관 이름으로 시작하면 그 기관
            heads = [r for r in rows if all(flat(o["name"] or "").startswith(flat(r["name"] or "")) for o in rows)]
            exact = heads if len(heads) == 1 else exact
        if len(exact) == 1 or len(rows) == 1:
            return (exact or rows)[0]["agency_code"]
        if not rows:
            said = f"'{name}'({canon[0]})" if canon and flat(canon[0]) != flat(name) else f"'{name}'"
            return s.ToolError(code="NOT_FOUND", message=f"{said} 이름의 기관을 찾지 못했습니다. 기관명을 더 짧게(예: '청주시') 넣거나 공고번호로 물어보세요.")
        counts = {r["agency_code"]: len(self.market_tool.store.by_agency.get(r["agency_code"], [])) for r in rows}
        # 12/7 꼬리물기 8차: 8곳이라면서 5곳만 보여 나머지를 고를 수 없었다. 12곳까지는 모두, 그보다 많으면 공고 많은 순 12곳과 남은 수
        top = sorted(rows, key=lambda r: (-counts[r["agency_code"]], r["name"]))[:12]
        names = ", ".join(f"{r['name']}({r['agency_code']})" for r in top)
        more = f" 외 {len(rows) - len(top)}곳(이름을 더 길게 넣으면 좁혀짐)" if len(rows) > len(top) else ""
        return s.ToolError(code="INVALID_INPUT", message=f"'{name}'에 맞는 기관이 {len(rows)}곳입니다: {names}{more}. agency_code 로 하나를 골라 주세요.")

    def _attachment(self, notice: str, rec: dict[str, Any], title: str) -> dict[str, Any]:
        """첨부 상태와 첨부에서 읽은 핵심 항목(12/4 KIM: 읽은 첨부가 있는데 '자료가 없다'고 하지 않게)."""
        from src.facts import facts_lines, notice_facts

        facts = None
        if notice in self.audits.bundles:
            prepared = self._prepared(notice)
            output, _ = self.audits.run(s.AuditInput(notice_no=notice))
            if not isinstance(prepared, s.ToolError) and not isinstance(output, s.ToolError):
                facts = notice_facts(output, prepared, title)
        elif notice in self.stored:
            facts = self.stored[notice].get("facts")
        if facts and facts.get("subcontract") == "하도급 제한":
            facts = {**facts, "subcontract": "하도급 불허"}  # 21차: 미리 읽어 둔 값의 옛 표기(원문은 불허·금지)
        if facts:
            # 12/5 KIM 사례(R26BK01850672): 첨부 문장('공동수급체를 중복 결성하여 … 참여할 수 없습니다')을 불허로 잘못 읽었다.
            # 나라장터 공고의 공동수급 방식 항목이 있으면 그것을 쓴다
            # 12/5 블라인드 시험(NRC R26BK01760974): 나라장터 항목은 허용인데 공고문은 '공동계약 및 하도급 불가'.
            # 둘이 다르면 한쪽을 고르지 않고 둘 다 보여 준다(공고문이 우선하는 경우가 많다)
            method = rec.get("cmmnSpldmdMethdNm") or ""
            text_ban = "불허" in (facts.get("consortium") or "")
            # 12/8 16차: 요약은 '불허'인데 같은 응답의 첨부 문장은 '공동수급(공동이행방식) 허용함'·'공동계약: 가능'이었다.
            # 첨부 본문에서 허용·불허 문구를 다시 보고, 엇갈리면 한쪽을 고르지 않는다
            att_ban, att_ok = self._attach_consortium(notice)
            # 12/8 AI(참가자격 절을 Claude가 읽어 고정한 값): 첨부 문구가 없거나 허용·불허가 함께 걸리면 그 값으로 정한다
            ai = self.eligibility_facts.get(self.audits._find(notice)[0] or notice) or {}
            if ai.get("read_by") == "claude" and ai.get("joint") and (att_ban is None or (att_ban and att_ok)):
                att_ban, att_ok = ai["joint"] == "banned", ai["joint"] == "allowed"
            if att_ban is not None:
                text_ban = att_ban
            if "불허" in method and att_ok and not att_ban:
                facts = {**facts, "consortium": "나라장터 공고 항목은 공동수급 불허, 공고 첨부에는 허용 문구가 있음(공고문 확인 필요)"}
            elif "불허" in method:
                facts = {**facts, "consortium": "공동수급 불허"}
            elif re.search(r"공동이행|분담이행|혼합|주계약", method):
                allowed = f"공동수급 허용({re.sub(r'^[(][^)]*[)]', '', method)})"
                if text_ban and att_ok:
                    allowed = f"나라장터 공고 항목은 {allowed}, 공고 첨부에는 허용·불허 문구가 함께 있음(공고문 확인 필요)"
                elif text_ban:
                    allowed = f"나라장터 공고 항목은 {allowed}, 공고 첨부에는 불허 문구가 있음(공고문 확인 필요)"
                facts = {**facts, "consortium": allowed}
            # 12/8 18차: 첨부 요약은 0036만 적었는데 찾은 구절에는 소프트웨어사업자(1468) 요건이 있었다.
            # 첨부를 미리 읽은 자격 값(read_by claude)의 업종 코드가 요약에 없으면 더한다
            if ai.get("read_by") == "claude" and ai.get("industry"):
                from src.facts import INDUSTRY_NAMES

                have = facts.get("industries") or []
                extra = [f"{INDUSTRY_NAMES[c]}({c})" if c in INDUSTRY_NAMES else f"업종코드 {c}"
                         for c in ai["industry"] if not any(f"({c})" in h or h.endswith(c) for h in have)]
                if extra:
                    facts = {**facts, "industries": (list(have) + extra)[:4]}
            # 12/5 R26BK01842045: 첨부에서 업종 코드를 못 읽어도 나라장터 항목이 '업종 제한 Y'면 '제한 없음'이라 하지 않는다
            if rec.get("indstrytyLmtYn") == "Y":
                facts = {**facts, "industry_limited": True}
            # 12/6 출입국 공고: 미리 계산한 인원 수가 '2명'이었는데 제안요청서에는 '인원: ’27년도 36명'. 첨부 본문에서 다시 센다
            heads = self._attach_headcounts(notice)
            if heads and heads > ((facts.get("staff") or {}).get("headcount") or 0):
                facts = {**facts, "staff": {**(facts.get("staff") or {}), "headcount": heads}}
            facts = self._refine_facts(notice, facts, title)
            flags = self._attach_flags(notice)
            if flags and "긴급 공고" in flags[0] and "긴급" not in (rec.get("bidNtceNm") or "") and "긴급" not in (rec.get("ntceKindNm") or ""):
                # 12/6 꼬리물기 3차: 나라장터 항목은 '등록공고'인데 첨부만 긴급이라 두 자료가 어긋났다
                flags = [flags[0] + " (나라장터 공고 항목에는 긴급 표시가 없음, 공고 원문 확인 필요)"]
            return {"attachment_status": "read", "attachment_facts": facts_lines(facts) + flags + self._attach_mismatch(notice, rec)}
        urls = any(rec.get(f"ntceSpecDocUrl{n}") for n in range(1, 11))
        return {"attachment_status": "not_collected" if urls else "none"}

    _FLAGS = (
        ("긴급 공고 표시(공고 기간을 줄였을 수 있음)", re.compile(r"긴급\s*(?:입찰|공고)|긴급\s*입찰\s*사유|공고\s*기간[^.\n]{0,20}단축")),
        ("정보 누출금지 대상 사업(누출금지 정보·보안 위약금 조항 있음)", re.compile(r"누출\s*금지\s*(?:대상\s*)?정보|정보\s*누출\s*금지")),
        # 블라인드 r3a: '팩스, 우편 또는 직접 제출'(확인서류)이나 예규 문구까지 방문 제출로 읽었다. 제안서·제출방법에 걸린 것만 본다
        ("제안서 직접(방문) 제출", re.compile(
            r"제안서[^.\n]{0,60}?(?<!또는\s)(?<!또는)(?:직접\s*)?(?:방문\s*)?(?:방문|직접)\s*(?:방문\s*)?(?:제출|접수)(?![^.\n]{0,6}가능)"
            r"|(?:제출|접수)\s*방법\s*:?\s*(?:나라장터[^.\n]{0,20})?직접\s*(?:방문\s*)?제출(?!\s*,)")),
        ("생성형 AI·외부 AI 언급(세부 구절은 물어보면 찾아 드림)", re.compile(r"생성형\s*(?:AI|인공지능)|외부\s*(?:AI|LLM|인공지능)|ChatGPT", re.I)),
    )

    _GENERIC_DOC = re.compile(r"예규|집행기준|결정기준|계약조건|일반조건|계약일반|\(행안부|\(기재부|\(조달청")

    def _attach_headcounts(self, notice: str) -> int | None:
        if self.attach_text is None:
            return None
        from src.facts import headcounts

        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 요약은 낸다
            return None
        found = headcounts([b for _, name, b in docs if not self._GENERIC_DOC.search(name or "")])
        return max(found) if found else None

    _LARGE_ALLOWED = re.compile(r"중소기업\s*참여\s*지원\s*예외|대기업[^.\n]{0,40}(?:도\s*)?참여\s*(?:가\s*)?(?:가능(?!\s*사업\s*금액)|할\s*수\s*있(?:는(?!\s*(?:사업\s*금액|$))|음|다))"
                                r"|상호\s*출자\s*제한\s*기업\s*집단[^.\n]{0,30}도[^.\n]{0,30}참여"
                                r"|모든\s*사업자\s*\(?\s*대기업\s*포함\s*\)?[^.\n]{0,20}참여")
    # 12/7 꼬리물기 6차: '대기업 참여 가능'으로 바꾼 11건 중 대부분이 원문은 '대기업·중견기업 참여 불가'였다. 걸린 문장은
    # '예외사업으로 인정받은 경우 …참여 가능' 같은 안내 서식이었다. 조건 없이 참여를 막는 문장이 있으면 바꾸지 않는다
    _GAZETTE = re.compile(r"대기업인\s*(?:소프트웨어|SW)\s*사업자[가의]?\s*참여\s*(?:할\s*수\s*있는|가능)\s*사업\s*금액의?\s*(?:하한|제한)")  # 고시 이름(허용 문구 아님)
    _LARGE_BLOCKED = re.compile(r"대기업[^.\n]{0,120}(?:참여|참가|입찰)\s*(?:할\s*수\s*없|불가|(?:가|를|이)?\s*제한(?:됩|됨|한다|합니다|하며))")
    _IF = re.compile(r"경우|인정\s*(?:을\s*)?받(?:은|을|는)|승인|하는\s*사업|이상인?\s*사업|에\s*한하여|라도|면\s")
    _STAFF_MUST = re.compile(r"인력\s*으?로\s*투입\s*하여야|필수\s*투입\s*인력|반드시\s*투입|투입\s*하여야\s*한다")

    # 3차 점검: 허용 서술어 없이 '…포함한 대기업은 입찰에 참여할 수 없습니다'(금지)에도 걸렸다. 인정·가능·허용이 있어야 하고 금지 말은 없어야 한다
    _CROSS_INCL = re.compile(r"(?:상호\s*출자\s*제한\s*기업(?:\s*집단)?\s*(?:에\s*속하는|소속)?\s*(?:기업)?\s*(?:을|를)?\s*포함(?:한|하여)?[^.\n]{0,30}?대기업"
                             r"|대기업\s*\(\s*상호\s*출자\s*제한\s*기업(?:\s*집단)?\s*포함\s*\)|상호\s*출자\s*제한\s*기업\s*집단에\s*속하는\s*대기업)"
                             r"(?![^.\n]{0,40}(?:없|불가|금지|배제))[^.\n]{0,30}?(?:참여|참가)[^.\n]{0,10}?(?:인정|가능|허용|할\s*수\s*있)[^.\n]{0,30}")

    def _refine_facts(self, notice: str, facts: dict[str, Any], title: str) -> dict[str, Any]:
        """12/6 꼬리물기 3차: 요약이 원문과 어긋난 유형을 첨부 본문으로 다시 본다.
        자격·경력이 '권장사항'인데 '요건 있음', 감리 표의 '상주 … 미시행'을 '상주 근무', 감리 대상 사업의 낱말을 과업으로,
        빈 양식 '20 년 월 일 ~'을 기간으로 적었다."""
        facts = dict(facts)
        if re.search(r"년\s*월\s*일", facts.get("period") or "") and not re.search(r"\d{1,2}\s*월\s*\d", facts.get("period") or ""):
            facts.pop("period", None)
        if "감리" in (title or "") and "감리" in (facts.get("scope") or []):
            facts["scope"] = ["감리"]
        st = facts.get("staff")
        if self.attach_text is None:
            return facts
        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 요약은 낸다
            return facts
        bodies = [b for _, name, b in docs if not self._GENERIC_DOC.search(name or "")]
        # 12/7 꼬리물기 4·5차: '중소기업 확인서' 제출 문구만 보고 '중소기업만 참여'로 적었는데, 같은 첨부에
        # '중소기업 참여지원 예외사업, 대기업도 참여 가능'이 있었다(6건, 낙찰자가 대기업인 공고 포함). 참여 가능 문구를 앞세운다
        def plain(rx: re.Pattern[str]) -> bool:
            """조건(…경우, 인정받은)이 붙지 않은 문장에서 걸리는지."""
            sents = (self._GAZETTE.sub("고시", sent) for b in bodies for sent in re.split(r"(?<=[.다])\s+|\n", b))
            return any(rx.search(sent) and not self._IF.search(sent) for sent in sents)

        if ((facts.get("size_limit") or "").startswith(("중소기업만", "소기업")) and plain(self._LARGE_ALLOWED)
                and not plain(self._LARGE_BLOCKED)):
            facts["size_limit"] = "대기업 참여 가능(첨부에 중소기업 참여지원 예외·대기업 참여 가능 문구. 중소기업 확인서는 제출 서류로 나옴)"
        # 12/8 16차: 첨부는 '상호출자제한기업을 포함한 대기업 참여 부분인정(20%)'인데 요약은 '상호출자제한기업집단 제외'였다
        incl = next((m for b in bodies if (m := self._CROSS_INCL.search(b))), None)
        if incl and "제외" in (facts.get("size_limit") or ""):
            share = re.search(r"(\d{1,3})\s*%|100\s*분의\s*(\d{1,3})", incl.group(0))
            pct = (share.group(1) or share.group(2)) + "%" if share else ""
            facts["size_limit"] = ("대기업 참여 가능(첨부: 상호출자제한기업집단 소속 포함 대기업 부분 참여 인정"
                                   + (f", 지분 {pct} 이내" if pct else "") + ")")
        if not st:
            return facts
        st = dict(st)
        if any(re.search(r"(?:자격|경력)[^.\n]{0,20}(?:사항은|사항|은|는)\s*권장", b) for b in bodies):
            # 12/7 꼬리물기 5차: 같은 제안요청서에 'DBA는 … 인력으로 투입하여야 한다', '필수투입인력'도 있었다
            st["advisory"] = "mixed" if any(self._STAFF_MUST.search(b) for b in bodies) else True
        if st.get("onsite") and any(re.search(r"상주[^.\n]{0,15}(?:미시행|미실시|해당\s*없음|불필요)|상주\s*및\s*추가\s*감리\s*실시\s*여부", b)
                                    for b in bodies):
            st.pop("onsite")
        facts["staff"] = st
        return facts

    def _attach_consortium(self, notice: str) -> tuple[bool | None, bool]:
        """첨부 본문(공통 예규 제외)에 공동수급 불허 문구, 허용 문구가 있는지. 본문이 없으면 (None, False)."""
        from src.facts import _CONSORTIUM_NO, _CONSORTIUM_OK

        if self.attach_text is None:
            return None, False
        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # noqa: BLE001
            return None, False
        bodies = [b for _, name, b in docs if not self._GENERIC_DOC.search(name or "")]
        if not bodies:
            return None, False
        # 3차 점검: '공동계약: 미허용', '허용안함', '공동계약 및 하도급을 허용하지 않습니다' 속 '허용'을 허용으로 셌다. 문장마다 부정을 본다
        sents = [x for b in bodies for x in re.split(r"(?<=[.다])\s+|\n", b) if re.search(r"공동\s*(?:수급|계약|도급|이행)", x)]
        # 12/8 18차: 공고문 양식에 남은 선택지 줄('공동계약불가 or 공동이행방식 or 분담이행방식')을 불허로 셌다
        sents = [x for x in sents if not re.search(r"\sor\s.*\sor\s|불\s*가\s*(?:or|/|또는)\s*공동\s*이행|□.*□", x)]
        neg = re.compile(r"미\s*허용|허용\s*안|허용\s*하지\s*않|허용되지\s*않|불\s*허|불\s*가(?!능)|금지|할\s*수\s*없|않\s*(?:음|습니다|는다)")
        # '공동수급체를 중복 결성하여 참여할 수 없다'(12/5 KIM 사례)처럼 구성 규칙 문장은 불허가 아니다
        rule = re.compile(r"중복|경우|구성원|대표사|분담|탈퇴|변경|하도급")
        ban = any(_CONSORTIUM_NO.search(x) or (neg.search(x) and not rule.search(x)) for x in sents)
        ok = any(_CONSORTIUM_OK.search(x) and not neg.search(x) for x in sents)
        return ban, ok

    def _attach_mismatch(self, notice: str, rec: dict[str, Any]) -> list[str]:
        """12/8 S2: 나라장터 공고 항목과 첨부 공고문의 금액·입찰 마감·계약 방법이 다르면 둘 다 적는다(src.facts.mismatches)."""
        from src.facts import mismatches

        if self.attach_text is None:
            return []
        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 요약은 낸다
            return []
        from src.facts import doc_disagreements

        own = [(kind, b) for kind, name, b in docs if not self._GENERIC_DOC.search(name or "")]
        names = {"notice": "공고문", "rfp": "제안요청서", "sow": "과업지시서"}
        labels = [(names.get(kind, "기타 첨부"), b) for kind, b in own]
        return mismatches(rec, [b for _, b in own]) + doc_disagreements(labels)

    def _attach_flags(self, notice: str) -> list[str]:
        """블라인드 시험: 첨부에 있는데 요약에 없어 답에서 빠진 사실(긴급·누출금지·방문 제출·생성형 AI 조항). VM 첨부 본문에서 찾는다."""
        if self.attach_text is None:
            return []
        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 요약은 낸다
            return []
        # 예규·기준·일반 계약조건 같은 공통 문서는 이 공고의 조건이 아니다
        bodies = [b for _, name, b in docs if not self._GENERIC_DOC.search(name or "")]
        found = []
        for label, rx in self._FLAGS:
            hit = next((m for b in bodies if (m := rx.search(b))), None)
            if hit is None:
                continue
            # 12/7 꼬리물기 9차: '보안 위약금 조항 있음'이라 적었는데 첨부에 '위약금'이 한 번도 없는 공고가 있었고,
            # '외부 AI 언급'이라 했는데 물어도 구절이 안 나왔다. 실제로 걸린 문구를 그대로 보여 준다
            if label.startswith("정보 누출금지"):
                fine = any(re.search(r"위약금|부정당\s*업자|입찰\s*참가\s*자격\s*제한", b) for b in bodies)
                label = "정보 누출금지 대상 사업(누출금지 정보" + ("·위반 시 위약금 등 제재 조항" if fine else " 문구") + " 있음)"
            elif label.startswith("생성형 AI"):
                text = hit.string
                start = max(text.rfind("\n", 0, hit.start()) + 1, hit.start() - 40)
                stop = text.find("\n", hit.end())
                end = min(len(text), hit.end() + 40, stop if stop != -1 else len(text))
                label = f"생성형 AI 언급(\"{' '.join(text[start:end].split())}\")"
            found.append(label)
        return ["첨부에 있음: " + ", ".join(found)] if found else []

    def _with_notice(self, out: Any, notice: str | None) -> Any:
        if isinstance(out, s.ToolError) or not notice:
            return out
        return out.model_copy(update={"notice": self._notice_info(notice)})

    def grade_cutoffs(self) -> dict[str, dict[str, Any]]:
        """5단계 등급의 기준표: 11/30 기준 최근 12개월, 표본 10건 이상 기관들의 값을 5분위로 나눈 경계(한 번만 계산)."""
        if getattr(self, "_cutoffs", None) is not None:
            return self._cutoffs
        from collections import defaultdict
        from statistics import fmean

        from src.figures import GRADE_MIN_N, quintiles
        from src.market import months_before

        store = self.market_tool.store
        start, end = months_before(store.as_of, 12).isoformat(), store.as_of.isoformat()
        people: dict[str, list[int]] = defaultdict(list)
        failed: dict[str, list[bool]] = defaultdict(list)
        rows = self.market_tool._groups(["ln.notice_date > ? AND ln.notice_date <= ?"], [start, end])
        for r in rows:  # 17차: 참가 수도 순위와 같은 사업 행에서 센다
            failed[r["agency_code"]].append(bool(r["had_failed"]))
            if r["participants"] is not None:
                people[r["agency_code"]].append(r["participants"])
        avg = [round(fmean(v), 2) for v in people.values() if len(v) >= GRADE_MIN_N]
        rate = [round(100 * sum(v) / len(v), 2) for v in failed.values() if len(v) >= GRADE_MIN_N]
        rule = (f"{store.as_of} 기준 최근 12개월, 표본 {GRADE_MIN_N}건 이상인 기관 {{n}}곳의 값을 다섯 구간으로 똑같이 나눈 경계. "
                "경계 이하면 아래 등급. 과거 통계의 상대 위치이며 이 공고의 결과를 예측하지 않는다.")
        self._cutoffs = {
            "avg_participants": {"cuts": quintiles(avg), "rule": rule.format(n=len(avg))},
            "failed_rate": {"cuts": quintiles(rate), "rule": rule.format(n=len(rate))},
        }
        return self._cutoffs

    def market_outlook(self, p: MarketOutlookInput) -> tuple[MarketOutlook | s.ToolError, list[s.ToolWarning]]:
        """블라인드 시험: 답에서 기준일이 빠지거나 연관을 원인처럼 쓰는 일이 잦았다. 첫 화면 끝에 기준 한 줄을 늘 붙인다."""
        out, warnings = self._market_outlook(p)
        if isinstance(out, s.ToolError):
            return out, warnings
        return out.model_copy(update={"display_text": finish_display(out.display_text)}), warnings

    def _market_outlook(self, p: MarketOutlookInput) -> tuple[MarketOutlook | s.ToolError, list[s.ToolWarning]]:
        warnings: list[s.ToolWarning] = []
        # 12/7 꼬리물기 5차: '감리 공고에서 참가 업체가 적은 기관'을 구할 수 없었다. 순위에 주제를 주면 그 주제 공고로 좁힌다
        if p.topic and p.rank_by in ("failed_rate", "avg_participants"):
            return self._ranking(p)
        # 12/8 16차: rank_by=conditions 에 topic 을 같이 주면 조건표 대신 주제 흐름이 나오고 한 줄 경고만 붙었다.
        # 조건표는 주제로 좁힐 수 없으니 전체 조건표를 주고, 그 사실을 맨 위에 적는다
        if p.topic and p.rank_by == "conditions":
            out, warnings = self._ranking(p.model_copy(update={"topic": None}))
            note = (f"조건별 유찰 차이 표는 주제로 좁혀 계산하지 않았습니다. 아래는 전체 사업 기준 표입니다(주제 '{p.topic}' 미적용). "
                    "주제별 흐름은 rank_by 없이 topic 만 넣어 따로 물어 주세요.")
            warnings = [s.ToolWarning(code="INPUT_IGNORED", message=note), *warnings]
            if not isinstance(out, s.ToolError):
                out = out.model_copy(update={"display_text": join(note, out.display_text)})
            return out, warnings
        if p.topic:
            return self._topic_trend(p)
        if p.rank_by:
            return self._ranking(p)
        if p.notice_no and p.notice_no.strip().upper().startswith("PS-"):
            return self._pre_spec_outlook(p)
        if p.agency_name and not p.agency_code and not p.notice_no:
            code = self._agency_by_name(p.agency_name)
            if isinstance(code, s.ToolError):
                return code, warnings
            # 12/7 15차: '법무부'를 본부(기관 코드 하나)로 조용히 정해, 산하 전체로 센 점검표 값과 달라 보였다. 본부만 셌다고 알린다
            db = getattr(self.market_tool, "db", None)
            own = db.rows("SELECT name FROM obj_agency WHERE agency_code = ?", [code]) if db is not None else []
            if own and own[0]["name"]:
                subs = db.rows("SELECT count(*) AS n FROM obj_agency WHERE name LIKE ?", [own[0]["name"].strip() + " %"])
                if subs and subs[0]["n"]:
                    warnings.append(s.ToolWarning(code="OUT_OF_SCOPE", message=(
                        f"'{own[0]['name']}'({code}) 한 기관 코드만 셌습니다. 산하 기관 {subs[0]['n']}곳은 넣지 않았습니다"
                        "(산하 전체 값은 공고번호로 물을 때 '상위 기관 산하 전체' 줄에 같은 방식으로 나옵니다).")))
            p = p.model_copy(update={"agency_code": code})
        peer, code, notes, ctx = None, p.agency_code, [], None
        if p.notice_no:
            found = self._record(p.notice_no)
            if isinstance(found, s.ToolError):
                return found, warnings
            record, ctx = found
            peer = self.baselines.lookup(ctx.budget_krw, award_method(record), ctx.agency_type, clean_text(record.get("bidNtceNm")))
            code = code or record.get("dminsttCd") or record.get("ntceInsttCd")
            if peer is None:
                notes.append("유사 공고 층의 표본이 30개 미만이라 기준선을 내지 않았습니다.")
        market, tool = None, self.market_tool
        if code and not p.notice_no and self._unknown_agency(code):
            return s.ToolError(code="NOT_FOUND", message=UNKNOWN_AGENCY), warnings
        if code:
            result, more = self._agency_stats(code, p.lookback_months)
            warnings += more
            # 12/6 대조 테스트: 경쟁입찰 낙찰이 0건이면 유찰률까지 버려, 순위에는 있는 기관 유찰률이 조회에서 사라졌다
            if not isinstance(result, s.ToolError) and (result.sample_size or result.failed_sample_size):
                market = result
        if peer is not None and peer.private_switch_rate is not None:
            notes.append("유찰 뒤 수의계약은 보통 재공고 입찰까지 유찰됐을 때 법령이 허용하는 절차입니다(자료에 유찰 1건만 보이면 중간 공고가 자료에 없거나 다른 수의계약 사유일 수 있습니다). 비율은 의도를 뜻하지 않습니다.")
        profile = self._agency_profile(code, p.lookback_months, market) if code else None
        size = outlook_size(market, peer)
        figures = key_figures(market, peer, overall(self.baselines.data), self.baselines.failed_of(peer.group) if peer else None)
        # 12/8 16차: 감리 공고를 기관 전체 값(주로 구축 사업)으로 '낮음'이라 매겼는데 감리 유사 공고 값은 반대였다
        graded = self._grade(figures, peer, ctx.budget_krw if ctx else None, profile)
        # 12/8 4차 점검(원인 7): 수의계약·카탈로그 등록 공고에도 경쟁 입찰 기준으로 '참가 매우 많음' 등급을 붙였다.
        # 경쟁 입찰이 아닌 공고는 등급을 매기지 않고 그렇다고 적는다(기관·유사 공고 값은 그대로 보인다)
        if graded and not p.notice_no:
            # 12/8 18차: 같은 기관을 공고번호로 물으면 유사 공고 기준 등급이 나와 기관명 조회 등급과 정반대로 보였다
            notes.append("이 등급은 기관 전체 공고 기준입니다. 특정 공고번호로 물으면 그 공고와 비슷한 공고(금액대·낙찰방법·기관유형) 기준 등급이 "
                         "먼저 나와 이 등급과 다를 수 있습니다.")
        if p.notice_no and (why := non_competitive(record)):
            graded = []
            notes.append(f"이 공고는 {why}이라 경쟁 입찰 등급(경쟁 강도·유찰 위험)을 매기지 않았습니다. 아래 값은 같은 기관·유사 경쟁 공고의 참고값입니다.")
        out = self._with_notice(MarketOutlook(
            notice_no=p.notice_no, display_text=join(grade_table(graded), chart_text(figures), self._basis_line(tool, p.lookback_months, market),
                                                     warning_line(warnings)), grades=graded,
            grade_table=grade_table(graded), summary=summary(figures),
            key_figures=figures, chart_text=chart_text(figures),
            sample_size=size, market=market, peer_baseline=peer, agency_profile=profile, notes=notes), p.notice_no)
        block = join(agency_profile_lines(profile), notice_block(out.notice, short=True))
        return (out.model_copy(update={"display_text": join(out.display_text, block)}) if block else out), warnings

    def _agency_stats(self, code: str, months: int) -> tuple[Any, list[s.ToolWarning]]:
        """기관 통계의 단 하나의 계산 경로. 12/7 원인 분석: 공고번호로 찾으면 공고 전날까지, 기관명으로 찾으면 11/30까지 세어
        같은 기관 유찰률이 도구마다 달랐다. 이제 모든 도구가 동결 기준일(11/30)까지 같은 기간으로 센다."""
        return self.market_tool.run(s.MarketStatsInput(agency_code=code, lookback_months=months))

    def _basis_line(self, tool: Any, months: int, market: Any) -> str:
        """12/6 꼬리물기 3차: '전체 유찰률'이 도구마다 50.4%·32%·36~48%로 달랐고, 기관 값의 12·36개월 기준이 섞여 보였다.
        경쟁 전망의 세 값과 등급 경계가 각각 어떤 기간·단위인지 한 줄로 적는다."""
        from src.market import DATA_START

        end = self.market_tool.store.as_of if self.market_tool else None
        parts = []
        if market is not None and tool is not None:
            day = tool.store.as_of
            parts.append(f"해당 기관 {day.isoformat()}까지 {months}개월 안에 마지막 공고가 나온 사업(어느 도구·조회 방식이든 같은 기간)")
        parts.append(f"유사 공고·전체 {DATA_START:%Y-%m}~{end.isoformat() if end else ''}")
        parts.append("사업 = 재공고 묶음 하나")
        parts.append("등급 = 최근 12개월 기관 분포의 5분위" + ("(조회 기간이 달라 참고용)" if months != 12 else ""))
        return "기준: " + " · ".join(parts)

    def _agency_profile(self, code: str, months: int | None = None, market: Any = None) -> AgencyProfile | None:
        """기관의 낙찰 업체 상위 5곳, 추정가격·낙찰률 사분위, 결과 모름 비율(동결 자료 11/30 기준).
        12/7 15차: 이 칸만 자료 전체 기간이라 같은 화면에서 '낙찰 사업 18개'와 '낙찰 7건', 경고의 '0건'이 함께 나왔다.
        이제 위 기관 통계와 같은 기간으로 세고, 낙찰률 사분위는 기관 통계의 값을 그대로 쓴다(계산 하나)."""
        db = getattr(self.market_tool, "db", None)
        if db is None:
            return None
        from src.baselines import SIDE_SQL
        from src.market import months_before

        months = months or 12
        start = months_before(self.market_tool.store.as_of, months)
        end = self.market_tool.store.as_of
        win = " AND n.notice_date > CAST(? AS DATE) AND n.notice_date <= CAST(? AS DATE)"
        span = [start.isoformat(), end.isoformat()]
        # 2차 점검: 추정가격 사분위까지 조회 기간으로 좁히면 기간마다 기관 중앙값이 출렁여 등급 기준(scale_apart)이 바뀐다. 사분위는 전체 기간
        whole = db.rows("""SELECT quantile_cont(n.budget_krw, [0.25, 0.5, 0.75]) AS budget_q FROM v_notice n
                           WHERE n.agency_code = ? AND n.is_latest AND n.stage = 'bid'""", [code])  # fmt: skip
        head = db.rows("""SELECT count(*) AS n, avg(CASE WHEN r.notice_no IS NULL THEN 1.0 ELSE 0.0 END) AS unknown,
                                 quantile_cont(n.budget_krw, [0.25, 0.5, 0.75]) AS budget_q
                          FROM v_notice n LEFT JOIN (SELECT DISTINCT from_id AS notice_no FROM link_resulted_in) r ON r.notice_no = n.notice_no
                          WHERE n.agency_code = ? AND n.is_latest AND n.stage = 'bid'""" + win, [code, *span])  # fmt: skip
        if not head or not head[0]["n"]:
            return None
        # 12/6 꼬리물기: 수의계약(낙찰률 99.9% 안팎)이 섞여 경쟁 전망의 낙찰률 범위와 달랐다. 경쟁 전망과 같은 기준(수의 제외, 100% 이하)
        rate_n, rate_q = 0, []
        if market is not None and not isinstance(market, s.ToolError):
            rate_n = int(getattr(market, "rate_sample_size", 0) or 0)
            iqr, med = getattr(market, "award_rate_iqr", None), getattr(market, "median_award_rate_pct", None)
            if iqr and med is not None and rate_n >= 5:
                rate_q = [iqr[0], med, iqr[1]]
        # 12/8 4차 점검(원인 1): 낙찰 업체를 개찰 건(공고)으로 세어 '결과 아는 사업 4건' 옆에 '낙찰 6건'이 나왔다. 사업 묶음으로 센다
        winners = db.rows("""SELECT c.name, count(DISTINCT n.notice_group) AS wins, sum(a.award_amount_krw) AS total,
                                    count(DISTINCT CASE WHEN regexp_matches(coalesce(n.title, ''), ?) THEN n.notice_group END) AS side
                             FROM v_award a JOIN v_notice n ON n.notice_no = a.notice_no
                             JOIN link_won_by w ON w.from_id = a.award_id JOIN obj_company c ON c.company_id = w.to_id
                             WHERE n.agency_code = ?""" + win + """ GROUP BY c.name ORDER BY wins DESC, total DESC NULLS LAST, c.name LIMIT 5""",
                          [SIDE_SQL, code, *span])  # fmt: skip
        total = db.rows("""SELECT count(DISTINCT n.notice_group) AS n FROM v_award a JOIN v_notice n ON n.notice_no = a.notice_no
                           JOIN link_won_by w ON w.from_id = a.award_id WHERE n.agency_code = ?""" + win, [code, *span])[0]["n"]  # fmt: skip
        h = head[0]
        return AgencyProfile(
            agency_code=code, notices=h["n"], result_unknown_pct=round(float(h["unknown"]) * 100, 1),
            top_winners=[WinnerRow(name=w["name"], wins=w["wins"], total_krw=int(w["total"]) if w["total"] else None,
                                   side_wins=int(w.get("side") or 0) or None) for w in winners],
            winners_total=total,
            budget_quartiles_krw=[int(x) for x in ((whole[0]["budget_q"] if whole else None) or []) if x is not None],
            award_rate_quartiles_pct=[round(float(x), 2) for x in rate_q if x is not None],
            award_rate_n=rate_n, period=f"{start.isoformat()}~{end.isoformat()}({months}개월)")

    def _unknown_agency(self, code: str) -> bool:
        db = getattr(self.market_tool, "db", None)
        return db is not None and not db.rows("SELECT 1 FROM v_agency WHERE agency_code = ?", [code])

    def _grade(self, figures: list[dict[str, Any]], peer: Any, budget: int | None, profile: Any) -> list[dict[str, Any]]:
        """등급 하나의 규칙(공고번호·사전규격 모두 이것). 16차: 감리 공고는 감리 유사 공고 값, 기관 금액대와 10배 넘게 다르면
        유사 공고 값을 먼저 보고, 기관 공고의 결과 모름이 절반을 넘으면 그렇다고 표시한다."""
        if not self.market_tool:
            return []
        side = bool(peer and str(peer.group).startswith("감리·컨설팅"))
        return grades(figures, self.grade_cutoffs(), "side" if side else scale_apart(budget, profile),
                      bool(profile and (profile.result_unknown_pct or 0) > 50))

    def _pre_spec_outlook(self, p: MarketOutlookInput) -> tuple[MarketOutlook | s.ToolError, list[s.ToolWarning]]:
        """사전규격 번호(PS-)면 공고 목록의 금액·기관으로 본다(12/4 점검: 공고 찾기에서 고른 사전규격이 NOT_FOUND).

        낙찰방법을 아직 모르므로 금액대·기관 유형으로 비교한다.
        """
        notices = getattr(self, "notices", None)
        entry = notices.lookup(p.notice_no) if notices is not None else None
        if entry is None:
            return s.ToolError(code="NOT_FOUND", message=s.NOTICE_NOT_FOUND), []
        kind = entry.output().get("agency_type")
        peer = self.baselines.lookup(entry.budget_krw, "", kind, entry.title)
        notes = ["사전규격 단계라 낙찰방법을 아직 몰라 금액대·기관 유형이 같은 공고와 비교했습니다."]
        market, warnings = None, []
        # 12/7 점검: 사전규격 원본에는 기관코드가 없어 기관 통계가 늘 빠졌다. 온톨로지가 이어 둔 기관(issued_by)을 쓴다
        code = entry.agency_code
        if not code and self.market_tool:
            hit = self.market_tool.db.rows("SELECT to_id FROM link_issued_by WHERE from_id = ? AND to_id NOT LIKE 'NM-%'", [entry.notice_no])
            code = hit[0]["to_id"] if hit else None
        if self.market_tool and code and not self._unknown_agency(code):
            result, warnings = self._agency_stats(code, p.lookback_months)
            market = result if not isinstance(result, s.ToolError) and result.sample_size else None
        figures = key_figures(market, peer, overall(self.baselines.data), self.baselines.failed_of(peer.group) if peer else None)
        # 12/8 4차 점검(원인 7): 사전규격만 감리 구분·금액 차이·결과 모름 비중을 빼고 등급을 매겨, 같은 기관이 공고번호로 볼 때와 달랐다
        profile = self._agency_profile(code, p.lookback_months, market) if self.market_tool and code and not self._unknown_agency(code) else None
        graded = self._grade(figures, peer, entry.budget_krw, profile)
        return MarketOutlook(
            notice_no=entry.notice_no, display_text=join(grade_table(graded), chart_text(figures),
                                                         self._basis_line(self.market_tool if market else None, p.lookback_months, market), warning_line(warnings)),
            grades=graded, grade_table=grade_table(graded), summary=summary(figures), key_figures=figures,
            chart_text=chart_text(figures), sample_size=outlook_size(market, peer),
            market=market, peer_baseline=peer, notes=notes), warnings

    # ── 순위 보기 (12/4 점검: "어떤 기관이 유찰이 잦나", "어떤 조건이 경쟁을 줄이나") ──

    def _topic_trend(self, p: MarketOutlookInput) -> tuple[MarketOutlook | s.ToolError, list[s.ToolWarning]]:
        from src.topic_trend import trend, trend_text

        warnings: list[s.ToolWarning] = []
        if p.notice_no or p.agency_code or p.agency_name or p.rank_by:
            warnings.append(s.ToolWarning(code="INPUT_IGNORED", message="주제 흐름을 볼 때는 공고번호·기관·순위 입력을 쓰지 않았습니다."))
        db = getattr(self.market_tool, "db", None)
        if db is None:
            return s.ToolError(code="NOT_FOUND", message="공고 기록을 불러오지 못했습니다.", retryable=False), warnings
        t = trend(db, p.topic or "", getattr(self.audits, "records", None))
        if t["sample_size"]:
            from src.topic_trend import contract_years, winners

            t["winners"] = winners(db, t["notice_nos"], company_key)
            t["contracts"] = contract_years(t["notice_nos"], self._contract, t.get("awarded_by_year"))
        t.pop("notice_nos", None)
        if not t["sample_size"]:
            return s.ToolError(code="NOT_FOUND", message=f"공고명에 '{t['topic']}'이(가) 들어간 공고가 없습니다.", retryable=False), warnings
        out = MarketOutlook(sample_size=t["sample_size"], topic_trend=t)
        whole = overall(self.baselines.data)
        # 12/6 꼬리물기 3차: 연도별 '전체'(공고 단위)와 경쟁 전망의 '전체'(사업 단위 50.4%)가 같은 이름으로 달라 보였다
        # 12/7 꼬리물기 10·11차: 연도별 값(37~48%)과 경쟁 전망의 '전체'(50.4%)를 '같은 방식'이라 적었는데 숫자가 달랐다.
        # 경쟁 전망의 값은 유사 공고 기준선(분석용 사업 묶음)에서 나와 묶는 방식이 다르다. 이 표와 같은 방식의 전체 기간 값을 따로 적는다
        own = (f"같은 방식으로 센 전체 기간 전체 사업 유찰률은 {t['all_failed_rate_pct']:g}%(결과 아는 사업 {t['all_with_result']:,}개)"
               if t.get("all_failed_rate_pct") is not None else None)
        basis = ("기준: 연도별 유찰률은 재공고로 이어진 공고를 한 사업으로 묶고 한 번이라도 유찰되면 유찰로 센 값(결과 아는 사업만)"
                 + (f". {own}" if own else "")
                 + (f". 경쟁 전망의 ‘전체’ {whole['failed_rate'] * 100:.1f}%(사업 {whole['projects']:,}개)는 유사 공고 기준선에서 사업을 다르게 묶어 센 값이라 "
                    "이 표의 값과 견주지 않음" if whole.get("failed_rate") is not None else ""))
        return out.model_copy(update={"display_text": join(trend_text(t, self.market_tool.store.as_of.isoformat()),
                                                           basis, warning_line(warnings))}), warnings

    def _ranking(self, p: MarketOutlookInput) -> tuple[MarketOutlook | s.ToolError, list[s.ToolWarning]]:
        warnings: list[s.ToolWarning] = []
        if p.notice_no or p.agency_code:
            warnings.append(s.ToolWarning(code="INPUT_IGNORED", message="순위를 볼 때는 notice_no·agency_code 를 쓰지 않았습니다."))
        if p.rank_by == "conditions" and (p.agency_type or p.topic or p.lookback_months != 12):
            # 12/6 꼬리물기: agency_type=central 을 넣었는데 말없이 전체 결과가 나왔다
            warnings.append(s.ToolWarning(code="INPUT_IGNORED", message=(
                "조건별 유찰 차이는 전체 기관·자료 전체 기간(2024-01~2026-11-30)으로 미리 센 표 하나뿐이라 "
                "기관 유형·주제·조회 기간으로 좁히지 않았습니다. 기관 유형은 비교할 때 같은 유형끼리 묶는 데만 썼습니다.")))
        if p.rank_by == "conditions":
            rows, rule = self._condition_rows(), (
                "결과를 아는 경쟁입찰 사업마다 첫 공고 하나를 두고, 금액대·낙찰방법·기관 유형·유지관리 여부가 같은 공고끼리 "
                "조건이 있을 때와 없을 때의 유찰률 차이를 합친 값(Mantel-Haenszel). 연관이며 원인이 아니다.")
        elif self.market_tool is None:
            return s.ToolError(code="NOT_FOUND", message="기관 통계를 불러오지 못했습니다.", retryable=False), warnings
        else:
            rows, rule = self._agency_rows(p)
        if p.rank_by == "conditions":
            # 표본은 비교한 사업 수(조건마다 있음+없음, 가장 큰 값)
            table = json.loads(CONDITION_TABLE.read_text(encoding="utf-8")) if CONDITION_TABLE.exists() else []
            size = max((r["with_n"] + r["without_n"] for r in table), default=0)
        else:
            size = sum(r.n for r in rows)
        out = MarketOutlook(sample_size=size, ranking=rows, ranking_rule=rule)
        basis = None
        if p.rank_by == "conditions":
            # 12/7 꼬리물기 5차: 조건표 26,969건과 경쟁 전망 ‘전체’ 26,994개가 설명 없이 달랐다
            whole = overall(self.baselines.data)
            if whole.get("projects") and size and whole["projects"] != size:
                basis = f"기준: 비교한 사업 {size:,}개(전체 {whole['projects']:,}개 중 같은 무리가 있는 사업)"
        head = rank_text(p.rank_by, p.order, rows, p.lookback_months, 5 if p.topic else 10)
        if p.topic and p.rank_by != "conditions":
            from src.topic_trend import topic_pattern

            label = topic_pattern(p.topic)[0]
            n = getattr(self, "_topic_rank_n", None) or 0
            # 12/7 15차: 순위의 '사업 N개'가 주제 흐름의 월별 사업 수 합과 달랐다. 순위는 결과를 아는 사업만 센다고 적는다
            unit = {"avg_participants": "참가 수를 아는 낙찰 사업",
                    "failed_rate": "결과 아는 사업(처음부터 수의계약으로 낙찰된 사업 제외, 주제 흐름의 월별 사업 수보다 적음)"}.get(p.rank_by or "", "사업")
            if p.agency_type:  # 2차 점검: 기관 유형으로 좁힌 값인지 밝힌다
                from src.display import type_label

                unit = f"{type_label(p.agency_type, None) or p.agency_type} 기관의 {unit}"
            head = (f"주제: {label} (최근 {p.lookback_months}개월 {unit} {n:,}개)\n" + (head or "")) if rows else (
                f"최근 {p.lookback_months}개월 공고명에 '{label}'이(가) 들어간 공고는 {n:,}건이지만, 그런 공고가 5건 이상인 기관이 없어 "
                "순위를 매기지 않았습니다. topic 만 넣으면 이 주제의 기관별 공고 수와 낙찰 업체를 볼 수 있습니다.")
        return out.model_copy(update={"display_text": join(head, basis, warning_line(warnings))}), warnings

    def _refine_checklist(self, out: Any, p: ActionPackInput) -> Any:
        """점검표를 확인한 사실로 ☑/☐/☒ 를 매긴다(12/4 KIM: 거의 전부 ☐ 이라 판단에 도움이 안 됨).

        ☒ = 데이터로 유찰과 연관이 뚜렷한 조건이 있음, ☑ = 그 항목에서 걸린 조건이 보이지 않음(초안에 적혀 있음 포함),
        ☐ = 원문으로 확인할 것. 법령 위반 판정이 아니다.
        """
        if isinstance(out, s.ToolError) or out.user_role != "agency" or not out.checklist:
            return out
        import re

        text = p.draft_text or ""
        badge = {b.key: b for b in out.condition_badges}
        brand, ratio = badge.get("brand_named"), badge.get("experience_one_third")
        healthy = out.competition.healthy if out.competition else None
        days = None
        legal_notice: tuple[int, str] | None = None  # (법정 최소 공고기간, 근거) — 공고번호로 물을 때
        legal_sure = False  # 법정 기간을 단정할 수 있는 기관(중앙·지자체)인가
        if text:
            days = notice_days_in(text)
        elif p.notice_no and not isinstance(found := self._record(p.notice_no), s.ToolError):
            ctx = found[1]
            days = ctx.notice_days
            # 12/7 꼬리물기 6차: 점검표가 경쟁이 잘 된 공고 중앙값과만 비교하고 법정 공고기간(협상 40일 등)과는 대조하지 않았다
            try:
                from src.engine.notice_context import required_days

                item = self.audits.book.threshold_item(ctx.law_regime, ctx.notice_date) if ctx.regime_certain else None
                need = required_days(ctx, item["krw"] if item else None)
                if need:
                    law = "지방계약법" if ctx.law_regime == "local" else "국가계약법"
                    kind = "협상계약" if ctx.is_negotiation else "입찰"
                    cut = " · 긴급·재공고 표시로 줄인 기간" if ctx.period_shortened else ""
                    legal_notice = (need, f"{law} 시행령 제35조 {kind} 기준{cut}")
                    # 12/7 15차: 공기업(조달청 대행) 3.6억 공고까지 '법정 최소 40일보다 짧음'으로 단정했다. 공기업·기타 기관은
                    # 계약사무규칙의 고시금액이 달라 같은 기준을 단정할 수 없으니 확인 항목으로 둔다
                    legal_sure = ctx.agency_type in ("central", "local") and ctx.law_binding
                    # 12/8 16차: 첨부에서 긴급입찰공고 사유서를 읽었다고 알리면서 공고기간은 'FAIL(법정 최소보다 짧음)'으로 표시했다
                    if legal_sure and not ctx.period_shortened and any("긴급" in f for f in self._attach_flags(p.notice_no)):
                        legal_sure = False
                        legal_notice = (need, legal_notice[1] + " · 첨부에 긴급 공고 표시가 있어 줄인 기간일 수 있음")
            except Exception:  # noqa: BLE001 - 기준을 못 정하면 중앙값 비교만 한다
                legal_notice = None
        related = {r.name for r in getattr(out, "related_conditions", [])}
        # 12/6 KIM: 공고 점검표가 거의 '확인 필요'였다. 공고번호로 물으면 읽어 둔 첨부 본문(VM)에서 같은 낱말을 찾는다
        attach: list[tuple[str, str]] = []
        if not text and p.notice_no and self.attach_text is not None:
            try:
                key = self.audits._find(p.notice_no)[0] or p.notice_no
                attach = [(name, body) for _, name, body in self.attach_text.docs(key) if not self._GENERIC_DOC.search(name or "")]
            except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 점검표는 낸다
                attach = []

        def said(rx: str) -> bool:
            return bool(text and re.search(rx, text))

        def attach_said(rx: str) -> str | None:
            """낱말이 처음 보이는 첨부 파일 이름(확장자 뺌)."""
            for name, body in attach:
                if re.search(rx, body):
                    return re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name or "첨부")[:40]
            return None

        def judge(item: str, old: str) -> tuple[str, str | None]:
            if item == "상표·규격 지정" and brand is not None and brand.present is not None:
                if brand.present and brand.caveat:
                    # 배지 caveat 와 맞춘다: 유지관리 사업끼리만 보면 구간이 0을 포함한다(12/4 리뷰)
                    return "CHECK", "특정 제품·모델 표기 있음. 유지관리 사업에서는 유찰과의 연관이 불확실"
                if brand.present:
                    return "FAIL", f"특정 제품·모델 표기 있음(조건이 있을 때 유찰 +{brand.risk_diff_pp:g}%p)"
                # 12/8 18차 재확인: 배지는 '제품·모델 이름은 있음(원문 확인)'인데 점검표는 PASS(보이지 않음)라 같은 응답 안에서 어긋났다
                if brand.caveat and "이름" in brand.caveat:
                    return "CHECK", "통계상 특정 제품 지정 표기로 보지 않았으나 제품·모델 이름은 있음(조건 배지 참고, 원문 확인)"
                return "PASS", "특정 제품·모델 표기가 보이지 않음"
            if item == "상표·규격 지정" and brand is None and text:
                # 12/5 재구축: 결과 재판정 뒤 이 조건은 다중 비교 보정에서 통계 신호가 아니게 됐다(+1.8%p, 보정 p≥0.05).
                # 배지는 내지 않지만, 표기가 있으면 ☑(안 보임)로 두지 않는다
                # 12/5 시연 초안: 'GPT-4o 사용'(AI 모델명)과 '동등 이상'이 붙은 Dell 을 놓쳐 ☑ 로 냈다. 이름이 있으면 모두 짚는다
                names = named_products(text)
                if names:
                    return "CHECK", (f"제품·모델·서비스 이름 있음({', '.join(names[:4])}). 특정 상표 지정으로 읽힐 수 있어, 성능 기준으로 "
                                     "바꾸거나 '동등 이상'과 판단 기준(성능 수치)을 함께 적었는지 확인(유찰과의 연관은 통계로 뚜렷하지 않음)")
                return "PASS", "특정 제품·모델 표기가 보이지 않음"
            if item == "상표·규격 지정" and not text and attach:
                # 12/7 꼬리물기 4·5차: 판단 재료는 '특정 제품·모델 이름이 동등 이상 표시 없이 나온다'인데 점검표는 '공고문으로 확인'이고,
                # 어떤 이름인지 근거가 없었다. 읽어 둔 첨부에서 이름과 파일을 함께 적는다
                for name, body in attach:
                    names = named_products(body)
                    if names:
                        doc = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name or "첨부")[:40]
                        return "CHECK", (f"첨부 ‘{doc}’에 제품·모델·서비스 이름 있음({', '.join(names[:4])}). '동등 이상'과 성능 기준을 "
                                         "함께 적었는지 확인(유찰과의 연관은 통계로 뚜렷하지 않음)")
            if item == "참가자격 제한":
                if ratio is not None and ratio.present:
                    return "FAIL", f"실적 금액이 추정가격의 1/3 이상(조건이 있을 때 유찰 +{ratio.risk_diff_pp:g}%p)"
                extra = [n.replace(" 있음", "").replace(" 문구", "") for n in
                         ("지역 요건 있음", "인증 요건 있음", "공동계약 불허 문구") if n in related]  # fmt: skip
                if extra:
                    return "CHECK", "·".join(extra) + " 조건이 있음. 꼭 필요한지 확인"
                if ratio is not None and ratio.present is False and text:
                    return "PASS", "실적 금액 1/3 이상·지역·인증·공동계약 제한이 보이지 않음"
                if ratio is not None and ratio.present is False:
                    return "CHECK", "실적 금액 1/3 이상 조건은 없음. 나머지 자격 조항은 공고문으로 확인"
                return "CHECK", "자격 조항은 공고문으로 확인"
            if item == "공고기간":
                # 12/5 시연 초안: 협상계약 3억에 10일인데 중앙값 비교만 나왔다. 법정 최소(지방계약법 시행령 제35조제5항)를 먼저 본다
                legal = local_nego_days(p, text)
                if days is not None and legal is not None and days < legal:
                    return "FAIL", (f"{days}일로, 지자체 협상계약 법정 공고기간 {legal}일보다 짧음(지방계약법 시행령 제35조제5항. "
                                    "재공고·긴급 등 같은 조 제4항 사유면 제6항에 따라 10일)")
                median = healthy.median_notice_days if healthy else None
                if days is not None and legal_notice:
                    need, why = legal_notice
                    vs = f", 경쟁이 잘 된 유사 공고 중앙값 {median:g}일" if median else ""
                    if days < need and legal_sure:
                        return "FAIL", (f"{days}일로, 법정 최소 {need}일보다 짧음({why}{vs}). "
                                        "긴급·재공고·고시금액 미만이면 같은 조에 따라 줄일 수 있으니 공고문의 단축 사유를 확인")
                    if days < need and "긴급 공고 표시" in why:
                        return "CHECK", f"{days}일로, 일반 기준 {need}일보다 짧지만({why}{vs}) 첨부의 긴급 공고 사유를 확인"
                    if days < need:
                        return "CHECK", (f"{days}일로, 국가계약법 시행령 기준이면 {need}일({why}). 이 기관은 공기업·기타 기관이라 "
                                         f"적용 규정·고시금액과 단축 사유를 계약 부서에 확인{vs}")
                    if median and days < median:
                        return "CHECK", f"{days}일로, 법정 최소 {need}일은 넘지만({why}) 경쟁이 잘 된 유사 공고 중앙값 {median:g}일보다 짧음{self._short_note()}"
                    return "PASS", f"{days}일로, 법정 최소 {need}일 이상({why}){vs}"
                if days is not None and median:
                    if days < median:
                        return "CHECK", f"{days}일로, 경쟁이 잘 된 유사 공고의 중앙값 {median:g}일보다 짧음{self._short_note()}"
                    return "PASS", f"{days}일로, 경쟁이 잘 된 유사 공고의 중앙값 {median:g}일 이상"
                return "CHECK", "공고기간을 확인하지 못함" if not days else f"{days}일(비교할 기준선 없음)"
            words = {"사업기간": r"사업\s*기간|계약\s*기간|착수일로부터|개월",
                     "평가 절차·결과 공개": r"평가\s*결과|결과\s*(공개|통보)",
                     "평가기준 공개": r"평가\s*기준|배점|평가\s*항목|기술\s*평가|가격\s*평가",
                     "소프트웨어사업 절차": r"과업\s*심의|과업내용\s*확정|직접\s*구매|분리\s*발주"}  # fmt: skip
            if text and item in words:
                return ("PASS", "초안에 적혀 있음") if said(words[item]) else ("CHECK", "초안에서 보이지 않음")
            if attach and item in words and old == "CHECK":
                where = attach_said(words[item])
                return ("PASS", f"첨부에 적혀 있음({where})") if where else ("CHECK", "읽은 첨부에서 관련 문구가 보이지 않음")
            return old, "공고문으로 확인" if old == "CHECK" else None

        items = []
        for c in out.checklist:
            status, reason = judge(c.item, c.status)
            items.append(c.model_copy(update={"status": status, "reason": reason}))
        return out.model_copy(update={"checklist": items})

    def _with_related(self, out: Any, text: str | None) -> Any:
        """붙여 넣은 문구·초안에 나온 조건의 전체 통계를 붙인다(12/4 점검: 지역·인증·공동계약 문구에 답이 없었다)."""
        if isinstance(out, s.ToolError) or not text:
            return out
        import re

        from src.facts import subcontract_ban

        rows = {r.name: r for r in self._condition_rows()}
        found = [rows[name] for name, rx in RELATED_WORDS if name in rows and re.search(rx, text)]
        # 12/6 꼬리물기 3차: '하도급 사전승인'을 '하도급 불허'로, 업종 코드 하나를 '업종 2개 이상'으로 붙였다
        codes = set(re.findall(r"(?<!\d)(\d{4})(?!\d)(?=[^\n]{0,3}(?:\)|업종|등록|,|·|\s|$))", " ".join(
            ln for ln in text.splitlines() if re.search(r"업종|등록", ln))))
        found = [r for r in found
                 if not (r.name == "하도급 불허" and not subcontract_ban(text))
                 and not (r.name == "업종 등록 2개 이상 요구" and len(codes) < 2)]  # 12/7: 직접생산확인은 업종 등록이 아니다
        # 공고기간은 10일 이하일 때만 그 조건이다(12/4 점검: 15일 초안에 '10일 이하' 줄이 붙었다)
        days = notice_days_in(text)
        found = [r for r in found if r.name != "공고기간 10일 이하" or (days is not None and days <= 10)]
        # 12/7 꼬리물기 5차: 'CSAP 보유 기업 우선 고려(참가자격 아님)'처럼 가점·우선 고려 문구도 인증 요건(참가자격)으로 잡았다
        # 12/8 16차: 초안의 '실적 금액 요건 없음'을 실적 요건으로, 'CSAP 인증 서비스를 사용'(수행 환경)을 업체 인증 요건으로 잡았다.
        # '없음·두지 않음' 줄과 서비스 사용 줄은 요건 줄에서 뺀다
        service = re.compile(r"(?:CSAP|클라우드\s*보안\s*인증)[^\n.]{0,30}(?:받은|인증된|인증을\s*받은)?\s*(?:서비스|클라우드)[^\n.]{0,20}(?:사용|이용|활용|적용|도입)", re.I)
        lines = [ln for ln in re.split(r"[\n.]", text)]
        for name, rx in (("실적 금액 요건 있음", r"실적"), ("지역 요건 있음", r"소재지|지역\s*제한|지역\s*업체")):
            hit = [ln for ln in lines if re.search(rx, ln)]
            if hit and all(negated(ln) for ln in hit):
                found = [r for r in found if r.name != name]
        cert_lines = [ln for ln in lines if re.search(r"(?<!확)인증(?!명)|ISMS|ISO|(?<![A-Za-z])GS(?![A-Za-z])", ln)
                      and not negated(ln) and not (service.search(ln) and not re.search(r"보유\s*(?:업체|기업|자)|참가\s*자격", ln))]
        if not cert_lines:
            found = [r for r in found if r.name != "인증 요건 있음"]
        if cert_lines and all(re.search(r"우선\s*고려|가점|우대|권장|참가\s*자격\s*(?:이|은)?\s*아(?:님|닌|니)|수행\s*단계|참고", ln) for ln in cert_lines):
            found = [r for r in found if r.name != "인증 요건 있음"]
        # 12/7 꼬리물기 7차: 실적이 정량평가 항목(배점)으로만 나오는데 '실적 금액 요건(참가자격)'으로 잡았다
        exp_lines = [ln for ln in re.split(r"[\n.]", text) if "실적" in ln]
        if exp_lines and all(re.search(r"평가|배점|점수|정량|\d+\s*점", ln) and not re.search(r"참가\s*자격|입찰\s*참가", ln) for ln in exp_lines):
            found = [r for r in found if r.name != "실적 금액 요건 있음"]
        # 12/8 18차 재확인: 금액 없이 '수행실적 1건 이상'만 있는 문구에 '실적 금액 요건 있음'을 붙였다. 금액·배수가 있어야 금액 요건이다
        money = re.compile(r"\d[\d,.]*\s*(?:원|천원|만\s*원|억)|금액|추정\s*가격|사업\s*(?:비|금액|예산)|배\s*(?:이상|의)|\d+\s*%|분의")
        if exp_lines and not any(money.search(ln) for ln in exp_lines):
            found = [r for r in found if r.name != "실적 금액 요건 있음"]
        return out.model_copy(update={"related_conditions": found})

    def _short_note(self) -> str:
        """12/7 15차: 짧은 공고기간을 위험처럼 표시했는데, 조건별 비교에서는 공고기간 10일 이하가 유찰이 더 적었다(반대 방향)."""
        short = next((r for r in self._condition_table() if r.get("label") == "공고기간 10일 이하"), None)
        if not short or short.get("risk_diff_pp", 0) >= 0:
            return ""
        return (f". 다만 조건별 비교에서 공고기간 10일 이하 공고는 유찰이 {abs(short['risk_diff_pp']):g}%p 적었으니"
                " 기간만으로 위험이라 보지 말고 준비 기간이 충분한지만 확인")

    def _condition_table(self) -> list[dict[str, Any]]:
        if getattr(self, "_cond_table", None) is None:
            self._cond_table = json.loads(CONDITION_TABLE.read_text(encoding="utf-8")) if CONDITION_TABLE.exists() else []
        return self._cond_table

    def _condition_rows(self) -> list[Any]:
        import re

        from src.linear_models import RankRow

        table = json.loads(CONDITION_TABLE.read_text(encoding="utf-8")) if CONDITION_TABLE.exists() else []
        table = sorted((r for r in table if r["with_n"] >= 30), key=lambda r: (-r["risk_diff_pp"], r["label"]))
        return [RankRow(rank=i, name=re.sub(r"\s*\([A-Z0-9-]+ 탐지\)", "", r["label"]), value=r["risk_diff_pp"], unit="%p",
                        n=r["with_n"], ci_pp=tuple(r["ci_pp"]), clear=r["signal"]) for i, r in enumerate(table, 1)]

    def _agency_rows(self, p: MarketOutlookInput) -> tuple[list[Any], str]:
        from collections import defaultdict
        from statistics import fmean

        from src.figures import GRADE_MIN_N, level
        from src.linear_models import RankRow
        from src.market import months_before

        tool = self.market_tool
        store = tool.store
        start, end = months_before(store.as_of, p.lookback_months).isoformat(), store.as_of.isoformat()
        values: dict[str, list[float]] = defaultdict(list)
        on_topic = None
        if p.topic:
            import re as _re

            from src.topic_trend import topic_pattern

            rx = _re.compile(topic_pattern(p.topic)[1])
            on_topic = {r["notice_no"] for r in tool.db.rows("SELECT notice_no, title FROM v_notice") if rx.search(r["title"] or "")}
            # 12/7 꼬리물기 7차: 낙찰 기록의 공고번호는 차수가 없어 참가 업체 수 순위가 0건이었다
            on_topic |= {no.rsplit("-", 1)[0] for no in on_topic}
        # 17차: 참가 수 순위는 낙찰 기록(개찰일 기준, 공고 단위), 유찰 순위는 사업 단위(첫 공고일 기준)로 세어
        # 같은 기관의 '낙찰 사업 56개'가 '결과 아는 사업 55개'보다 많았다. 둘 다 같은 사업 행(_groups)에서 센다
        last = {r["notice_group"]: r["last_notice_no"] for r in tool.db.rows("SELECT notice_group, last_notice_no FROM v_notice_group")} \
            if on_topic is not None else {}
        for r in tool._groups(["ln.notice_date > ? AND ln.notice_date <= ?"], [start, end]):
            if on_topic is not None and last.get(r["notice_group"]) not in on_topic:
                continue
            if p.rank_by == "avg_participants":
                if r["participants"] is not None:
                    values[r["agency_code"]].append(r["participants"])
            else:
                values[r["agency_code"]].append(100.0 * bool(r["had_failed"]))
        from src.engine.agency_family_map import BY_CODE

        # 12/7: 같은 기관 무리는 같은 유형으로(해군군수사령부 '기타' → 중앙, 농어촌공사 지역본부 '기타' → 공기업·준정부)
        info = {r["agency_code"]: {**r, "agency_type": BY_CODE.get(r["agency_code"], r["agency_type"])}
                for r in tool.db.rows("SELECT agency_code, name, agency_type FROM v_agency", [])}
        # 주제로 좁히면 기관마다 공고가 적어 표본 기준을 5건으로 낮춘다(순서는 95% 구간의 보수적인 끝이라 작은 표본이 앞서지 않는다)
        min_n = 5 if p.topic else GRADE_MIN_N
        # 2차 점검: 사업 수를 기관 유형·'각 수요기관' 거르기 전에 세어, 지자체로 좁혀도 전국 사업 수가 찍혔다
        self._topic_rank_n = sum(len(v) for code, v in values.items()
                                 if not re.search(r"^\s*각\s*수요\s*기관", (info.get(code) or {}).get("name") or "")
                                 and (p.agency_type is None or (info.get(code) or {}).get("agency_type") == p.agency_type)) if p.topic else None
        kept = [(code, round(fmean(v), 2), len(v), interval(v, p.rank_by == "failed_rate")) for code, v in values.items()
                if len(v) >= min_n
                # 12/7 15차: '각 수요기관(기타)'(디지털서비스 카탈로그 공용 표기)이 실제 기관처럼 유찰률 1위에 올랐다
                and not re.search(r"^\s*각\s*수요\s*기관", (info.get(code) or {}).get("name") or "")
                and (p.agency_type is None or (info.get(code) or {}).get("agency_type") == p.agency_type)]  # fmt: skip
        # 12/4 리뷰: 표본이 작은 기관이 값만 커서 1위에 오르지 않게 95% 구간의 보수적인 끝으로 정렬한다
        # (큰 값부터면 아래 끝이 큰 순, 작은 값부터면 위 끝이 작은 순)
        if p.order == "high":
            kept.sort(key=lambda x: (-x[3][0], -x[2], x[0]))
        else:
            kept.sort(key=lambda x: (x[3][1], -x[2], x[0]))
        cuts = self.grade_cutoffs()[p.rank_by]["cuts"]
        unit = "곳" if p.rank_by == "avg_participants" else "%"
        rows = [RankRow(rank=i, name=(info.get(code) or {}).get("name") or code, code=code,
                        agency_type=(info.get(code) or {}).get("agency_type"), value=value, unit=unit, n=n,
                        level=level(value, cuts), ci_pp=ci) for i, (code, value, n, ci) in enumerate(kept[: p.top], 1)]  # fmt: skip
        what = "평균 참가 업체 수(낙찰된 경쟁입찰)" if p.rank_by == "avg_participants" else "유찰률(유찰 확인된 사업)"
        if p.topic:
            from src.topic_trend import topic_pattern, word_rule

            what = f"공고명에 {word_rule(topic_pattern(p.topic)[1])} 이(가) 들어간 공고의 " + what
        rule = (f"{store.as_of} 기준 최근 {p.lookback_months}개월, 표본 {min_n}건 이상인 기관 {len(kept)}곳의 {what}. "
                "순서는 95% 구간의 보수적인 끝(큰 값부터면 아래 끝)으로 매겨 표본이 작은 기관이 값만으로 앞서지 않게 했다. "
                "등급은 최근 12개월 기관 분포의 5분위. 과거 통계의 상대 위치이며 기관 평가가 아니다.")
        return rows, rule

    def spec_precedents(self, p: SpecPrecedentsInput) -> tuple[SpecPrecedents | s.ToolError, list[s.ToolWarning]]:
        out, warnings = self._spec_precedents(p)
        warnings = ignored_warnings(p) + warnings
        out = pre_spec_error(out, p.notice_no)
        out = self._with_related(out, p.clause_text)
        out = self._with_notice_quotes(out, p)
        return self._with_display(self._with_notice(out, p.notice_no), spec_text, warnings), warnings

    def _with_notice_quotes(self, out: Any, p: SpecPrecedentsInput) -> Any:
        """비슷한 이의와 같은 낱말이 나온 공고 첨부 문구를 짧게(가린 첨부 본문에서, 문구마다 160자 안)."""
        if isinstance(out, s.ToolError) or not p.notice_no or self.attach_text is None or not out.precedents:
            return out
        words = list(dict.fromkeys(w for pr in out.precedents for w in (pr.matched or [])))[:8]
        if not words:
            return out
        try:
            found = self.attach_text.find(self.audits._find(p.notice_no)[0] or p.notice_no, " ".join(words), limit=4)
        except Exception:  # noqa: BLE001 - 첨부 본문을 못 읽어도 응답은 낸다
            return out
        quotes = []
        for row in found.get("passages") or []:
            lines = [ln.strip() for ln in row["text"].split("\n") if ln.strip()]
            best = max(lines, key=lambda ln: (sum(w in ln for w in words), -len(ln)), default="")
            # 12/7 꼬리물기 5차: 같은 문장이 hwp·pdf 두 첨부에서 두 번 나와 근거가 둘인 것처럼 보였다
            if best and len(best) >= 15 and any(w in best for w in words) and len(quotes) < 2                     and not any("".join(q["text"].split())[:60] == "".join(best.split())[:60] for q in quotes):
                quotes.append({"doc_label": row["doc_label"], "text": best if len(best) <= 160 else best[:160] + "…"})
        return out.model_copy(update={"notice_quotes": quotes}) if quotes else out

    def action_pack(self, p: ActionPackInput) -> tuple[ActionPack | s.ToolError, list[s.ToolWarning]]:
        # 첫 화면은 응답할 때 만든다(미리 계산한 결과에는 넣지 않으므로 다시 계산하지 않아도 된다)
        out, warnings = self._action_pack(p)
        if (isinstance(out, s.ToolError) and out.code == "NOT_FOUND" and p.notice_no and not p.draft_text
                and "첨부를 확보하지 못해" in out.message):
            # 12/6 꼬리물기: 첨부가 없는 공고는 공고 정보·기관 기록·계약 방법 안내까지 통째로 못 받았다.
            # 조항·자격 점검만 빼고 나머지는 준다
            warnings = warnings + [s.ToolWarning(code="DOC_NOT_COLLECTED", message=out.message)]
            out = ActionPack(user_role=p.user_role, notice_no=p.notice_no, sample_size=0,
                             summary="이 공고는 첨부를 확보하지 못해 조항·자격 점검은 하지 않았습니다(문제없음이라는 뜻이 아닙니다). "
                                     "공고 정보·기관 기록·계약 방법 안내만 드립니다.")
        warnings = ignored_warnings(p) + warnings
        out = pre_spec_error(out, p.notice_no)
        out = self._with_related(out, p.draft_text)
        out = self._refine_checklist(out, p)
        out = self._with_contract_guide(self._with_notice(out, p.notice_no), p)
        out = self._reconcile_materials(out)
        out = self._reconcile_input(out, p)
        out = self._with_passages(out, p)
        out = self._with_notice_review(out, p)
        if not isinstance(out, s.ToolError) and p.notice_no:
            out = out.model_copy(update={"agency_record": self._agency_record(p.notice_no)})
        if not isinstance(out, s.ToolError) and p.draft_text:
            out = out.model_copy(update={"narrowing_notes": narrowing_notes(p.draft_text, self._condition_rows()),
                                         "ratio_compare": self._ratio_compare(p.draft_text),
                                         "clause_examples": self.attach_text.clause_examples(p.draft_text) if self.attach_text else []})
        return self._with_display(out, action_pack_text, warnings), warnings

    @staticmethod
    def _reconcile_materials(out: Any) -> Any:
        """미리 계산한 판단 재료의 '하도급 불허'를 첨부 요약과 맞춘다(12/6 꼬리물기 3차: 요약은 '사전승인 필요'인데 재료는 '불허')."""
        from src.briefs import SWITCH_BASIS

        if isinstance(out, s.ToolError) or not getattr(out, "judgment_materials", None):
            return out
        facts = " ".join(getattr(out.notice, "attachment_facts", None) or []) if getattr(out, "notice", None) else ""
        lines = []
        for m in out.judgment_materials:
            if "이 공고에 있는 조건 중" in m:
                if facts and "하도급 불허" not in facts:
                    m = re.sub(r",\s*하도급 불허\([^()]*(?:\([^()]*\)[^()]*)*\)|하도급 불허\([^()]*(?:\([^()]*\)[^()]*)*\),\s*", "", m)
                    if re.search(r"것:\s*하도급 불허\(", m) and not re.search(r"\)\s*,", m.split("것:", 1)[1]):
                        continue  # 그 조건 하나뿐이었으면 줄째로 뺀다
                if SWITCH_BASIS.strip() not in m:
                    m = m.replace(". 경쟁을 넓히려면", SWITCH_BASIS + ". 경쟁을 넓히려면", 1)
            lines.append(m)
        return out.model_copy(update={"judgment_materials": lines})

    @staticmethod
    def _reconcile_input(out: Any, p: ActionPackInput) -> Any:
        """이음매 검사(입력 ↔ 안내). 12/6 기획서 대조:
        - 입력에 '공동수급은 허용하지 않는다'가 있는데 자격 미달 안내가 '공동수급 허용 여부를 확인하세요'였다.
        - 입력·첨부에 '공동수급체 구성원 모두 자격을 갖춰야'가 있는데 '함께 참여할 수 있습니다'라고 했다(꼬리물기 3차 B2.3).
        - 조건 통계 문장에 '원인이 아님'이 빠져 있었다(기획서 시나리오 2)."""
        from src.facts import _CONSORTIUM_NO

        if isinstance(out, s.ToolError):
            return out
        facts = " ".join(getattr(out.notice, "attachment_facts", None) or []) if getattr(out, "notice", None) else ""
        text = p.draft_text or ""
        # 3차 점검: '나라장터 공고 항목은 공동수급 불허, 공고 첨부에는 허용 문구가 있음' 병기 속 낱말에 걸려 불허로 단정했다
        banned = bool(_CONSORTIUM_NO.search(text)) or ("공동수급 불허" in facts and "허용 문구" not in facts and "허용·불허" not in facts)
        all_members = bool(re.search(r"구성원\s*(?:은|는)?\s*(?:모두|전원|각각|모든)[^.\n]{0,30}(?:자격|요건)", text))
        items = []
        for e in getattr(out, "eligibility", None) or []:
            if e.advice and "공동수급" in e.advice and e.status == "NOT_MET":
                if banned:
                    e = e.model_copy(update={"advice": "요건 미달입니다. 입력한 글(공고문)에 공동수급 불허가 있어 다른 회사와 함께 참여해 보완할 수 없습니다."})
                elif all_members:
                    e = e.model_copy(update={"advice": "요건 미달입니다. 공동수급체 구성원 모두가 자격을 갖춰야 한다는 문구가 있어, 함께 참여해도 이 요건은 보완되지 않습니다."})
            items.append(e)
        lines = []
        for m in getattr(out, "judgment_materials", None) or []:
            if "조건이 있을 때 " in m and "유찰이 약" in m and "원인" not in m:
                m += " 연관이며 원인이라는 뜻은 아닙니다."
            lines.append(m)
        update: dict[str, Any] = {}
        if items:
            update["eligibility"] = items
        if lines:
            update["judgment_materials"] = lines
        return out.model_copy(update=update) if update else out

    _DRAFT_TECH = re.compile(r"기술[^\d\n]{0,15}(\d{2})\s*(?:점|%)")
    _DRAFT_PRICE = re.compile(r"가격[^\d\n]{0,15}(\d{1,2})\s*(?:점|%)")

    def _ratio_compare(self, draft: str) -> str | None:
        """초안에 적은 기술:가격 비율이 최근 12개월 공고(나라장터 평가 비율 칸)에서 얼마나 쓰였는지. 비율이 없으면 None."""
        from collections import Counter

        from src.market import months_before

        t, pr = self._DRAFT_TECH.search(draft or ""), self._DRAFT_PRICE.search(draft or "")
        if not t or not pr or int(t.group(1)) + int(pr.group(1)) != 100:
            return None
        want = f"{int(t.group(1))} : {int(pr.group(1))}"
        as_of = self.market_tool.store.as_of
        start = months_before(as_of, 12).isoformat()
        latest: dict[str, dict[str, Any]] = {}
        for r in (getattr(self.audits, "records", None) or {}).values():
            cur = latest.get(r.get("bidNtceNo"))
            if cur is None or (r.get("bidNtceOrd") or "") > (cur.get("bidNtceOrd") or ""):
                latest[r.get("bidNtceNo")] = r
        seen: list[tuple[str, str]] = []
        for no, r in latest.items():
            day = (r.get("bidNtceDt") or "")[:10]
            ratio = _record_fields(r)["tech_price_ratio"]
            if ratio and start <= day <= as_of.isoformat() and r.get("ntceKindNm") != "취소공고":
                seen.append((ratio, f"{no}-{r.get('bidNtceOrd')}", day))
        if not seen:
            return None
        counts = Counter(x[0] for x in seen)
        total = len(seen)
        top = ", ".join(f"{k} {v:,}건({v / total:.0%})" for k, v in counts.most_common(3))
        same = sorted((x for x in seen if x[0] == want), key=lambda x: x[2], reverse=True)[:2]
        examples = f" 예: {', '.join(x[1] for x in same)}" if same else ""
        return (f"초안 {want}. 최근 12개월({start}~{as_of.isoformat()}) 평가 비율이 적힌 공고 {total:,}건 중 "
                f"많이 쓴 비율은 {top}이고, 초안과 같은 비율은 {counts.get(want, 0):,}건입니다.{examples}. "
                "나라장터 공고 항목 기준이며, 사업 성격(유지관리·구축)별로 나누지 않은 값입니다.")

    attach_text: Any = None  # src.attach_text.AttachText (VM 에만 있는 가린 첨부 본문, 12/5)

    def _with_notice_review(self, out: Any, p: ActionPackInput) -> Any:
        """실제 공고 첨부를 정확도 70% 이상 규칙에만 대 본 검토 후보(12/6 KIM 승인). 본문이 없으면 그대로."""
        from src.review_candidates import notice_rules

        if isinstance(out, s.ToolError) or not p.notice_no or self.attach_text is None or out.user_role != "agency":
            return out
        rules = notice_rules()
        if not rules:
            return out
        notice = self.audits._find(p.notice_no)[0] or p.notice_no
        try:
            docs = self.attach_text.docs(notice)
        except Exception:  # 본문 DB 읽기 실패는 다른 칸에 영향을 주지 않는다
            return out
        text = "\n".join(body for _, _, body in docs)
        if not text.strip():
            return out
        n = out.notice
        method = "negotiation" if n is not None and "협상" in (n.contract_method or "") else None
        prepared = self.audits.prepare_text(text, n.budget_krw if n else None, method, n.agency_type if n else None)
        if isinstance(prepared, s.ToolError):
            return out
        output, _ = self.audits.run_prepared(prepared)
        if isinstance(output, s.ToolError):
            return out
        return out.model_copy(update={"review_candidates": review_candidates(output, self.audits.book, rules)})

    def _with_passages(self, out: Any, p: ActionPackInput) -> Any:
        """질문에 맞는 첨부 구절(12/5 KIM: "이것도 원문이 없어?"). 본문 파일이 없는 서버면 그렇다고만 적는다."""
        if isinstance(out, s.ToolError) or not (p.question and p.notice_no):
            return out
        notice = self.audits._find(p.notice_no)[0] or p.notice_no
        if self.attach_text is None:
            return out.model_copy(update={"attachment_note": NO_ATTACH_TEXT})
        found = self.attach_text.find(notice, p.question)
        if not found["docs"]:
            note = "이 공고는 읽을 수 있는 첨부 본문이 없습니다. 나라장터 공고 원문을 확인하세요."
        elif not found["passages"]:
            note = f"첨부 {found['docs']}개에서 '{p.question}'에 맞는 구절을 찾지 못했습니다. 나라장터 공고 원문을 확인하세요."
        else:
            note = (f"첨부 {found['docs']}개에서 질문 낱말({', '.join(found['terms'])})이 많이 겹치는 구절 {len(found['passages'])}개입니다. "
                    "연락처·담당자 이름은 가렸고, 전체 내용은 나라장터 공고 원문에 있습니다.")
            missing = found.get("missing") or []
            best = max((x.get("matched") or 0 for x in found["passages"]), default=0)
            if missing:
                note = (f"첨부 전체에 질문 낱말 '{', '.join(missing)}'이(가) 한 번도 나오지 않습니다. 아래 구절은 다른 낱말만 겹친 것이라 "
                        "질문의 답이 아닐 수 있습니다. " + note)
            elif len(found["terms"]) >= 3 and best * 2 < len(found["terms"]):
                note = f"질문 낱말 {len(found['terms'])}개 중 {best}개까지만 한 구절에 함께 나와, 딱 맞는 구절은 아닐 수 있습니다. " + note
        keep = ("doc_kind", "doc_label", "file_name", "text")
        return out.model_copy(update={"attachment_passages": [AttachPassage(**{k: x[k] for k in keep}) for x in found["passages"]],
                                      "attachment_note": note})

    def _with_contract_guide(self, out: Any, p: ActionPackInput) -> Any:
        """계약 방법 안내(12/4 KIM: 계약 방법 질문에 법령 근거로 답하게)."""
        from src.contract_guide import CLOUD_WORDS, SW_WORDS, guide, regime_of, similar_contracts
        from src.engine.money import budget_from_text, parse_money

        if isinstance(out, s.ToolError):
            return out
        if out.notice is not None:
            n = out.notice
            budget, text, method = n.budget_krw, n.title or "", n.contract_method or ""
            regime = regime_of(n.agency_type)
        else:
            text = p.draft_text or ""
            # 12/5 품질 시험 O01·O03: 사용자가 넣은 예산·기관 유형을 먼저 쓴다(지자체 초안에 국가계약법 안내 방지)
            budget = p.budget_krw or budget_from_text(text) or parse_money(text)
            method = text + (" 협상" if p.contract_method == "negotiation" else "")
            regime = regime_of(p.agency_type, text)
        cloud = bool(CLOUD_WORDS.search(text))
        rows = guide(budget, regime, sw=bool(SW_WORDS.search(text)) or out.notice is not None, cloud=cloud, nego="협상" in method)
        similar = similar_contracts(self.audits.records, budget, cloud)
        return out.model_copy(update={"contract_guide": [ContractRule(**r) for r in rows],
                                      "similar_contracts": SimilarContracts(**similar) if similar else None})

    @staticmethod
    def _with_display(out: Any, make: Any, warnings: list[s.ToolWarning]) -> Any:
        """질문에 맞춘 첫 화면(12/4 KIM), 끝에 경고 한 줄. 오류면 그대로."""
        if isinstance(out, s.ToolError):
            return out
        from src.display import passage_lines

        # 12/6 꼬리물기: 질문으로 찾은 구절이 공고 정보·지난 회차 아래에 묻혔다. 질문했으면 구절을 맨 위에 둔다
        found = passage_lines(out) if make is action_pack_text and getattr(out, "attachment_note", None) else None
        if found:
            # 12/7 꼬리물기 5차(3건): 질문마다 공고 요약·기관 통계·법령 안내 약 1만 자가 되풀이돼 찾은 구절이 묻혔다.
            # 질문이 있으면 찾은 구절과 공고 핵심 한 덩어리만 보이고, 나머지는 data 에 그대로 둔다
            return out.model_copy(update={"display_text": finish_display(join(
                found, notice_block(getattr(out, "notice", None), short=True),
                "공고 요약·점검표·기관 기록·계약 방법 안내는 question 없이 부르면 화면에 보입니다(응답 data 에는 모두 있음).",
                warning_line(warnings)))})
        return out.model_copy(update={"display_text": finish_display(join(notice_block(getattr(out, "notice", None)), make(out), warning_line(warnings)))})

    def _spec_precedents(self, p: SpecPrecedentsInput) -> tuple[SpecPrecedents | s.ToolError, list[s.ToolWarning]]:
        warnings: list[s.ToolWarning] = []
        history = None
        if p.notice_no:
            present, output, prepared = self._notice_present(p.notice_no)
            if isinstance(output, s.ToolError):
                return output, warnings
            evidence = self._notice_evidence(p.notice_no, output, prepared)
        else:
            present = text_present(p.clause_text or "")
            evidence = text_evidence(p.clause_text or "")
            if said := stated_evidence(p.clause_text or ""):
                evidence["experience_one_third"] = [e | {"doc_kind": "pasted"} for e in said]
            if self.history is not None:
                result, more = self.history.run(s.ClauseHistoryInput(mode="clause", clause_text=p.clause_text))
                warnings += more
                history = None if isinstance(result, s.ToolError) else result
        found = badges(self.stats, present, self._maintenance(p.notice_no) if p.notice_no else None, evidence)
        found = with_brand_note(found, self._brand_texts(p.notice_no, prepared) if p.notice_no else [p.clause_text or ""])
        if not p.notice_no:
            found = self._pasted_badges(found, p.clause_text or "")
        size = sum(b.with_n + b.without_n for b in found[:1]) + (history.similar_count if history else 0)
        precedents, types, note = self._precedents(p)
        return SpecPrecedents(notice_no=p.notice_no, sample_size=size, condition_badges=found, clause_history=history,
                              precedents=precedents, precedent_types=types, precedents_note=note,
                              pasted_note=None if p.notice_no else self._brand_note(p.clause_text or "")), warnings  # fmt: skip

    @staticmethod
    def _pasted_badges(found: list[ConditionBadge], text: str) -> list[ConditionBadge]:
        """12/5 품질 시험 S08: 실적 이야기가 없는 붙여 넣은 문구에는 '실적 금액 1/3(알 수 없음)' 줄을 보이지 않는다."""
        return [b for b in found if not (b.key == "experience_one_third" and "실적" not in text)]

    @staticmethod
    def _brand_note(text: str) -> str | None:
        """12/5 품질 시험 S08: 붙여 넣은 문구에 제품·모델명이 있으면 그 사실을 한 줄로 짚는다."""
        # 12/5 시연 초안: AI 모델명(GPT-4o)도 짚고, 줄마다 '동등 이상'이 있는지 따로 본다(한 곳에만 있어도 전체를 동등으로 보던 문제)
        open_, fixed = [], []
        for line in (text or "").splitlines():
            for name in named_products(line):
                (open_ if _BRAND_OK.search(line) else fixed).append(name)
        if not open_ and not fixed:
            return None
        parts = []
        if fixed:
            parts.append(f"글에 특정 제품·모델 이름({', '.join(dict.fromkeys(fixed))})이 '동등 이상' 같은 문구 없이 있습니다. "
                         "특정 상표 지정으로 읽힐 수 있어 성능 기준으로 바꿀지 확인하세요.")
        if open_:
            parts.append(f"'{', '.join(dict.fromkeys(open_))}'에는 '동등 이상' 문구가 있으니, 동등 여부를 판단할 성능 기준도 함께 적혀 "
                         "있는지 확인하세요.")
        return " ".join(parts) + " 비슷한 상표·규격 이의 사례가 아래에 있습니다."

    def _queries(self, p: SpecPrecedentsInput) -> list[str]:
        """검색할 문구: 붙여 넣은 문구, 또는 공고 문서에서 이의 유형 낱말이 많은 조항 3개."""
        if p.clause_text:
            return [p.clause_text]
        prepared = self._prepared(p.notice_no or "")
        if isinstance(prepared, s.ToolError):
            return []
        return self._clause_queries(prepared)

    @staticmethod
    def _clause_queries(prepared: Any) -> list[str]:
        from src.precedents import types_of
        from src.signals import _View

        view = _View(prepared.docs)
        clauses = [c.text for d in view.docs if d.doc_kind in ("notice", "rfp", "sow") for c in view.clauses.get(d.doc_id, ())
                   if 20 <= len(c.text) <= 400 and types_of(c.text) and types_of(c.text) != ["기타"]]
        ranked = sorted(range(len(clauses)), key=lambda i: (-len(types_of(clauses[i])), i))
        return [clauses[i] for i in sorted(ranked[:3])]

    def _precedents(self, p: SpecPrecedentsInput | None,
                    queries: list[str] | None = None) -> tuple[list[Precedent], list[TypeAcceptance], str | None]:  # fmt: skip
        """queries 를 주면(초안) 그 문구로 찾고, 아니면 p 의 공고나 문구로 찾는다."""
        if self.precedent_index is None:
            return [], [], PRECEDENTS_PENDING
        seen, out, wanted = set(), [], []
        stored = self._stored(p.notice_no) if p is not None and p.notice_no and queries is None else None
        searches = ([(stored["precedent_types"], [self.precedent_index.by_key[h["key"]] | {"score": h["score"], "matched": h.get("matched", [])}
                                                  for h in stored["precedents"] if h["key"] in self.precedent_index.by_key])]
                    if stored else (self.precedent_index.search(text, k=3) for text in (queries if queries is not None else self._queries(p))))  # fmt: skip
        from src.precedents import only_boilerplate, weak_match

        year = self._notice_year(p.notice_no) if p is not None and p.notice_no else None
        for types, hits in searches:
            wanted += [t for t in types if t not in wanted]
            for h in hits:
                if only_boilerplate(h.get("matched")) or (stored and weak_match(h.get("matched"))):
                    continue
                text_key = re.sub(r"\W", "", h.get("excerpt") or "")[:120]
                if text_key in seen:
                    continue  # 12/7 13차: 같은 문장·같은 답변이 키만 달리 세 번 나와 건수가 부풀었다
                seen.add(text_key)
                if year and str(h.get("year") or "0").isdigit() and int(h["year"]) > year:
                    continue  # 12/6 꼬리물기 3차: 2024 공고에 2026 의견을 '과거 사례'로 보였다
                if h["key"] not in seen and len(out) < 3:
                    seen.add(h["key"])
                    out.append(Precedent(key=h["key"], year=h["year"], types=h["types"], accepted=h["accepted"],
                                         excerpt=h["excerpt"], reply_gist=h["reply_gist"], score=h["score"],
                                         matched=h.get("matched", [])))  # fmt: skip
        rates = [TypeAcceptance(type=t, **self.precedent_index.rates[t]) for t in wanted if t in self.precedent_index.rates]
        note = None if out else "같은 유형의 비슷한 과거 사전규격 이의를 찾지 못했습니다."
        return out, rates, (note or PRECEDENTS_NOTE)

    def _notice_year(self, notice: str) -> int | None:
        try:
            found = self._record(notice)
        except (KeyError, TypeError):
            return None
        if isinstance(found, s.ToolError):
            return None
        day = str(found[0].get("bidNtceDt") or "")[:4]
        return int(day) if day.isdigit() else None

    def _draft_pack(self, p: ActionPackInput) -> tuple[ActionPack | s.ToolError, list[s.ToolWarning]]:
        """공고 전 초안 본문으로 만드는 실행 재료(12/3). 공고번호 경로와 같은 계산을 초안 한 개에 적용한다.

        초안 본문은 저장하지 않는다. 응답에는 초안 문장 중 규칙에 걸린 조항(clause_rewrites.before)만 들어갈 수 있다.
        """
        from src.briefs import (REQUIREMENT_LABEL, _short, agency_guidance, check_words, checklist, eligibility,
                                experience_ratio, notice_signals)  # fmt: skip
        from src.engine.money import format_krw

        from src.engine.money import budget_from_text

        read_budget = None
        if p.budget_krw is None and (read_budget := budget_from_text(p.draft_text or "")):
            p = p.model_copy(update={"budget_krw": read_budget})  # 12/5 질문 은행 #22: 초안의 '추정가격 9천만원'을 예산으로 쓴다
        # 12/6 KIM 빌더 PDF 시험: 낙찰방법·기관 유형을 안 넣으면 '기타' 묶음(최저가 공고까지 섞여 평균 참가 10.77곳)과 비교했다.
        # 넣지 않았으면 초안 글에서 '협상에 의한 계약'과 지자체(○○시·군·구 등)를 읽어 쓴다
        from src.contract_guide import regime_of

        inferred = []
        if p.contract_method is None and re.search(r"협상에\s*의한\s*계약|협상\s*계약", p.draft_text or ""):
            p = p.model_copy(update={"contract_method": "negotiation"})
            inferred.append("낙찰방법 협상에 의한 계약")
        if p.agency_type is None and regime_of(None, p.draft_text or "") == "local":
            p = p.model_copy(update={"agency_type": "local"})
            inferred.append("기관 유형 지자체")
        prepared = self.audits.prepare_text(p.draft_text or "", p.budget_krw, p.contract_method, p.agency_type)
        if isinstance(prepared, s.ToolError):
            return prepared, []
        output, warnings = self.audits.run_prepared(prepared)
        if isinstance(output, s.ToolError):
            return output, warnings
        output = _draft_experience(output, p.draft_text or "")
        signals = notice_signals(self.audits.book, prepared.docs)
        ratio = experience_ratio(output, p.budget_krw)
        written = stated_ratio(p.draft_text or "")
        if ratio is None and written is not None:
            ratio = written  # 금액이 아니라 '추정가격의 1/3 이상'처럼 비율로 적은 초안
        present = {"brand_named": "brand_named" in signals,
                   "experience_one_third": (None if p.budget_krw is None and written is None
                                            else bool(ratio and ratio >= 1 / 3))}
        from src.signals import evidence_from_docs

        found = badges(self.stats, present, None,
                       evidence_from_docs(prepared.docs) | {"experience_one_third": ratio_evidence(output, p.budget_krw)
                                                             or stated_evidence(p.draft_text or "")})
        found = with_brand_note(found, [p.draft_text or ""])
        shown = [b for b in found if b.present]
        # 2차 점검: 감리·ISP·컨설팅 초안도 구축 사업 기준선과 비교했다. 초안 앞부분(사업명이 있는 곳)으로 성격을 본다
        peer = self.baselines.lookup(p.budget_krw, "협상" if p.contract_method == "negotiation" else "", p.agency_type,
                                     (p.draft_text or "")[:300])
        materials, questions = self._pack_lines(peer, shown, "이 초안")
        if peer is None:
            materials.append("예산(budget_krw)을 넣으면 같은 금액대·낙찰방법·기관 유형 공고의 기준선과 비교합니다." if p.budget_krw is None
                             else "유사 공고 층의 표본이 30개 미만이라 기준선을 내지 않았습니다.")
        if p.budget_krw is None:
            materials.append("예산을 모르면 '실적 금액 ≥ 추정가격의 1/3' 조건은 판단하지 않습니다.")
        if read_budget:
            materials.append(f"예산은 초안에 적힌 금액({format_krw(read_budget)})으로 읽었습니다. 다르면 budget_krw 로 넣어 주세요.")
        if inferred:
            materials.append(f"{'·'.join(inferred)}은(는) 초안 글에서 읽었습니다. 다르면 contract_method·agency_type 으로 넣어 주세요.")
        # 12/6 꼬리물기 3차: 초안에 공고일·마감일이 있어 기간을 셌는데도 '공고일을 알 수 없어'라고 했다
        days = notice_days_in(p.draft_text or "")
        materials.append(DRAFT_NOTE if days is None else
                         f"붙여 넣은 초안 한 개만 보았습니다. 공고기간은 초안에 적힌 날짜로 센 {days}일입니다.")
        materials += [f"초안의 자격요건: {REQUIREMENT_LABEL.get(r.kind, r.kind)} "
                      f"({format_krw(r.value) if r.kind == 'experience_amount' and isinstance(r.value, int) else _short(str(r.value), 40)})"
                      for r in output.requirements[:8]]
        precedents, types, _ = self._precedents(None, self._clause_queries(prepared))
        common = {"notice_no": None, "sample_size": peer.projects if peer else 0, "competition": peer,
                  "condition_badges": found, "precedents": precedents, "precedent_types": types}
        if p.user_role == "sme":
            for b in shown:
                questions.append(f"'{b.label}' 조건이 과업 수행에 꼭 필요한지, 완화할 수 있는지 사전규격 의견으로 물어볼 수 있습니다.")
            # 12/7 15차: 회사 정보 없이 초안을 넣으면 초안의 자격요건(업종 1468·중소기업)이 빈 목록으로 왔다. 회사 정보가 없어도
            # 찾은 요건은 '확인 필요'로 보여 준다
            profile = p.company_profile or s.CompanyProfile()
            items = eligibility(output.requirements, profile)
            found_text = text_eligibility(p.draft_text or "", profile)
            if found_text:  # 문구에서 읽은 지역·업종 판정이 있으면 같은 요건의 엔진 항목은 뺀다
                items = [i for i in items if not (i.requirement == "지역 요건" and any(f.requirement.startswith("본사") for f in found_text))
                         and not (i.requirement.startswith("업종코드") and i.status != "NOT_MET" and any(f.requirement.startswith("업종 등록")
                                                                            and str(i.required) in str(f.required).split("·") for f in found_text))]
            items += found_text + [OTHER_ELIGIBILITY]
            pack = ActionPack(user_role="sme", summary="초안 기준 참여 판단 재료입니다. 참여 여부는 회사가 판단합니다.",
                              judgment_materials=materials, questions_to_raise=questions, eligibility=items, **common)
        else:
            # 2차 점검(D1 t6): 발주자 초안은 자격요건이 빈 목록이었다. 문구에서 읽은 업종·지역·중소기업 요건을 판단 재료로 적는다
            read = text_eligibility(p.draft_text or "", s.CompanyProfile())
            if read:
                materials.append("초안 문구에서 읽은 자격요건: " + " · ".join(i.requirement for i in read))
            materials += [d.replace("이 공고", "이 초안") for d in guidance_lines(agency_guidance(peer, ratio, None, signals), shown)]
            rewrites = [s.ClauseRewrite(rule_id=f.rule_id, category=f.category, before=f.quoted_clause,
                                        after=f.suggested_rewrite, guideline_ref=f.guideline_ref) for f in output.findings]
            pack = ActionPack(user_role="agency", judgment_materials=materials, clause_rewrites=rewrites,
                              checklist=checklist(self.audits, output),
                              review_candidates=review_candidates(output, self.audits.book, None, p.budget_krw),
                              summary=("공고 전 초안 점검 재료: 초안에서 찾은 조건, 유사 공고에서 유찰·이의가 잦았던 조건, "
                                       "경쟁이 잘 된 공고의 기준선, 초안 조항과 비슷한 과거 사전규격 이의입니다."), **common)
        check_words({"materials": pack.judgment_materials, "questions": pack.questions_to_raise, "summary": pack.summary})
        return pack, warnings

    @staticmethod
    def _pack_lines(peer: s.PeerBaseline | None, shown: list[ConditionBadge],
                    subject: str = "이 공고") -> tuple[list[str], list[str]]:  # fmt: skip
        materials: list[str] = []
        if peer is not None:
            materials.append(f"유사 공고({peer.group}) {peer.projects}개 사업: 유찰 {round(peer.failed_rate * 100, 1):g}%"
                             + (f", 평균 참가 {peer.avg_participants}곳" if peer.avg_participants is not None else "")
                             # 12/6 KIM(초안만, 공고는 미리 계산한 결과와 맞춤): 평균 10.77곳·중앙값 3곳처럼 소수의 다수 참가 공고가 평균을 끌어올린다. 중앙값을 같이 적는다
                             + (f"(중앙값 {peer.median_participants:g}곳)" if subject == "이 초안" and peer.avg_participants is not None
                                and getattr(peer, "median_participants", None) is not None else "")
                             + (f", 유찰 뒤 수의계약 {round(peer.private_switch_rate * 100, 1):g}%" if peer.private_switch_rate is not None else ""))
        for b in shown:
            materials.append(f"{subject}에 '{b.label}' 조건이 있습니다. 금액대·낙찰방법·기관 유형·유지관리 여부가 같은 공고끼리 비교하면 이 조건이 있을 때 "
                             f"유찰이 약 {b.risk_diff_pp:.1f}%p 많았습니다(95% 구간 {b.ci_pp[0]:.1f}~{b.ci_pp[1]:.1f}%p, 조건 있음 {b.with_n}건)."
                             + (" " + b.caveat if b.caveat else ""))
        return materials, []

    def _action_pack(self, p: ActionPackInput) -> tuple[ActionPack | s.ToolError, list[s.ToolWarning]]:
        if p.draft_text:
            return self._draft_pack(p)
        assert p.notice_no
        brief, warnings = self.briefs.run(s.BriefInput(notice_no=p.notice_no, user_role=p.user_role,
                                                       company_profile=p.company_profile))  # fmt: skip
        if isinstance(brief, s.ToolError):
            stored = self._stored_pack(p.notice_no, p.user_role)
            if stored is None:
                return brief, warnings
            return self._stored_eligibility(stored, p), [s.ToolWarning(
                code="PRECOMPUTED", message=PACK_NOTE_PROFILE if p.company_profile and p.user_role == "sme" else PACK_NOTE)]
        present, output, prepared = self._notice_present(p.notice_no)
        found = badges(self.stats, present, self._maintenance(p.notice_no), self._notice_evidence(p.notice_no, output, prepared))
        found = with_brand_note(found, self._brand_texts(p.notice_no, prepared))
        shown = [b for b in found if b.present]
        peer = brief.peer_baseline
        materials, questions = self._pack_lines(peer, shown)
        if p.user_role == "sme":
            materials += [w for w in brief.risk_warnings if w.startswith("[")]
            for b in shown:
                questions.append(f"'{b.label}' 조건이 과업 수행에 꼭 필요한지, 완화할 수 있는지 사전규격 의견으로 물어볼 수 있습니다.")
            summary = "참여 판단 재료: 유사 공고의 경쟁·유찰 통계와 이 공고의 조건입니다. 참여 여부는 회사가 판단합니다."
            return ActionPack(user_role="sme", notice_no=p.notice_no, sample_size=peer.projects if peer else 0,
                              summary=summary, judgment_materials=materials, questions_to_raise=questions,
                              competition=peer, condition_badges=found, eligibility=brief.eligibility,
                              report_url=None), warnings  # fmt: skip  (보고서 링크는 meta.report_url, 12/6)
        # 유사 공고 줄은 위에서 이미 넣었으므로 발주자 안내의 같은 줄은 뺀다
        materials += guidance_lines(brief.failure_risk_assessment.drivers, shown)
        summary = "공고 전 점검 재료: 유사 공고에서 유찰·이의가 잦았던 조건과 경쟁이 잘 된 공고의 기준선입니다."
        return ActionPack(user_role="agency", notice_no=p.notice_no, sample_size=peer.projects if peer else 0,
                          summary=summary, judgment_materials=materials, competition=peer, condition_badges=found,
                          clause_rewrites=brief.before_after_clause_table, checklist=brief.pre_notice_checklist,
                          report_url=None), warnings  # fmt: skip  (보고서 링크는 meta.report_url, 12/6)
