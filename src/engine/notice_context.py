"""공고 원본 레코드에서 진단에 필요한 값을 정한다 (순수 함수, SPEC §16.2).

기관코드와 이름으로 적용 법령을 확실히 정할 수 있는 것은 중앙부처, 지자체, 교육청뿐이다.
- 공공기관으로 보이는 기관(코드 B·D): 국가계약법을 참고 기준으로 쓰되 regime_certain=False
  로 두어 금액에 따라 달라지는 규칙을 needs_review 로 보낸다.
- 대학·민간 등: 국가·지방계약법이 적용되는지 모르므로 law_binding=False 로 두어
  모든 판정을 needs_review 로 보낸다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Literal

from src.engine.public_agencies import KCA_BOUND, OTHER_PUBLIC
from src.normalize import clean_text, notice_budget, parse_krw

AgencyType = Literal["central", "local", "public_corp", "other"]
Regime = Literal["national", "local"]

_STATE_ORGAN = re.compile(r"^(?:국회|국방부|대법원|법원|헌법재판소|감사원|중앙선거관리위원회)")
_CORP = re.compile(r"(?:공사|공단)(?:\s|$)")
_REGION = re.compile(
    r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청|충북|충남|전라|전북|전남|경상|경북|경남|제주|"
    r"[가-힣]{2,}(?:시|군|구)(?=[가-힣\s]*(?:공사|공단))|도시공사|시설관리공단|교통공사"
)
# 지방공기업(지방공기업법 → 지방계약법 준용)으로 보이는 이름, 지자체 청사 이름
_LOCAL_CORP = re.compile(
    r"(?:도시공사|도시개발공사|주택도시공사|시설공단|시설관리공단|교통공사|물재생시설공단|환경공단|관광공사|에너지공사|개발공사)$"
)
_LOCAL_OFFICE = re.compile(r"(?:도청|시청|군청|구청)(?:\s|$)")
# 기관코드가 없는 사전규격용(12/5 품질 시험 S09: 관세청·천안시·전주시가 '기타'로 나옴). 코드가 있으면 쓰지 않는다
_LOCAL_NAME = re.compile(
    r"^(?:(?:서울특별시|[가-힣]{2}광역시|세종특별자치시|[가-힣]{2,3}특별자치도|경기도|강원도|충청북도|충청남도|전라북도|전라남도|"
    r"경상북도|경상남도)(?:\s+[가-힣]{1,5}(?:시|군|구))*|[가-힣]{1,4}(?:시|군|구))$"
)
_CENTRAL_NAME = re.compile(r"^[가-힣]{1,12}(?:부|처|청|위원회)(?:\s+[가-힣]{2,12}(?:청|국|사무소))?$")
_NAME_NOISE = re.compile(r"\(주\)|㈜|주식회사|재단법인|사단법인|\(재\)|\(사\)|\s")


def _norm_name(name: str) -> str:
    return re.sub(r"(?:본부|본사)$", "", _NAME_NOISE.sub("", name))


_KCA_BOUND = frozenset(map(_norm_name, KCA_BOUND))
_OTHER_PUBLIC = frozenset(map(_norm_name, OTHER_PUBLIC))
_MAINTENANCE = re.compile(r"유지\s*(?:관리|보수)|운영")
_NOT_SW_PROJECT = re.compile(r"감리|영향\s*평가|임차|렌탈|라이선스|구독")
_SW_CLASSES = frozenset(
    {
        "정보시스템개발서비스",
        "정보시스템유지관리서비스",
        "패키지소프트웨어개발및도입서비스",
        "소프트웨어유지및지원서비스",
        "인터넷지원개발서비스",
    }
)
# 조달 분류나 낙찰방법만으로 SW사업이라고 확정하지 않는다. 아래 말이 제목에 있으면 확인이 필요하다.
_EQUIPMENT = re.compile(
    r"CCTV|영상\s*정보|영상\s*경관|RFID|IoT|GNSS|PC|HW|H/W|ICT|AI\s*반도체|로봇|디바이스|센서|단말|"
    r"장비|기기|시설|설비|하드웨어|인프라|네트워크|통신|회선|데이터\s*센터|방송|전광판|키오스크|"
    r"계측|관측|비탈면|우선\s*신호|센터\s*이전|자원\s*이전|관제\s*센터",
    re.I,
)
_NOT_DEVELOPMENT = re.compile(
    r"ISP|ISMP|PMO|정보화\s*전략|컨설팅|설계|연구|데이터\s*(?:셋|세트|구축|품질|개방|기반)|학습\s*데이터|"
    r"공공\s*데이터|자산화|라벨링|DB\s*구축|대장|콘텐츠|교육|도입|구매|납품",
    re.I,
)
_SOFTWARE = re.compile(
    r"시스템|플랫폼|홈페이지|누리집|포털|포탈|애플리케이션|모바일\s*앱|소프트웨어|SW|S/W|프로그램", re.I
)
_DEVELOPMENT = re.compile(
    r"(?:시스템|플랫폼|홈페이지|누리집|포털|포탈|애플리케이션|앱|웹|소프트웨어|SW|S/W|프로그램)"
    r"[^\n]{0,15}(?:개발|구축|고도화|개선|강화|개편)",
    re.I,
)
_OTHER_PERIOD = re.compile(r"경쟁적|규격|기술|2단계")
_URGENT = re.compile(r"긴급|재\s*공고|재\s*입찰")
# 제목의 "2인 이상 견적 제출", "견적서 제출 안내", "수의계약" 은 입찰이 아니라 견적 제출 공고다
_PRIVATE_TITLE = re.compile(r"견적\s*(?:서\s*)?제출|2\s*인\s*이상\s*견적|수의\s*(?:계약|견적)")


_MILITARY = re.compile(r"^(?:국방부\s)?(?:국군조직\s)?(?:육군|해군|공군|해병대|국군|합동참모|방위사업|병무)")


def agency_type(code: str | None, name: str | None) -> AgencyType:
    """기관 유형. 12/7: 같은 기관 무리(본부·소속)는 같은 유형으로, 사전규격처럼 코드가 없어도 입찰공고와 같은 유형으로
    (src/agency_family.py 규칙, 표는 src/engine/agency_family_map.py)."""
    from src.engine.agency_family_map import BY_CODE, BY_NAME

    code_s, name_c = (code or "").strip(), clean_text(name)
    if code_s and code_s in BY_CODE:
        return BY_CODE[code_s]  # type: ignore[return-value]
    if not code_s and (hit := BY_NAME.get("".join(name_c.split()))):
        return hit  # type: ignore[return-value]
    if _MILITARY.search(name_c):
        return "central"
    return _base_agency_type(code, name)


def _base_agency_type(code: str | None, name: str | None) -> AgencyType:
    code, name = (code or "").strip(), clean_text(name)
    if "교육청" in name:
        return "local"
    if code[:1] == "1" or _STATE_ORGAN.match(name):
        return "central"
    if code[:1] in {"3", "4", "5", "6"}:
        return "local"
    if not code and _LOCAL_NAME.match(name):
        return "local"
    if not code and _CENTRAL_NAME.match(name):
        return "central"
    short = _norm_name(name)
    # 12/2: 알리오 공공기관 목록(2026)의 공기업·준정부기관은 국가계약법령을 따르는 공공기관으로 본다
    if short in _KCA_BOUND:
        return "public_corp"
    if short not in _OTHER_PUBLIC and (_LOCAL_CORP.search(short) or _LOCAL_OFFICE.search(name)):
        return "local"
    if code[:1] in {"B", "D"} and _CORP.search(name) and not _REGION.search(name):
        return "public_corp"
    return "other"


def kca_bound(name: str | None) -> bool:
    """알리오 목록의 공기업·준정부기관인가 (계약사무규칙에 따라 국가계약법령을 따름)."""
    return _norm_name(clean_text(name)) in _KCA_BOUND


@dataclass(frozen=True)
class NoticeContext:
    notice_no: str | None = None
    title: str = ""
    agency_type: AgencyType | None = None  # None = 초안 점검
    law_regime: Regime = "national"
    regime_certain: bool = True
    law_binding: bool = True  # False = 계약 법령이 적용되는 기관인지 모름
    budget_krw: int | None = None
    duration_days: int | None = None
    is_negotiation: bool | None = None
    notice_date: str | None = None  # YYYY-MM-DD
    notice_days: int | None = None  # 공고일부터 마감일까지의 날짜 차이
    period_shortened: bool = False  # 이전 공고번호가 있거나 제목에 '긴급'·'재공고'가 있음
    is_sw_project: bool | None = None
    is_maintenance: bool | None = None
    is_sw_development: bool | None = None  # None = 개발사업인지 분류만으로 알 수 없음
    is_private_contract: bool | None = None  # 수의계약(견적 제출 공고 포함)
    closing_date: str | None = None  # 공고 정보의 마감일 YYYY-MM-DD
    # 공고기간 기준을 정할 수 없는 사유(지명경쟁, 국제입찰, 공고문과 공고 정보의 마감일이 다름). 있으면 판단하지 않는다
    period_unknown: str | None = None

    def with_overrides(self, **values: Any) -> NoticeContext:
        return replace(self, **{k: v for k, v in values.items() if v is not None})


def _day(value: Any) -> date | None:
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    try:
        return date(*map(int, match.groups())) if match else None
    except ValueError:
        return None


def is_negotiation(rec: Mapping[str, Any]) -> bool | None:
    from src.normalize import award_method

    method = award_method(rec)
    title = clean_text(rec.get("bidNtceNm"))
    if "협상" in method or re.search(r"협상에\s*의한", title):
        return True
    if not method or method == "공고서참조":
        return None
    # 경쟁적 대화와 (지방) 규격·기술입찰에는 다른 공고기간이 적용되므로 판단하지 않는다
    if _OTHER_PERIOD.search(method):
        return None
    return False


def is_private_contract(rec: Mapping[str, Any]) -> bool:
    return clean_text(rec.get("cntrctCnclsMthdNm")) == "수의계약" or "수의" in clean_text(
        rec.get("sucsfbidMthdNm")
    )


def is_sw_project(rec: Mapping[str, Any]) -> bool | None:
    """SW 조달 분류이고, 낙찰방법이나 제목도 SW사업이며, 장비 사업으로 보이지 않을 때만 True."""
    title = clean_text(rec.get("bidNtceNm"))
    method = "(SW사업)" in clean_text(rec.get("sucsfbidMthdNm"))
    sw_class = clean_text(rec.get("pubPrcrmntClsfcNm")) in _SW_CLASSES
    if _NOT_SW_PROJECT.search(title) or not (method or sw_class):
        return False
    software = method or bool(_SOFTWARE.search(title))
    return True if sw_class and software and not _EQUIPMENT.search(title) else None


def is_sw_development(rec: Mapping[str, Any]) -> bool | None:
    """분류는 개발, 낙찰방법은 SW사업이고 제목에도 개발이라고 나올 때만 True. 나머지는 알 수 없음."""
    title = clean_text(rec.get("bidNtceNm"))
    if clean_text(rec.get("pubPrcrmntClsfcNm")) != "정보시스템개발서비스":
        return None
    if "(SW사업)" not in clean_text(rec.get("sucsfbidMthdNm")):
        return None
    if _EQUIPMENT.search(title) or _NOT_DEVELOPMENT.search(title):
        return None
    return True if _DEVELOPMENT.search(title) else None


def from_record(rec: Mapping[str, Any]) -> NoticeContext:
    title = clean_text(rec.get("bidNtceNm"))
    code = rec.get("dminsttCd") or rec.get("ntceInsttCd")
    name = rec.get("dminsttNm") if rec.get("dminsttCd") else rec.get("ntceInsttNm")
    kind = agency_type(code, name)
    start, end = _day(rec.get("bidNtceDt")), _day(rec.get("bidClseDt"))
    # 변경공고는 최초 공고일을 알 수 없어 공고기간을 계산하지 않는다
    countable = start and end and end >= start and rec.get("ntceKindNm") != "변경공고"
    maintenance = bool(_MAINTENANCE.search(title)) or "유지" in clean_text(
        rec.get("pubPrcrmntClsfcNm")
    )
    return NoticeContext(
        notice_no=f"{rec['bidNtceNo']}-{rec['bidNtceOrd']}",
        title=title,
        agency_type=kind,
        law_regime="local" if kind == "local" else "national",
        regime_certain=kind in ("central", "local") or kca_bound(name),
        law_binding=kind != "other" or (code or "")[:1] in {"B", "D"} or _norm_name(clean_text(name)) in _OTHER_PUBLIC,
        budget_krw=notice_budget(rec),
        is_negotiation=is_negotiation(rec),
        notice_date=start.isoformat() if start else None,
        notice_days=(end - start).days if countable else None,
        period_shortened=bool(rec.get("befBidBbancNo")) or bool(_URGENT.search(title))
        or rec.get("ntceKindNm") == "재공고",
        is_sw_project=is_sw_project(rec),
        is_maintenance=maintenance,
        is_sw_development=False if maintenance else is_sw_development(rec),
        # 낙찰 통계(awards.py)와 달리 진단에서는 제목의 견적 제출 표시도 수의계약으로 본다
        is_private_contract=is_private_contract(rec) or bool(_PRIVATE_TITLE.search(title)),
        closing_date=end.isoformat() if end else None,
        # 지명경쟁은 공고가 아니라 지명통지 기간을 따른다
        period_unknown="지명경쟁입찰은 지명통지 기준이 적용됨"
        if clean_text(rec.get("cntrctCnclsMthdNm")) == "지명경쟁" else None,
    )


def base_days(ctx: NoticeContext, threshold: int | None) -> int | None:
    """단축 사유를 적용하지 않은 공고기간 (수정 문구 안내용)."""
    return required_days(replace(ctx, period_shortened=False), threshold)


def required_days(ctx: NoticeContext, threshold: int | None) -> int | None:
    """법령상 최소 공고기간(마감일 전날부터 계산). 정할 수 없으면 None.

    국가: 시행령 제35조①④⑤ / 지방: 시행령 제35조①④⑤⑥.
    긴급·재공고 표시가 있으면 줄일 수 있는 가장 짧은 기간을 쓴다(실제 사유가 맞는지는 보지 않는다).
    """
    if ctx.is_negotiation is None or ctx.is_private_contract or ctx.period_unknown:
        return None  # 수의계약에는 입찰공고 기간 조문을 적용하지 않는다
    if not ctx.is_negotiation:
        return 5 if ctx.period_shortened else 7
    if ctx.period_shortened:
        return 10
    if ctx.budget_krw is None:
        return None
    if ctx.law_regime == "local":
        if ctx.budget_krw < 100_000_000:
            return 10
        return 20 if ctx.budget_krw < 1_000_000_000 else 40
    if threshold is None:
        return None
    return 10 if ctx.budget_krw < threshold else 40
