"""보고서(HWPX) 본문 (12/6 KIM 원칙: 핵심 먼저, 줄글, 근거(숫자·조문·사례), 상급자에게 올리는 시각, 구어체 최소).

도구 4개의 응답(같은 입력이면 같은 값)만 써서 글을 만든다. LLM 이 없고, 응답에 없는 숫자는 쓰지 않는다.
- 발주기관용(agency): 공고 전 검토 보고 — 경쟁 전망, 조건 점검, 비슷한 이의, 계약 근거
- 입찰기업용(sme): 참여 검토 보고 — 경쟁 전망, 참가 자격·조건, 기관 낙찰 이력, 계약 근거
- 주제(topic): 정책·시장 흐름 보고 — 분기별 공고 수·비중·금액, 연도별 기관 유형·낙찰 방법·유찰률
"""

from __future__ import annotations

from typing import Any

from src.hwpx_writer import AMBER, BLUE, GREEN, ORANGE, ROSE, TEAL, VIOLET, Document
from src.png_chart import BLUE_C, ORANGE_C, SLATE_C, TEAL_C, VIOLET_C, bar_chart

# 등급 → 카드 색. 유찰 위험은 높을수록 붉게, 경쟁 강도는 낮을수록 붉게
_RISK = {"매우 낮음": GREEN, "낮음": TEAL, "보통": AMBER, "높음": ORANGE, "매우 높음": ROSE}
_COMP = {"매우 낮음": ROSE, "낮음": ORANGE, "보통": AMBER, "높음": TEAL, "매우 높음": GREEN}
SCOPE_COLORS = [ORANGE_C, BLUE_C, SLATE_C]  # 해당 기관 · 유사 공고 · 전체 공고
# 12/6 KIM: 보고서는 공식 용어로(유사 공고 → 유사 공고). 도구 응답 문장에도 같이 적용한다
FORMAL = (("유사 공고", "유사 공고"), ("비슷한 유형", "유사 유형"), ("비슷한 의견", "유사 의견"), ("비슷한 사전규격", "유사 사전규격"),
          ("비슷한 문구", "유사 문구"), ("비슷한 ", "유사 "), ("**비슷함**", "**유사**"), ("비슷함", "유사"), ("비슷합니다", "유사합니다"),
          ("해당 기관의", "해당 기관의"), ("해당 기관", "해당 기관"), ("이 공고의", "본 공고의"), ("이 공고에", "본 공고에"), ("이 공고", "본 공고"),
          ("이 보고서", "본 보고서"), ("이 주제", "해당 주제"))
from src.topic_trend import quarter

AS_OF = "2026-11-30"
STATUS = {"PASS": "걸린 조건 안 보임", "CHECK": "확인 필요", "FAIL": "유찰과 연관이 뚜렷한 조건 있음"}
TYPE_KO = {"central": "중앙행정기관", "local": "지자체·교육청", "public_corp": "공기업·준정부기관", "other": "기타 공공기관"}
LIMIT = ("이 보고서는 2026-11-30 기준으로 동결한 나라장터 공고·개찰 기록과 사전규격 의견을 센 값입니다. 과거에 관찰된 수치와 사례를 "
         "정리한 것이며, 이 공고의 결과를 예측하거나 법령 위반·특혜·의도를 판단하지 않습니다. 첨부에서 읽은 항목은 원문과 다를 수 있으니 "
         "중요한 조건은 공고 원문으로 확인해야 합니다.")


def _won(value: Any) -> str:
    return f"{int(value):,}원" if value else "-"


def _eok(value: Any) -> str:
    return f"{value / 1e8:,.1f}억 원" if value else "-"


def _pct(value: Any) -> str:
    return f"{value:g}%" if value is not None else "-"


def _grade_sentence(mo: dict[str, Any]) -> str | None:
    grades = {g["name"]: g for g in mo.get("grades") or []}
    risk, comp = grades.get("유찰 위험"), grades.get("경쟁 강도")
    if not risk and not comp:
        return None
    parts = []
    if risk:
        parts.append(f"유찰 위험은 다섯 단계 중 '{risk['level']}'(유찰률 {risk['value']:g}%)")
    if comp:
        parts.append(f"경쟁 강도는 '{comp['level']}'(평균 참가 {comp['value']:g}곳)")
    n = (risk or comp)["n"]
    return f"유사 공고 {n:,}건과 견주어 보면 " + ", ".join(parts) + "입니다."


def _agency_short(name: Any) -> str:
    """'경상남도교육청 경상남도교육청미래교육원' → '경상남도교육청미래교육원'(뒤 이름이 앞 이름을 품으면 뒤만)."""
    parts = str(name or "-").split()
    return parts[-1] if len(parts) == 2 and parts[1].startswith(parts[0]) else str(name or "-")


def _grade_lines(mo: dict[str, Any]) -> list[str]:
    """'유찰 위험 '매우 높음' — 유사 공고 1,174건 유찰률 48.7%' 같은 한 줄 판정."""
    out = []
    for g in sorted(mo.get("grades") or [], key=lambda g: g["name"] != "유찰 위험"):
        unit = g.get("unit") or ("%" if "유찰" in g["name"] else "곳")
        out.append(f"{g['name']} '{g['level']}' — {g.get('scope') or '유사 공고'} {g['n']:,}건 {'유찰률' if unit == '%' else '평균 참가'} "
                   f"{g['value']:g}{unit}")
    return out


def _switch_line(text: str) -> str:
    """긴 통계 문장 → '유찰 뒤 수의계약 전환과 연관된 조건: 제한경쟁 +6.7%p · 하도급 불허 +2.8%p'."""
    import re

    body = text.removeprefix("[통계] ")
    found = re.findall(r"(?:^|,\s*)([^,:(]+?)\s*(?:\([^)+]*\))?\(\+([\d.]+)%p", body.split("것:", 1)[-1])
    if not found:
        return body
    return "유찰 뒤 수의계약 전환이 더 많았던 이 공고의 조건: " + " · ".join(f"**{name.strip()}** +{pp}%p" for name, pp in found)


def _compare_lines(mo: dict[str, Any]) -> list[str]:
    """지표마다 '해당 기관 20% · 유사 공고 48.7% · 전체 50.4% → 유사 공고보다 낮음'."""
    out = []
    for fig in mo.get("key_figures") or []:
        vals = fig["values"]
        if len(vals) < 2:
            continue
        own, peer = vals[0]["value"], vals[1]["value"]
        gap = own - peer
        word = "비슷함" if abs(gap) <= max(abs(peer) * 0.1, 0.5 if fig["unit"] == "%" else 0.1) else ("높음" if gap > 0 else "낮음")
        label = fig["label"].split("(")[0]
        out.append(f"{label}: " + " · ".join(f"{v['scope']} {v['value']:g}{fig['unit']}" for v in vals)
                   + f" → {vals[1]['scope']}보다 **{word}**" if word != "비슷함" else
                   f"{label}: " + " · ".join(f"{v['scope']} {v['value']:g}{fig['unit']}" for v in vals) + f" → {vals[1]['scope']}와 **비슷함**")
    return out


def _short_day(value: Any) -> str:
    text = str(value or "")
    return f"{text[5:7]}/{text[8:10]} {text[11:16]}".strip() if len(text) >= 10 else "-"


def _cards(mo: dict[str, Any], notice: dict[str, Any]) -> list[tuple[str, str, str]]:
    grades = {g["name"]: g for g in mo.get("grades") or []}
    cards = []
    if risk := grades.get("유찰 위험"):
        cards.append(("유찰 위험(5단계)", risk["level"], f"유사 공고 유찰률 {risk['value']:g}%", _RISK.get(risk["level"], BLUE)))
    if comp := grades.get("경쟁 강도"):
        cards.append(("경쟁 강도(5단계)", comp["level"], f"평균 참가 {comp['value']:g}곳", _COMP.get(comp["level"], BLUE)))
    budget = notice.get("assigned_budget_krw") or notice.get("budget_krw")
    if budget:
        cards.append(("배정예산" if notice.get("assigned_budget_krw") else "추정가격", _eok(budget).replace(" 원", "원"),
                      f"추정가격 {_eok(notice.get('budget_krw'))}" if notice.get("assigned_budget_krw") and notice.get("budget_krw") else "나라장터 공고 항목", VIOLET))
    if notice.get("result") in ("awarded", "failed"):
        main = "낙찰" if notice["result"] == "awarded" else "유찰"
        sub = " · ".join(x for x in (f"참가 {notice['participants']}곳" if notice.get("participants") is not None else None,
                                     f"낙찰 {_eok(notice.get('award_amount_krw'))}" if notice.get("award_amount_krw") else None) if x)
        cards.append(("개찰 결과", main, sub or f"개찰 {notice.get('opened_at') or '-'}", GREEN if main == "낙찰" else ROSE))
    elif notice.get("close_date"):
        cards.append(("입찰 마감", _short_day(notice["close_date"]), f"개찰 {_short_day(notice.get('open_date'))}", BLUE))
    return cards[:4]


def _overview(doc: Document, notice: dict[str, Any], number: int) -> None:
    doc.heading(f"{number}. 공고 개요")
    rows = [
        ["공고명", notice.get("title") or "-"],
        ["수요기관", f"{notice.get('agency_name') or '-'} ({TYPE_KO.get(notice.get('agency_type'), '-')})"],
        ["계약·낙찰 방법", " / ".join(x for x in (notice.get("competition"), notice.get("award_method")) if x) or "-"],
        ["추정가격 / 배정예산", f"{_won(notice.get('budget_krw'))} / {_won(notice.get('assigned_budget_krw'))}"],
        ["공고일 / 입찰 마감", f"{notice.get('notice_date') or '-'} / {str(notice.get('close_date') or '-')[:16]}"],
        ["공동수급 / 평가 비율", f"{notice.get('consortium') or '-'} / 기술:가격 {notice.get('tech_price_ratio') or '-'}"],
    ]
    if notice.get("winner_name") or notice.get("award_amount_krw"):
        final = f" · 최종낙찰일 {notice['final_award_date']}" if notice.get("final_award_date") else ""
        rows.append(["낙찰", f"{notice.get('winner_name') or '-'} · {_won(notice.get('award_amount_krw'))}{final}"])
    if notice.get("changes"):
        rows.append(["변경공고로 바뀐 값", "; ".join(notice["changes"])])
    from types import SimpleNamespace

    from src.display import pre_spec_lines, scale_lines

    ns = SimpleNamespace(**{k: notice.get(k) for k in ("pre_spec", "attachment_facts", "budget_krw", "opened_at", "open_date", "close_date", "result")})
    spec = pre_spec_lines(ns)
    if spec:
        rows.append(["사전규격·업체 의견", spec[0].removeprefix("사전규격: ")])
    for line in scale_lines(ns):
        label, _, text = line.partition(": ")
        rows.append([label, text])
    doc.table(["항목", "내용"], rows, [1, 3.2], caption="나라장터 공고 항목")
    facts = [f for f in notice.get("attachment_facts") or [] if not f.startswith("읽은 첨부")]
    if facts:
        read = next((f for f in notice.get("attachment_facts") or [] if f.startswith("읽은 첨부")), "")
        rows = [list(f.split(": ", 1)) if ": " in f else ["기타", f] for f in facts]
        doc.table(["구분", "첨부에서 읽은 내용"], rows, [1, 3.2], caption=f"첨부에서 읽은 핵심 조건({read.removeprefix('읽은 첨부: ') or '첨부'})")
        doc.note("※ 나라장터 항목과 첨부 내용이 다르면 두 값을 모두 확인해야 합니다.")
    rounds = notice.get("past_rounds") or []
    if rounds:
        res = {"awarded": "낙찰", "failed": "유찰"}
        doc.table(["공고일", "공고번호", "계약 방법", "추정가격", "결과"],
                  [[r.get("notice_date") or "-", r.get("notice_no") or "-", r.get("competition") or "-", _won(r.get("budget_krw")),
                    " · ".join(x for x in (res.get(r.get("result") or "", "모름"),
                                           f"참가 {r['participants']}곳" if r.get("participants") is not None else None,
                                           "수의계약" if r.get("private_contract") else None, r.get("winner_name"),
                                           _won(r.get("award_amount_krw")) if r.get("award_amount_krw") else None) if x)]
                   for r in rounds], [1, 1.4, 1, 1.2, 2.4],
                  caption="이름이 조금 다른 앞선 공고(같은 기관, 연도·일반 낱말을 뺀 핵심 사업명이 거의 같음. 같은 사업인지 공고 원문 확인 필요)" if any(r.get("similar_name") for r in rounds) else "앞선 같은 사업 공고(지난 회차·재공고)")
        # 2차 점검: 재공고면 2주 전 유찰 공고를 '지난 회차'로 비교했다. 화면과 같은 기준(반년 넘게 앞선 공고)을 쓴다
        from types import SimpleNamespace

        from src.display import _last_round_budget

        now, before = notice.get("budget_krw"), _last_round_budget(SimpleNamespace(notice_date=notice.get("notice_date")), rounds)
        if now and before:
            doc.note(f"※ 추정가격: 지난 회차 {_won(before)} → 본 공고 {_won(now)} ({(now - before) / before * 100:+.0f}%). 같은 기관·같은 사업명(연도·차수 표기 제외)으로 찾은 공고입니다.")


def _competition(doc: Document, mo: dict[str, Any], number: int) -> None:
    doc.heading(f"{number}. 경쟁 전망")
    figures = (mo.get("key_figures") or [])[:2]
    if figures:
        scopes = [v["scope"] for v in figures[0]["values"]]
        doc.items(_compare_lines(mo))
        doc.note(f"유사 공고 = 같은 금액대·낙찰 방법·기관 유형. 막대 색: 주황 {scopes[0]} · 파랑 {scopes[1] if len(scopes) > 1 else '-'}"
                 + (f" · 회색 {scopes[2]}" if len(scopes) > 2 else "") + ".")
    for fig in figures:
        values = fig["values"]
        doc.image(bar_chart([v["value"] for v in values], fig["unit"], colors=SCOPE_COLORS, height=400),
                  caption=f"{fig['label']} — " + " · ".join(f"{v['scope']} {v['value']:g}{fig['unit']}" for v in values))
    if figures:
        scopes = [v["scope"] for v in figures[0]["values"]]
        rows = [[f["label"], *[f"{v['value']:g}{f['unit']} (n={v['n']:,})" for v in f["values"]]] for f in (mo.get("key_figures") or [])]
        doc.table(["지표", *scopes], rows, [2.2] + [1] * len(scopes), caption="지표별 비교(괄호는 표본 수)")
    peer = mo.get("peer_baseline") or {}
    healthy = peer.get("healthy") or {}
    if healthy.get("projects"):
        doc.lead("경쟁이 잘 된 공고의 기준선.",
                 f"같은 유형에서 3곳 이상이 참가해 낙찰된 사업 {healthy['projects']:,}건은 공고기간 중앙값이 {healthy.get('median_notice_days', 0):g}일이었고, "
                 f"지역 요건 {healthy.get('region_requirement_share', 0) * 100:.0f}%, 인증 요건 {healthy.get('certification_requirement_share', 0) * 100:.0f}%, "
                 f"공동계약 불허 {healthy.get('joint_contract_ban_share', 0) * 100:.0f}%였습니다.")
    for note in mo.get("notes") or []:
        doc.note("※ " + note)


def _precedents(doc: Document, sp: dict[str, Any], number: int) -> bool:
    types = [t for t in sp.get("precedent_types") or [] if t.get("accepted_rate") is not None]
    cases = sp.get("precedents") or []
    if not types and not cases:
        return False
    doc.heading(f"{number}. 비슷한 사전규격 이의 사례")
    if types:
        top = max(types, key=lambda t: t["opinions"])
        doc.paragraph(f"비슷한 유형의 사전규격 의견 가운데 가장 많은 것은 '{top['type']}'({top['opinions']:,}건)이며, 기관 답변으로 수용 여부를 알 수 있는 "
                      f"{top['decided']:,}건 중 {top['accepted_rate'] * 100:.0f}%가 수용됐습니다.")
        doc.table(["의견 유형", "의견 수", "판단 가능", "수용률"],
                  [[t["type"], f"{t['opinions']:,}", f"{t['decided']:,}", f"{t['accepted_rate'] * 100:.1f}%"] for t in types],
                  [2, 1, 1, 1], caption="유형별 사전규격 의견과 수용률")
    labels = {"accepted": "수용", "rejected": "불수용"}
    if cases:
        rows = [[f"{c['year']}", labels.get(c.get("accepted"), "판단 어려움"), "·".join(c.get("types") or []), c.get("excerpt", "")[:200]]
                for c in cases[:3]]
        doc.table(["연도", "결과", "유형", "의견 요지(원문 발췌)"], rows, [0.6, 0.8, 1.2, 4], caption="비슷한 의견 사례")
    if sp.get("precedents_note"):
        doc.note("※ " + sp["precedents_note"])
    return True


def _contract(doc: Document, ap: dict[str, Any], number: int) -> bool:
    rules = ap.get("contract_guide") or []
    if not rules:
        return False
    doc.heading(f"{number}. 계약 방법 근거")
    doc.table(["내용", "근거(법령 원문)"], [[r["text"], r["cite"]] for r in rules], [3, 2], caption="금액·기관에 맞는 계약 방법 규칙")
    return True


def _checklist(doc: Document, ap: dict[str, Any], number: int) -> None:
    doc.heading(f"{number}. 공고 전 점검")
    rows = [[c["item"], STATUS.get(c["status"], c["status"]), c.get("reason") or ""] for c in ap.get("checklist") or []]
    fails = [r for r in rows if r[1] == STATUS["FAIL"]]
    checks = [r for r in rows if r[1] == STATUS["CHECK"]]
    if rows:
        doc.lead("판정", f"점검 {len(rows)}건 중 유찰 연관 조건 {len(fails)}건 · 확인 필요 {len(checks)}건 · 문제 안 보임 {len(rows) - len(fails) - len(checks)}건"
                 + (" — 공고 전에 이 조건이 꼭 필요한지 검토 권장" if fails else ""))
    generic = [r for r in rows if r[1] == STATUS["CHECK"] and r[2] == "공고문으로 확인"]
    shown = [r for r in rows if r not in generic]
    if shown:
        doc.table(["항목", "판정", "근거"], shown, [1.3, 1.3, 3], caption="공고 전 점검표")
    if generic:
        doc.note("※ 자동 판정 근거가 부족해 공고문 원문 확인이 필요한 항목: " + ", ".join(r[0] for r in generic)
                 + ". 해당 조항이 문제라는 뜻이 아니라, 판정할 근거 문구를 찾지 못했다는 뜻입니다.")
    extra = [m.removeprefix("[통계] ") for m in (ap.get("judgment_materials") or [])[1:]
             if "이 공고에 있는 조건 중" not in m and "3곳 이상 참가해" not in m]
    if extra:
        doc.subheading("함께 볼 통계")
        doc.items(extra)


def _eligibility(doc: Document, ap: dict[str, Any], mo: dict[str, Any], number: int) -> None:
    doc.heading(f"{number}. 참가 조건과 해당 기관의 낙찰 이력")
    badges = [b for b in ap.get("condition_badges") or [] if b.get("present")]
    if badges:
        doc.paragraph("이 공고에 있는 조건 가운데 유사 공고에서 유찰과 연관이 있었던 것은 다음과 같습니다.")
        doc.table(["조건", "유찰률 차이"], [[b["label"], f"+{b['risk_diff_pp']:g}%p"] for b in badges], [3, 1], caption="이 공고의 조건과 과거 유찰률 차이")
    else:
        doc.paragraph("이 공고에서 과거 유찰과 연관이 뚜렷한 조건은 확인되지 않았습니다. 참가 자격의 세부 내용은 공고 개요의 첨부 항목과 공고 원문으로 확인해야 합니다.")
    profile = mo.get("agency_profile") or {}
    winners = profile.get("top_winners") or []
    if winners:
        doc.paragraph(f"해당 기관의 {profile.get('period') or f'자료 전체 기간(2024-01~{AS_OF})'} 공고 {profile.get('notices', 0):,}건 중 많이 낙찰된 업체입니다. "
                      "공개된 개찰 결과를 센 것이며, 특정 업체에 유리하다는 뜻이 아닙니다.")
        doc.table(["업체", "낙찰 건수", "낙찰 금액 합"], [[w["name"], f"{w['wins']}건", _won(w.get("total_krw"))] for w in winners],
                  [3, 1, 2], caption="해당 기관에서 많이 낙찰된 업체")
    questions = ap.get("questions_to_raise") or []
    if questions:
        doc.subheading("사전규격 의견으로 물어볼 점")
        doc.items(questions)


def _limits(doc: Document, number: int, text: str, url: str | None = None) -> None:
    doc.heading(f"{number}. 해석 기준과 한계")
    lines = [text] + ([f"공고 원문: {url}"] if url else [])
    doc.box("", lines, tone="plain")


def notice_report(role: str, mo: dict[str, Any], ap: dict[str, Any], sp: dict[str, Any]) -> Document:
    notice = mo.get("notice") or ap.get("notice") or {}
    title = notice.get("title") or "공고"
    kind = "발주기관 · 공고 전 검토 보고" if role == "agency" else "입찰기업 · 참여 검토 보고"
    doc = Document(title, wording=FORMAL)
    doc.cover(f"{kind}   ·   주릅AI", f"공고번호 {notice.get('notice_no', '-')}    ·    {_agency_short(notice.get('agency_name'))}    ·    기준일 {AS_OF}")
    doc.kpis(_cards(mo, notice))
    lines = _grade_lines(mo) + _compare_lines(mo)[:1]
    warn: list[str] = []
    if role == "agency":
        lines += [_switch_line(m) for m in ap.get("judgment_materials") or [] if "이 공고에 있는 조건 중" in m][:1]
        warn = [f"**{c['item']}** — {c.get('reason') or ''}".rstrip(" —") for c in ap.get("checklist") or [] if c["status"] == "FAIL"]
        checks = sum(1 for c in ap.get("checklist") or [] if c["status"] == "CHECK")
        if not warn:
            lines.append(f"공고 전 점검: 유찰과 연관이 뚜렷한 조건 **없음** · 공고문으로 확인할 항목 {checks}건")
    else:
        warn = [f"**{b['label']}** — 유사 공고 유찰률 +{b['risk_diff_pp']:g}%p" for b in ap.get("condition_badges") or [] if b.get("present")]
        lines.append("참여 여부는 **회사 판단** — 이 보고서는 판단 재료만 정리")
    doc.box("핵심 판단", lines)
    if warn:
        doc.box("공고 전에 검토할 조건" if role == "agency" else "유찰과 연관이 있었던 이 공고의 조건", warn, tone="warn")
    n = 1
    _overview(doc, notice, n)
    n += 1
    _competition(doc, mo, n)
    n += 1
    if role == "agency":
        _checklist(doc, ap, n)
    else:
        _eligibility(doc, ap, mo, n)
    n += 1
    if _precedents(doc, sp, n):
        n += 1
    if _contract(doc, ap, n):
        n += 1
    _limits(doc, n, LIMIT, notice.get("detail_url"))
    return doc


def topic_report(mo: dict[str, Any]) -> Document:
    from src.topic_trend import pattern_notes, word_rule

    t = mo["topic_trend"]
    rows = t["quarters"]
    doc = Document(f"'{t['topic']}' 공고 흐름", wording=FORMAL)
    doc.cover("정책·시장 흐름 보고   ·   주릅AI", f"공고명 기준    ·    2024-01~{AS_OF}    ·    본공고 {t['sample_size']:,}건")
    partial = quarter(AS_OF)
    full = [r for r in rows if r["quarter"] != partial] or rows  # 기준일이 든 분기는 덜 셌다
    first, peak, last_full = full[0], max(full, key=lambda r: r["notices"]), full[-1]
    years = t["years"]
    y = years[-1] if years else {}
    cards = [(f"{last_full['quarter']} 공고", f"{last_full['notices']:,}건", f"전체 공고의 {last_full['share_pct']:g}%"),
             ("가장 많았던 분기", peak["quarter"], f"{peak['notices']:,}건"),
             (f"{last_full['quarter']} 추정가격 합", _eok(last_full["budget_krw"]).replace(" 원", "원"), f"{first['quarter']} {_eok(first['budget_krw'])}")]
    if y.get("failed_rate_pct") is not None:
        cards.append((f"{y['year']}년 유찰률", f"{y['failed_rate_pct']:g}%", f"전체 공고 {_pct(y.get('all_failed_rate_pct'))}"))
    doc.kpis(cards)
    lines = [
        f"공고 수: {first['quarter']} {first['notices']:,}건({first['share_pct']:g}%) → {last_full['quarter']} {last_full['notices']:,}건"
        f"({last_full['share_pct']:g}%) · 최대 {peak['quarter']} {peak['notices']:,}건",
        f"추정가격 합: {first['quarter']} {_eok(first['budget_krw'])} → {last_full['quarter']} {_eok(last_full['budget_krw'])}",
        f"사전규격: {first['quarter']} {first['pre_specs']:,}건 → {last_full['quarter']} {last_full['pre_specs']:,}건",
    ]
    if y.get("failed_rate_pct") is not None and y.get("all_failed_rate_pct") is not None:
        diff = y["failed_rate_pct"] - y["all_failed_rate_pct"]
        lines.append(f"{y['year']}년 유찰률: {y['failed_rate_pct']:g}% (전체 공고 {y['all_failed_rate_pct']:g}%) → "
                     f"**{abs(diff):.1f}%p {'높음' if diff > 0 else '낮음' if diff < 0 else '같음'}**")
    doc.box("핵심 판단", lines)
    notes = pattern_notes(t, AS_OF)
    if notes:
        doc.box("눈여겨볼 모양", notes, tone="plain")
    doc.heading("1. 분기별 공고 흐름")
    muted = {i for i, r in enumerate(rows) if r["quarter"] == partial}
    year_color = {"2024": TEAL_C, "2025": BLUE_C, "2026": VIOLET_C}
    doc.image(bar_chart([r["notices"] for r in rows], "", labels=[r["quarter"][2:] for r in rows], muted=muted, height=420,
                        colors=[year_color.get(r["quarter"][:4], BLUE_C) for r in rows]),
              caption="분기별 공고 수(건). 막대 색: 청록 2024 · 파랑 2025 · 보라 2026, 연한 막대는 기준일까지만 센 분기")
    doc.table(["분기", "공고", "전체 대비", "추정가격 합", "사전규격"],
              [[r["quarter"], f"{r['notices']:,}건", f"{r['share_pct']:g}%", _eok(r["budget_krw"]), f"{r['pre_specs']:,}건"] for r in rows],
              [1, 1, 1, 1.5, 1], caption="분기별 공고 수·비중·추정가격 합·사전규격 수")
    doc.note(f"※ {rows[-1]['quarter']}은 {AS_OF}까지만 셌습니다. 4분기는 연말 유지관리 공고가 몰려 전체 공고 수가 늘어나므로 비중이 낮아 보일 수 있습니다.")
    doc.heading("2. 연도별 구성과 유찰률")
    doc.table(["연도", "공고", "기관 유형", "낙찰 방법", "유찰률 (전체)"],
              [[y["year"], f"{y['notices']:,}건", " · ".join(f"{k} {v}" for k, v in y["agency_types"].items()),
                " · ".join(f"{k} {v}" for k, v in y["award_methods"].items()),
                f"{_pct(y['failed_rate_pct'])} ({_pct(y['all_failed_rate_pct'])})"] for y in years],
              [0.7, 0.8, 2.4, 2.2, 1.3], caption="연도별 기관 유형·낙찰 방법 분포와 유찰률")
    if t.get("top_agencies"):
        doc.table(["수요기관", "공고"], [[name, f"{count:,}건"] for name, count in t["top_agencies"]], [3, 1],
                  caption="이 주제 공고를 많이 낸 수요기관(전체 기간)")
    if t.get("top_parents"):
        doc.table(["상위 기관", "공고"], [[name, f"{count:,}건"] for name, count in t["top_parents"]], [3, 1],
                  caption=f"상위 기관별(법인 표기를 뺀 기관명 첫 단어로 묶음, 기관 {t.get('agency_count', 0):,}곳)")
    w = t.get("winners") or {}
    if w.get("top"):
        doc.heading("3. 누가 따 갔나")
        doc.table(["업체", "낙찰 사업", "낙찰금액 합"], [[x["name"], f"{x['wins']:,}건", _eok(x["amount_krw"])] for x in w["top"]],
                  [3, 1, 1.3], caption=f"많이 낙찰한 업체(낙찰된 사업 {w['awarded']:,}건 · 낙찰 업체 {w['companies']:,}곳, 같은 사업은 한 번만)")
    if t.get("contracts"):
        doc.table(["계약 연도", "계약", "총 계약금액 합", "중앙값", "이어진 비율"],
                  [[c["year"], f"{c['contracts']:,}건", _eok(c["total_krw"]), _eok(c["median_krw"]),
                    f"약 {c['linked_pct']}%" if c.get("linked_pct") is not None else "-"] for c in t["contracts"]],
                  [1, 1, 1.5, 1.2, 1.2], caption="나라장터 계약현황에 이어진 계약 규모(이어진 비율이 낮은 해는 합계를 비교하지 않는다)")
    _limits(doc, 4 if w.get("top") else 3, f"공고명에 '{word_rule(t['pattern'])}'이(가) 들어간 공고를 센 값입니다. 공고명에 낱말이 없는 관련 사업은 빠지고, "
                    "낱말이 들어갔지만 주제와 거리가 먼 사업은 섞일 수 있습니다. 늘거나 준 흐름을 보여 줄 뿐, 정책·예산 같은 원인을 뜻하지 않습니다. " + LIMIT)
    return doc
