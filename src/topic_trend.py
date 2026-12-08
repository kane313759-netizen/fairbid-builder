"""주제별 공고 흐름(12/6 KIM: "국가 시책이 실제 어떻게 흘러가는지가 참고가 된다").

공고명에 주제 낱말이 들어간 공고를 분기별로 센다: 본공고 수·전체 대비 비중·추정가격 합, 사전규격 수,
연도별 기관 유형·낙찰 방법 분포와 유찰률. 나라장터 기록을 세기만 하고 원인은 해석하지 않는다(LLM 없음).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from src import lexicon

# 주제 낱말과 같은 뜻 표기는 src/lexicon.py 한곳에 둔다(12/7 KIM: 같은 것을 다르게 부르는 말을 합치기)
AGENCY_TYPE = {"central": "중앙", "local": "지자체", "public_corp": "공기업·준정부", "other": "출연연·기타공공·민간"}
_PRIVATE = re.compile(r"\(주\)|㈜|주식회사|\(유\)|유한회사")


def topic_pattern(topic: str) -> tuple[str, str]:
    """(보여 줄 이름, 정규식). 사전에 있는 낱말이면 같은 뜻 표기를 모두, 없으면 그 낱말을 띄어쓰기 무관으로 찾는다."""
    return lexicon.label(topic) or topic.strip(), lexicon.concept_regex(topic)


def word_rule(pattern: str) -> str:
    """정규식을 사람이 읽는 낱말 목록으로('생성형 · LLM · 거대언어')."""
    text = re.sub(r"\(\?<?[!=][^)]*\)", "", pattern.replace("(?i)", ""))
    words = [w.replace(r"\s*", "").replace("\\", "") for w in text.split("|") if w.strip()]
    # 다른 표기를 품은 표기는 보여 주지 않는다('생성형'이 있으면 '생성형AI'는 뺀다)
    words = [w for w in words if not any(o != w and o.lower() in w.lower() and not re.fullmatch(r"[a-z]{1,4}", o) for o in words)]
    # 짧은 영문(AI·LLM·ISP)은 대문자로 보인다
    words = [re.sub(r"(?<![a-z])[a-z]{1,4}(?![a-z])", lambda m: m.group().upper(), w) for w in words]
    if len(words) == 1 and r"\s*" in pattern:
        return words[0] + " (띄어쓰기 무관)"
    return " · ".join(words)


def quarter(day: Any) -> str:
    d = str(day)[:7]
    return f"{d[:4]}Q{(int(d[5:7]) - 1) // 3 + 1}"


def method_label(name: str) -> str:
    for word, label in (("협상", "협상"), ("적격", "적격심사"), ("최저", "최저가"), ("2단계", "2단계"), ("규격", "규격·가격 분리")):
        if word in name:
            return label
    return "기타·모름"


def record_labels(rec: dict[str, Any] | None) -> tuple[str, str]:
    """(기관 유형, 낙찰 방법). 공고 정보 화면과 같은 기준(수요기관 우선, 나라장터 낙찰방법)."""
    from src.engine.notice_context import agency_type
    from src.normalize import award_method

    if not rec:
        return "출연연·기타공공·민간", "기타·모름"
    prefix = "dminstt" if rec.get("dminsttCd") else "ntceInstt"
    kind = agency_type(rec.get(f"{prefix}Cd"), rec.get(f"{prefix}Nm"))
    return AGENCY_TYPE.get(kind, "출연연·기타공공·민간"), method_label(award_method(rec))


# 카탈로그 등록(디지털서비스·클라우드융합서비스) 공고(각 수요기관 · 수의시담 · 3자단가 한도액). 실제 발주가 아니라 등록이라
# 금액 합·가장 큰 공고·유찰률에서 뺀다(12/6 꼬리물기: 1,000억 한도액이 실제 발주 규모처럼 읽혔다)
# 12/8 16차: '클라우드융합서비스_'(각 수요기관·한도액 등록)를 놓치고, 실제 계약인 '…용역(카탈로그계약)'을 등록 공고로 셌다
_CATALOG = re.compile(r"^\s*(?:디지털|클라우드\s*융합)\s*서비스\s*[_\-]|카탈로그\s*(?:등록|구매\s*등록)")
from src.baselines import SIDE as _SIDE  # noqa: E402  본 사업과 성격이 다른 공고(분류 정규식 하나, 12/7 2차 점검)


def trend(db: Any, topic: str, records: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """분기별·연도별 집계. 같은 DB·같은 주제면 같은 값. records 는 공고번호-차수 → 나라장터 공고 기록."""
    label, pattern = topic_pattern(topic)
    rx = re.compile(pattern)
    rows = db.rows(
        """SELECT n.notice_no, n.notice_group, n.title, n.stage, n.budget_krw, n.notice_date, n.contract_method,
                  (SELECT r2.status FROM link_resulted_in l JOIN obj_award_result r2 ON r2.award_id = l.to_id
                   WHERE l.from_id = n.notice_no ORDER BY r2.opened_at DESC, r2.award_id DESC LIMIT 1) AS status
           FROM obj_notice n
           WHERE n.is_latest AND n.notice_date IS NOT NULL ORDER BY n.notice_no"""
    )
    total: Counter[str] = Counter()
    bids: Counter[str] = Counter()
    money: Counter[str] = Counter()
    pre: Counter[str] = Counter()
    kinds: dict[str, Counter[str]] = defaultdict(Counter)
    methods: dict[str, Counter[str]] = defaultdict(Counter)
    results: dict[str, Counter[str]] = defaultdict(Counter)
    everyone: dict[str, Counter[str]] = defaultdict(Counter)  # 같은 해 전체 공고의 결과(비교 기준)
    records = records or {}
    agencies: Counter[str] = Counter()
    months: Counter[str] = Counter()  # 'YYYY-MM' → 주제 공고 수
    biggest: dict[str, int] = {}  # 분기 → 가장 큰 공고 1건의 추정가격
    biggest_no: dict[str, str] = {}  # 분기 → 그 공고번호(12/7 꼬리물기 5차: 227억이 어느 공고인지 대조할 수 없었다)
    hits: list[str] = []  # 주제 공고 번호(낙찰 업체·계약을 따라갈 때 쓴다)
    awarded_by_year: Counter[str] = Counter()  # 공고 연도 → 낙찰된 주제 공고 수(계약 자료가 얼마나 이어졌는지 보는 분모)
    parents: Counter[str] = Counter()  # 상위 기관(기관명 첫 단어) → 공고 수
    catalog: Counter[str] = Counter()  # 연도 → 카탈로그 등록(디지털서비스·클라우드융합서비스) 공고 수
    # 12/7 꼬리물기 7차: 같은 사업의 첫 공고와 재공고를 따로 세어 공고 수·금액 합이 부풀었다(250억 사업이 두 분기에 최대 공고로).
    # 사업(재공고 묶음)마다 마지막 공고 하나만 센다
    # 12/7 원인 분석: 사업 묶음은 스냅샷의 사업 키(notice_group, src.normalize.chain_projects) 하나만 쓴다.
    # 예전에는 여기서 사업명으로 따로 묶어 기관 통계·공고 목록과 사업 수가 달랐다
    # 12/7 꼬리물기 10차: 사업의 마지막 공고 결과로만 유찰을 세어(재공고 뒤 낙찰이면 유찰 아님) 경쟁 전망의 '전체'(유찰을 한 번이라도 겪은 사업)
    # 50.4%와 20%대로 두 배 넘게 달랐다. 같은 기준으로 묶음 안에 유찰 공고가 하나라도 있으면 유찰 사업으로 센다
    ever_failed = {r.get("notice_group") for r in rows if r["stage"] != "pre_spec" and r.get("status") == "FAILED" and r.get("notice_group")}
    last: dict[str, tuple[str, str]] = {}
    for r in rows:
        if r["stage"] != "pre_spec" and r.get("notice_group") and (records.get(r["notice_no"]) or {}).get("ntceKindNm") != "취소공고":
            key = (str(r["notice_date"]), r["notice_no"])
            if key > last.get(r.get("notice_group"), ("", "")):
                last[r.get("notice_group")] = key
    for r in rows:
        if r["stage"] != "pre_spec" and r.get("notice_group") and last.get(r.get("notice_group"), ("", ""))[1] != r["notice_no"]:
            continue
        q = quarter(r["notice_date"])
        hit = bool(rx.search(r["title"] or ""))
        if r["stage"] == "pre_spec":
            pre[q] += hit
            continue
        if (records.get(r["notice_no"]) or {}).get("ntceKindNm") == "취소공고":
            continue  # 취소된 공고는 세지 않는다(다른 통계와 같은 기준)
        total[q] += 1
        year = q[:4]
        status = "FAILED" if r.get("notice_group") in ever_failed else r["status"]
        if status in ("AWARDED", "FAILED"):
            everyone[year][status] += 1
        if not hit:
            continue
        bids[q] += 1
        months[str(r["notice_date"])[:7]] += 1
        is_catalog = bool(_CATALOG.search(r["title"] or ""))
        catalog[year] += is_catalog
        if not is_catalog:
            money[q] += int(r["budget_krw"] or 0)
            if int(r["budget_krw"] or 0) > biggest.get(q, 0):
                biggest[q] = int(r["budget_krw"] or 0)
                biggest_no[q] = r["notice_no"]
        kind, method = record_labels(records.get(r["notice_no"]))
        kinds[year][kind] += 1
        rec = records.get(r["notice_no"]) or {}
        name = (rec.get("dminsttNm") or rec.get("ntceInsttNm") or "").strip()
        if not is_catalog:  # 낙찰 업체·계약 규모도 카탈로그 등록(한도액 계약)은 뺀다
            hits.append(r["notice_no"])
            awarded_by_year[year] += r["status"] == "AWARDED"
        if name and "각 수요" not in name:  # '각 수요기관'은 여러 기관 묶음 표시라 기관으로 세지 않는다
            agencies[name] += 1
            parents[parent_agency(name)] += 1
        methods[year][method] += 1
        if status in ("AWARDED", "FAILED") and not is_catalog:
            results[year][status] += 1
    quarters = [{"quarter": q, "notices": bids[q], "share_pct": round(bids[q] / total[q] * 100, 1) if total[q] else 0.0,
                 "budget_krw": money[q], "pre_specs": pre[q], "all_notices": total[q]} for q in sorted(total)]
    years = []
    for y in sorted(kinds):
        done = results[y]["AWARDED"] + results[y]["FAILED"]
        base = everyone[y]["AWARDED"] + everyone[y]["FAILED"]
        years.append({"year": y, "notices": sum(kinds[y].values()), "agency_types": dict(kinds[y].most_common()),
                      "award_methods": dict(methods[y].most_common()), "with_result": done, "catalog": catalog[y],
                      "failed_rate_pct": round(results[y]["FAILED"] / done * 100, 1) if done else None,
                      "all_failed_rate_pct": round(everyone[y]["FAILED"] / base * 100, 1) if base else None})
    base_all = sum(everyone[y]["AWARDED"] + everyone[y]["FAILED"] for y in everyone)
    return {"topic": label, "pattern": pattern, "quarters": quarters, "years": years,
            "all_failed_rate_pct": round(sum(everyone[y]["FAILED"] for y in everyone) / base_all * 100, 1) if base_all else None,
            "all_with_result": base_all,
            "sample_size": sum(bids.values()), "top_agencies": sorted(agencies.items(), key=lambda kv: (-kv[1], kv[0]))[:5],
            "agency_count": len(agencies), "months": dict(sorted(months.items())),
            "biggest_in_quarter": {q: biggest[q] for q in sorted(biggest)},
            "biggest_notice_in_quarter": {q: biggest_no[q] for q in sorted(biggest_no)}, "notice_nos": hits, "awarded_by_year": dict(awarded_by_year),
            "top_parents": sorted(parents.items(), key=lambda kv: (-kv[1], kv[0]))[:5]}


_ORG_FORM = re.compile(r"^(?:주식회사|유한회사|재단법인|사단법인|학교법인|의료법인|사회복지법인|\((?:주|재|사|학)\)|㈜)\s*")


def parent_agency(name: str) -> str:
    """상위 기관: 법인 형태 표기를 뺀 기관명의 첫 단어('법무부 서울출입국.외국인청' → '법무부',
    '재단법인 서울디지털재단' → '서울디지털재단'). 한 단어 기관은 그 자신."""
    rest = _ORG_FORM.sub("", (name or "").strip())
    return (rest.split() or [name or ""])[0]


def winners(db: Any, notice_nos: list[str], key: Any, top: int = 5) -> dict[str, Any]:
    """주제 공고의 낙찰 업체(won_by). 같은 사업(notice_group)은 한 번만 센다. 업체는 key(상호 정규화)로 묶는다."""
    if not notice_nos:
        return {"awarded": 0, "top": []}
    rows = db.rows("""SELECT DISTINCT n.notice_group, c.name, a.award_amount_krw, n.title
                      FROM obj_notice n JOIN link_resulted_in r ON r.from_id = n.notice_no
                      JOIN obj_award_result a ON a.award_id = r.to_id AND a.status = 'AWARDED'
                      JOIN link_won_by w ON w.from_id = a.award_id JOIN obj_company c ON c.company_id = w.to_id
                      WHERE n.notice_no IN (SELECT unnest(?))""", [list(notice_nos)])  # fmt: skip
    groups: dict[str, set[str]] = defaultdict(set)
    money: Counter[str] = Counter()
    label: dict[str, Counter[str]] = defaultdict(Counter)
    seen: set[tuple[str, str]] = set()
    side: Counter[str] = Counter()
    for r in rows:
        k = key(r["name"])
        if not k or (r["notice_group"], k) in seen:
            continue
        seen.add((r["notice_group"], k))
        groups[k].add(r["notice_group"])
        # 12/7 꼬리물기 4·5차: 'AI 사업을 누가 따 갔나'에 감리법인이 1·2위로 표시 없이 나왔다. 감리·영향평가·컨설팅 낙찰 수를 함께 센다
        if _SIDE.search(r.get("title") or ""):
            side[k] += 1
        money[k] += int(r["award_amount_krw"] or 0)
        label[k][r["name"]] += 1
    awarded = len({g for v in groups.values() for g in v})
    ranked = sorted(groups, key=lambda k: (-len(groups[k]), -money[k], k))[:top]
    # 12/7 꼬리물기 4·5차: 건수 순위만 있어 808억을 딴 대형 수주사가 빠졌다. 금액 순위도 함께 둔다
    by_money = sorted(groups, key=lambda k: (-money[k], -len(groups[k]), k))[:3]

    def row(k: str) -> dict[str, Any]:
        return {"name": max(label[k].items(), key=lambda kv: (kv[1], kv[0]))[0], "wins": len(groups[k]), "amount_krw": money[k],
                **({"side_wins": side[k]} if side[k] else {})}
    return {"awarded": awarded, "companies": len(groups), "top": [row(k) for k in ranked], "top_amount": [row(k) for k in by_money]}


def contract_years(notice_nos: list[str], contract: Any, awarded_by_year: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """주제 공고에 이어진 계약(contracted_as)을 계약 연도별로: 계약 수, 총 계약금액 합·중앙값.
    linked_pct = 그해 계약 수 ÷ 그해 낙찰된 주제 공고 수(계약현황 자료가 얼마나 모였는지 가늠하는 값, 연도가 어긋날 수 있어 대략)."""
    by: dict[str, list[int]] = defaultdict(list)
    seen: set[str] = set()
    for no in notice_nos:
        base = str(no).split("-")[0]
        if base in seen:
            continue
        seen.add(base)
        c = contract(no)
        if c and c.get("total_krw") and c.get("first_date"):
            by[str(c["first_date"])[:4]].append(int(c["total_krw"]))
    out = []
    for y in sorted(by):
        v = sorted(by[y])
        won = (awarded_by_year or {}).get(y)
        out.append({"year": y, "contracts": len(v), "total_krw": sum(v), "median_krw": v[len(v) // 2],
                    "linked_pct": round(min(100.0, len(v) / won * 100)) if won else None})
    return out


def _eok(won: float) -> str:
    v = won / 1e8
    return f"{v:,.1f}억" if v < 10 else f"{v:,.0f}억"


def _partial(as_of: str) -> bool:
    return not as_of.endswith(("03-31", "06-30", "09-30", "12-31"))


def pattern_notes(t: dict[str, Any], as_of: str) -> list[str]:
    """표에서 놓치기 쉬운 모양을 숫자로 적는다(12/6 블라인드 채점: 금액 출렁임·몰리는 달·기관 분산·감소 분기).
    해석(원인)은 붙이지 않는다."""
    notes: list[str] = []
    rows = list(t["quarters"])
    last_partial = bool(rows) and rows[-1]["quarter"] == quarter(as_of) and _partial(as_of)
    full = rows[:-1] if last_partial else rows
    total = t["sample_size"]
    if total < 5:
        notes.append(f"공고가 {total}건뿐이라 분기별 흐름이나 계절성을 말할 수 없습니다.")
        return notes
    # 1) 늘었어도 매 분기 는 것은 아님
    dips = [f"{b['quarter']}({a['notices']}→{b['notices']})" for a, b in zip(full, full[1:]) if b["notices"] < a["notices"]]
    grew = len(full) >= 8 and sum(r["notices"] for r in full[-4:]) > 1.3 * sum(r["notices"] for r in full[:4])
    if dips and grew:  # 늘어난 주제에서만: 계절성이 큰 주제는 아래 '많은 달'이 설명한다
        notes.append("매 분기 늘지는 않았습니다. 앞 분기보다 준 분기: " + " · ".join(dips[:6]) + (" 외" if len(dips) > 6 else ""))
    # 2) 같은 기간 비교(마지막 분기가 덜 센 경우)
    if last_partial:
        mm = [f"{as_of[:4]}-{m:02d}" for m in range((int(as_of[5:7]) - 1) // 3 * 3 + 1, int(as_of[5:7]) + 1)]
        same = []
        for back in (2, 1, 0):
            y = int(as_of[:4]) - back
            same.append(f"{y}년 {sum(t['months'].get(f'{y}{m[4:]}', 0) for m in mm)}건")
        notes.append(f"마지막 분기를 같은 달({int(mm[0][5:])}~{int(mm[-1][5:])}월)끼리 비교: " + " · ".join(same))
    # 3) 많이 몰리는 달
    months = t.get("months") or {}
    if months and total >= 20:
        by_month: Counter[int] = Counter()
        for k, v in months.items():
            by_month[int(k[5:7])] += v
        top_m, top_v = max(by_month.items(), key=lambda kv: (kv[1], -kv[0]))
        q4 = by_month[10] + by_month[11] + by_month[12]
        cut = f"({as_of[:4]}년 12월은 기준일 뒤라 빠짐)" if as_of[5:7] != "12" else ""
        notes.append(f"가장 많은 달은 {top_m}월({top_v}건, 전체의 {top_v / total * 100:.0f}%)이고, 10~12월이 전체의 {q4 / total * 100:.0f}%{cut}입니다.")
    # 4) 금액 출렁임: 금액이 가장 큰 분기를 공고 1건이 좌우할 때만 적는다
    money = [(r["quarter"], r["budget_krw"]) for r in full if r["budget_krw"] > 0]
    if len(money) >= 4:
        hi_q, hi = max(money, key=lambda kv: kv[1])
        lo_q, lo = min(money, key=lambda kv: kv[1])
        big = (t.get("biggest_in_quarter") or {}).get(hi_q, 0)
        if lo and hi / lo >= 3 and big / hi >= 0.3:
            big_no = (t.get("biggest_notice_in_quarter") or {}).get(hi_q)
            notes.append(f"추정가격 합은 분기마다 {_eok(lo)}({lo_q})~{_eok(hi)}({hi_q}) 사이를 오가며 크게 흔들립니다. "
                         f"{hi_q} 금액의 {big / hi * 100:.0f}%를 가장 큰 공고 1건" + (f"({big_no}, {_eok(big)})" if big_no else "")
                         + "이 차지해, 금액보다 건수 흐름이 더 믿을 만합니다.")
        # 12/6 꼬리물기: 가장 큰 분기만 짚어 2024Q1(한 건 75%)·2025Q1(88%) 같은 다른 쏠림을 놓쳤다
        biggest = t.get("biggest_in_quarter") or {}
        hi_share = biggest.get(hi_q, 0) / hi if hi else 0
        tilted = sorted(((q, biggest.get(q, 0) / m) for q, m in money if (q != hi_q or hi_share < 0.5) and m and biggest.get(q, 0) / m >= 0.5),
                        key=lambda kv: -kv[1])[:3]
        if tilted:
            nos = t.get("biggest_notice_in_quarter") or {}
            # 12/7 꼬리물기 5차: 위에서 말한 분기가 이 목록에 없어 빠진 것처럼 읽혔다
            # 12/7 꼬리물기 10차: '(2026Q3 말고)'가 2026Q3도 절반을 넘은 것처럼 읽혔다(실제 49%). 위 분기가 절반을 넘었을 때만 '그 밖에'
            notes.append(("그 밖에 공고 1건이 분기 금액의 절반 넘게 차지한 분기: " if hi_share >= 0.5 and lo and hi / lo >= 3 and big / hi >= 0.3
                          else "공고 1건이 분기 금액의 절반 넘게 차지한 분기: ")
                         + " · ".join(f"{q}({_eok(biggest[q])}, {share * 100:.0f}%" + (f", {nos[q]}" if nos.get(q) else "") + ")"
                                      for q, share in tilted))
    # 5) 발주 기관 분산
    # 12/7 꼬리물기 12차: 위 목록(소속 기관 합침)은 서울특별시 9개인데 이 문장은 본청만 6개라 달랐다. 같은 목록을 쓴다
    top = t.get("top_parents") or t.get("top_agencies") or []
    if top and t.get("agency_count"):
        name, cnt = top[0]
        share = cnt / total * 100
        if share < 15:
            notes.append(f"발주 기관은 {t['agency_count']:,}곳에 흩어져 있습니다. 가장 많이 낸 기관(소속 기관 합침, {name})도 사업 {cnt}개, 전체의 {share:.0f}%라 "
                         "한 기관이 주도하지 않습니다." + (" 건수가 적어 순위는 쉽게 바뀝니다." if cnt < 10 else ""))
        else:
            notes.append(f"가장 많이 낸 기관(소속 기관 합침)은 {name}(사업 {cnt}개, 전체의 {share:.0f}%)입니다.")
    return notes
    # 1) 늘었어도 매 분기 는 것은 아님
    dips = [f"{b['quarter']}({a['notices']}→{b['notices']})" for a, b in zip(full, full[1:]) if b["notices"] < a["notices"]]
    grew = len(full) >= 8 and sum(r["notices"] for r in full[-4:]) > 1.3 * sum(r["notices"] for r in full[:4])
    if dips and grew:  # 늘어난 주제에서만: 계절성이 큰 주제는 아래 '많은 달'이 설명한다
        notes.append("매 분기 늘지는 않았습니다. 앞 분기보다 준 분기: " + " · ".join(dips[:6]) + (" 외" if len(dips) > 6 else ""))
    # 2) 같은 기간 비교(마지막 분기가 덜 센 경우)
    if last_partial:
        mm = [f"{as_of[:4]}-{m:02d}" for m in range((int(as_of[5:7]) - 1) // 3 * 3 + 1, int(as_of[5:7]) + 1)]
        same = []
        for back in (2, 1, 0):
            y = int(as_of[:4]) - back
            same.append(f"{y}년 {sum(t['months'].get(f'{y}{m[4:]}', 0) for m in mm)}건")
        notes.append(f"마지막 분기를 같은 달({int(mm[0][5:])}~{int(mm[-1][5:])}월)끼리 비교: " + " · ".join(same))
    # 3) 많이 몰리는 달
    months = t.get("months") or {}
    if months and total >= 20:
        by_month: Counter[int] = Counter()
        for k, v in months.items():
            by_month[int(k[5:7])] += v
        top_m, top_v = max(by_month.items(), key=lambda kv: (kv[1], -kv[0]))
        q4 = by_month[10] + by_month[11] + by_month[12]
        cut = f"({as_of[:4]}년 12월은 기준일 뒤라 빠짐)" if as_of[5:7] != "12" else ""
        notes.append(f"가장 많은 달은 {top_m}월({top_v}건, 전체의 {top_v / total * 100:.0f}%)이고, 10~12월이 전체의 {q4 / total * 100:.0f}%{cut}입니다.")
    # 4) 금액 출렁임: 금액 합은 큰 공고 몇 건에 좌우된다
    money = [(r["quarter"], r["budget_krw"]) for r in full if r["budget_krw"] > 0]
    if len(money) >= 4:
        hi_q, hi = max(money, key=lambda kv: kv[1])
        lo_q, lo = min(money, key=lambda kv: kv[1])
        big = (t.get("biggest_in_quarter") or {}).get(hi_q, 0)
        if lo and hi / lo >= 3:
            notes.append(f"추정가격 합은 분기마다 {lo / 1e8:,.0f}억({lo_q})~{hi / 1e8:,.0f}억({hi_q})으로 크게 흔들립니다. "
                         f"{hi_q}는 가장 큰 공고 1건이 {big / hi * 100:.0f}%를 차지해, 금액보다 건수 흐름이 더 믿을 만합니다.")
    # 5) 발주 기관 분산
    # 12/7 꼬리물기 12차: 위 목록(소속 기관 합침)은 서울특별시 9개인데 이 문장은 본청만 6개라 달랐다. 같은 목록을 쓴다
    top = t.get("top_parents") or t.get("top_agencies") or []
    if top and t.get("agency_count"):
        share = top[0][1] / total * 100
        if share < 15:
            notes.append(f"발주 기관은 {t['agency_count']:,}곳에 흩어져 있고, 가장 많은 {top[0][0]}도 {top[0][1]}건({share:.0f}%)이라 한 기관이 주도하지 않습니다."
                         + (" 건수가 적어 순위는 쉽게 바뀝니다." if top[0][1] < 10 else ""))
        else:
            notes.append(f"{top[0][0]}이 {top[0][1]}건으로 전체의 {share:.0f}%를 냈습니다.")
    return notes


def trend_text(t: dict[str, Any], as_of: str) -> str:
    rows = t["quarters"]
    top = max((r["notices"] for r in rows), default=0) or 1
    lines = [f"'{t['topic']}' 공고 흐름 (공고명 기준, 2024-01~{as_of}, 사업 {t['sample_size']:,}개, 재공고는 마지막 공고 하나로 셈)",
             f"찾은 낱말: {word_rule(t['pattern'])}",
             "분기     사업  비중   추정가격 합   사전규격"]
    for r in rows:
        bar = "▇" * max(1 if r["notices"] else 0, round(r["notices"] / top * 16))
        # 12/7 꼬리물기 5차: 표는 '0억', 아래 설명은 '0.3억'으로 같은 값이 달라 보였다. 표도 설명과 같은 방식으로 적는다
        lines.append(f"{r['quarter']}  {r['notices']:>5}  {r['share_pct']:>4.1f}%  {_eok(r['budget_krw']):>9}  {r['pre_specs']:>5}  {bar}")
    if rows and rows[-1]["quarter"] == quarter(as_of) and _partial(as_of):
        lines.append(f"(마지막 분기는 {as_of}까지만 셌습니다. 4분기는 연말 유지관리 공고가 몰려 전체 공고 수가 늘어나는 계절성이 있습니다.)")
    lines.append("")
    lines.append("연도별 (기관 유형 | 낙찰 방법 | 유찰률: 이 주제 vs 같은 해 전체 사업, 결과 아는 사업만)")
    for y in t["years"]:
        kinds = " · ".join(f"{k} {v}" for k, v in y["agency_types"].items())
        methods = " · ".join(f"{k} {v}" for k, v in y["award_methods"].items())
        rate = (f"{y['failed_rate_pct']:g}% (결과 아는 사업 {y["with_result"]}개) vs 전체 {y['all_failed_rate_pct']:g}%"
                if y["failed_rate_pct"] is not None and y["all_failed_rate_pct"] is not None else "-")
        lines.append(f"{y['year']} 사업 {y["notices"]:,}개: {kinds} | {methods} | {rate}"
                     + (f" | 그중 카탈로그 등록(디지털서비스·클라우드융합서비스) {y['catalog']}건(금액 합·유찰률에서 뺌)" if y.get("catalog") else ""))
    # 12/7 꼬리물기 5차: '많이 낸 수요기관'과 '상위 기관별' 두 목록에서 같은 기관 건수가 달라(9건 vs 10건) 하나로 합쳤다.
    # 소속 기관은 상위 기관에 합치고, 나라장터를 쓰는 민간 회사는 (민간)으로 표시한다
    if t.get("top_parents") or t.get("top_agencies"):
        lines.append(f"많이 낸 기관(소속 기관 합침, 전체 기간, 기관 {t.get('agency_count', 0)}곳): "
                     + " · ".join(f"{n}{' (민간)' if _PRIVATE.search(n) else ''} {c}개" for n, c in (t.get("top_parents") or t["top_agencies"])))
    w = t.get("winners") or {}
    if w.get("top"):
        lines.append("")
        lines.append(f"많이 낙찰한 업체(낙찰된 사업 {w['awarded']:,}개, 낙찰 업체 {w['companies']:,}곳, 공동수급은 대표사. 낙찰금액은 부가세 포함이라 추정가격(부가세 제외) 합보다 클 수 있음)")
        lines.extend(f"- {x['name']} {x['wins']}건" + (f"(그중 감리·영향평가·컨설팅 {x['side_wins']}건)" if x.get("side_wins") else "")
                     + f" · 낙찰금액 합 {_eok(x['amount_krw'])}" for x in w["top"])
        share = sum(x["wins"] for x in w["top"]) / w["awarded"] * 100 if w["awarded"] else 0
        lines.append(f"  상위 {len(w['top'])}곳이 낙찰된 사업의 {share:.0f}% (건수 순)")
        if w.get("top_amount"):
            lines.append("  낙찰금액 순 상위: " + " · ".join(f"{x['name']} {_eok(x['amount_krw'])}({x['wins']}건)" for x in w["top_amount"]))
    if t.get("contracts"):
        lines.append("")
        lines.append("계약 규모(나라장터 계약현황, 계약 연도별 · 총 계약금액, 2024-01 이후 자료)")
        lines.extend(f"- {c['year']}: 계약 {c['contracts']}건 · 합 {_eok(c['total_krw'])} · 중앙값 {_eok(c['median_krw'])}"
                     + (f" (그해 낙찰 공고 대비 약 {c['linked_pct']}%)" if c.get("linked_pct") is not None else "")
                     for c in t["contracts"])
        thin = [c["year"] for c in t["contracts"] if (c.get("linked_pct") or 100) < 50]
        if thin:
            lines.append(f"  {'·'.join(thin)}년은 계약 자료가 절반도 이어지지 않아 합계를 해마다 비교하면 안 됩니다. 중앙값만 참고하세요.")
    notes = pattern_notes(t, as_of)
    if notes:
        lines.append("")
        lines.append("눈여겨볼 모양")
        lines.extend(f"- {n}" for n in notes)
    lines.append("")
    lines.append("공고명에 낱말이 들어간 공고를 센 값입니다. 늘거나 준 흐름을 보여 줄 뿐, 정책·예산 같은 원인을 뜻하지 않습니다.")
    return "\n".join(lines)
