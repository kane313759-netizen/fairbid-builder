"""자격 문구에서 지역(본사 소재지)·중소기업 요건을 읽어 회사 정보와 비교한다.

12/5 품질 시험(S05·S06): 요건 추출기가 실적·인증·업종만 잡아, '본사 소재지가 충청북도인 중소기업' 같은
자격이 빠진 채 판정이 ☑ 로만 보였다. 규칙(정규식)으로만 읽고, 못 읽은 자격은 '직접 확인' 항목으로 남긴다.
붙여 넣은 초안(draft_text)과 공고번호의 첨부 공고문 둘 다 같은 규칙을 쓴다.

실제 첨부 공고문으로 확인한 표현(12/5): '주된 영업소(본사)의 소재지가 경상북도에 있는 업체',
'본사의 소재지가 세종특별자치시 또는 대전광역시인 자', '서울·인천·경기 지역인 업체', '수도권 또는 충청북도',
'충청남도 보령시에 있는 업체'(시·군 단위), '지역업체 참여도 … 점수'(자격이 아니라 배점이라 뺀다).
"""

from __future__ import annotations

import re

from src import schemas as s

# 긴 이름을 먼저 둔다(‘충청북도’가 ‘충북’보다 먼저 맞도록). 값은 시·도 묶음
REGIONS: dict[str, tuple[str, ...]] = {
    "전남광주통합특별시": ("전남", "광주"), "수도권": ("서울", "인천", "경기"),
    "서울특별시": ("서울",), "부산광역시": ("부산",), "대구광역시": ("대구",), "인천광역시": ("인천",),
    "광주광역시": ("광주",), "대전광역시": ("대전",), "울산광역시": ("울산",), "세종특별자치시": ("세종",),
    "경기도": ("경기",), "강원특별자치도": ("강원",), "강원도": ("강원",), "충청북도": ("충북",), "충청남도": ("충남",),
    "전북특별자치도": ("전북",), "전라북도": ("전북",), "전라남도": ("전남",), "경상북도": ("경북",),
    "경상남도": ("경남",), "제주특별자치도": ("제주",),
    **{k: (k,) for k in ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충북",
                         "충남", "전북", "전남", "경북", "경남", "제주")},
}
# 회사 정보에 시 이름만 적은 경우('본사 청주')를 위한 시 → 도 (도 소속 시 전부)
CITIES = {
    "경기": "수원 성남 고양 용인 부천 안산 안양 남양주 화성 평택 의정부 시흥 파주 김포 광명 군포 하남 오산 이천 안성 의왕 양주 구리 포천 동두천 과천 여주",
    "강원": "춘천 원주 강릉 동해 태백 속초 삼척",
    "충북": "청주 충주 제천",
    "충남": "천안 공주 보령 아산 서산 논산 계룡 당진",
    "전북": "전주 군산 익산 정읍 남원 김제",
    "전남": "목포 여수 순천 나주 광양",
    "경북": "포항 경주 김천 안동 구미 영주 영천 상주 문경 경산",
    "경남": "창원 진주 통영 사천 김해 밀양 거제 양산",
    "제주": "서귀포",
}
CITY_REGION = {c: k for k, v in CITIES.items() for c in v.split()}
_NAMES = "|".join(REGIONS)
_NAME = re.compile(_NAMES)
_REGION_REQ = re.compile(r"(?:본사|본점|영업소|사업장|소재지)[^.\n]{0,30}?(?:" + _NAMES + r")")
# 시·군 단위 제한: '충청남도 보령시', '전남 화순군'
_LOCAL = re.compile(r"(?:" + _NAMES + r")\s*([가-힣]{1,4}[시군])(?=[\s에내안,·)」』”]|$)")
# 자격이 아닌 문장: 지역업체 참여 배점, 공동수급 비율, '…제한하는 자격이 아니다'
_NOT_LIMIT = re.compile(r"참여도|배점|점수|가점|가산|감점|공동수급체를\s*구성|참여\s*비율|아니다|아닙니다|예시|작성\s*요령")
_QUALIFY = re.compile(r"자격|제한|한정|인\s*자|업체|소재하여야|있어야|여야")

# 중소기업 한정 입찰의 표현(첨부 공고문 300건에서 확인)
_SME_LIMIT = re.compile(
    r"제한경쟁\s*\(\s*(?:중|소기업)|중소기업자\s*(?:간|로서|인\s*경우)|중소기업자와의\s*우선조달|"
    r"(?:중소기업|소기업|소상공인)[^.\n]{0,40}확인서[^.\n]{0,40}(?:소지|신청|보유|제출)|직[접업]생산\s*(?:확인|증명)|"
    r"경쟁입찰\s*참여자격|중소기업자?만"
)
# 자격이 아닌 문장: 계약 조건의 '직접생산 확인기준 위반 시 … 조치', 가점·우대
# 12/7 15차(R26BK01814876): '중소기업자간 경쟁입찰 참여제한 대상 중소기업에 대해서는 적용하지 않는다', '중소기업자간 경쟁 사업의
# 경우이거나 … 평가하지 않는다' 같은 예외·조건 문장을 중소기업 한정으로 읽었다(공고는 대기업 참여 가능)
_SME_NOT = re.compile(r"중견기업|확인이\s*가능한\s*입찰참가자격|우대|가점|위반|조치|해지|포함되어\s*있으나|통합\s*발주"
                      r"|적용하지\s*않|평가하지\s*않|경우이거나|경우에는|참여\s*제한\s*대상")
# 공고가 대기업 참여를 허용한다고 적었으면 중소기업 한정이 아니다
_BIG_OK = re.compile(r"대기업[^.\n]{0,15}?(?:의\s*)?(?:입찰\s*)?참여\s*(?:가능|할\s*수\s*있|허용)")
# 업종 등록 요건의 업종코드: '소프트웨어사업자(컴퓨터관련서비스, 1468)', '업종코드: 0036', '(업종코드 6146)'
_INDUSTRY = re.compile(r"업종\s*코드\s*[:：]?\s*(\d{4})(?!\d)|[(（\[,，]\s*(\d{4})\s*(?=[)）\],，])")
_INDUSTRY_LINE = re.compile(r"업종|사업자|등록")
# 소기업·소상공인만(중기업은 못 들어간다). 기호·띄어쓰기를 지운 뒤 판단한다:
# '중·소기업·소상공인 확인서', '중 · 소기업자 또는', '중기업‧소기업', '중소기업확인서(…)' 는 중기업도 된다
_SEP = re.compile(r"[\s·ㆍ‧・․,]")
_MEDIUM_OK = re.compile(r"중소기업자?(?:또는|및|으로서|로서|\(|확인서|인경우|간|소상공인)|중기업")


def _small_only(line: str) -> bool:
    norm = _SEP.sub("", line)
    return "소기업" in norm and "소상공인" in norm and not _MEDIUM_OK.search(norm)
_SPLIT = re.compile(r"(?<=[.。\n])|\s(?=\d{1,2}[.)]\s)")  # 목록 번호는 1~2자리(업종코드 '1468)' 앞에서 끊지 않는다)


def region_keys(text: str | None) -> set[str]:
    """'충청북도'·'충북'·'충북 청주시'·'청주' → {'충북'}. 못 찾으면 빈 집합."""
    if not text:
        return set()
    for name, keys in REGIONS.items():
        if name in text:
            return set(keys)
    for city, key in CITY_REGION.items():
        if city in text:
            return {key}
    return set()


def region_key(text: str | None) -> str | None:
    keys = region_keys(text)
    return sorted(keys)[0] if len(keys) == 1 else None


def _lines(text: str) -> list[str]:
    return [x.strip() for x in _SPLIT.split(text or "") if x and x.strip()]


def _region_fact(line: str) -> dict:
    names: list[str] = []
    for m in _NAME.finditer(line[_REGION_REQ.search(line).start():]):  # type: ignore[union-attr]
        covered = {k for n in names for k in REGIONS[n]}
        if m.group(0) not in names and not set(REGIONS[m.group(0)]) <= covered:  # '수도권(서울, 인천, 경기)'
            names.append(m.group(0))
    local = next((m for m in _LOCAL.finditer(line) if not m.group(1).endswith(("광역시", "특별시", "자치시"))), None)
    return {"names": names, "local": local.group(1) if local else None}


def extract_facts(text: str, pasted: bool = True) -> dict:
    """자격 문구에서 읽은 요건만(원문은 남기지 않는다). {'region': {...} | None, 'sme': 'sme' | 'small' | None}

    pasted=True: 사용자가 붙여 넣은 자격 문구(넓게 읽는다). False: 첨부 공고문 전체(좁은 표현만).
    """
    lines = _lines(text)
    region = next((_region_fact(x) for x in lines
                   if _REGION_REQ.search(x) and _QUALIFY.search(x) and not _NOT_LIMIT.search(x)), None)
    hits = [x for x in lines if not _SME_NOT.search(x) and (
        _SME_LIMIT.search(x) or (pasted and re.search(r"중소기업|소기업|소상공인", x) and _QUALIFY.search(x)))]
    sme = ("small" if any(_small_only(x) for x in hits) else "sme") if hits else None
    if sme and any(_BIG_OK.search(x) for x in lines):
        sme = None
    codes: list[str] = []
    for x in lines:
        if not (_INDUSTRY_LINE.search(x) and _QUALIFY.search(x)) or _NOT_LIMIT.search(x):
            continue
        for m in _INDUSTRY.finditer(x):
            code = m.group(1) or m.group(2)
            if (m.group(1) or not code.startswith("20")) and code not in codes:  # '(2026)' 같은 연도는 업종코드가 아니다
                codes.append(code)
    return {"region": region, "sme": sme, **({"industry": codes[:8]} if codes else {})}


def _region_item(fact: dict, profile: s.CompanyProfile) -> s.EligibilityItem:
    names, local = fact["names"], fact["local"]
    need = {k for n in names for k in REGIONS[n]}
    have = region_keys(profile.hq_region)
    label = "본사 소재지 " + "·".join(names) + (f" {local}" if local else "")
    if not have:
        status, advice = "UNKNOWN", "회사 본사 소재지(hq_region)를 넣으면 비교합니다."
    elif not have & need:
        status, advice = "NOT_MET", "회사 본사 소재지가 요건 지역과 다릅니다. 지역 제한 입찰이면 단독으로는 참여할 수 없습니다."
    elif local and local[:-1] not in (profile.hq_region or ""):
        status, advice = "UNKNOWN", f"시·군 단위({local}) 제한입니다. 회사 본사의 시·군을 확인하세요."
    else:
        status, advice = "MET", "요건을 충족하는 것으로 보입니다. 기준일(예: 공고일 전일부터 계약일까지)을 공고문에서 확인하세요."
    return s.EligibilityItem(requirement=label, required="·".join(names), company_value=profile.hq_region,
                             status=status, advice=advice)


def _sme_item(kind: str, profile: s.CompanyProfile) -> s.EligibilityItem:
    small = kind == "small"
    label = "소기업·소상공인 한정" if small else "중소기업 한정"
    if profile.is_sme is None:
        status, advice = "UNKNOWN", "회사의 중소기업 여부(is_sme)를 넣으면 비교합니다."
    elif not profile.is_sme:
        status, advice = "NOT_MET", f"{label} 입찰로 보입니다. 공고문의 제한 범위를 확인하세요."
    elif small:  # 회사 정보에는 중소기업 여부만 있어 소기업인지 모른다
        status, advice = "UNKNOWN", "중소기업이어도 중기업이면 참여할 수 없습니다. 소기업·소상공인 확인서가 있는지 확인하세요."
    else:
        status, advice = "MET", "중소기업(소상공인) 확인서의 유효기간을 확인하세요."
    return s.EligibilityItem(requirement=label, required=True, company_value=profile.is_sme, status=status, advice=advice)


def _industry_item(codes: list[str], profile: s.CompanyProfile, logic: str | None = None) -> s.EligibilityItem:
    """logic: 'all'(모두 등록), 'any'(하나만 있으면 됨), None(모름). 12/8: 공고 참가자격 절을 Claude가 읽고 정해 둔 값."""
    have = [str(c).strip() for c in profile.industry_codes]
    joiner = " 또는 " if logic == "any" else "·"
    label = "업종 등록 " + joiner.join(codes) + (" (모두 필요)" if logic == "all" and len(codes) > 1 else "")
    if not have:
        status, advice = "UNKNOWN", "회사 업종코드(industry_codes)를 넣으면 비교합니다."
    elif logic == "any" and set(codes) & set(have):
        status, advice = "MET", "요건 업종 중 하나 이상을 등록한 것으로 보입니다(공고문이 '또는'으로 적음). 등록 기준일을 공고문에서 확인하세요."
    elif logic == "all" and len(set(codes)) == 2 and set(codes) & set(have) and not set(codes) <= set(have):  # 셋 이상은 묶음이 섞일 수 있어 아래 일반 규칙
        lack = "·".join(c for c in codes if c not in have)
        status, advice = "NOT_MET", (f"공고문은 업종을 모두 요구합니다. 회사에 없는 업종({lack})이 있어 단독으로는 자격이 안 됩니다. "
                                     "그 업종을 가진 업체와의 공동수급(허용될 때)을 검토하세요.")
    elif set(codes) <= set(have):
        status, advice = "MET", "요건 업종을 모두 등록한 것으로 보입니다. 등록 기준일을 공고문에서 확인하세요."
    elif set(codes) & set(have):
        # 2차 점검: 1468·0036 을 요구하는데 1468 만 있어도 '충족'이라 했다. 일부만 있으면 확인 필요(모두 필요한지·분담 가능한지)
        lack = "·".join(c for c in codes if c not in have)
        status, advice = "UNKNOWN", (f"회사에 없는 업종({lack})이 있습니다. 공고문이 모든 업종을 요구하는지, 하나만 있으면 되는지, "
                                     "공동수급으로 나눠 맡을 수 있는지 확인하세요.")
    else:
        status, advice = "NOT_MET", "회사가 등록한 업종이 요건 업종과 다릅니다. 업종 등록 또는 해당 업종 업체와의 공동수급을 검토하세요."
    return s.EligibilityItem(requirement=label, required="·".join(codes), company_value=have or None, status=status, advice=advice)


def judge_facts(facts: dict | None, profile: s.CompanyProfile) -> list[s.EligibilityItem]:
    """extract_facts 결과를 회사 정보와 비교한다(미리 계산한 공고에도 같은 비교를 쓴다)."""
    out: list[s.EligibilityItem] = []
    if facts and facts.get("industry"):
        item = _industry_item(facts["industry"], profile, facts.get("industry_logic"))
        if facts.get("joint") == "banned" and item.status != "MET":
            item = item.model_copy(update={"advice": item.advice.replace("공동수급(허용될 때)을 검토하세요.", "").replace(
                "공동수급으로 나눠 맡을 수 있는지 확인하세요.", "확인하세요.") + " 이 공고는 공동수급을 허용하지 않습니다(참가자격 절)."})
        out.append(item)
    if facts and facts.get("region"):
        out.append(_region_item(facts["region"], profile))
    if facts and facts.get("sme"):
        out.append(_sme_item(facts["sme"], profile))
    return out


def text_eligibility(text: str, profile: s.CompanyProfile, pasted: bool = True) -> list[s.EligibilityItem]:
    return judge_facts(extract_facts(text, pasted), profile)


def docs_text(docs: list, first: tuple[str, ...] = ("notice",)) -> str:
    """첨부 문서 블록의 글. 공고문(notice)을 앞에 두어 공고문의 자격 문장이 먼저 잡히게 한다.

    지역 제한 문장이 공고문이 아닌 첨부에만 있는 공고가 있어(표본 300건 중 6건) 나머지 문서도 뒤에 붙인다.
    """
    chosen = sorted(docs, key=lambda d: d.doc_kind not in first)
    return "\n".join(b[0] for d in chosen for b in d.blocks if isinstance(b, (list, tuple)) and isinstance(b[0], str))


OTHER = s.EligibilityItem(requirement="그 밖의 자격 문구", required=None, company_value=None, status="UNKNOWN",
                          advice="기술자 등급, 신용평가 등급, 실적 건수 등 위에 없는 요건은 자동으로 비교하지 않았습니다. 공고문에서 직접 확인하세요.")
