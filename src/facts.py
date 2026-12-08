"""공고 첨부에서 핵심 항목만 뽑는다(정해진 낱말·숫자 규칙, 결정적).

미리 계산할 때(scripts/build_notice_signals.py) 첨부를 읽으며 함께 뽑아 저장하고, 서버는 저장한 값만 보여 준다.
원문 문장은 저장하지 않고 짧게 정리한 값(업종명, 지역, 배점, 기간, 인원)만 남긴다. 개인정보가 들어갈 자리가 없다.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

# 나라장터 업종코드 이름. 12/5 첨부 표본 4,000건에서 코드 앞에 적힌 이름으로 확인한 것만 둔다(블라인드 시험: 1426을 측량업으로 잘못 적음)
INDUSTRY_NAMES = {
    "1468": "소프트웨어사업자(컴퓨터관련서비스)",
    "1426": "소프트웨어사업자(패키지소프트웨어 개발·공급)",
    "1469": "소프트웨어사업자(디지털콘텐츠개발서비스)",
    "1470": "소프트웨어사업자(데이터베이스제작·검색서비스)",
    "0036": "정보통신공사업",
    "1169": "학술연구용역",
    "6146": "정보시스템 감리법인",
    "5029": "수치지도제작업",
    "1458": "기간통신사업",
    "9999": "기타자유업종",
}
_INDUSTRY_WORDS = (
    ("1468", re.compile(r"소프트웨어\s*사업자\s*[(\[〔]?\s*(?:분야\s*[:：]\s*)?컴퓨터\s*관련\s*서비스")),
    ("1469", re.compile(r"디지털\s*콘텐츠\s*개발\s*서비스")),
    ("1470", re.compile(r"데이터베이스\s*제작\s*(?:및)?\s*검색\s*서비스")),
    ("1426", re.compile(r"패키지\s*소프트웨어\s*개발\s*(?:및|·)?\s*공급")),
    ("0036", re.compile(r"정보통신\s*공사업")),
    ("6146", re.compile(r"정보시스템\s*감리\s*법인")),
)
REGIONS = ("서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시", "대전광역시", "울산광역시", "세종특별자치시",
           "경기도", "강원특별자치도", "강원도", "충청북도", "충청남도", "전북특별자치도", "전라북도", "전라남도", "경상북도",
           "경상남도", "제주특별자치도")
_REGION = re.compile("|".join(REGIONS) + r"|(서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)(?=\s*(?:시|도|지역|관내|소재))")
_REGION_CLAUSE = re.compile(r"(본점|본사|주된\s*(?:영업소|사업\s*소재지))[^.]{0,30}(소재|위치|속한|내|둔)|소재지가|에\s*본사를\s*둔")
_CITY = re.compile(r"(?<![가-힣])([가-힣]{2,4}(?:시|군))(?=\s*(?:에|내|관내|소재|안))")
_SME_ONLY = re.compile(r"중소기업자?\s*\)?\s*(만|에\s*한하여|로\s*제한|로\s*한정)|소기업\s*·?\s*소상공인[^.]{0,10}(만|제한|한정)")
_SMALL_ONLY = re.compile(r"(?<![중·ㆍ․‧･∙]\s)(?<![중·ㆍ․‧･∙])소기업\s*(?:[·ㆍ･․‧∙,]|및|또는)?\s*소상공인[’'”]?\s*(?:확인서|대상|만|으로\s*(?:자격을\s*)?제한|에\s*한|\s*간\s*제한)")
_SME_CERT = re.compile(r"중소기업\s*확인서|중소기업\s*,\s*소상공인\s*확인서|중\s*[·ㆍ․‧･]?\s*소\s*기업\s*자?\s*(?:[·ㆍ･․‧,(]|및|또는)?\s*\(?\s*소상공인|소기업\s*또는\s*소상공인\s*확인서|제한\s*경쟁\s*입찰\s*\(\s*중소기업|중소기업자\s*간(?!\s*경쟁\s*제품)|중\s*[·ㆍ,･․‧]\s*소기업\s*[·ㆍ･․‧]?\s*소상공인\s*확인서|중소기업\s*[·ㆍ･․‧]\s*소상공인\s*확인서|중소기업\s*\(\s*소상공인\s*\)\s*확인서|자격을\s*중소기업"
                       r"|제한경쟁\s*\(\s*중소기업자|제한\s*\([^)]{0,10}중소기업[^)]{0,10}\)\s*경쟁|대기업인\s*(?:SW|소프트웨어)\s*사업자가\s*아닌\s*자")
_QUALIFY = re.compile(r"보유|확인서|인\s*자로서|제한하며|입찰\s*참가\s*자격[이을]?\s*없|소지(?:한|하여야|해야)|대상|자간\s*경쟁|제한경쟁|아닌\s*자")
# 17차: 가점·신인도·상생협력 증빙으로 내는 중소기업 확인서를 참가 자격으로 읽었다
_CONDITIONAL = re.compile(r"할\s*경우는|하는\s*경우에는|경우이거나|협동조합|적용하지\s*않|참여제한\s*대상|(?<!평)가\s*점|신인도|상생\s*협력|증빙\s*서류|평가\s*시")
# 블라인드 3차 Q26: '80억원 이상 사업으로 … 대기업의 입찰 참여 가능'(대기업 이름 앞에 긴 괄호)
_LARGE_OK_80 = re.compile(r"(?:80|팔십)\s*억\s*원?\s*이상(?:인|의)?\s*사업[^.]{0,160}대기업[^.]{0,160}참여\s*(?:가\s*)?가능")
_LARGE_MID = re.compile(r"대기업\s*(및|과|·|,)\s*중견기업[^.]{0,80}(제한|참여할\s*수\s*없|참여\s*불가|참가할\s*수\s*없|참여가\s*불가|입찰\s*참가[를을]?\s*제한)")
_LARGE = re.compile(r"대기업[^.]{0,40}(참여[를을가이]?\s*제한|입찰[이]?\s*제한|참여할\s*수\s*없|참여\s*불가|참가할\s*수\s*없|참여가\s*불가|입찰\s*참가[를을]?\s*제한)")
# 12/6 꼬리물기 2차: 석유공사·국정원 공고 '예외인정 사업으로 상호출자제한기업집단도 참여 가능'을 '대기업 참여 제한'으로 요약했다
_LARGE_EXCEPTION = re.compile(r"(?:예외\s*[를을]?\s*(?:인정|사업|적용|심의)|국가\s*안보)[^.]{0,120}참여\s*(?:가\s*)?(?:가능|허용|할\s*수\s*있)"
                              r"|상호\s*출자\s*제한\s*기업\s*집단\s*포함[^.]{0,40}참여\s*(?:가\s*)?(?:가능|할\s*수\s*있)"  # 12/6 LLM 검수
                              r"|상호\s*출자\s*제한\s*기업\s*집단[^.]{0,40}(?:소속\s*)?(?:기업|회사)?도[^.]{0,40}참여\s*(?:가\s*)?(?:가능|할\s*수\s*있)")
_LARGE_OK = re.compile(r"대기업[^.]{0,30}참여가\s*가능|대기업[^.]{0,60}(?:입찰\s*)?참여\s*가능|대기업[^.]{0,40}도\s*입찰\s*에?\s*참여할\s*수\s*있|대기업[^.]{0,40}참여\s*(?:허용|할\s*수\s*있도록)|(80|팔십)\s*억\s*원\s*이상[^.]{0,40}대기업")
_TECH = re.compile(r"기술\s*(?:능력)?\s*(?:평가|점수)(?:\s*분야)?\s*[(:：]?\s*(\d{2})\s*(?:점|%)")
_PRICE = re.compile(r"가격\s*(?:평가|점수)\s*[(:：]?\s*(\d{1,2})\s*(?:점|%)")
_THRESHOLD = re.compile(r"배점\s*한도\s*의?\s*(\d{2})\s*%")
_GRADE = re.compile(r"(특급|고급|중급|초급)\s*(?:기술자|개발자|기술인력)?\s*[:：]?\s*(\d{1,2})\s*(?:명|인)")
_HEAD = re.compile(r"(?:투입|상주|수행|운영|유지관리)\s*인력(?!\s*(?:현황|보유|조건|요건|의))[^.\d]{0,20}(?<![\d,])(\d{1,3})\s*(?:명|인(?![가-힣]))\s*(?:이상)?"
                   r"|(?<![가-힣,\d])(?<![가-힣]\s)인원\s*[:：][^.\n]{0,15}?(?<![\d,])(\d{1,3})\s*명"  # '인원: ’27년도 36명'(12/6 출입국 공고)
                   r"|총\s*(\d{1,3})\s*명\s*(?:이상\s*)?(?:상주|투입|으로|규모)"
                   r"|(?<![\d,])(\d{1,3})\s*명\s*(?:이상\s*)?(?:을\s*|이\s*)?(?:상주|투입)")


def headcounts(texts: list[str]) -> list[int]:
    """첨부 문장에서 투입·상주 인원 수. 연도 같은 큰 수는 뺀다."""
    out = []
    for t in texts:
        for groups in _HEAD.findall(t):
            out += [int(n) for n in (groups if isinstance(groups, tuple) else (groups,)) if n and 1 <= int(n) <= 300]
    return out
_ONSITE = re.compile(r"(?<!비)상주\s*(근무|인력|하여|해야|하여야)")
_STAFF_EVAL = re.compile(r"투입\s*인력[^.]{0,20}(적정성|정성)\s*평가")
_PERIOD_REL = re.compile(r"(계약|착수)\s*(?:체결)?\s*(?:일|후)\s*(?:로\s*)?(?:부터)?\s*(?:~\s*)?(\d{1,3})\s*(개월|일)")
_PERIOD_LABEL = re.compile(r"(사업|용역|계약|수행)\s*기간\s*\)?\s*[:：]\s*([^\n]{4,48})")
_PERIOD_UNTIL = re.compile(r"(계약|착수)\s*(?:체결)?\s*일\s*(?:로부터)?\s*~?\s*(?:’|')?(20)?\d{2}\s*[.년]\s*\d{1,2}\s*[.월]\s*(\d{1,2}\s*[.일]?)?")
# '공동수급체를 중복 결성하여 … 참여할 수 없습니다', '협정서를 … 변경할 수 없으며' 는 불허가 아니다(12/5)
_CONSORTIUM_NO = re.compile(r"공동\s*(?:수급|계약)\s*(?::|은|는|이|을)?\s*(?:불허|불가|허용하지\s*않)(?![^.]{0,6}경우)"
                            r"|공동\s*수급(?:(?!허용(?!하지)|가능|후에|구성은)[^.]){0,20}(?:불허|허용하지\s*않)(?![^.]{0,6}경우)"  # 12/5 표본 측정: 조건문·하도급 불허 오인 제외
                            # 12/6 LLM 검수 표본: '공동계약 및 하도급 불가', '공동계약 : 불 가', '공동계약 및 구성방식: | 불가',
                            # '공동계약 : 해당 없음', '단독입찰만 가능', '지역제한, 단독계약, 총액입찰'을 놓쳤다
                            r"|공동\s*(?:수급|계약|도급|이행)(?:(?!허용|가능)[^.]){0,20}?\)?\s*(?:및|과|,|·)\s*(?:재\s*)?하\s*도급\s*(?:은|는|이)?\s*(?:모두\s*)?(?:불\s*허|불\s*가|금지|허용하지\s*않|허용되지\s*않)"
                            r"|공동\s*(?:수급|계약|이행)(?:(?!하\s*도급|가능|허용(?!하지|되지)|협정서|구성하지\s*못|후에|구성은)[^.]){0,15}?(?:허용하지\s*않|허용되지\s*않|불\s*허|불\s*가(?!능|피))(?![^.]{0,6}경우)"
                            r"|공동\s*(?:수급|계약)(?:\s*및\s*구성\s*방식)?\s*[:：|]\s*[|\s]*(?:불\s*가|불\s*허|해당\s*\s*없음)"
                            r"|공동\s*(?:수급|계약)[^.]{0,10}불\s*가능"
                            r"|단독\s*(?:입찰|계약)\s*(?:만|으로\s*(?:한정|제한))|,\s*단독\s*계약\s*,")
_CONSORTIUM_OK = re.compile(r"공동\s*수급[^.]{0,20}(허용|가능)"
                            # 12/6 LLM 검수 표본: '공동계약 : 가능(공동이행방식)', '공동이행방식으로만 입찰참여가 가능',
                            # '공동수급체 구성원은 대표사 포함 5인 이하', '공동계약 및 구성방식: 전자문서 / 공동이행'을 놓쳤다
                            r"|공동\s*(?:계약|도급|이행)[^.]{0,40}?(?:허용(?!된\s*경우|되는\s*경우)|(?<!불)(?<!불\s)가능|참여할\s*수|참가할\s*수)"
                            r"|공동\s*수급\s*체?[^.]{0,30}\d\s*(?:인|개사|개\s*업체)\s*이하"
                            r"|공동\s*계약\s*및\s*구성\s*방식\s*[:：|]?[^.]{0,20}공동\s*이행|공동\s*수급\s*\(\s*공동\s*이행")
# 12/5 표본: '불허' 누락, 조문 제목 오인. 12/6 LLM 검수 표본: '하청 또는 재하청을 할 수 없음', '하도급업체의 직원은 허락하지 않음'을 놓쳤다
_SUBCONTRACT_NO = re.compile(r"(?<!재)(?:하도급|하청)(?:(?!허용하나|가능한|경우)[^.]){0,25}(불허|금지(?!급)|불가(?!능한)|할\s*수\s*없|허용하지\s*않|허락하지\s*않)(?![^.]{0,6}경우)")
# 사전승인은 불허와 다르다(꼬리물기 2차: 사전승인을 '하도급 제한'으로 보여 혼동). 따로 적는다
_SUBCONTRACT_APPROVAL = re.compile(r"하\s*도급[^.]{0,40}(?:사전\s*[승숭]인|서면[^.]{0,10}승인|승인을\s*(?:받아야|얻어야|받은\s*후|득)|사전에?\s*협의|협의하여야)"
                                   r"|승인\s*(?:이\s*)?없이[^.]{0,20}하\s*도급|하\s*도급\s*승인\s*(?:방법|절차)|하\s*도급은?\s*발주[^.]{0,10}승인한\s*경우")


def subcontract_ban(text: str) -> bool:
    """하도급 불허 문장인가. 승인·협의 없이 못 한다는 말, 재하도급, '…없으나'는 뺀다(12/6 LLM 검수 새 표본)."""
    for m in _SUBCONTRACT_NO.finditer(text):
        before, span = text[max(0, m.start() - 40):m.start()], m.group(0)
        if re.search(r"승인|협의|동의", before + span) or re.search(r"다시\s*$|일괄\s*(?:하여)?\s*$", before):
            continue
        # '하도급 계약 시 재하도급을 불허'는 재하도급만 막는다. '하청·재하청은 불허'는 둘 다 막는다
        if re.search(r"재\s*하\s*(?:도급|청)|다시\s*하\s*도급", span) and not re.match(r"(?:하도급|하청)\s*(?:[·ㆍ,]|및|또는)\s*재", span):
            continue
        if re.match(r"\s*(?:으나|나,|나\s)", text[m.end():m.end() + 4]):
            continue
        return True
    return False


SCOPE_WORDS = (
    ("운영", r"운영"), ("유지관리", r"유지\s*(관리|보수)"), ("구축", r"구축"), ("고도화", r"고도화"), ("개발", r"개발"),
    ("ISP·컨설팅", r"ISP|ISMP|정보화\s*전략|컨설팅"), ("데이터 구축", r"데이터\s*(구축|가공|수집|라벨)|DB\s*구축"),
    ("콘텐츠 제작", r"콘텐츠|컨텐츠"), ("장비·HW", r"장비|하드웨어|H/W|서버\s*도입"), ("감리", r"감리"),
    ("AI(인공지능)", r"AI|인공지능|학습\s*모델"), ("클라우드", r"클라우드"),  # 12/6: '클라우드' 낱말만으로 '전환'이라 했다
)
DOC_KIND_NAMES = {"notice": "공고문", "rfp": "제안요청서", "sow": "과업지시서", "eval_criteria": "평가기준표",
                  "special_terms": "계약특수조건", "other": "기타"}


def _flat(text: str) -> str:
    return " ".join(text.replace("\x00", " ").split())


_NOT_CITY = ("도시", "각시", "당시", "동시", "수시", "즉시", "상시", "개시", "명시", "제시", "표시", "지시", "게시", "감시")


def _region(requirements: list[Any], texts: list[str]) -> str | None:
    values = [str(r.value) for r in requirements if r.kind == "region"]
    # 17차: 가점·신인도 정의('혁신도시 지역업체', '7개 도 지역업체 공동수급 가점')를 참가 지역 제한으로 읽었다
    values += [t for t in texts if _REGION_CLAUSE.search(t) and not re.search(r"(?<!평)가\s*점|신인도|우대|지역\s*업체\s*(?:와의\s*)?공동", t)]
    for v in values:
        # 12/5 표본: '경기도, 서울특별시인 업체'처럼 여러 지역을 함께 적는 공고가 있다
        found = list(dict.fromkeys(m.group(0) for m in _REGION.finditer(v)))
        if found:
            # 17차: '충청남도 보령시에 있는 업체'를 '충청남도'로만 적어 다른 시·군도 되는 것처럼 읽혔다
            city = _CITY.search(v)
            if len(found) == 1 and city and city.group(1) not in _NOT_CITY:
                return f"{found[0]} {city.group(1)}"
            return "·".join(found[:3])
        city = _CITY.search(v)
        if city and city.group(1) not in _NOT_CITY:
            return city.group(1)
    return None


# 12/6 LLM 검수 새 표본: 표 머리말 '참여가능 사업금액의 하한', '…5년이 지나지 않은 대기업은 참여가 가능하나 그 이외의 대기업은 참여할 수 없으며'
_LARGE_TABLE = re.compile(r"참여\s*가능\s*사업\s*금액")
_LARGE_BUT = re.compile(r"그\s*(?:이외|외)의?\s*대기업[^.]{0,40}(?:참여할\s*수\s*없|참여\s*(?:를|가)?\s*제한|참가할\s*수\s*없)")


_SEP = re.compile(r"[\s·ㆍ‧・․･∙,]")
_MEDIUM_OK = re.compile(r"중소기업자?(?:또는|으로서|로서|인경우)|중기업(?!은?제외)")
_SUBMIT_LINE = re.compile(r"확인서\s*(?:등|\d\s*부)|^\s*[-·]\s*[^.]{0,40}확인서")


def _size_limit(texts: list[str]) -> str | None:
    joined = [t for t in texts if "기업" in t]
    joined_ok = [t for t in joined if not _LARGE_BUT.search(t) and not _LARGE_TABLE.search(t)]
    # 12/5 표본 측정: '소기업·소상공인확인서가 … 확인되지 않으면 입찰참가자격이 없다'처럼 확인서로 자격을 거는 꼴이 많다
    if any(_LARGE_OK_80.search(t) for t in joined_ok):
        return "대기업 참여 가능(상호출자제한기업집단 제외)"
    qualified = [t for t in joined if _QUALIFY.search(t) and not _CONDITIONAL.search(t)]
    # 12/7 꼬리물기 9차: 자격 문장은 '중·소기업 또는 소상공인'(중기업 포함)인데 제출 서류 줄 '소기업·소상공인 확인서 등'이나
    # 같은 문장 끝의 확인서 이름만 보고 '소기업·소상공인만'이라 적었다. 중기업을 넣는 자격 문장이 있으면 소기업 한정으로 보지 않는다
    medium_ok = any(_MEDIUM_OK.search(_SEP.sub("", t)) and "소상공인" in t for t in qualified)
    if not medium_ok and any(_SMALL_ONLY.search(t) and not _SUBMIT_LINE.search(t) for t in qualified):
        return "소기업·소상공인만 참여"
    if medium_ok or any(_SME_ONLY.search(t) for t in joined) or any(_SME_CERT.search(t) for t in qualified):
        return "중소기업만 참여"
    if any(_LARGE_EXCEPTION.search(t) for t in joined):
        return "대기업 참여 가능(예외 인정 사업: 상호출자제한기업집단 소속도 참여 가능)"
    # 블라인드 시험 Q26: '80억원 이상 사업으로서 대기업은 참여가 가능하나 상호출자제한기업집단은 제한'을 대기업 제한으로 읽었다
    if any(_LARGE_OK.search(t) and "경우" not in t for t in joined_ok):
        return "대기업 참여 가능(상호출자제한기업집단 제외)"
    if any(_LARGE_MID.search(t) for t in joined):
        return "대기업·중견기업 참여 제한"
    if any(_LARGE.search(t) or _LARGE_BUT.search(t) for t in joined):
        return "대기업 참여 제한"
    if any(_LARGE_OK.search(t) for t in joined_ok):
        return "대기업 참여 가능(상호출자제한기업집단 제외)"
    return None


def _most(values: list[int]) -> int | None:
    return Counter(values).most_common(1)[0][0] if values else None


def _eval(texts: list[str]) -> dict[str, int] | None:
    tech, price, threshold = [], [], []
    for t in texts:
        threshold += [int(v) for v in _THRESHOLD.findall(t)]
        clean = _THRESHOLD.sub(" ", t)
        tech += [int(v) for v in _TECH.findall(clean) if 50 <= int(v) <= 95]
        price += [int(v) for v in _PRICE.findall(clean) if 5 <= int(v) <= 50]
    t, p = _most(tech), _most(price)
    if t is None and p is None:
        return None
    if t is None:
        t = 100 - p
    if p is None or t + p != 100:
        p = 100 - t
    out = {"tech": t, "price": p}
    th = _most([v for v in threshold if 60 <= v <= 95])
    if th:
        out["threshold"] = th
    return out


def _staff(requirements: list[Any], texts: list[str]) -> dict[str, Any] | None:
    grades: dict[str, int] = {}
    heads: list[int] = []
    for t in texts:
        for g, n in _GRADE.findall(t):
            grades[g] = max(grades.get(g, 0), int(n))
    heads += headcounts(texts)
    heads += [int(r.value) for r in requirements if r.kind == "headcount" and str(r.value).isdigit()]
    out: dict[str, Any] = {}
    if grades:
        out["grades"] = {g: grades[g] for g in ("특급", "고급", "중급", "초급") if g in grades}
    if heads:
        out["headcount"] = max(heads)
    if any(_ONSITE.search(t) for t in texts):
        out["onsite"] = True
    if any(_STAFF_EVAL.search(t) for t in texts):
        out["staff_eval"] = True
    return out or None


def _period(texts: list[str]) -> str | None:
    labelled = []
    for t in texts:
        m = _PERIOD_LABEL.search(t)
        if m and re.search(r"\d|계약", m.group(2)) and not re.search(r"○○|산정|기준으로|지연", m.group(2)):
            value = re.split(r"\s(?:※|-|o|○|◦)\s|[(（]다년", m.group(2))[0].strip(" ,.")
            # 블라인드 4차 Q14: '사업기간 및 금액: 1,000,000,000원 (계약 후 480일)' 의 금액이 기간 칸에 들어갔다
            if re.search(r"\d[\d,]*\s*원", value):
                part = re.search(r"(?:계약|착수)[^()\d]{0,12}\d+\s*(?:일|개월)(?:\s*이내)?|\d+\s*(?:개월|일)(?:\s*이내)?", value)
                if not part:
                    continue
                value = part.group(0)
            labelled.append(value)
    if labelled:
        return Counter(labelled).most_common(1)[0][0][:40]
    rel = []
    for t in texts:
        for start, n, unit in _PERIOD_REL.findall(t):
            if (unit == "개월" and 1 <= int(n) <= 60) or (unit == "일" and 30 <= int(n) <= 1000):
                rel.append(f"{'계약일' if start == '계약' else '착수일'}부터 {n}{unit}")
    return Counter(rel).most_common(1)[0][0] if rel else None


def _industries(requirements: list[Any], texts: list[str]) -> list[str]:
    codes = [str(r.value) for r in requirements if r.kind == "industry"]
    for t in texts:
        codes += re.findall(r"업종\s*코드\s*[:：]?\s*(\d{4})", t)
        # 12/5 R26BK01842045: '[소프트웨어사업자(컴퓨터관련서비스업)(1468)]을 등록한 업체' 꼴(이름 뒤 괄호 코드)
        codes += [c for c in re.findall(r"(?:업|사업자|서비스)\s*\)?\s*\(\s*(\d{4})\s*\)", t)
                  if c in INDUSTRY_NAMES or not c.startswith(("19", "20"))]
        # 코드 없이 이름만 적은 꼴: '소프트웨어사업자(컴퓨터 관련서비스)로 등록한 업체'
        if re.search(r"등록|입찰참가자격|면허|소지|신고|허가", t):
            codes += [code for code, rx in _INDUSTRY_WORDS if rx.search(t)]
    seen: list[str] = []
    for c in codes:
        if re.fullmatch(r"\d{4}", c) and c not in seen:
            seen.append(c)
    return [f"{INDUSTRY_NAMES[c]}({c})" if c in INDUSTRY_NAMES else f"업종코드 {c}" for c in seen[:4]]


def _scope(title: str, texts: list[str]) -> list[str]:
    head = " ".join(texts[:400])
    found = []
    for name, rx in SCOPE_WORDS:
        in_title = re.search(rx, title or "")
        count = len(re.findall(rx, head))
        if in_title or count >= 15:
            found.append((0 if in_title else 1, -count, name))
    return [name for _, _, name in sorted(found)[:3]]


def notice_facts(output: Any, prepared: Any, title: str) -> dict[str, Any]:
    """AuditOutput(자격요건)과 Prepared(첨부 조항)에서 핵심 항목을 뽑는다. 값이 없으면 키를 넣지 않는다."""
    from src.signals import _View

    view = _View(prepared.docs)
    texts = [_flat(c.text) for d in view.docs for c in view.clauses[d.doc_id]]
    requirements = list(getattr(output, "requirements", None) or [])
    kinds = Counter(DOC_KIND_NAMES.get(d.doc_kind, "기타") for d in view.docs)
    facts: dict[str, Any] = {"docs": dict(sorted(kinds.items()))}
    for key, value in (
        ("industries", _industries(requirements, texts)),
        ("region", _region(requirements, texts)),
        ("size_limit", _size_limit(texts)),
        ("eval", _eval(texts)),
        ("staff", _staff(requirements, texts)),
        ("period", _period(texts)),
        ("scope", _scope(title, texts)),
    ):
        if value:
            facts[key] = value
    if any(_CONSORTIUM_NO.search(t) for t in texts):
        facts["consortium"] = "공동수급 불허"
    elif any(_CONSORTIUM_OK.search(t) for t in texts):
        facts["consortium"] = "공동수급 허용"
    if any(re.search(r"직접\s*생산\s*확인\s*증명서", t) and re.search(r"소지|제출|발급|있어야|자\b", t) for t in texts):
        facts["direct_production"] = True
    if any(subcontract_ban(t) for t in texts):
        facts["subcontract"] = "하도급 불허"  # 21차: 원문이 불허·금지인데 '제한'으로 약하게 적었다
    elif any(_SUBCONTRACT_APPROVAL.search(t) for t in texts):
        facts["subcontract"] = "하도급 사전승인 필요"
    exp = [r for r in requirements if r.kind in ("experience_amount", "experience_count")]
    if exp:
        facts["experience"] = True
    return _drop_leaks(facts)


def _flat_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in _flat_strings(k) + _flat_strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _flat_strings(v)]
    return []


def _drop_leaks(facts: dict[str, Any]) -> dict[str, Any]:
    """첨부에서 옮긴 값이 개인정보 검사에 걸리면 그 항목은 뺀다(예: 기간 칸에 들어간 '(주)0000')."""
    from src.precedents import leaks

    return {k: v for k, v in facts.items() if not any(leaks(s) for s in _flat_strings(v))}


def facts_lines(facts: dict[str, Any] | None) -> list[str]:
    """보여 줄 짧은 줄. 첨부를 읽은 공고에만 쓴다."""
    if not facts:
        return []
    lines = []
    docs = facts.get("docs") or {}
    if docs:
        lines.append("읽은 첨부: " + ", ".join(f"{k} {v}개" for k, v in docs.items()))
    qual = list(facts.get("industries") or [])
    if facts.get("region"):
        qual.append(f"본점 소재지 {facts['region']}")
    if facts.get("experience"):
        qual.append("수행 실적 요구")
    if facts.get("industry_limited") and not facts.get("industries"):
        qual.insert(0, "업종 제한 있음(나라장터 공고 항목, 업종 이름은 공고서 확인)")
    if facts.get("direct_production"):
        qual.append("직접생산확인증명서 필요")
    lines.append("참가자격: " + (", ".join(qual) if qual else "업종·지역·실적 제한 문구 없음"))
    if facts.get("size_limit"):
        lines.append(f"기업 규모: {facts['size_limit']}")
    ev = facts.get("eval")
    if ev:
        th = f", 기술점수 {ev['threshold']}% 이상이면 협상 대상" if ev.get("threshold") else ""
        lines.append(f"평가: 기술 {ev['tech']} : 가격 {ev['price']}{th}")
    st = facts.get("staff")
    if st:
        parts = []
        # 12/6 꼬리물기: 10억 감리에 '최대 1명', 264억 유지관리에 '2명'처럼 인원 수가 자주 틀렸다(표·분야별 인원을 하나로 셀 수 없음).
        # 숫자를 요약에 쓰지 않고, 인력 요건이 있다는 사실만 적은 뒤 구절 확인으로 넘긴다
        if st.get("grades") or st.get("headcount"):
            parts.append("인원·등급 요건 있음(인원 수는 분야·표마다 달라 자동으로 세지 않음. question에 '투입 인력'을 넣으면 구절을 찾음)")
        if st.get("advisory") == "mixed":
            parts.append("투입 인력 자격·경력은 첨부에 '권장사항' 문구와 '투입하여야'(필수) 문구가 함께 있음(분야마다 다름)")
        elif st.get("advisory"):
            parts.append("투입 인력 자격·경력은 첨부에 '권장사항'으로 적힘")
        if st.get("onsite"):
            parts.append("상주 근무")
        if st.get("staff_eval"):
            parts.append("투입 인력 적정성 평가")
        lines.append("인력: " + ", ".join(parts))
    if facts.get("scope"):
        lines.append("과업: " + "·".join("AI(인공지능)" if w == "AI 모델" else w for w in facts["scope"]))  # 21차: 'AI' 낱말만으로 'AI 모델'이라 적었다
    if facts.get("period"):
        lines.append(f"기간: {facts['period'].strip('| ')}")
    extra = [facts[k] for k in ("consortium", "subcontract") if facts.get(k)]
    if extra:
        lines.append("기타: " + ", ".join(extra))
    return lines


# 12/8 S2: 나라장터 공고 항목과 첨부 공고문이 다른 금액·마감일·계약 방법을 한곳에서 대조한다.
# 한쪽을 고르지 않고 둘 다 적는다(어느 쪽이 맞는지는 공고 원문으로 확인).
_MONEY_KEY = re.compile(r"(배정\s*예산|추정\s*가격|사업\s*금액|사업\s*예산)")  # 사업비·사업예산(여러 해 전체)·기초금액(배정예산과 원래 다름)은 대조하지 않는다
_MONEY = re.compile(r"(?<![\d,])(\d{1,3}(?:,\d{3}){2,})\s*원")
# 입찰참가자격 '등록 마감'(보통 마감 전날)은 입찰 마감이 아니다
_CLOSE = re.compile(r"(?<!등록\s)(?<!등록)(?:입찰서?\s*(?:제출\s*|접수\s*)?마감|입찰\s*마감)(?!\s*일?\s*(?:전|이전|까지))\s*(?:일시|일자|일)?(?!\s*(?:전|이전))[^0-9\n]{0,25}"
                    r"(20\d\d)\s*[.\-년/]\s*(\d{1,2})\s*[.\-월/]\s*(\d{1,2})")
_NEGO = re.compile(r"협상에\s*의한\s*계약(?!\s*체결\s*기준|\s*집행|\s*관련)")  # 예규 이름은 빼고
_QUAL = re.compile(r"적격\s*심사")


def _krw(value: Any) -> int | None:
    try:
        n = int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None
    return n or None


def mismatches(rec: dict[str, Any], bodies: list[str]) -> list[str]:
    """나라장터 공고 항목(rec)과 첨부 본문(공통 예규 제외)이 다른 항목. 다르면 둘 다 적은 문장, 같거나 첨부에 없으면 빈 목록."""
    out: list[str] = []
    # 첨부의 '배정예산'은 나라장터 배정예산과, '추정가격'은 나라장터 추정가격과 대조한다(부가세 포함·제외는 같은 금액으로 본다)
    fields = {"배정예산": _krw(rec.get("asignBdgtAmt")), "추정가격": _krw(rec.get("presmptPrce"))}
    seen: dict[str, set[int]] = {}
    for b in bodies:
        for k in _MONEY_KEY.finditer(b):
            m = _MONEY.search(b, k.end(), k.end() + 40)
            if m and (n := int(m.group(1).replace(",", ""))) >= 10_000_000:
                seen.setdefault(re.sub(r"\s+", "", k.group(1)), set()).add(n)
    for label, ours in fields.items():
        if not ours or ours < 1_000_000 or label not in seen:
            continue
        near = (ours, round(ours * 1.1), round(ours / 1.1))
        if any(abs(n - v) <= max(v // 100, 1000) for n in seen[label] for v in near):
            continue  # 첨부에 같은 금액이 하나라도 있으면 다르다고 하지 않는다(다른 금액은 다른 해·다른 사업일 수 있음)
        shown = ", ".join(f"{n:,}원" for n in sorted(seen[label])[:2])
        out.append(f"자료끼리 다름: 나라장터 {label} {ours:,}원, 공고 첨부 {label} {shown}(공고 원문 확인 필요)")
    # 12/8 18차: 공고서 '사업금액'(추정가격+부가세)과 나라장터 배정예산이 다른데 알리지 않았다.
    # 사업금액·사업예산은 여러 해 전체일 수 있어, 추정가격(부가세 포함·제외)과 같은데 배정예산과는 다를 때만 알린다.
    # 표본 2,643건 중 약 21%가 이 경우라 '자료끼리 다름' 경고가 아니라 금액 기준 차이 설명으로 적는다
    budget, price = fields["배정예산"], fields["추정가격"]
    if budget and price:
        for label in ("사업금액", "사업예산"):
            for n in sorted(seen.get(label, ())):
                if any(abs(n - v) <= max(v // 1000, 1000) for v in (price, round(price * 1.1))) and abs(n - budget) > max(budget // 1000, 1000):
                    out.append(f"금액 기준 차이: 공고 첨부 {label} {n:,}원은 추정가격 {price:,}원에 부가세를 더한 값이고, 나라장터 배정예산 {budget:,}원과 {abs(budget - n):,}원 다름(배정예산은 기준이 달라 차이가 흔함, 계약 금액은 공고 원문 확인)")
                    break
            else:
                continue
            break
    close = str(rec.get("bidClseDt") or "")[:10]
    posted = str(rec.get("bidNtceDt") or "")[:10]
    if re.fullmatch(r"20\d\d-\d\d-\d\d", close) and re.fullmatch(r"20\d\d-\d\d-\d\d", posted):
        from datetime import date

        def near(y: str, mo: str, d: str) -> str | None:  # 지난 사업 문장(다른 해 날짜)은 빼고 공고일 앞뒤 60일 안만 본다
            try:
                day = date(int(y), int(mo), int(d))
            except ValueError:
                return None
            return day.isoformat() if abs((day - date.fromisoformat(posted)).days) <= 60 else None

        dates = {x for b in bodies for y, mo, d in _CLOSE.findall(b) if (x := near(y, mo, d))}
        if dates and close not in dates:
            out.append(f"자료끼리 다름: 나라장터 입찰 마감 {close}, 공고 첨부 마감 {', '.join(sorted(dates))}"
                       "(변경공고로 바뀌었을 수 있음, 공고 원문 확인 필요)")
    method = f"{rec.get('cntrctCnclsMthdNm') or ''} {rec.get('sucsfbidMthdNm') or ''}"
    # '공고서참조'는 나라장터 항목이 방법을 적지 않은 것이고, 수의계약은 협상 절차를 함께 쓰는 일이 많아 대조하지 않는다
    if method.strip() and "참조" not in method and "수의" not in method:
        nego = any(_NEGO.search(b) for b in bodies)
        qual = any(_QUAL.search(b) for b in bodies)
        if nego and not qual and "협상" not in method:
            out.append(f"자료끼리 다름: 나라장터 계약 방법 '{method.strip()}', 공고 첨부는 협상에 의한 계약(공고 원문 확인 필요)")
        elif qual and not nego and "협상" in method:
            out.append(f"자료끼리 다름: 나라장터 계약 방법 '{method.strip()}', 공고 첨부는 적격심사(공고 원문 확인 필요)")
    return out


_EXP_MONEY = re.compile(r"실적[^.\n]{0,40}?(\d[\d,]*(?:\.\d+)?)\s*(억|천만|백만|만)?\s*원")
_BIG = re.compile(r"[^.\n]*대기업[^.\n]*(?:참여|참가|입찰)[^.\n]*(?:제한|불가|없|배제|할\s*수\s*없)[^.\n]*")
_UNIT = {"억": 100_000_000, "천만": 10_000_000, "백만": 1_000_000, "만": 10_000, None: 1}


def doc_disagreements(docs: list[tuple[str, str]]) -> list[str]:
    """12/8 18차 재확인: 같은 공고의 첨부끼리 다른 값(공고문 실적 2억·과업지시서 3억, 공고문 '대기업·중견 불가'·제안요청서 '대기업만 불가').
    docs 는 (문서 이름, 본문). 다르면 둘 다 적은 문장."""
    out: list[str] = []
    exp: dict[str, set[int]] = {}
    for label, body in docs:
        vals = set()
        for num, unit in _EXP_MONEY.findall(body):
            try:
                v = int(float(num.replace(",", "")) * _UNIT[unit or None])
            except ValueError:
                continue
            if v >= 10_000_000:
                vals.add(v)
        if vals:
            exp[label] = vals
    if len(exp) >= 2:
        labels = list(exp)
        for i, a in enumerate(labels):
            for b in labels[i + 1:]:
                if not exp[a] & exp[b] and len(exp[a]) == 1 and len(exp[b]) == 1:
                    va, vb = next(iter(exp[a])), next(iter(exp[b]))
                    out.append(f"자료끼리 다름: 수행실적 금액이 {a} {va:,}원, {b} {vb:,}원으로 다름(공고 원문 확인 필요)")
                    break
            if out:
                break
    big = {label: any("중견" in s for s in found) for label, body in docs if (found := _BIG.findall(body))}
    if True in big.values() and False in big.values():
        # 표본 2,000건 중 약 9%: 공고문은 대기업·중견기업, 제안요청서는 대기업 참여 제한만 적는 일이 흔하다(모순이 아니라 표기 범위 차이)
        mid = next(k for k, v in big.items() if v)
        only = next(k for k, v in big.items() if not v)
        out.append(f"기업 규모 표기 차이: {mid}에는 대기업·중견기업 참여 제한, {only}에는 대기업 참여 제한만 적혀 있음"
                   "(중견기업 참여 가능 여부는 공고문 확인)")
    return out
