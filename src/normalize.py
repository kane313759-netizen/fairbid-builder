"""나라장터 원본 레코드 정규화 (순수 함수, 표준 라이브러리만).

live·snapshot·오프라인 빌드가 모두 이 함수를 쓴다(SPEC §2.2). 근거 수치는
docs/progress/2026-12-02.md 의 데이터 대조 결과.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

Outcome = Literal["awarded", "failed", "cancelled", "unknown"]
CANCEL_KIND = "취소공고"

_SPACES = re.compile(r"\s+")  # 유니코드 공백( , 　 등) 포함
_ZERO_WIDTH = re.compile("[​‌‍﻿]")


def clean_text(value: Any) -> str:
    """NFC 정규화, 폭 없는 문자 제거, 공백 하나로 정리."""
    text = unicodedata.normalize("NFC", str(value or ""))
    return _SPACES.sub(" ", _ZERO_WIDTH.sub("", text)).strip()


def award_method(rec: Any) -> str:
    """낙찰방법. 나라장터 값이 '공고서참조'면 공고문에서 읽은 값(award_method_docs, 12/5 scripts.derive_award_method)."""
    api = clean_text(rec.get("sucsfbidMthdNm"))
    if api.startswith("공고서참조") and rec.get("award_method_docs"):
        return clean_text(rec["award_method_docs"])
    return api


def parse_krw(value: Any) -> int | None:
    """원 단위 금액. 0·빈값·음수·숫자 아님은 None (SPEC §16.2)."""
    text = str(value if value is not None else "").replace(",", "").strip()
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0:
        return None
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP)) or None


def notice_budget(rec: dict[str, Any]) -> int | None:
    """공고의 추정가격(부가세 제외). 추정가격 칸이 비면 배정예산÷1.1(SPEC §16.2). 12/7 2차 점검: 검색·온톨로지만 이 규칙을 쓰고
    공고 상세·기준선·지난 회차는 추정가격 칸만 읽어, 같은 공고가 표에서는 227억, 상세에서는 금액 없음이 됐다. 모든 곳이 이것을 쓴다."""
    if (value := parse_krw(rec.get("presmptPrce"))) is not None:
        return value
    if (value := parse_krw(rec.get("asignBdgtAmt"))) is not None:
        return value * 10 // 11
    return None


def extract_items(payload: Any) -> list[dict[str, Any]]:
    """data.go.kr 응답에서 items 목록을 꺼낸다 (리스트, {"item": ...} 모두)."""
    if not isinstance(payload, dict):
        return []
    body = (payload.get("response") or {}).get("body") or {}
    items = body.get("items") or []
    if isinstance(items, dict):
        items = items.get("item") or []
    if isinstance(items, dict):
        items = [items]
    return [i for i in items if isinstance(i, dict)]


def notice_no(rec: Mapping[str, Any]) -> str:
    return f"{rec['bidNtceNo']}-{rec['bidNtceOrd']}"


def raw_key(rec: Mapping[str, Any]) -> tuple[str, str, str]:
    """원본 중복 제거 키. 입찰공고 목록에는 bidClsfcNo 가 없어서 빈 문자열이 된다."""
    return (rec["bidNtceNo"], rec["bidNtceOrd"], rec.get("bidClsfcNo") or "")


def _rank(rec: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        rec.get("chgDt") or "",
        rec.get("rgstDt") or "",
        json.dumps(rec, ensure_ascii=False, sort_keys=True),
    )


def dedupe(
    records: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    """같은 키가 여러 번 오면 입력 순서와 무관하게 항상 같은 레코드를 고른다."""
    best: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for rec in records:
        key = raw_key(rec)
        cur = best.get(key)
        if cur is None or (cur != rec and _rank(rec) > _rank(cur)):
            best[key] = rec
    return best


def latest_orders(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """공고번호별 마지막 차수."""
    latest: dict[str, Mapping[str, Any]] = {}
    for rec in records:
        cur = latest.get(rec["bidNtceNo"])
        if cur is None or rec["bidNtceOrd"] > cur["bidNtceOrd"]:
            latest[rec["bidNtceNo"]] = rec
    return latest


def cancelled_numbers(latest: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """마지막 차수가 취소공고인 공고번호. 이 번호의 모든 차수를 집계에서 뺀다."""
    return {no for no, rec in latest.items() if rec.get("ntceKindNm") == CANCEL_KIND}


def renotice_parents(latest: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """{공고번호: 직전 공고번호}.

    재공고는 새 번호(차수 000)로 나오고 befBidBbancNo 가 직전 공고를 가리킨다.
    같은 번호 안에서 차수가 느는 것은 변경·취소 때다.
    """
    return {
        no: rec["befBidBbancNo"]
        for no, rec in latest.items()
        if rec.get("befBidBbancNo") and rec["befBidBbancNo"] != no
    }


def notice_group(no: str, parents: Mapping[str, str]) -> str:
    """재공고 연결을 거슬러 올라간 첫 공고번호 (사업 단위 키).

    연결이 순환하면 순환에 속한 번호 중 가장 작은 값을 쓴다.
    """
    path: list[str] = []
    cur = no
    while cur in parents:
        if cur in path:
            return min(path[path.index(cur) :])
        path.append(cur)
        cur = parents[cur]
    return cur


def outcome(
    no: str,
    *,
    awarded: set[str],
    contracted: set[str],
    cancelled: set[str],
    has_renotice: set[str],
    failed_direct: set[str] | frozenset[str] = frozenset(),
) -> Outcome:
    """공고번호 단위 결과.

    유찰을 직접 나타내는 필드는 수집한 c·d 응답에 없다. 개찰 업체별(d) 빈 응답은
    계약까지 간 공고에도 나오므로 유찰 근거로 쓰지 않는다. 낙찰(c)과
    계약과정(f)의 낙찰자·계약 기록이 모두 없고 재공고가 뒤따른 경우만
    failed 다. f 기록만 있으면 유찰 후 수의계약일 수도 있어 unknown 으로
    둔다. 그래서 유찰률은 하한값이다.

    12/5: 낙찰정보 서비스의 개찰결과 목록에 '유찰'로 나온 공고(failed_direct, 기준일 이전 개찰)는
    낙찰 기록이 없으면 failed 다(scripts.collect_open_status, data/api_raw/g). 개찰결과 메모에 낙찰자 없음·
    예가 초과·하한 미달이 적힌 공고도 같다. 계약 목록(data/api_raw/h)에 기준일 이전 경쟁 방식 계약이 있으면
    awarded 에 넣는다(scripts.augment_snapshot).
    """
    if no in cancelled:
        return "cancelled"
    if no in awarded:
        return "awarded"
    if no in failed_direct:
        return "failed"
    if no in has_renotice and no not in contracted:
        return "failed"
    return "unknown"


def chain_projects(items: list[dict[str, Any]], max_gap_days: int = 120,
                   no_join: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> dict[str, str]:
    """사업(재공고 묶음) 키의 단 하나의 정의. {공고번호: 사업 키}.

    12/7 원인 분석: '같은 사업'을 공고 목록(이전 공고번호), 지난 회차(같은 사업명), 주제 흐름(같은 사업명·낙찰에서 끊음),
    기관 통계(이전 공고번호)가 각각 다르게 묶어 같은 사업이 화면마다 한 줄·두 줄로, 사업 수가 도구마다 달랐다.
    이제 이 함수가 만든 키를 스냅샷에 넣고 모든 도구가 그것만 쓴다.

    items 마다: notice(공고번호), group(이전 공고번호로 거슬러 올라간 키), chain(같은 기관·사업명·괄호 구분 키, 없으면 None),
    date(YYYY-MM-DD), budget(원 또는 None), awarded(낙찰로 끝났는지).
    같은 chain 안에서 날짜순으로 앞 공고와 잇되, 앞 공고가 낙찰로 끝났거나, 같은 날이거나, 추정가격이 2배 넘게 다르거나,
    max_gap_days 보다 멀면 새 사업으로 본다. 묶인 사업의 키는 가장 이른 공고의 원래 키다.
    no_join: 이름이 같아도 잇지 않을 (앞 공고, 뒤 공고) 쌍. 12/8 Claude가 공고명을 읽고 판정한 결과(data/guidelines/round_splits.json):
    '2024-1차'와 '2024-2차', '(1권역)'과 '(2권역)', '(8차)'와 '(9차)'처럼 병렬로 낸 다른 사업이다.
    """
    from collections import defaultdict
    from datetime import date

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first: dict[str, tuple[str, str]] = {}
    for it in items:
        key = (it["date"], it["notice"])
        if it["group"] not in first or key < first[it["group"]]:
            first[it["group"]] = key
    chains: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if it.get("chain"):
            chains[it["chain"]].append(it)
    for members in chains.values():
        members.sort(key=lambda m: (m["date"], m["notice"]))
        for prev, cur in zip(members, members[1:]):
            if prev["awarded"] or prev["date"] == cur["date"] or (prev["notice"], cur["notice"]) in no_join:
                continue
            a, b = prev.get("budget"), cur.get("budget")
            if a and b and max(a, b) > 2 * min(a, b):
                continue
            try:
                gap = (date.fromisoformat(cur["date"]) - date.fromisoformat(prev["date"])).days
            except ValueError:
                continue
            if gap > max_gap_days:
                continue
            ra, rb = find(prev["group"]), find(cur["group"])
            if ra != rb:
                keep, drop = (ra, rb) if first.get(ra, ("~",)) <= first.get(rb, ("~",)) else (rb, ra)
                parent[drop] = keep
    # 12/8 18차: 유찰 뒤 수의계약 공고가 이름만 조금 달라('감리 용역 사업'→'감리사업', '시설물 프로그램'→'시설물관리 프로그램',
    # '(협상에 의한 계약)' 꼬리) 다른 사업으로 세어졌다. 그래서 기관의 '유찰 뒤 수의 전환'이 0%로 나오고 지난 회차가 빠졌다.
    # 같은 기관·추정가격이 원 단위까지 같고, 120일 안이며, 사업명 글자쌍이 70% 넘게 겹치면 잇는다
    loose: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        chain, budget = it.get("chain"), it.get("budget")
        if chain and budget and budget >= 1_000_000:
            loose[(chain.split("|", 1)[0], int(budget))].append(it)
    for members in loose.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: (m["date"], m["notice"]))
        for i, cur in enumerate(members):
            for prev in reversed(members[:i]):
                if prev["date"] == cur["date"] or (prev["notice"], cur["notice"]) in no_join or prev["chain"] == cur["chain"]:
                    continue
                try:
                    gap = (date.fromisoformat(cur["date"]) - date.fromisoformat(prev["date"])).days
                except ValueError:
                    continue
                if gap > max_gap_days:
                    break
                if prev["awarded"] or not _same_title(prev["chain"], cur["chain"]):
                    continue
                ra, rb = find(prev["group"]), find(cur["group"])
                if ra != rb:
                    keep, drop = (ra, rb) if first.get(ra, ("~",)) <= first.get(rb, ("~",)) else (rb, ra)
                    parent[drop] = keep
                break
    return {it["notice"]: find(it["group"]) for it in items}


_TAG_METHOD = re.compile(r"^(?:협상에의한계약|협상|긴급|재공고|수의|수의계약|수의시담)?$")


def _same_title(a: str, b: str) -> bool:
    """chain 키 '기관|사업명|괄호 구분'. 괄호 구분이 다르면(권역·차수) 다른 사업, 계약 방법 꼬리만 다르면 같은 사업으로 본다."""
    _, ka, ta = (a.split("|") + ["", ""])[:3]
    _, kb, tb = (b.split("|") + ["", ""])[:3]
    if ta != tb and not (_TAG_METHOD.match(ta) and _TAG_METHOD.match(tb)):
        return False
    strip = re.compile(r"용역|사업|협상에의한계약|수의시담|수의계약")
    ka, kb = strip.sub("", ka), strip.sub("", kb)
    if not ka or not kb:
        return False
    if min(len(ka), len(kb)) < 6:
        return False
    # 다른 글자는 군더더기 낱말뿐이어야 한다('디지털정읍문화대전'과 '디지털김해문화대전', 'PMO'와 '감리'는 다른 사업)
    from difflib import SequenceMatcher

    for op, i1, i2, j1, j2 in SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op != "equal" and not (_FILLER.fullmatch(ka[i1:i2]) and _FILLER.fullmatch(kb[j1:j2])):
            return False
    return True


_FILLER = re.compile(r"(?:관리|및|입찰|재공고|공고|수의시담|수의견적|수의|견적|제출|안내|계약|이용|년도|운영|의)*")
