"""Tool 1 공고 검색: 고정 스냅샷에서 공고명으로 찾는다 (SPEC §2.3). 네트워크와 현재 시각을 쓰지 않는다."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from src import lexicon
from src import schemas as s
from src.display import join, notice_table
from src.engine.notice_context import agency_type
from src.normalize import clean_text, parse_krw

STATS_AS_OF = "2026-11-30"  # 통계 동결일. 공고 목록(as_of)은 매일 늘 수 있다

DOC_HOSTS = frozenset({"www.g2b.go.kr"})
# 입찰공고 번호(R26BK01850957, 20240101720)와 사전규격 번호(PS-…), 뒤의 차수(-000)는 있어도 없어도 된다
NOTICE_NO = re.compile(r"^(?:(R\d{2}[A-Z]{2}\d{8}|\d{11})(?:-\d{3})?|PS-\S+)$", re.IGNORECASE)


class SnapshotMismatch(RuntimeError):
    """스냅샷 파일이 manifest 와 다르다. 서버를 시작하지 않는다 (AT-14)."""


def flat(text: str) -> str:
    """대소문자와 공백을 무시하고 비교하기 위한 글."""
    return "".join(clean_text(text).casefold().split())


def matcher(keyword: str) -> Callable[[Entry], bool]:
    """검색어 하나를 공고명과 비교하는 함수.

    세 글자 이하의 영문·숫자는 낱말 단위로 찾는다("AI"로 "KAIST"가 나오지 않게).
    한글이 바로 붙은 것("AI기반")은 찾고, 나머지 검색어는 부분일치로 찾는다.
    """
    word = flat(keyword)
    if re.fullmatch(r"[a-z0-9]{1,3}", word):
        rx = re.compile(rf"(?<![a-z0-9]){word}(?![a-z0-9])")
        return lambda entry: bool(rx.search(entry.title.casefold()))
    return lambda entry: word in entry.search_text


@lru_cache(maxsize=65536)
def _word_tails(raw: str) -> tuple[str, ...]:
    """기관 이름의 낱말 첫머리부터 끝까지(flat). '경북 바이오산업연구원' → ('경북바이오산업연구원', '바이오산업연구원')."""
    words = [w for w in re.split(r"[\s|(·)]+", raw or "") if w]
    return tuple(flat("".join(words[i:])) for i in range(len(words)))


def agency_hit(name: str, entry: "Entry", whole: bool = True) -> bool:
    """기관 이름(flat)이 공고의 수요기관·공고기관 이름에 맞는가.

    12/8 S5: '산업연구원'이 '경북바이오산업연구원'에 걸렸다. 자료에 그 이름의 기관이 따로 있으면(whole) 기관 이름의
    낱말 첫머리에서 시작할 때만 맞춘다('국민연금' → '국민연금공단'은 맞음). 자료에 없는 부분 이름은 예전처럼 어디든 맞춘다."""
    if not whole:
        return name in flat(entry.agency_name or "") or name in entry.notice_agency
    return any(t.startswith(name) for raw in (entry.agency_name or "", entry.notice_agency_name or entry.notice_agency)
               for t in _word_tails(raw))


# 같은 뜻으로 찾는 낱말은 src/lexicon.py 한곳에 둔다(12/7 KIM: 같은 것을 다르게 부르는 말을 합치기)
_AGENCY_WORDS: dict[str, tuple[str, ...]] = {}  # 검색어 낱말 → 기관 정식 이름(flat). NoticeSearch 가 채운다


def word_matcher(word: str) -> Callable[[Entry], bool]:
    """낱말 하나와 같은 뜻 낱말 중 하나라도 공고명에 있으면 맞는다.

    12/7 꼬리물기 5차('서울시 챗봇' → 1건): 낱말이 기관 약칭·이름이면 공고명에 없어도 기관이 맞으면 맞는다."""
    checks = [matcher(w) for w in lexicon.forms(word)]
    agencies = _AGENCY_WORDS.get(flat(word), ())
    if agencies:
        return lambda entry: any(c(entry) for c in checks) or any(
            agency_hit(a, entry) for a in agencies)
    return lambda entry: any(c(entry) for c in checks)


def group_matcher(group: str) -> Callable[[Entry], bool]:
    """띄어 쓴 낱말은 모두 들어 있어야 맞는다(순서 무관). "데이터 구축" = 데이터 AND 구축.

    12/7: 띄어 쓴 말 전체가 사전의 한 표기면('생성 AI', '정보시스템 감리', '개인정보 영향평가') 나누지 않는다."""
    if " " in group.strip() and lexicon.concept_of(group):
        return word_matcher(group)
    checks = [word_matcher(w) for w in group.split() if flat(w)]
    return lambda entry: all(c(entry) for c in checks)


def parse_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None


def _urls(rec: dict[str, Any], prefix: str, count: int) -> tuple[str, ...]:
    """나라장터 주소만 남긴다."""
    found = (rec.get(f"{prefix}{n}") for n in range(1, count + 1))
    return tuple(
        u for u in found if u and urlsplit(u).scheme == "https" and urlsplit(u).hostname in DOC_HOSTS
    )


@dataclass(frozen=True)
class Entry:
    notice_no: str
    stage: s.Stage
    title: str
    search_text: str
    agency_code: str | None
    agency_name: str | None
    budget_krw: int | None
    budget_basis: s.BudgetBasis | None
    posted: date
    deadline: datetime | None
    doc_urls: tuple[str, ...]
    reissue_of: str | None = None  # 앞 공고의 번호(차수 없이)
    notice_agency: str = ""  # 공고기관 이름(공백 없이, 기관명 검색용)
    notice_agency_name: str = ""  # 공고기관 이름(원래 띄어쓰기, 기관 이름 경계 맞춤용)
    method: str = ""  # 계약방법·낙찰방법(공백 없이, 계약방법 검색용)

    @property
    def base_no(self) -> str:
        return self.notice_no.rsplit("-", 1)[0] if self.stage == "bid" else self.notice_no

    def output(self, earlier: list[str] | None = None) -> dict[str, Any]:
        names = ("notice_no", "stage", "title", "agency_code", "agency_name", "budget_krw",
                 "budget_basis", "deadline")  # fmt: skip
        return {
            "$ref": f"Notice:{self.notice_no}",
            **{n: getattr(self, n) for n in names},
            "agency_type": agency_type(self.agency_code, self.agency_name) if self.agency_name else None,
            "notice_date": self.posted,
            "earlier_notice_nos": earlier or [],
            "doc_urls": list(self.doc_urls),
        }


def bid_entry(rec: dict[str, Any]) -> Entry | None:
    posted = parse_time(rec.get("bidNtceDt"))
    if posted is None:
        return None
    # 12/7 15차: 추정가격 칸이 빈 공고를 검색은 금액 '-'로, 주제 흐름(온톨로지)은 배정예산÷1.1로 세어 227억 공고가
    # 금액 검색에서 빠졌다. 온톨로지(scripts/build_ontology.budget)와 같은 규칙을 쓴다
    price, basis = parse_krw(rec.get("presmptPrce")), "presumed_price"
    if price is None and (assigned := parse_krw(rec.get("asignBdgtAmt"))) is not None:
        price, basis = assigned * 10 // 11, "assigned_vat_incl_est"
    title = clean_text(rec.get("bidNtceNm"))
    # 수요기관이 없으면 공고기관을 쓴다(코드와 이름을 섞지 않는다)
    prefix = "dminstt" if rec.get("dminsttCd") else "ntceInstt"
    return Entry(
        notice_no=f"{rec['bidNtceNo']}-{rec['bidNtceOrd']}",
        stage="bid",
        title=title,
        search_text=flat(title),
        agency_code=rec.get(f"{prefix}Cd"),
        agency_name=clean_text(rec.get(f"{prefix}Nm")) or None,
        budget_krw=price,
        budget_basis=basis if price else None,
        posted=posted.date(),
        deadline=parse_time(rec.get("bidClseDt")),
        doc_urls=_urls(rec, "ntceSpecDocUrl", 10),
        reissue_of=clean_text(rec.get("befBidBbancNo")) or None,
        notice_agency=flat(rec.get("ntceInsttNm") or ""),
        notice_agency_name=clean_text(rec.get("ntceInsttNm")) or "",
        method=flat(f"{rec.get('cntrctCnclsMthdNm') or ''}|{rec.get('sucsfbidMthdNm') or ''}|{rec.get('award_method_docs') or ''}"),
    )


def spec_entry(rec: dict[str, Any]) -> Entry | None:
    posted = parse_time(rec.get("rgstDt"))
    if posted is None:
        return None
    assigned = parse_krw(rec.get("asignBdgtAmt"))
    # 배정예산에는 대부분 부가세가 포함돼 있어 10%를 뺀 추정값을 쓴다 (SPEC §16.2)
    price = assigned * 10 // 11 if assigned else None
    title = clean_text(rec.get("prdctClsfcNoNm"))
    return Entry(
        notice_no=f"PS-{rec['bfSpecRgstNo']}",
        stage="pre_spec",
        title=title,
        search_text=flat(title),
        agency_code=None,  # 사전규격 원본에는 기관코드가 없다
        agency_name=clean_text(rec.get("rlDminsttNm") or rec.get("orderInsttNm")) or None,
        budget_krw=price or None,
        budget_basis="assigned_vat_incl_est" if price else None,
        posted=posted.date(),
        deadline=parse_time(rec.get("opninRgstClseDt")),
        doc_urls=_urls(rec, "specDocFileUrl", 5),
    )


REGION_ALIASES = {
    "서울": ("서울",), "부산": ("부산",), "대구": ("대구",), "인천": ("인천",), "광주": ("광주광역시", "광주시교육청"),
    "대전": ("대전",), "울산": ("울산",), "세종": ("세종특별자치시", "세종시"), "경기": ("경기",), "강원": ("강원",),
    "충북": ("충청북도", "충북"), "충남": ("충청남도", "충남"), "전북": ("전라북도", "전북"), "전남": ("전라남도", "전남"),
    "경북": ("경상북도", "경북"), "경남": ("경상남도", "경남"), "제주": ("제주",),
}
REGION_FULL = {"충청북도": "충북", "충청남도": "충남", "전라북도": "전북", "전북특별자치도": "전북", "전라남도": "전남",
               "경상북도": "경북", "경상남도": "경남", "강원특별자치도": "강원", "제주특별자치도": "제주"}


def region_names(region: str | None) -> tuple[str, ...]:
    """'경남', '경상남도', '부산광역시' 같은 지역 이름 → 기관명에서 찾을 낱말들."""
    key = flat(region or "")
    if not key:
        return ()
    key = REGION_FULL.get(key, key)
    for short, names in REGION_ALIASES.items():
        if key.startswith(short) or key in names:
            return names
    return (key,)


class NoticeSearch:
    def __init__(self, snapshot_id: str, as_of: date, entries: dict[str, list[Entry]]) -> None:
        self.snapshot_id, self.as_of, self.entries = snapshot_id, as_of, entries
        self.rounds: Callable[[str], list[dict[str, Any]]] | None = None  # 공고번호 → 지난 회차 목록(LinearTools 가 채운다)
        self.detail: Callable[[str], str | None] | None = None  # 공고번호 → 결과·첨부 핵심(LinearTools 가 채운다)
        self.result_of: Callable[[str], str | None] | None = None  # 공고번호 → 개찰 결과(LinearTools 가 채운다)
        self.winner_of: Callable[[str], str | None] | None = None  # 공고번호 → 낙찰 업체(LinearTools 가 채운다, 12/7)
        self.won_by: Callable[[str], set[str]] | None = None  # 업체 이름 → 낙찰한 공고의 번호(차수 없이)
        self.by_no = {e.base_no.upper(): e for es in entries.values() for e in es}
        # 기관 이름(flat) 모음: 약칭·옛 이름을 자료에 있는 정식 이름으로 풀 때 쓴다(src/lexicon.py)
        names: set[str] = set()
        parts: set[str] = set()  # 상위 기관 이름('한국전력공사 전력기금사업단'의 '한국전력공사')
        for es in entries.values():
            for e in es:
                if e.agency_name:
                    names.add(flat(e.agency_name))
                    words = e.agency_name.split()
                    parts.update(flat(" ".join(words[:k])) for k in range(1, len(words)))
                if e.notice_agency:
                    names.add(e.notice_agency)
        self.agency_names, self.agency_parts = names, parts | names
        for alias in lexicon.AGENCY_ALIASES:
            hit = lexicon.agency_candidates(alias, names.__contains__, self.agency_parts.__contains__)
            if hit and flat(alias) not in names:
                _AGENCY_WORDS[flat(alias)] = tuple(flat(h) for h in hit)
        # 재공고: 앞 공고 번호 → 뒤 공고. 같은 앞 공고를 두 번 이은 드문 경우는 번호가 큰 쪽을 쓴다
        self.later: dict[str, Entry] = {}
        for e in sorted(entries["bid"], key=lambda e: e.notice_no):
            if e.reissue_of and e.reissue_of != e.base_no and e.reissue_of in self.by_no:
                self.later[e.reissue_of] = e

    def set_projects(self, groups: dict[str, str]) -> None:
        """공고번호(차수 없이) → 사업 키. 사업 키가 있으면 재공고 이력은 같은 사업 키의 공고들이다(src.normalize.chain_projects)."""
        from collections import defaultdict

        self.project_of = groups
        members: dict[str, list[Entry]] = defaultdict(list)
        for no, g in groups.items():
            if (e := self.by_no.get(no)) is not None and e.stage == "bid":
                members[g].append(e)
        for es in members.values():
            es.sort(key=lambda e: (e.posted, e.notice_no))
        self.project_members = members

    def _project(self, entry: Entry) -> list[Entry] | None:
        groups = getattr(self, "project_of", None)
        if not groups or entry.stage != "bid":
            return None
        g = groups.get(entry.base_no.upper())
        return self.project_members.get(g) if g else None

    def later_nos(self, entry: Entry) -> set[str]:
        """재공고를 따라가며 만나는 뒤 공고 번호들."""
        if (es := self._project(entry)) is not None:
            return {e.base_no for e in es if (e.posted, e.notice_no) > (entry.posted, entry.notice_no)}
        seen: set[str] = set()
        while (nxt := self.later.get(entry.base_no)) and nxt.base_no not in seen and nxt.base_no != entry.base_no:
            seen.add(nxt.base_no)
            entry = nxt
        return seen

    def earlier(self, entry: Entry) -> list[str]:
        """이 공고 앞의 공고들(가까운 것부터)."""
        if (es := self._project(entry)) is not None:
            return [e.notice_no for e in reversed(es) if (e.posted, e.notice_no) < (entry.posted, entry.notice_no)]
        out, seen = [], {entry.base_no}
        while (no := entry.reissue_of) and no not in seen and (prev := self.by_no.get(no)):
            seen.add(no)
            out.append(prev.notice_no)
            entry = prev
        return out

    def lookup(self, keyword: str) -> Entry | None:
        """공고번호처럼 생긴 검색어면 그 공고. 차수는 무시하고 마지막 차수를 준다."""
        word = keyword.strip()
        if not NOTICE_NO.match(word):
            return None
        key = word.upper() if word.upper().startswith("PS-") else word.upper().rsplit("-", 1)[0]
        # 12/7 꼬리물기 9·10차: 본공고 응답에 보인 사전규격 번호(R26BD…)를 그대로 넣으면 'PS-' 를 붙이지 않아 못 찾았다
        return self.by_no.get(key) or self.by_no.get(word) or self.by_no.get("PS-" + word.upper())

    @classmethod
    def load(cls, folder: Path) -> NoticeSearch:
        manifest = json.loads((folder / "notices.manifest.json").read_text(encoding="utf-8"))

        def rows(name: str) -> list[dict[str, Any]]:
            data = (folder / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != manifest["files"][name]["sha256"]:
                raise SnapshotMismatch(f"스냅샷 파일이 manifest 와 다릅니다: {name}")
            return [json.loads(line) for line in data.decode("utf-8").splitlines()]

        # 변경 전 차수는 빼고 마지막 차수만 보여 준다
        bids = (bid_entry(r) for r in rows("bid_notices.jsonl") if r["is_latest"])
        specs = (spec_entry(r) for r in rows("pre_specs.jsonl"))
        entries = {"bid": [e for e in bids if e], "pre_spec": [e for e in specs if e]}
        return cls(manifest["snapshot_id"], date.fromisoformat(manifest["as_of"]), entries)

    def search(self, params: s.SearchOpportunitiesInput) -> s.SearchOpportunitiesOutput:
        # 12/3 써 본 평가: 공고번호를 넣으면 기간·금액 조건 없이 그 공고를 바로 준다
        direct = [e for k in params.keywords if (e := self.lookup(k))]
        if direct:
            items = [e.output(self.earlier(e)) for e in dict.fromkeys(direct)][: params.limit]
            self._with_results(items)
            # 17차: display_text 에는 앞선 같은 사업 공고가 있는데 items 구조값은 비어, data 만 읽으면 지난 회차를 놓쳤다
            for it in items[:3]:
                if self.rounds and it["stage"] == "bid":
                    it["past_rounds"] = self.rounds(it["notice_no"])
            # 12/4 청주시 사례: 공고번호로 물으면 결과(낙찰·참가 수)와 첨부 핵심 항목까지 함께 준다
            details = [d for it in items[:3] if self.detail and (d := self.detail(it["notice_no"]))]
            return s.SearchOpportunitiesOutput.model_validate(
                {"count": len(items), "items": items, "total_matched": len(items), "next_offset": None,
                 "display_text": join(notice_table(items, len(items), direct=True), *details, self.basis_line())}
            )
        found, note = self._find(params, [group_matcher(k) for k in params.keywords if flat(k)]), None
        if not found and params.keywords and all(NOTICE_NO.match(k.strip()) for k in params.keywords):
            # 12/5 품질 시험 J08: 없는 공고번호를 공고명 낱말로 찾지 않는다
            note = (f"공고번호 '{params.keyword}'은(는) 동결 자료(2026-11-30 기준, AI·데이터·SW 용역)에 없습니다. "
                    "번호를 다시 확인하거나, 11/30 이후 공고이거나 물품·공사 공고일 수 있습니다.")
        elif not found and params.open_only and (closed := self._find(params.model_copy(update={"open_only": False}),
                                                                       [group_matcher(k) for k in params.keywords if flat(k)])):
            # 12/7 꼬리물기 4차: 마감 전 공고만 없을 때 '공고가 없다'고 하면 공고 자체가 없는 줄 안다
            note = (f"최근 {params.days_back}일 안에 {(repr(params.keyword) + ' ') if params.keyword else ''}공고 {len(closed)}건이 있으나 모두 마감되어 "
                    "마감 전(open_only) 공고는 없습니다. open_only 를 빼면 마감된 공고가 보입니다.")
        elif not found and params.company:
            note = (f"최근 {params.days_back}일 안에 '{params.company}' 이름의 업체가 낙찰한 AI·데이터·SW 용역 공고가 "
                    + (f"'{params.keyword}' 조건과 함께는 " if params.keyword else "") + "없습니다. 업체 이름을 더 짧게(예: '(주)'를 뺀 이름) 넣거나 기간(days_back)을 늘려 보세요.")
        elif not found and not params.keywords:
            note = f"최근 {params.days_back}일 안에 '{params.agency}' 기관의 AI·데이터·SW 용역 공고가 없습니다. 기관명을 더 짧게 넣거나 기간(days_back)을 늘려 보세요."
        elif not found and (why := self._zero_cause(params)):
            note = why
        elif not found:
            # 12/4 점검: "우주정거장 청소"를 낱말 하나씩 넓히면 엉뚱한 공고가 나와, 넓히지 않고 다음 검색을 안내한다
            note = (f"최근 {params.days_back}일 안에 '{params.keyword}'이(가) 공고명에 들어간 AI·데이터·SW 용역 공고가 없습니다. "
                    "더 짧은 낱말, 쉼표로 나눈 낱말(예: 'AI, 챗봇'), 더 긴 기간(days_back)으로 찾아볼 수 있습니다.")
        page = found[params.offset : params.offset + params.limit]
        items = [e.output(self.earlier(e)) for e in page]
        self._with_results(items)
        more = params.offset + len(page) < len(found)
        next_offset = params.offset + len(page) if more else None
        table = notice_table(items, len(found), next_offset, params.keyword)
        return s.SearchOpportunitiesOutput.model_validate({
            "count": len(items), "items": items, "total_matched": len(found), "next_offset": next_offset, "note": note,
            "display_text": join(note, table, self.basis_line()),
        })

    # 0건일 때 하나씩 빼 볼 조건: (입력 이름, 뺄 때 넣을 값, 사람이 읽는 이름)
    _FILTERS = (("agency", None, "기관"), ("region", None, "지역"), ("agency_type", None, "기관 유형"),
                ("contract_method", None, "계약 방법"), ("min_budget_krw", None, "최소 금액"),
                ("max_budget_krw", None, "최대 금액"), ("reissue_only", False, "재공고만"))

    def _zero_cause(self, params: s.SearchOpportunitiesInput) -> str | None:
        """12/8 S5: 낱말과 다른 조건을 함께 넣어 0건이면 낱말 탓으로 안내했다. 조건을 하나씩 빼 보고 0건을 만든 조건을 알린다."""
        used = [(k, v, label) for k, v, label in self._FILTERS if getattr(params, k, None) not in (None, False, "")]
        if not used:
            return None
        checks = [group_matcher(k) for k in params.keywords if flat(k)]
        said = f"'{params.keyword}' " if params.keyword else ""
        culprits = []
        for k, v, label in used:
            n = len(self._find(params.model_copy(update={k: v}), checks))
            if n:
                culprits.append(f"{label}({getattr(params, k)}) 조건을 빼면 {n}건")
        if culprits:
            return (f"최근 {params.days_back}일 안에 {said}공고는 있으나 넣은 조건을 모두 맞는 공고가 없습니다: "
                    + ", ".join(culprits) + "입니다.")
        if checks and (bare := self._find(params.model_copy(update={k: v for k, v, _ in used}), checks)):
            names = ", ".join(label for _, _, label in used)
            return f"최근 {params.days_back}일 안에 {said}공고는 {len(bare)}건 있으나 {names} 조건을 함께 맞는 공고가 없습니다."
        return None

    def _with_results(self, items: list[dict[str, Any]]) -> None:
        """12/5 품질 시험 O05·S01: 재공고는 마지막 공고로 묶되, 앞 공고들의 결과(유찰 등)를 같이 보인다."""
        if not self.result_of:
            return
        for it in items:
            if it["stage"] != "bid":
                continue
            it["result"] = self.result_of(it["notice_no"])
            # 12/7 꼬리물기 5차: 표에 낙찰 업체 칸이 없어 기관 통계의 '인포벨리코리아 5건'이 어느 공고인지 볼 수 없었다
            if self.winner_of:
                it["winner"] = self.winner_of(it["notice_no"])
            it["earlier_results"] = [self.result_of(no) for no in it["earlier_notice_nos"]]

    def basis_line(self) -> str:
        # 12/4 결정: 새 공고는 매일 더하지만 통계는 11/30 동결이라, 두 기준일을 나눠 보인다
        return f"통계 기준일 {STATS_AS_OF} · 공고 기준일 {self.as_of.isoformat()}"

    def _find(self, params: s.SearchOpportunitiesInput, checks: list[Callable[[Entry], bool]]) -> list[Entry]:
        since = self.as_of - timedelta(days=params.days_back)
        low, high = params.min_budget_krw, params.max_budget_krw

        agency = flat(params.agency or "")
        # 12/7: 약칭·옛 이름('행안부', '심평원', '경기도청', '서울시')은 자료에 있는 정식 이름으로 찾는다
        canon = lexicon.agency_candidates(params.agency or "", self.agency_names.__contains__, self.agency_parts.__contains__)
        agencies = tuple(flat(c) for c in canon) or ((agency,) if agency else ())
        regions = region_names(params.region)
        method = flat(params.contract_method or "").replace("계약", "") or None
        won = self.won_by(params.company) if params.company and self.won_by else None

        def fits(entry: Entry) -> bool:
            if not since <= entry.posted <= self.as_of:
                return False
            names = flat(entry.agency_name or "") + "|" + entry.notice_agency
            if agencies and not any(agency_hit(a, entry, a in self.agency_names) for a in agencies):
                return False
            agency = agencies[0] if len(agencies) == 1 else ""
            # 12/6 꼬리물기 3차: '국방'이 '한국방송…'에 걸렸다. 두 글자 이하 낱말은 기관 이름의 낱말 첫머리에서만 맞춘다
            if agency and len(agency) <= 2 and not re.search(r"(?:^|[\s|(·])" + re.escape(agency),
                                                             (entry.agency_name or "") + "|" + entry.notice_agency):
                return False
            # 12/7 꼬리물기 4차: '해'가 '…해양…'에 걸렸다. 한 글자는 기관 이름 낱말과 똑같을 때만 맞춘다
            if agency and len(agency) == 1 and agency not in re.split(r"[\s|(·)]+", (entry.agency_name or "") + "|" + entry.notice_agency):
                return False
            if regions and not any(r in names for r in regions):
                return False
            # 12/7 꼬리물기 6차: 중앙부처 공고만 보려면 부처명을 하나씩 넣어야 했다
            if params.agency_type and agency_type(entry.agency_code, entry.agency_name) != params.agency_type:
                return False
            if method and method not in entry.method:
                return False
            # 12/7 15차·2차 점검: 나라장터 '이전 공고번호'만 있고 그 공고가 자료에 없는 공고(취소 뒤 재등록일 수 있음)가 재공고로
            # 걸렸는데 표에는 앞 공고가 없었다. 표와 같은 기준(자료에 있는 앞 공고, 또는 제목의 '재공고')으로만 고른다
            if params.reissue_only and not ("재공고" in entry.search_text or self.earlier(entry)):
                return False
            if checks and not any(check(entry) for check in checks):
                return False
            if won is not None and entry.base_no not in won:
                return False
            # 마감 전: 기준일 다음 날 0시 이후 마감(기준일 당일 마감은 이미 지났을 수 있어 뺀다)
            if params.open_only and not (entry.deadline and entry.deadline.date() > self.as_of):
                return False
            if low is None and high is None:
                return True
            price = entry.budget_krw  # 금액을 모르면 금액 조건에 맞는다고 보지 않는다
            return (
                price is not None
                and (low is None or price >= low)
                and (high is None or price <= high)
            )

        found = [e for e in self.entries[params.stage] if fits(e)]
        # 재공고는 마지막 공고 하나로 묶는다: 뒤 공고도 검색에 걸렸으면 앞 공고는 뺀다(12/3 써 본 평가)
        hit = {e.base_no for e in found}
        found = [e for e in found if not (self.later_nos(e) & hit)]
        # 12/6 기획서 대조: '데이터 구축' 상위 5건 중 데이터 구축 사업은 1건(낱말이 따로 떨어진 ISP·플랫폼 구축이 섞임), 정렬은 마감일순이었다.
        # 검색어가 공고명에 붙어서(띄어쓰기 무시) 나오는 공고를 먼저, 그 안에서는 최신 공고순으로 보인다(정렬은 안정적이라 같으면 번호순)
        phrases = [flat(k) for k in params.keywords if len(flat(k)) >= 2]
        found.sort(key=lambda e: e.notice_no)
        found.sort(key=lambda e: e.deadline or datetime.min, reverse=True)  # 같은 날 공고면 마감 늦은 순(12/3 순서 유지)
        found.sort(key=lambda e: e.posted, reverse=True)
        if phrases:
            found.sort(key=lambda e: not any(ph in flat(e.title) for ph in phrases))
        return found
