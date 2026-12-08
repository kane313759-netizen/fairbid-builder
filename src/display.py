"""도구마다 질문에 맞는 '첫 화면'(display_text)을 코드로 만든다 (12/4 KIM: 질문에 맞게 한눈에).

- 공고 찾기: 공고 표
- 경쟁 전망: 5단계 등급 + 글자 막대 (src/figures.py)
- 조건·이의: 조건마다 있음/없음과 유찰 차이 막대, 비슷한 이의의 수용 여부와 유형별 수용률
- 의견서·점검표: 입찰기업은 자격 충족 표, 발주기관은 점검표와 경쟁이 잘 된 공고의 기준선

LLM 없이 만든다. 같은 응답이면 같은 글이다(결과 해시 유지). 응답에 있는 값만 쓴다.
"""

from __future__ import annotations

import re

from typing import Any

BAR = 20
TYPE_LABEL = {"central": "중앙", "local": "지자체", "public_corp": "공기업", "other": "기타"}
ACCEPTED = {"accepted": "수용", "partial": "일부 수용", "rejected": "불수용", "unknown": "알 수 없음"}
CHECK = {"PASS": "☑", "FAIL": "☒", "CHECK": "☐"}
ELIGIBLE = {"MET": "☑ 충족", "NOT_MET": "☒ 미달", "UNKNOWN": "☐ 확인 필요"}


def short_krw(value: int | None) -> str:
    """표에 넣을 짧은 금액: 15.3억, 5,380만."""
    if not value:
        return "-"
    if value >= 100_000_000:
        return f"{value / 100_000_000:,.1f}억".replace(".0억", "억")
    return f"{value // 10_000:,}만"


def _cell(text: Any, limit: int = 40) -> str:
    s = " ".join(str(text or "-").split()).replace("|", "/")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _bar(value: float, top: float) -> str:
    return "▇" * max(1, round(value / top * BAR)) if value > 0 and top > 0 else "·"


def join(*parts: str | None) -> str | None:
    text = "\n\n".join(p for p in parts if p)
    return text or None


SHORT_WARNING = {
    "PRECOMPUTED": "회사 정보 없이 미리 계산한 결과입니다(자격 조항과 회사 정보를 넣으면 회사 기준으로 봅니다).",
    "LOW_SAMPLE": "표본이 적은 값은 비우거나 '표본 적음'으로 표시했습니다.",
}


def stats_basis_line(sample_size: int | None) -> str:
    """통계 첫 화면 끝의 기준 한 줄(기준일·표본·연관이지 원인이 아님)."""
    size = f", 표본 {sample_size:,}건" if sample_size else ""
    return f"기준: 2026-11-30 동결 자료{size}. 과거 공고에서 관찰된 차이이며, 원인이나 효과를 뜻하지 않습니다."


_PRIVATE_NAME = re.compile(r"\(주\)|㈜|주식회사|\(유\)|유한회사")


def type_label(kind: str | None, name: str | None) -> str:
    """기관 유형 이름. 나라장터를 쓰는 민간 회사는 '기타' 대신 '민간'(12/7 꼬리물기 5차: 순위에 민간 회사가 공공기관처럼 보였다)."""
    if kind == "other" and _PRIVATE_NAME.search(name or ""):
        return "민간"
    return TYPE_LABEL.get(kind or "", "")


_BASIS = re.compile(r"^(?:표본 |유찰률 )?기준:\s*(.+?)[.\s]*$")


def finish_display(text: str | None) -> str | None:
    """화면 곳곳의 '기준:' 줄을 빼서 맨 아래 '기준' 한 줄로 모은다(12/7 KIM: 설명은 한 번만, 답 맨 아래에)."""
    if not text:
        return text
    body, basis = [], []
    for line in text.split("\n"):
        m = _BASIS.match(line)
        if m:
            if m.group(1) not in basis:
                basis.append(m.group(1))
        else:
            body.append(line)
    parts = [b for b in basis if "동결 자료" not in b] + ["2026-11-30 동결 자료", "과거 관찰값이며 원인·효과를 뜻하지 않음"]
    return join(re.sub(r"\n{3,}", "\n\n", "\n".join(body)).strip(), "기준: " + " · ".join(parts))


def warning_line(warnings: list[Any]) -> str | None:
    """첫 화면 끝의 참고 한 줄. 짧고 덜 단정적으로(12/4 KIM: 한계는 말하되 치명적이지 않고 짧게).

    화면에 없는 값(낙찰률)에 대한 경고는 뺀다. 원래 경고는 응답의 meta.warnings 에 그대로 있다.
    """
    seen: list[str] = []
    for w in warnings:
        if w.code == "LOW_SAMPLE" and "낙찰률" in w.message:
            continue
        said = w.message if w.message.startswith("회사 정보는 첨부에서") else SHORT_WARNING.get(w.code, w.message)
        if said not in seen:
            seen.append(said)
    return ("참고: " + " ".join(seen)) if seen else None


# ── 순위 보기 ──


def rank_text(rank_by: str, order: str, rows: list[Any], months: int, min_n: int = 10) -> str | None:
    """기관 순위(유찰률·평균 참가 업체 수, 95% 구간) 또는 조건 순위(뚜렷한 조건만 막대, 나머지는 한 줄)."""
    if not rows:
        return "조건에 맞는 기관이 없습니다(표본 10건 이상인 기관만 셉니다)."
    if rank_by == "conditions":
        clear = [r for r in rows if r.clear]
        other = [r.name for r in rows if not r.clear]
        top = max((abs(r.value) for r in clear), default=1) or 1
        lines = ["조건별 유찰 차이 (같은 금액대·낙찰방법·기관 유형·유지관리 여부끼리 비교, 보정 뒤에도 뚜렷한 조건만)",
                 "  + 는 조건이 있을 때 유찰이 늘어난 쪽, - 는 줄어든 쪽"]
        for r in clear:
            lines.append(f"  {r.value:+g}%p {_bar(abs(r.value), top)} [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}] {r.name} (조건 있는 사업 {r.n:,}개)")
        # 12/6 꼬리물기: 구간이 0을 넘지 않는데 '뚜렷한 차이 없음'이라 모순처럼 보였다. 여러 조건 동시 비교 보정 때문임을 적는다
        edge = [r for r in rows if not r.clear and (r.ci_pp[0] > 0 or r.ci_pp[1] < 0)]
        for r in edge:
            lines.append(f"  ○ {r.name} {r.value:+g}%p [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}]: 이 조건 하나만 보면 차이가 있으나, "
                         f"조건 {len(rows)}개를 함께 비교한 보정 뒤에는 우연과 구분되지 않음")
        rest = [n for n in other if n not in {r.name for r in edge}]
        if rest:
            lines.append(f"  뚜렷한 차이 없음: {', '.join(rest[:2])}" + (f" 외 {len(rest) - 2}개" if len(rest) > 2 else ""))
        lines.append("  '뚜렷함' 기준: 95% 구간이 0을 넘지 않고, 여러 조건을 함께 비교한 보정(Holm) 뒤에도 p<0.05")
        if any(r.name == "공고기간 10일 이하" for r in clear):
            # 12/6 꼬리물기 3차: 점검표는 긴 공고기간을 기준으로 보는데 이 줄은 짧을수록 유찰이 적어 반대로 읽혔다
            lines.append("  공고기간 10일 이하에서 유찰이 적은 것은 연관일 뿐이며 공고기간을 줄이라는 뜻이 아님"
                         "(짧은 공고에는 성격이 다른 공고가 섞일 수 있음. 점검표의 공고기간 기준선은 경쟁이 잘 된 공고의 중앙값)")
        return "\n".join(lines)
    title = {("failed_rate", "high"): "유찰이 잦은 기관", ("failed_rate", "low"): "유찰이 드문 기관",
             ("avg_participants", "high"): "참가 업체가 많은 기관", ("avg_participants", "low"): "참가 업체가 적은 기관"}[(rank_by, order)]
    top = max(r.value for r in rows) or 1
    grade = "경쟁 강도" if rank_by == "avg_participants" else "유찰 위험"
    # 12/7 꼬리물기 5차: 막대 길이와 순서가 어긋나 보였다(순서는 95% 구간의 보수적인 끝). 순서 기준을 머리줄에 적는다
    edge = "아래 끝" if order == "high" else "위 끝"
    unit = "낙찰 사업" if rank_by == "avg_participants" else "사업"
    lines = [f"{title} (최근 {months}개월, {unit} {min_n}개 이상인 기관 {len(rows)}곳, 순서는 95% 구간 {edge} 기준)"]
    for r in rows:
        kind = type_label(r.agency_type, r.name)
        ci = f" [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}]" if r.ci_pp else ""
        lines.append(f"  {r.rank:>2}. {_bar(r.value, top)} {r.value:g}{r.unit}{ci} {unit} {r.n:,}개  {_cell(r.name, 24)}"
                     f"{f' ({kind})' if kind else ''} · {grade} {r.level}")
    return "\n".join(lines)


# ── 공고 찾기 ──


# 12/8 16차: '클라우드융합서비스_'(각 수요기관·한도액 등록)를 놓치고, 실제 계약인 '…용역(카탈로그계약)'을 등록 공고로 셌다
_CATALOG = re.compile(r"^\s*(?:디지털|클라우드\s*융합)\s*서비스\s*[_\-]|카탈로그\s*(?:등록|구매\s*등록)")
# 2차 점검: 같은 분류 정규식이 4곳에서 달랐다(ISP 는 'ISP사업'에서 안 맞음). src.baselines.SIDE 하나만 쓴다
from src.baselines import SIDE as _SIDE  # noqa: E402


def _side_title(title: str) -> bool:
    """감리·영향평가·ISP·컨설팅 공고명인가. 17차: 'AI 영상분석 및 컨설팅 용역'처럼 본 과업 뒤에 '컨설팅'이 붙은 공고까지 뺐다."""
    from src.baselines import notice_kind

    if kind := notice_kind(title):  # 12/8: 낱말 규칙으로 갈리지 않는 공고명은 정해 둔 성격을 쓴다
        return kind == "side"
    m = _SIDE.search(title)
    if not m:
        return False
    only_consult = not re.search(r"감리|영향\s*평가|ISMP|정보화\s*전략|ISP(?![A-Za-z])", title)
    return not (only_consult and re.search(r"구축|개발|운영|유지\s*(?:관리|보수)|분석|플랫폼|시스템\s*(?:도입|고도화)", title))


def notice_table(items: list[dict[str, Any]], total: int | None = None, next_offset: int | None = None,
                 keyword: str | None = None, direct: bool = False) -> str | None:
    """공고 표. direct = 공고번호로 바로 찾은 표(17차: 찾은 공고 자신을 '성격이 다른 공고'로 적었다). 깔대기 첫 단계라, 성격이 다른 공고(카탈로그 등록, 본 사업이 아닌 감리·영향평가 등)를 표 아래에 짚어 둔다."""
    if not items:
        return None
    results = any(it.get("result") for it in items)
    winners = any(it.get("winner") for it in items)
    # 12/7 꼬리물기 5차: 사전규격의 금액은 부가세 포함 배정예산인데 '추정가격' 칸에 넣어 본공고 추정가격과 같은 기준처럼 보였다
    price = "추정가격(배정예산÷1.1)" if all(it.get("stage") == "pre_spec" for it in items) else "추정가격"
    rows = [f"| # | 공고명 | 수요기관 | {price} | 마감 | 공고번호 |" + (" 결과 |" if results else "") + (" 낙찰 업체 |" if winners else ""),
            "|---|---|---|---|---|---|" + ("---|" if results else "") + ("---|" if winners else "")]
    chains = []
    for i, it in enumerate(items, 1):
        deadline = str(it.get("deadline") or "")[:16].replace("T", " ") or "-"
        again = " (재공고)" if it.get("earlier_notice_nos") and "재공고" not in str(it.get("title") or "") else ""
        kind = type_label(it.get("agency_type"), it.get("agency_name"))
        agency = f"{_cell(it.get('agency_name'), 20)}{f' ({kind})' if kind else ''}"
        # 12/7 15차: 사전규격과 본공고가 섞인 표에서 사전규격 값(배정예산÷1.1)이 본공고 추정가격과 같은 칸 이름으로 324.2억·322.7억처럼 보였다
        est = short_krw(it.get("budget_krw")) + (" (사전규격, 배정예산÷1.1)" if it.get("stage") == "pre_spec" and price == "추정가격"
                                                  and it.get("budget_krw") else
                                                  " (추정가격 칸 비어 배정예산÷1.1)" if it.get("budget_basis") == "assigned_vat_incl_est"
                                                  and it.get("stage") == "bid" else "")
        rows.append(f"| {i} | {_cell(it.get('title'))}{again} | {agency} | {est} | "
                    f"{deadline} | {it.get('notice_no')} |" + (f" {RESULT_LABEL.get(it.get('result'), '-')} |" if results else "")
                    + (f" {_cell(it.get('winner'), 18) if it.get('winner') else '-'} |" if winners else ""))
        if it.get("earlier_notice_nos"):  # 12/5 품질 시험 O05·S01: 재공고 이력(이번 공고 ← 앞 공고와 그 결과)
            earlier = it["earlier_notice_nos"]
            states = it.get("earlier_results") or [None] * len(earlier)
            # 12/7 꼬리물기 9차: 나라장터 '이전 공고번호'를 따라가면 낙찰된 지난 회차까지 이어져, 낙찰 뒤에 재공고가 붙은 것처럼 읽혔다
            cut = next((k for k, r in enumerate(states) if r == "awarded"), len(earlier))
            line = f"  {i}번 재공고 이력: {it.get('notice_no')}(이번)" + "".join(
                f" ← {no}({'모름·재공고 이어짐' if r == 'unknown' else RESULT_LABEL.get(r, '-')})" for no, r in zip(earlier[:cut], states[:cut]))
            if cut < len(earlier):
                line += " · 지난 회차(낙찰로 끝난 앞 사업): " + " ← ".join(
                    f"{no}({RESULT_LABEL.get(r, '-')})" for no, r in zip(earlier[cut:], states[cut:]))
            chains.append(line)
    # 12/6 꼬리물기 3차: 27억 카탈로그 등록 건이 '낙찰' 사업처럼 읽혔고, 감리·영향평가가 본 사업과 섞여 해석됐다
    catalog = [str(i) for i, it in enumerate(items, 1) if _CATALOG.search(str(it.get("title") or ""))]
    side = [str(i) for i, it in enumerate(items, 1)
            if not direct and _side_title(str(it.get("title") or "")) and not (keyword and _SIDE.search(keyword))
            and str(i) not in catalog]
    notes = []
    if catalog:
        notes.append(f"  {'·'.join(catalog)}번은 카탈로그 등록(디지털서비스·클라우드융합서비스) 공고(실제 발주가 아니라 등록·한도액)라 금액·결과를 다른 공고와 같이 보지 않습니다")
    if side:
        notes.append(f"  {'·'.join(side)}번은 감리·영향평가·ISP·컨설팅 공고로, 구축·운영 공고와 성격이 달라 함께 해석하지 않습니다")
    if any(it.get("earlier_notice_nos") for it in items) or len(items) > 1:
        notes.append("  재공고 이력은 나라장터 공고의 '이전 공고번호' 항목을 따라 묶습니다(낙찰로 끝난 앞 공고는 지난 회차로 따로 적음). 그 항목이 없는 지난 회차는 공고번호로 물으면 보입니다")
    more = f"조건에 맞는 공고 {total}건 중 {len(items)}건" if total is not None else f"{len(items)}건"
    if next_offset is not None:
        more += f", 다음 쪽은 offset={next_offset}"
    if chains:
        more += "\n" + "\n".join(chains)
    if notes:
        more += "\n" + "\n".join(notes)
    return "\n".join(rows) + f"\n{more}"


RESULT_LABEL = {"awarded": "낙찰", "failed": "유찰", "cancelled": "취소", "unknown": "모름"}


# ── 조건 배지 ──


def badge_lines(badges: list[Any]) -> str | None:
    """있는 조건은 막대·구간·근거까지, 없거나 알 수 없는 조건은 한 줄씩 짧게(12/4 점검: 관련 없는 막대가 눈을 흐림)."""
    if not badges:
        return None
    top = max(b.risk_diff_pp for b in badges) or 1
    # 12/6 기획서 시나리오 2: '원인 아님(관련성)' 문구가 화면에 없었다
    lines = ["조건 (같은 층끼리 비교했을 때 조건이 있으면 유찰이 늘어난 정도. 연관이며 원인은 아님)"]
    for b in badges:
        if b.present is not True:
            lines.append(f"  {'○ 없음' if b.present is False else '? 알 수 없음'}  {b.label}"
                         + ("  (추정가격을 알면 계산)" if b.present is None and "추정가격" in b.label else "")
                         + (f"  ({b.note})" if getattr(b, "note", None) else ""))
            continue
        lines.append(f"  ● 있음  {b.label}")
        lines.append(f"      {_bar(b.risk_diff_pp, top)} +{b.risk_diff_pp:g}%p [{b.ci_pp[0]:g}~{b.ci_pp[1]:g}] (조건 있는 사업 {b.with_n:,}개)")
        if getattr(b, "caveat", None):
            lines.append("      참고: 유지관리 사업끼리만 보면 차이가 뚜렷하지 않습니다.")
        found = [e for e in b.evidence if e.excerpt or e.matched]
        if found:
            lines.append("      근거: " + " / ".join(f"{e.doc_kind} \"{_cell(e.excerpt or e.matched, 50)}\"" for e in found))
    return "\n".join(lines)


def related_lines(rows: list[Any]) -> str | None:
    """붙여 넣은 글에 나온 조건의 전체 통계. 보정 뒤 뚜렷하지 않으면 숫자 대신 '뚜렷한 차이 없음'."""
    if not rows:
        return None
    lines = ["글에 나온 조건의 전체 통계 (조건이 있을 때 유찰 차이)"]
    for r in rows:
        if r.clear:
            said = f"{r.value:+g}%p [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}]"
        elif r.ci_pp[0] > 0 or r.ci_pp[1] < 0:
            said = f"{r.value:+g}%p [{r.ci_pp[0]:g}~{r.ci_pp[1]:g}], 여러 조건 함께 비교한 보정 뒤에는 뚜렷하지 않음"
        else:
            said = "뚜렷한 차이 없음"
        lines.append(f"  {'●' if r.clear else '○'} {r.name}: {said} (조건 있는 사업 {r.n:,}개)")
    return "\n".join(lines)


def precedent_lines(precedents: list[Any], types: list[Any]) -> str | None:
    """비슷한 이의의 수용 여부 개수와, 답변으로 판단된 의견 중 유형별 수용률 막대."""
    parts = []
    if precedents:
        count: dict[str, int] = {}
        for p in precedents:
            count[p.accepted] = count.get(p.accepted, 0) + 1
        said = " · ".join(f"{ACCEPTED[k]} {count[k]}" for k in ("accepted", "partial", "rejected", "unknown") if k in count)
        parts.append(f"비슷한 과거 사전규격 이의 {len(precedents)}건: {said}")
        for p in precedents:  # 고른 이유: 같은 유형 안에서 겹친 낱말(12/5 KIM)
            words = getattr(p, "matched", None) or []
            if words:
                parts.append(f"  · {p.year} {ACCEPTED[p.accepted]} ({'·'.join(p.types)}) 겹친 말: {', '.join(words)}")
    shown = [t for t in types if t.accepted_rate is not None]
    if shown:
        lines = ["유형별 수용률 (기관 답변으로 수용 여부를 판단할 수 있었던 의견 중)"]
        for t in shown:
            pct = round(t.accepted_rate * 100, 1)
            lines.append(f"  {_bar(pct, 100)} {pct:g}% {t.type} (n={t.decided:,})")
        parts.append("\n".join(lines))
    return "\n".join(parts) or None


# ── 의견서·점검표 ──


def peer_line(peer: Any) -> str | None:
    if peer is None:
        return None
    group = " · ".join(TYPE_LABEL.get(g, g) for g in peer.group.split(" · "))
    bits = [f"유찰 {peer.failed_rate * 100:.1f}%"]
    if peer.avg_participants is not None:
        bits.append(f"평균 참가 {peer.avg_participants:g}곳")
    if peer.private_switch_rate is not None:
        bits.append(f"유찰 뒤 수의계약 {peer.private_switch_rate * 100:.1f}%")
    return f"유사 공고({group}) {peer.projects:,}개 사업: " + " · ".join(bits)


def healthy_lines(peer: Any) -> str | None:
    h = peer.healthy if peer else None
    if h is None:
        return None
    # 17차: 0.47%가 '0%'로 보여 진짜 0(실적·지역 요건)과 구별되지 않았다. 1% 미만은 소수 한 자리로 적는다
    pct = lambda v: "-" if v is None else f"{v * 100:.1f}%" if 0 < v < 0.01 else f"{v * 100:.0f}%"  # noqa: E731
    days = "-" if h.median_notice_days is None else f"{h.median_notice_days:g}일"
    return (f"경쟁이 잘 된 유사 공고(3곳 이상 참가해 낙찰) {h.projects:,}개의 조건\n"
            f"  공고기간 중앙값 {days} · 실적 금액 요건 {pct(h.experience_amount_requirement_share)} · "
            f"지역 요건 {pct(h.region_requirement_share)} · 인증 요건 {pct(h.certification_requirement_share)} · "
            f"공동계약 불허 {pct(h.joint_contract_ban_share)}")


def eligibility_lines(items: list[Any]) -> str | None:
    if not items:
        return None
    lines = ["자격 요건 (회사 정보 기준)"]
    for e in items:
        need = short_krw(e.required) if isinstance(e.required, int) and e.required >= 10_000 else (e.required or "-")
        have = short_krw(e.company_value) if isinstance(e.company_value, int) and e.company_value >= 10_000 else (
            e.company_value if e.company_value is not None else "모름")
        if isinstance(e.required, bool) or e.required is None:  # 중소기업 여부·그 밖의 문구
            need = "해당" if e.required else "-"
            have = {True: "예", False: "아니오"}.get(e.company_value, have) if isinstance(e.company_value, bool) else have
        if e.requirement == "그 밖의 자격 문구":
            lines.append(f"  {ELIGIBLE[e.status]}  그 밖의 자격 문구 — {e.advice}")
            continue
        lines.append(f"  {ELIGIBLE[e.status]}  {_cell(e.requirement, 50)} — 요건 {need}, 회사 {have}")
    return "\n".join(lines)


def checklist_lines(items: list[Any]) -> str | None:
    if not items:
        return None
    rows = [f"  {CHECK[c.status]} {c.item}" + (f" — {c.reason}" if getattr(c, "reason", None) else "") for c in items]
    return "공고 전 점검표 (☑ 걸린 조건 안 보임 · ☐ 확인할 것 · ☒ 유찰과 연관이 뚜렷한 조건 있음)\n" + "\n".join(rows)


def numbered(title: str, items: list[str]) -> str | None:
    if not items:
        return None
    return title + "\n" + "\n".join(f"  {i}. {t}" for i, t in enumerate(items, 1))


NOT_COLLECTED = "첨부: 이 공고는 첨부를 확보하지 못해 공고 목록 정보와 과거 통계로만 답합니다."
NO_ATTACHMENT = "첨부: 원문 없음(공고에 첨부 파일이 없음)."


def result_line(notice: Any) -> str | None:
    """이 공고의 개찰 결과 한 줄."""
    result = getattr(notice, "result", None)
    if result is None:
        return None
    if result == "unknown":  # 12/5 KIM: 왜 모르는지 한 줄. 모름 7,173건의 세 갈래(개찰 전, 협상, 전자 개찰 기록 없음)
        opened = str(getattr(notice, "open_date", None) or getattr(notice, "opened_at", None) or "")
        if opened[:10] > "2026-11-30":
            # 12/5 품질 시험 J03: 11/30 뒤에 나온 취소·변경 공고는 동결 자료에 없다
            why = "개찰일이 통계 기준일(2026-11-30) 이후라 결과를 넣지 않았습니다. 그 뒤의 취소·변경 공고도 반영하지 않았습니다"
        elif "협상" in (getattr(notice, "contract_method", None) or ""):
            # 블라인드 시험: '협상 계약은 결과가 안 올라오는 경우가 많다'는 일반화가 결과가 있는 협상 공고와 어긋났다
            why = "이 협상 계약 공고는 나라장터 개찰·낙찰·계약 기록에서 결과를 찾지 못했습니다"
        else:
            why = "나라장터 개찰·낙찰·계약 기록에서 결과를 찾지 못했습니다(직접·우편 제출 입찰 등)"
        return f"결과: 모름. {why}(유찰로 세지 않음)."
    parts = ["낙찰" if result == "awarded" else "유찰"]
    if result == "failed" and getattr(notice, "failed_reason", None):
        parts.append(f"유찰 사유(나라장터 개찰결과) {notice.failed_reason}")
    if notice.participants is not None:
        parts.append(f"참가 {notice.participants}곳")
    if notice.award_rate_pct is not None:
        parts.append(f"낙찰률 {notice.award_rate_pct:g}%(예정가격 대비)")  # 12/6: 추정가격 대비로 읽혀 100% 넘는 것처럼 보였다
    if notice.opened_at:
        parts.append(f"실제 개찰 {notice.opened_at}")  # 12/6: 공고의 개찰 예정일과 달라 두 값처럼 보였다
    tail = " (수의계약)" if notice.private_contract else ""
    line = "결과: " + " · ".join(parts) + tail
    winner = getattr(notice, "winner_name", None)
    amount = getattr(notice, "award_amount_krw", None)
    if winner or amount:
        final = getattr(notice, "final_award_date", None)
        line += "\n낙찰: " + " · ".join(x for x in (winner, f"{amount:,}원(부가세 포함)" if amount else None,
                                                    f"최종낙찰일 {final}" if final else None) if x)
    if getattr(notice, "bids", None):
        line += "\n투찰 업체(개찰 순위): " + bid_text(notice.bids, getattr(notice, "bids_total", None), getattr(notice, "participants", None))
    if getattr(notice, "contract", None):
        line += "\n" + contract_text(notice.contract, amount)
        if getattr(notice, "result", None) == "failed" and not winner:
            # 22차: 개찰은 유찰인데 계약현황에 계약이 있어 서로 어긋나 보였다. 두 자료를 그대로 두고 관계를 적는다
            line += "\n  (개찰결과는 유찰인데 계약현황에는 이 공고번호의 계약이 있음. 유찰 뒤 수의계약 등으로 맺은 계약일 수 있으니 계약 방법은 나라장터 계약현황 확인)"
    return line


def contract_text(c: dict, award_krw: int | None = None) -> str:
    """계약현황(나라장터) 한 줄: 총 계약금액·계약일·종료일·장기계속 차수·공동수급 구성."""
    bits = []
    if c.get("total_krw"):
        bits.append(f"총 계약금액 {c['total_krw']:,}원")
        # 12/8 18차 재확인: 낙찰금액과 계약금액이 9원 달라 서로 다른 값처럼 보였다. 차이를 적고 어느 자료 값인지 밝힌다
        if award_krw and c["total_krw"] != award_krw:
            gap = c["total_krw"] - award_krw
            if abs(gap) <= max(award_krw // 1000, 1000):
                bits.append(f"낙찰금액과 {abs(gap):,}원 차이(낙찰은 개찰결과, 계약은 계약현황 자료 값을 그대로 적음)")
            else:
                bits.append(f"낙찰금액보다 {abs(gap):,}원 {'많음' if gap > 0 else '적음'}(계약 변경·연차 계약 여부는 계약현황 원문 확인)")
        # 12/7 꼬리물기 4·5차: 장기계속계약의 이번 차수(첫해) 금액이 data 에만 있어 첫해 예산 비교를 놓쳤다
        if c.get("this_krw") and c["this_krw"] != c["total_krw"]:
            bits.append(f"이번 계약분(차수) {c['this_krw']:,}원")
    elif c.get("this_krw"):  # 12/6: 총 계약금액이 0으로 실린 계약은 이번 계약금액을 보인다
        bits.append(f"계약금액 {c['this_krw']:,}원(이번 계약분, 총액 칸 비어 있음)")
    if c.get("first_date"):
        bits.append(f"계약 {c['first_date']}" + (f"~{c['end']} 종료" if c.get("end") else "")
                    + (" (계약현황은 자료 기준일 11-30 뒤에 받은 것까지 포함)" if str(c["first_date"]) > "2026-11-30" else ""))
    if (c.get("count") or 0) > 1:
        bits.append(f"연차별 계약 {c['count']}건")
    if c.get("long_term") and "장기" in str(c.get("long_term")):
        bits.append("장기계속계약")
    members = [m for m in (c.get("members") or []) if m.get("name")]
    if len(members) > 1:  # 12/6: 공동계약 여부 칸이 N이어도 구성원이 여럿이면 모두 보인다
        bits.append("계약 구성원 " + ", ".join(
            m["name"] + (f" {m['share']:g}%" if isinstance(m.get("share"), (int, float)) else "")
            + (" 주계약" if m.get("role") == "주계약업체" else "") for m in members))
    elif members:
        bits.append(f"계약 상대 {members[0]['name']}")
    if c.get("changed"):
        bits.append("계약 변경 있음")
    return "계약(나라장터 계약현황): " + " · ".join(bits)


_DATE = re.compile(r"(20\d{2})\s*[.\-년]\s*(\d{1,2})\s*[.\-월]\s*(\d{1,2})")


def _first_date(text: str) -> Any:
    from datetime import date

    m = _DATE.search(text or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def scale_lines(notice: Any) -> list[str]:
    """규모·일정 계산(12/6 전문가 점검표): 연 환산 금액, 개찰부터 착수까지 날 수, 이 금액에서 대기업 참여 가능 여부."""
    from datetime import date

    g = lambda k: getattr(notice, k, None)  # noqa: E731
    facts = g("attachment_facts") or []
    period = next((f.split(": ", 1)[1] for f in facts if f.startswith("기간: ")), "")
    out: list[str] = []
    dates = [date(int(a), int(b), int(c)) for a, b, c in _DATE.findall(period) if 1 <= int(b) <= 12 and 1 <= int(c) <= 31][:2]
    budget = g("budget_krw")
    if len(dates) == 2 and budget and dates[1] > dates[0]:
        years = ((dates[1] - dates[0]).days + 1) / 365.25
        if years >= 1.5:
            out.append(f"연 환산 추정가격: 약 {budget / years / 1e8:,.1f}억 원 (계약 기간 약 {years:.1f}년)")
    # 12/8 16차: 실제 개찰일이 있으면 그것으로 센다(개찰 예정일로 세어 15일 어긋났다)
    opened = _first_date(str(g("opened_at") or g("open_date") or g("close_date") or "").replace("-", "."))
    # 12/6 꼬리물기: '계약일 ~ 2026.12.20'처럼 시작일이 없으면 종료일을 착수일로 잘못 셌다. '~' 앞에 날짜가 있을 때만 센다
    head = re.split(r"[~∼]", period, maxsplit=1)[0] if re.search(r"[~∼]", period) else ""
    starts = _DATE.findall(head)
    # 12/7 꼬리물기 5차: 유찰된 공고에 '개찰부터 착수까지 51일'을 보여 이 공고로 착수한 것처럼 읽혔다
    if dates and starts and opened and dates[0] > opened and g("result") != "failed":
        gap = (dates[0] - opened).days
        out.append(f"개찰부터 착수까지: {gap}일 ({opened} → {dates[0]})" + (". 협상·계약 기간을 빼면 인수인계 기간이 짧습니다" if gap <= 21 else ""))
    quals = " ".join(f for f in facts if f.startswith(("참가자격", "기업 규모")))
    if budget and ("1468" in quals or "소프트웨어사업자" in quals):
        def who(eok: float) -> str:
            if eok >= 80:
                return "대기업도 매출 규모와 상관없이 참여할 수 있는 금액입니다(상호출자제한기업집단 소속은 제외)"
            if eok >= 40:
                return "매출 8천억 원 미만 대기업·중견기업은 참여 가능, 매출 8천억 원 이상 대기업은 참여할 수 없는 금액입니다"
            if eok >= 20:
                return "중견기업이 된 지 5년 안 된 곳만 대기업·중견 중 참여할 수 있는 금액입니다"
            return "대기업·중견기업은 참여할 수 없는 금액입니다(중소기업 대상)"

        eok = budget / 1e8
        line = f"대기업 참여 하한(SW사업, 추정가격 {eok:,.1f}억 기준): {who(eok)}. 예외 인정 사업이면 다릅니다"
        # 17차: 다년 사업 공고는 '연차별 평균 사업금액 20억 미만'으로 판단했는데 총액으로만 계산해 첨부와 반대 결론이 났다
        if len(dates) == 2 and dates[1] > dates[0] and (yrs := ((dates[1] - dates[0]).days + 1) / 365.25) >= 1.5                 and who(eok / yrs) != who(eok):
            line += f". 다년 사업이라 연평균 금액(약 {eok / yrs:,.1f}억)으로 보면 '{who(eok / yrs)}'이므로 공고문의 기준 금액을 확인하세요"
        out.append(line)
    return out


def pre_spec_lines(notice: Any) -> list[str]:
    """사전규격→본공고 연결과 그 사전규격에 업체가 낸 의견(본문이 있는 것만 모은 색인)."""
    ps = getattr(notice, "pre_spec", None)
    if not ps:
        return []
    head = f"사전규격: {ps['spec_no']}" if ps.get("spec_no") else "사전규격: 번호 없음"
    if ps.get("registered"):
        head += f" · 공개 {ps['registered']}" + (f" · 의견 마감 {ps['opinion_close']}" if ps.get("opinion_close") else "")
    if ps.get("opinions"):
        unknown = ps["opinions"] - (ps.get("accepted") or 0) - (ps.get("rejected") or 0)
        # 12/6 꼬리물기: 처리 결과를 모르는 의견을 '수용 0, 미수용 0'으로만 적어 0건처럼 읽혔다
        head += (f" · 업체 의견 {ps['opinions']}건(수용·일부수용 {ps['accepted']}, 불수용 {ps['rejected']}"
                 + (f", 기관 처리 결과 모름 {unknown}" if unknown > 0 else "") + ")")
    else:
        head += " · 모은 업체 의견 없음(본문 있는 의견만 모았습니다)"
    lines = [head]
    label = {"accepted": "수용", "partial": "일부수용", "rejected": "불수용"}
    for e in ps.get("examples") or []:
        lines.append(f"- [{label.get(e.get('accepted'), '처리 모름')}] {e['excerpt']}" + (f" → 답변: {e['reply']}" if e.get("reply") else ""))
    return lines


def _last_round_budget(notice: Any, rounds: list[dict[str, Any]]) -> int | None:
    from datetime import date, timedelta

    try:
        day = date.fromisoformat(str(getattr(notice, "notice_date", None) or "")[:10])
    except ValueError:
        return rounds[0].get("budget_krw") if rounds else None
    for r in rounds:
        try:
            if date.fromisoformat(r.get("notice_date") or "") <= day - timedelta(days=180):
                return r.get("budget_krw")
        except ValueError:
            continue
    return None


def bid_text(bids: list[dict[str, Any]], total: int | None = None, participants: int | None = None) -> str:
    """'1위 가회사(투찰률 88.1%, 기술 85.3) · 2위 … 외 N곳'. 12/6 꼬리물기: 참가 9곳인데 6곳만 보여 헷갈렸다."""
    out = []
    for b in bids:
        extra = [f"투찰률 {b['rate']:g}%" if b.get("rate") is not None else None,
                 f"기술 {b['tech']:g}" if b.get("tech") else None, f"가격 {b['price']:g}" if b.get("price") else None,
                 b["note"] if b.get("note") and b["note"] != "정상" else None]
        extra = [x for x in extra if x]
        out.append(f"{b['rank']}위 {b['name']}" if b.get("rank") else b["name"])
        if extra:
            out[-1] += f"({', '.join(extra)})"
    text = " · ".join(out)
    if total and total > len(bids):
        text += f" 외 {total - len(bids)}곳"
    have = total or len(bids)
    if participants and participants > have:
        text += f" (참가 {participants}곳 중 투찰 자료가 있는 곳은 {have}곳)"
    return text


def past_round_lines(notice: Any) -> list[str]:
    """지난 회차(12/6 KIM: 연도만 바뀐 같은 사업이 지난번 유찰 뒤 수의계약으로 끝난 것을 첫 답이 놓쳤다)."""
    rounds = getattr(notice, "past_rounds", None) or []
    if not rounds:
        return []
    head = ("이름이 조금 다른 앞선 공고(같은 기관, 연도·일반 낱말을 뺀 핵심 사업명이 거의 같음. 같은 사업인지 공고 원문 확인 필요)" if any(r.get("similar_name") for r in rounds)
            else "앞선 같은 사업 공고(지난 회차·재공고. 같은 기관·같은 사업명, 연도·차수 표기만 다름)")
    lines = [f"{head} {len(rounds)}건, 최근 순:"]
    # 12/7 15차: 지난 회차의 첫 공고와 그 재공고를 둘 다 '[지난 회차]'로 적어 다른 회차처럼 보였다. 같은 사업 키의 첫 공고만 '지난 회차'
    first_of: dict[str, str] = {}
    for r in sorted(rounds, key=lambda x: (x.get("notice_date") or "", x.get("notice_no") or "")):
        if r.get("project"):
            first_of.setdefault(r["project"], r.get("notice_no") or "")
    def followed(r: dict[str, Any]) -> bool:
        # 17차: 재공고가 이어진 앞 공고를 '결과 모름(유찰로 세지 않음)'으로만 적어, 유찰률 정의(재공고가 뒤따르면 유찰)와 어긋나 보였다
        if r.get("same_project"):
            return True
        return bool(r.get("project")) and any(o.get("project") == r["project"] and (o.get("notice_date") or "", o.get("notice_no") or "")
                                              > (r.get("notice_date") or "", r.get("notice_no") or "") for o in rounds)

    for r in rounds:
        res = {"awarded": "낙찰", "failed": "유찰"}.get(r.get("result") or "") or (
            "결과 모름(개찰 기록 없이 재공고가 이어짐. 유찰 기록이 없어 유찰로 세지 않음)" if followed(r) else "결과 모름")
        bits = [res]
        if r.get("failed_reason"):
            bits.append(f"유찰 사유 {r['failed_reason']}")
        if r.get("participants") is not None:
            bits.append(f"참가 {r['participants']}곳")
        if r.get("private_contract"):
            bits.append("수의계약")
        if r.get("winner_name"):
            bits.append(r["winner_name"])
        if r.get("award_amount_krw"):
            bits.append(f"낙찰 {r['award_amount_krw']:,}원(부가세 포함)")
        head = " · ".join(x for x in (r.get("notice_date"), r.get("notice_no"), r.get("competition"),
                                      f"추정가격 {r['budget_krw']:,}원(부가세 제외)" if r.get("budget_krw") else None) if x)
        if r.get("same_project"):
            kind = "이번 사업의 앞 공고(재공고 전)"
        elif r.get("project") and (r.get("round_first") or first_of.get(r["project"])) != r.get("notice_no"):
            kind = f"지난 회차의 재공고({r.get('round_first') or first_of[r['project']]} 다음)"
        else:
            kind = "지난 회차"
        lines.append(f"- [{kind}] {head} → {' · '.join(bits)}")
        if r.get("bids"):
            lines.append(f"  투찰 업체: {bid_text(r['bids'], r.get('bids_total'), r.get('participants'))}")
        if r.get("contract"):
            lines.append("  " + contract_text(r["contract"], r.get("award_amount_krw")))
    first = rounds[0]
    if first.get("incumbent"):
        streak = first.get("incumbent_streak") or 1
        wins = first.get("incumbent_agency_wins")
        lines.append(f"직전 수행사: {first['incumbent']} (" + ("이 사업 직전 회차 낙찰" if streak == 1 else f"이 사업 최근 {streak}회 연속 낙찰")
                     + (f" · 해당 기관 공고에서 낙찰 {wins}건, 2024-01 이후" if wins else "") + ")")
    # 같은 해 재공고가 아니라 지난 회차(공고일이 반년 넘게 앞선 공고)와 비교한다
    now, before = getattr(notice, "budget_krw", None), _last_round_budget(notice, rounds)
    if now and before:
        lines.append(f"추정가격: 지난 회차 {before:,}원 → 이번 {now:,}원 ({(now - before) / before * 100:+.0f}%)")
    # 12/7 14차: 이번 사업 자신의 유찰(재공고 전 공고)까지 '지난 회차 유찰'로 셌다. 지난 회차만 센다
    past = [r for r in rounds if not r.get("same_project")]
    failed = [r for r in past if r.get("result") == "failed"]
    private = [r for r in past if r.get("private_contract")]
    if failed and private:
        # 2차 점검: 한 회차 안의 유찰 2번을 '2건'으로 셌다. 공고 수와 회차 수를 함께 적는다
        rounds_n = len({r.get("project") or r.get("notice_no") for r in failed})
        # 21차: 조회한 공고마다 목록 범위가 달라 '3건/2건/4건'이 서로 다른 사실처럼 읽혔고, 수의 견적 공고의 유찰을
        # 경쟁 전망의 '유찰 뒤 수의계약으로 간 사업'(경쟁입찰 뒤 전환)과 같은 것처럼 적었다
        quote = all("수의" in (r.get("competition") or "") for r in failed)
        lines.append(f"위 목록의 지난 회차에 유찰 공고 {len(failed)}건({rounds_n}개 회차) 뒤 수의계약으로 끝난 기록이 있습니다(목록에 나온 공고만 셈)."
                     + (" 유찰된 공고도 수의계약 견적 공고라, 경쟁 전망의 '유찰 뒤 수의계약으로 간 사업'(경쟁입찰 뒤 전환)에는 세지 않습니다." if quote else "")
                     + " 같은 조건이면 이번에도 참가가 적을 수 있는지 함께 보세요(과거 기록, 원인은 알 수 없음).")
    return lines


def notice_fields_line(notice: Any) -> str | None:
    """공고 원자료 칸(개찰일·공동수급·제한·평가 비율·낙찰하한율·배정예산·상세 주소)."""
    if notice is None:
        return None
    g = lambda k: getattr(notice, k, None)  # noqa: E731
    parts = []
    if g("notice_kind") and g("notice_kind") != "등록공고":
        parts.append(g("notice_kind"))
    if g("competition"):
        parts.append(g("competition") + (" (긴급)" if g("urgent") else ""))
    if g("award_method"):
        parts.append(f"낙찰 방법 {g('award_method')}")
    if g("notice_date"):
        parts.append(f"공고일 {g('notice_date')}" + (f"(마감까지 {g('notice_days')}일)" if g("notice_days") is not None else ""))
    if g("close_date"):
        parts.append(f"입찰 마감 {str(g('close_date'))[:16]}{_closed(g('close_date'))}")
    elif g("open_date"):  # 12/6 KIM 첫 Playground 답: 중구 챗봇 공고는 나라장터 마감 칸이 비어 '자료에 없음'만 보였다
        parts.append("입찰 마감 나라장터 항목에 없음(개찰 예정 시각을 기준으로 보고 공고 원문에서 확인)")
    if g("open_date"):
        parts.append(f"개찰 예정 {g('open_date')[:16]}")
    if g("consortium"):
        parts.append(f"공동수급 {g('consortium')}")
    if g("industry_limited") is not None:
        parts.append("업종 제한 있음" if g("industry_limited") else "업종 제한 없음")
    # 12/5 KIM 사례(R26BK01850672): 중소기업 한정 제한경쟁인데 '참가 제한 없음'으로 보여 헷갈렸다.
    # 나라장터 '입찰참가제한' 항목은 있을 때만 적는다(없다고 해서 자격 제한이 없다는 뜻이 아니다)
    if g("participation_limited"):
        parts.append("나라장터 입찰참가제한 표시 있음")
    if g("tech_price_ratio"):
        parts.append(f"기술:가격 {g('tech_price_ratio')}")
    if g("lower_limit_rate_pct") is not None:
        parts.append(f"낙찰하한율 {g('lower_limit_rate_pct'):g}%")
    elif g("tech_price_ratio"):  # 기술·가격 평가 공고는 하한율 칸이 비어 있다(12/5 질문 은행 #19)
        parts.append("낙찰하한율 없음(기술·가격 평가)")
    if g("assigned_budget_krw"):
        parts.append(f"배정예산 {g('assigned_budget_krw'):,}원")
    if g("budget_krw"):
        parts.append(f"추정가격 {g('budget_krw'):,}원(부가세 제외)")
    lines = ["공고 정보: " + " · ".join(parts)] if parts else []
    if g("changes"):
        lines.append("변경공고로 바뀐 값: " + "; ".join(g("changes")))
    from src.seams import seam_lines

    scale = scale_lines(notice)
    lines.extend(past_round_lines(notice))
    lines.extend(pre_spec_lines(notice))
    lines.extend(scale)
    # 12/6 꼬리물기 3차 뒤 설계 점검: 자료끼리 다른 곳은 한곳(src/seams.py)에서 검사해 모든 도구가 같은 줄을 보인다
    lines.extend(seam_lines(notice, scale))
    if g("detail_url"):
        lines.append(f"공고 원문: {g('detail_url')}")
    return "\n".join(lines) or None


# 12/7 15차: '읽은 첨부: 공고문 1개, 제안요청서 1개' 바로 아래에 '과업지시서'까지 읽었다고 적혀 어긋났다. 문서 종류를 못박지 않는다
ATTACH_NOTE = ("위 '읽은 첨부'에 적힌 문서는 주릅AI가 이미 받아 읽었고, 위는 그 핵심 항목입니다. "
               "과업·보안 같은 세부 내용은 질문하면 첨부에서 해당 구절을 찾아 보여 주고, 원문 전체는 나라장터 공고 원문에서 볼 수 있습니다.")


def attach_key_lines(attach: Any, notice_no: str) -> str | None:
    """첨부에서 찾은 제출·기업 규모·업종·재공고·공동수급 문장(질문 없이 공고 찾기를 불러도 보이게, 12/6)."""
    if attach is None or not notice_no:
        return None
    try:
        rows = attach.key_sentences(notice_no)
    except Exception:  # 본문 DB 가 없거나 읽기 실패: 다른 칸은 그대로 보여 준다
        return None
    if not rows:
        return None
    return "\n".join(["**첨부 원문에서 찾은 문장(그대로 옮김)**"] + [f"- {label}: \"{text}\" ({doc})" for label, doc, text in rows]
                     + ["다른 세부(과업·인력·보안 등)는 build_action_pack 에 notice_no 와 question 을 넣으면 해당 구절을 찾아 줍니다."])


def notice_block(notice: Any, short: bool = False) -> str | None:
    """개찰 결과와 공고 첨부에서 읽은 핵심. 첨부가 정말 없을 때만 '원문 없음'(12/4 KIM)."""
    if notice is None:
        return None
    body = None
    status = getattr(notice, "attachment_status", None)
    if status == "none":
        body = NO_ATTACHMENT
    elif status == "not_collected":
        body = NOT_COLLECTED
    elif status == "read":
        lines = [l for l in notice.attachment_facts if not (short and l.startswith("읽은 첨부"))]
        if short:
            lines = [l for l in lines if l.split(":")[0] in ("참가자격", "기업 규모", "평가", "기간")]
        if lines:
            body = "\n".join(["**공고 첨부에서 읽은 핵심**"] + [f"- {l}" for l in lines])
            if not short:  # 12/5 KIM 사례: 이미 읽은 첨부를 '받아 드릴까요'라고 되묻는 일이 있었다
                body += "\n" + ATTACH_NOTE
    return join(result_line(notice), notice_key_line(notice) if short else notice_fields_line(notice), body)


def _closed(close: Any) -> str:
    """12/7 꼬리물기 5차: 이미 마감·낙찰된 공고를 '들어가 보려는' 기업에게 마감이 지났다고 따로 알리지 않았다."""
    return " (공고 기준일 2026-11-30에 이미 마감)" if str(close)[:10] < "2026-11-30" else ""


def notice_key_line(notice: Any) -> str | None:
    """경쟁 전망처럼 짧게 보여 줄 때도 빠뜨리지 않을 공고 항목(12/6 기획서 시나리오 1: 마감·계약 방법·배정예산·변경 여부)."""
    g = lambda k: getattr(notice, k, None)  # noqa: E731
    parts = []
    if g("close_date"):
        parts.append(f"입찰 마감 {str(g('close_date'))[:16]}{_closed(g('close_date'))}")
    elif g("open_date"):
        parts.append(f"입찰 마감 항목 없음(개찰 예정 {str(g('open_date'))[:16]})")
    method = " · ".join(x for x in (g("competition"), g("award_method")) if x)
    if method:
        parts.append(f"계약 방법 {method}")
    if g("assigned_budget_krw"):
        parts.append(f"배정예산 {g('assigned_budget_krw'):,}원")
    changes = g("changes") or []
    if changes or (g("notice_kind") or "") in ("변경공고", "정정공고"):
        # 12/8 21차: 글자 수로 자르면 날짜가 '2025-11-1)'처럼 잘려 틀린 마감으로 읽혔다. 항목 단위로만 줄인다
        shown, more = [], 0
        for c in changes:
            if shown and len("; ".join(shown + [c])) > 160:
                more += 1
            else:
                shown.append(c)
        tail = f" 외 {more}건(search_notices 참고)" if more else ""
        parts.append("변경공고 있음" + (f"({'; '.join(shown)}{tail})" if changes else ""))
    else:
        parts.append("변경공고 없음")
    return "공고 핵심: " + " · ".join(parts)


def contract_lines(pack: Any) -> str | None:
    """계약 방법 안내(법령 조문·시행일)와 유사 공고의 실제 계약방법 분포."""
    rows, similar = getattr(pack, "contract_guide", []), getattr(pack, "similar_contracts", None)
    if not rows and not similar:
        return None
    lines = ["**계약 방법 안내** (법령 원문 기준)"] + [f"- {r.text} — {r.cite}" for r in rows]
    if similar:
        parts = ", ".join(f"{m} {c * 100 / similar.n:.0f}%" for m, c in similar.methods)
        med = f", 추정가격 중앙값 {short_krw(similar.median_krw)}" if similar.median_krw else ""
        # 12/8 18차: 경쟁 전망의 '유사 공고'(금액대·낙찰방법·기관유형 층, 사업 단위)와 이 줄(추정가격 ±2배, 공고 단위)이 같은 이름이라 숫자가 어긋나 보였다
        lines.append(f"- 추정가격이 비슷한 공고({similar.scope}) {similar.n:,}건의 실제 계약방법: {parts}{med} "
                     "(경쟁 전망의 '유사 공고'와 묶는 기준이 달라 건수가 다름)")
    return "\n".join(lines)


def passage_lines(pack: Any) -> str | None:
    """질문에 맞게 첨부에서 찾은 구절(12/5). 질문을 했을 때만 맨 위에 나온다."""
    note = getattr(pack, "attachment_note", None)
    if not note:
        return None
    rows = [f"첨부에서 찾은 구절\n  {note}"]
    for i, x in enumerate(getattr(pack, "attachment_passages", []) or [], 1):
        body = "\n".join(f"     {line}" for line in x.text.splitlines())
        rows.append(f"  {i}) {x.doc_label} · {x.file_name}\n{body}")
    return "\n".join(rows)


def action_pack_text(pack: Any, passages: bool = True) -> str | None:
    """입찰기업: 자격 → 조건 → 유사 공고 → 물어볼 점. 발주기관: 점검표 → 조건 → 기준선 → 비슷한 이의. 끝에 계약 방법.

    첨부 세부 내용을 물었으면(question) 찾은 구절을 맨 위에 둔다(12/5)."""
    ratio = getattr(pack, "ratio_compare", None)
    examples = [f"[{e['topic']}] {e['notice_no']} {e['file_name']}: {e['text']}" for e in getattr(pack, "clause_examples", None) or []]
    return join(passage_lines(pack) if passages else None, f"평가 비율 비교: {ratio}" if ratio else None,
                numbered("다른 공고의 비슷한 조항(첨부 원문, 연락처·이름 가림)", examples),
                numbered("참여 업체를 줄일 수 있는 조건", getattr(pack, "narrowing_notes", None) or []),
                _pack_body(pack))


def agency_record_line(pack: Any) -> str | None:
    """해당 기관의 기록(12/6 전문가 점검표: 실행 패키지에 기관 유찰률·자주 낙찰한 업체가 없었다)."""
    a = getattr(pack, "agency_record", None)
    if not a:
        return None
    bits = []
    if a.get("failed_pct") is not None:
        if a.get("failed_n"):
            bits.append(f"사업 {a['failed_n']}개 중 유찰 확인 {a.get('failed_count')}개({a['failed_pct']:g}%)")
        else:
            bits.append(f"유찰 {a['failed_pct']:g}%")
    part = []
    if a.get("avg_competitors") is not None:
        part.append(f"평균 참가 {a['avg_competitors']:g}곳")
    if a.get("single_bid_pct") is not None:
        part.append(f"1곳만 참가 {a['single_bid_pct']:g}%")
    if part:
        # 12/7 15차: '1곳만 참가 0%'가 단독 응찰 유찰·수의계약까지 없었다는 뜻으로 읽혔다. 분모를 적는다
        bits.append(f"경쟁입찰로 낙찰된 {a.get('sample')}건 기준(유찰·수의계약 제외) " + ", ".join(part))
    when = f"{a['as_of']}까지 " if a.get("as_of") else ""
    span = f"최근 {a.get('months')}개월" + (f"(자료가 2024-01부터라 실제 {a['data_months']}개월)" if a.get("data_months") else "")
    line = f"해당 기관({a.get('name') or '-'}) {when}{span}: " + " · ".join(bits)
    if a.get("notice_agency"):
        line += f" (공고 기관: {a['notice_agency']}, 대신 공고)"
    if p := a.get("parent"):
        line += (f"\n상위 기관 {p['name']} 산하 전체(기관 {p['units']}곳) 같은 기간·같은 방식: 사업 {p['sample']}개 중 "
                 f"유찰 확인 {p.get('failed_count', '-')}개({p['failed_pct']:g}%)")
    if a.get("frequent_bidders"):
        line += "\n해당 기관 입찰에 자주 들어온 업체(자료 전체 기간): " + " · ".join(
            f"{n} {c}회(1순위 {w})" for n, c, w in a["frequent_bidders"])
    if a.get("top_winners"):
        # 2차 점검: 기관 프로필(기관 통계와 같은 기간)에서 온 값인데 '자료 전체 기간'으로 적혀 위 줄(전체 기간 1순위 횟수)보다 작아 보였다
        line += f"\n해당 기관에서 많이 낙찰한 업체({a.get('winners_period') or '자료 전체 기간'}): " +" · ".join(f"{n} {w}건" for n, w in a["top_winners"])
    return line


def review_candidate_lines(pack: Any) -> str | None:
    """조항→위험 규칙 검토 후보. 판정이 아니며, 규칙마다 실제 공고로 잰 정확도를 붙인다(12/6 KIM 승인)."""
    from src.review_candidates import accuracy_label

    rows = getattr(pack, "review_candidates", None) or []
    if not rows:
        return None
    where = "이 공고 첨부" if getattr(pack, "notice_no", None) else "이 초안"
    lines = [f"**검토 후보: {where}에서 점검 규칙에 걸린 문구** (위반 판정이 아닙니다. 담당자가 사유를 확인할 대상입니다)"]
    for r in rows:
        lines.append(f"- {r['title']}: \"{r['quote']}\" ({accuracy_label(r)})")
    lines.append("정확도는 별도 AI가 실제 공고 표본을 읽고 맞는 지적인지 판정한 비율입니다. 법률 전문가 판정이 아닙니다.")
    return "\n".join(lines)


def _pack_body(pack: Any) -> str | None:
    if pack.user_role == "sme":
        return join(eligibility_lines(pack.eligibility), badge_lines(pack.condition_badges),
                    related_lines(getattr(pack, "related_conditions", [])), peer_line(pack.competition),
                    agency_record_line(pack), numbered("사전규격 의견으로 물어볼 점", pack.questions_to_raise),
                    precedent_lines(pack.precedents, pack.precedent_types), contract_lines(pack))
    return join(checklist_lines(pack.checklist), review_candidate_lines(pack), badge_lines(pack.condition_badges),
                related_lines(getattr(pack, "related_conditions", [])), peer_line(pack.competition),
                agency_record_line(pack), healthy_lines(pack.competition), precedent_lines(pack.precedents, pack.precedent_types), contract_lines(pack))


NOTHING_FOUND = ("이 글에서 통계로 비교할 수 있는 조건을 찾지 못했습니다. 실적·인증·지역·공동계약·공고기간 같은 "
                 "조건 문구를 넣으면 비교합니다.")


NOT_A_VERDICT = "참고: 조건 표시와 사례는 과거 통계이며 위반 여부 판정은 아닙니다."  # 12/5 질문 은행 #99


def spec_text(out: Any) -> str | None:
    related = getattr(out, "related_conditions", [])
    note = getattr(out, "pasted_note", None)
    found = any(b.present for b in out.condition_badges) or related or out.precedents or note
    quotes = getattr(out, "notice_quotes", None) or []
    quote_text = ("이의 사례와 같은 낱말이 나온 공고 첨부 문구\n" + "\n".join(f"  - {q['doc_label']}: “{q['text']}”" for q in quotes)) if quotes else None
    return join(None if found else NOTHING_FOUND, note, badge_lines(out.condition_badges), related_lines(related),
                precedent_lines(out.precedents, out.precedent_types), quote_text, NOT_A_VERDICT)


# ── 그림 도구용 차트 값 (12/4 KIM: 그림 도구가 있으면 그래프로) ──


def chart_data(out: Any) -> list[dict[str, Any]]:
    """응답에 이미 있는 숫자만으로 막대 차트 값을 만든다. 같은 응답이면 같은 값."""
    charts: list[dict[str, Any]] = []
    for f in getattr(out, "key_figures", None) or []:
        f = f if isinstance(f, dict) else f.model_dump()
        charts.append({"title": f["label"], "unit": f["unit"],
                       "bars": [{"label": v["scope"], "value": v["value"], "n": v["n"]} | ({"count": v["count"]} if v.get("count") is not None else {})
                                for v in f["values"]]})
    rows = getattr(out, "ranking", None) or []
    if rows:
        unit = rows[0].unit
        title = "조건별 유찰 차이(뚜렷한 조건)" if unit == "%p" else ("평균 참가 업체 수" if unit == "곳" else "유찰률")
        shown = [r for r in rows if r.clear] if unit == "%p" else rows
        charts.append({"title": title, "unit": unit, "bars": [{"label": r.name, "value": r.value, "n": r.n} for r in shown]})
    topic = getattr(out, "topic_trend", None)
    if topic:
        charts.append({"title": f"'{topic['topic']}' 분기별 공고 수(공고명 기준)", "unit": "건",
                       "bars": [{"label": q["quarter"], "value": q["notices"], "n": q["all_notices"]} for q in topic["quarters"]]})
    present = [b for b in getattr(out, "condition_badges", None) or [] if b.present]
    if present:
        charts.append({"title": "이 공고에 있는 조건: 조건이 있을 때 유찰이 늘어난 정도", "unit": "%p",
                       "bars": [{"label": b.label, "value": b.risk_diff_pp, "n": b.with_n} for b in present]})
    types = [x for x in getattr(out, "precedent_types", None) or [] if x.accepted_rate is not None]
    if types:
        charts.append({"title": "비슷한 이의 유형별 수용률", "unit": "%",
                       "bars": [{"label": x.type, "value": round(x.accepted_rate * 100, 1), "n": x.decided} for x in types]})
    return charts


def agency_profile_lines(profile: Any) -> str | None:
    """기관 낙찰 업체 상위와 금액·낙찰률 분포(12/4)."""
    if profile is None:
        return None
    # 12/5 품질 시험 O04: 위 막대(최근 기간)와 달리 이 아래는 자료 전체 기간이라 기간을 적는다
    period = getattr(profile, "period", "") or "자료 전체 기간 2024-01~2026-11-30"
    lines = [f"해당 기관 공고 {profile.notices}건 · {period}, 위 기관 통계와 같은 기간 (결과 모름 {profile.result_unknown_pct:g}%, 유찰로 세지 않음)"]
    if profile.budget_quartiles_krw:
        q = profile.budget_quartiles_krw
        lines.append("추정가격 분포(25·50·75%, 자료 전체 기간): " + " · ".join(short_krw(x) for x in q))
    if profile.award_rate_quartiles_pct:
        lines.append(f"낙찰률 분포(25·50·75%, 낙찰률이 공개된 경쟁입찰 낙찰 {getattr(profile, 'award_rate_n', 0)}건. 낙찰률 없는 협상계약 등·수의계약 제외): "
                     + " · ".join(f"{x:g}%" for x in profile.award_rate_quartiles_pct))
    if profile.top_winners:
        lines.append(f"자주 낙찰받은 업체 (업체 확인된 낙찰 사업 {profile.winners_total}개 중, 사업 묶음 단위)")
        for i, w in enumerate(profile.top_winners, 1):
            lines.append(f"  {i}. {w.name} {w.wins}건" + (f"(그중 감리·영향평가·컨설팅 {w.side_wins}건)" if getattr(w, "side_wins", None) else "")
                         + (f" · 합계 {short_krw(w.total_krw)}" if w.total_krw else ""))
    return "\n".join(lines)
