"""사전규격 이의 선례 (12/2 KIM 결정과 지시 4가지).

- 원문은 서버에 올리지 않는다. 가린 쟁점 발췌(150~200자)와 가린 기관 답변 요지(100자 이내), 유형, 수용 여부만 쓴다.
- 가리기는 일부러 강하게 한다: 이메일·전화·사업자번호, 법인 표기 + 이름, 직함 앞뒤 이름, '당사 OOO' 등.
- 검색은 2단계: 입력 문구의 유형(고정 사전)을 먼저 정하고 같은 유형 안에서 BM25(글자 2-gram) 상위를 고른다.
  수용·불수용이 분명한 사례를 먼저 보여 준다. 결정적이며 LLM·임베딩을 쓰지 않는다.
"""

from __future__ import annotations

import gzip
import hashlib
import html
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "data/guidelines/precedents"
DATA = ROOT / "data/parsed/precedents/precedents.jsonl.gz"

# ── 가리기 ──
# '저희' 뒤에 와도 이름이 아닌 말 (나머지는 업체명으로 보고 가린다)
_WE_OK = r"(?:의견|입장|생각|요청|제안|업체|측|들|에서|에게|로서|로써|와|도|만|쪽|기관|사업|제품|회사)"
_SURNAME = "김이박최정강조윤장임한오서신권황안송류홍전고문양손배백허남심노하곽성차주우구민유진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용"
_INTRO = (r"((?:[가-힣A-Za-z\]]+(?:과|실|팀|부|청|원|국|처|단|센터|TF|본부|위원회)|연구실의|학교의?)\s+)"
          r"[" + _SURNAME + r"][가-힣]{2}(?:(?![가-힣])\s*(?:[가-힣]{1,3}\s*)?)?입니다")  # 12/7: '…팀 정○○입니다'처럼 붙여 쓴 것도
_RANK = (r"[가-힣]{2,4}\s*(?:대령|중령|소령|대위|중위|소위|원사|상사|중사|하사|경정|경감|경위|경사|경장|순경|교수님?|박사님?)(?=[\s,.]|입|의|께|$)|"
         r"[가-힣]{2,4}\s*위원(?=\s*입니다)")
# 직함 뒤에 와도 이름이 아닌 말: '팀장 이상 상주', '과장 이상 기술자', '부장 급 인력'
_AFTER_TITLE_OK = (r"(?:이상|이하|미만|초과|급|업무|경력|상주|인력|기술자|등급|수준|직급|직위|이며|으로|또는|및|1명|2명|명|"
                   r"포함|참여|투입|자격|해당|상당|대우|역할|권한|에게|께|님|과|와|은|는|이|가|을|를|의)")
_TITLES = r"(?:대표이사|대표|이사|본부장|실장|팀장|부장|차장|과장|대리|주임|매니저|연구원|담당자|담당|주무관|사무관|작성자|성명|이름|문의)"
# 한 글자씩 띄어 쓴 이름: '대표이사 홍 길 동', '홍 길 동 팀장'
_SPACED = (r"(?<![가-힣])[가-힣](?:\s[가-힣]){1,3}(?![가-힣])\s*" + _TITLES + r"|"
           + _TITLES + r"\s*[:：]?\s*(?!" + _AFTER_TITLE_OK + r")[가-힣]\s[가-힣](?:\s?[가-힣]){0,2}(?![가-힣])")  # '팀장 홍 길동' 처럼 일부만 띄어 써도
# 주요 SI·컨설팅 업체 이름 (영문이 섞여 법인 표기 없이 자주 쓰임). 제품 제조사(Oracle, Microsoft 등)는 규격 내용이라 두지 않는다.
_SI = (r"삼성\s*SDS|삼성에스디에스|LG\s*CNS|엘지씨엔에스|SK\s*C\s*&\s*C|SK\s*주식회사\s*C&C|에스케이씨앤씨|"
       r"KT\s*DS|케이티디에스|포스코\s*(?:DX|ICT)|롯데정보통신|현대오토에버|한화시스템|신세계\s*I\s*&\s*C|"
       r"CJ\s*올리브네트웍스|아시아나\s*IDT|대우정보시스템|쌍용정보통신|농심\s*NDS|DB\s*Inc|메가존\s*클라우드|메가존|베스핀\s*글로벌|"
       r"더존\s*비즈온|티맥스\s*(?:소프트|데이터|티베로)?|다우기술|비트컴퓨터|오픈베이스|이씨스|인성정보|투이컨설팅|"
       r"삼정\s*KPMG|딜로이트|PwC|EY\s*한영|삼일\s*회계법인|KPMG|Accenture|액센츄어|"
       r"[A-Za-z][\w&-]*(?:\s[A-Za-z][\w&-]*){0,2}[,\s]+(?:Co\.?,?\s*Ltd\.?|Inc\.?|Ltd\.?|Corp\.?|Corporation)(?![A-Za-z])")
_MASKS = [
    (re.compile(r"[\w.+-]+\s*@\s*[\w-]+(?:\s*\.\s*[\w-]+)+"), "[이메일]"),  # 'hong @ x.co.kr' 도
    (re.compile(r"\+\s*82[-) .]*\(?0?\)?\s*\d{1,2}[-) .]*\d{3,4}[- .]*\d{4}"), "[전화]"),  # +82 10 1234 5678
    (re.compile(_SPACED), "[담당자]"),
    (re.compile(_SI, re.I), "[업체명]"),
    (re.compile(r"\d{2,4}[-) .]\d{3,4}[- .]\d{4}"), "[전화]"),
    (re.compile(r"\d{3}-\d{2}-\d{5}"), "[사업자번호]"),
    (re.compile(r"(?<!\d)0\d{8,10}(?!\d)"), "[전화]"),  # 붙여 쓴 전화 01012345678
    (re.compile(r"(?<!\d)\d{3}\s?\d{2}\s?\d{5}(?!\d)"), "[사업자번호]"),  # 붙여 쓴 사업자번호
    (re.compile(r"\d{9,}"), "[번호]"),
    # 서명 줄: '에이비씨정보통신 김영희 드림', '... 올림', 끝의 '... 배상'
    (re.compile(r"(?:[^\s.,]+\s+){0,3}[^\s.,]*\s*(?:드림|올림)(?=$|[\s.,!])|(?:[^\s.,]+\s+){0,3}[^\s.,]*\s*배상\s*\.?\s*$"), "[서명]"),
    # 법인 표기가 없는 업체명: 업체명에 흔한 끝말 앞에 두 글자 이상이 붙은 낱말
    (re.compile(r"[가-힣A-Za-z0-9&]{2,}(?:정보통신|시스템즈|테크놀로지|테크|소프트웨어|소프트|솔루션즈|솔루션|네트웍스|네트웍|네트웍크|"
                r"텔레콤|코리아|컴퍼니|아이앤씨|데이타|씨앤씨|인포텍|이노베이션|랩스|아이티|엔지니어링)(?=[\s,.)은는이가의와과에도]|$)"), "[업체명]"),
    (re.compile(r"\(\s*(?:주|유|재|사)\s*\)\s*\S+|㈜\s*\S+|\S+\s*㈜|주식회사\s*\S+|\S+\s*주식회사|"
                r"(?:유한|합자|합명)회사\s*\S+|(?:재단|사단)법인\s*\S+|\S+(?:협회|조합|연합회)(?=\s|$|[,.)])"), "[업체명]"),
    (re.compile(r"(?:당사|저희\s*회사|폐사|본사)\s*(?:의\s*)?[가-힣A-Za-z]{2,10}"), "[업체명]"),
    (re.compile(r"저희\s*(?!" + _WE_OK + r")(?:의\s*)?(?!" + _WE_OK + r")[가-힣A-Za-z]{2,10}"), "[업체명]"),  # '저희 에이비씨는'
    (re.compile(r"[가-힣]{2,4}\s*(?:대표이사|대표|이사|본부장|실장|팀장|부장|차장|과장|대리|주임|사원|매니저|"
                r"책임|선임|수석|연구원|연구사|연구관|담당자|담당|주무관|사무관|계장)"
                r"(?!\s*(?:기술자|기술인|인력|이상|이하|급|등급|자격|경력|상주|업무))"), "[담당자]"),  # '사업책임 기술자'는 둔다
    (re.compile(r"[가-힣]{2,4}\s*(?:님|씨)?\s*께서"), "[담당자]"),
    # 자기소개: '정보통신과 홍길동 경장입니다', '연구실의 홍길동 입니다'
    (re.compile(_INTRO), r"\1[담당자] 입니다"),
    (re.compile(_RANK), "[담당자]"),
    (re.compile(r"(?:대표이사|대표|팀장|부장|차장|과장|대리|매니저|연구원|담당자|담당|주무관)\s*[:：]?\s*(?!" + _AFTER_TITLE_OK + r"(?![가-힣]))[가-힣]{2,4}"), "[담당자]"),
    (re.compile(r"(?:작성자|성명|이름|문의)\s*[:：]?\s*[가-힣]{2,4}"), "[담당자]"),
]
_GREETING = re.compile(
    r"(?:안녕하(?:십니까|세요)|무궁한\s*발전|발전을\s*기원|감사(?:드립|합)니다|감사드리며|답변\s*(?:드리겠|드립니다)|수고\s*많으십|노고에|평안하|"
    r"관심을\s*가져|소중한\s*의견|귀\s*(?:기관|사|하)의?|아래와\s*같이\s*(?:의견|답변)|다음과\s*같이\s*(?:의견|답변))"
)
_ISSUE = re.compile(
    r"요청|삭제|완화|하향|동등|실적|규격|변경|수정|제한|과도|특정|모델|제조사|인증|자격|인력|상주|기간|배점|평가|"
    r"공동|하도급|직접구매|분리발주|허용|불허|추가|명시|조정|확대|인정"
)
_ATTACH_ONLY = re.compile(r"첨부|붙임|파일|참조|참고")
_BRAND = re.compile(r"Intel|인텔|Xeon|AMD|EPYC|NVIDIA|엔비디아|A100|H100|Oracle|오라클|Tibero|티베로|VMware|Cisco|Dell|Lenovo|IBM|"
                    r"NetApp|Huawei|화웨이|HPE?\b|SAP|Microsoft|Windows|Linux|Red\s*Hat|GPU|CPU|서버|스토리지", re.I)


def mask(text: str) -> str:
    text = html.unescape(text or "")
    for rx, rep in _MASKS:
        text = rx.sub(rep, text)
    return re.sub(r"\s+", " ", text).strip()


# 만든 뒤 출력 파일을 다시 훑는 검사. 하나라도 걸리면 자료를 만들지 않는다(scripts/build_precedents.py).
LEAK_CHECKS = {
    "긴 숫자": re.compile(r"\d{9,}"),
    "전화 모양": re.compile(r"\d{2,4}[-) .]\d{3,4}[- .]\d{4}"),
    "이메일": re.compile(r"@\s*[\w-]+\s*\."),
    "국가번호 전화": re.compile(r"\+\s*82"),
    "띄어 쓴 이름": re.compile(_SPACED),
    "주요 업체명": re.compile(_SI, re.I),
    "서명(드림·올림)": re.compile(r"(?:드림|올림)(?=$|[\s.,!])"),
    "서명(배상)": re.compile(r"배상\s*\.?\s*$"),
    "저희 + 이름": re.compile(r"저희\s*(?!" + _WE_OK + r")(?:의\s*)?(?!" + _WE_OK + r")[가-힣A-Za-z]{2,}"),
    "법인 표기": re.compile(r"\(\s*(?:주|유|재|사)\s*\)|㈜|주식회사|(?:유한|합자|합명)회사"),
    "직함 앞 이름": re.compile(r"[가-힣]{2,4}\s*(?:대표이사|본부장|팀장|부장|차장|과장|대리|주무관|사무관|연구사|연구관)"
                            r"(?!\s*(?:기술자|기술인|인력|이상|이하|급|등급|자격|경력|상주|업무))"),
    "자기소개": re.compile(_INTRO),
    "계급·교수 앞 이름": re.compile(_RANK),
    "께서": re.compile(r"[가-힣]{2,4}\s*(?:님|씨)?\s*께서"),
}


def leaks(text: str) -> list[str]:
    return [name for name, rx in LEAK_CHECKS.items() if rx.search(text or "")]


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。])\s+|\s*(?:\n|□|■|○|◦|ㅇ|•|▶|※|-\s)\s*|\s+(?=\d+\.\s)", text)
    return [p.strip(" .") for p in parts if p and len(p.strip()) >= 8]


def issue_excerpt(text: str, limit: int = 200) -> str:
    """인사말·끝인사를 빼고 쟁점 낱말이 많은 문장 1~2개를 원래 순서로 (가린 뒤 자른다)."""
    sents = [s for s in _sentences(mask(text)) if not _GREETING.search(s) or _ISSUE.search(s) and len(s) > 40]
    scored = sorted(range(len(sents)), key=lambda i: (-len(_ISSUE.findall(sents[i])), i))
    chosen = sorted(scored[:2])
    out = " ".join(sents[i] for i in chosen) if chosen else ""
    return out if len(out) <= limit else out[: limit - 1] + "…"


def attachment_only(text: str) -> bool:
    body = mask(text)
    return len(body) < 40 or (len(body) < 150 and bool(_ATTACH_ONLY.search(body)) and not _ISSUE.search(body))


# ── 유형과 수용 (고정 사전, 커버리지 분석과 같음) ──
_TYPES = json.loads((GUIDE / "opinion_types.json").read_text(encoding="utf-8"))
_ACCEPT = json.loads((GUIDE / "acceptance_rule.json").read_text(encoding="utf-8"))
TYPE_RX = {t: [re.compile(x) for x in v["regex"]] for t, v in _TYPES["types"].items() if v.get("regex")}
_A = [re.compile(x) for x in _ACCEPT["accept"]]
_R = [re.compile(x) for x in _ACCEPT["reject"]]
_SWC = re.compile(_TYPES["flags"]["template_swcenter"]["regex"])
_AGENCY = re.compile(_TYPES["flags"]["agency_post"]["title_regex"])


def types_of(text: str) -> list[str]:
    t = re.sub(r"\s+", " ", html.unescape(text or ""))
    return [ty for ty, rs in TYPE_RX.items() if any(x.search(t) for x in rs)]


_STATED = re.compile(r"^\s*[\[(〔【<]?\s*(일부\s*수용|부분\s*수용|불\s*수용|미\s*수용|수용\s*불가|미\s*반영|수용|반영)\s*[\])〕】>]")


def stated_decision(reply: str | None) -> str | None:
    """12/6 꼬리물기 3차: 답변이 '(일부수용)'인데 '수용'으로, '그대로 유지하기로'인데 '일부 수용'으로 셌다.
    답변 첫머리에 결론을 적었거나, 요건을 그대로 둔다고만 했으면 그것을 쓴다(정한 규칙 decide 는 그대로 두고 그 위에 얹는다)."""
    t = re.sub(r"\s+", " ", html.unescape(reply or ""))
    m = _STATED.match(t)
    if m:
        w = m.group(1).replace(" ", "")
        return "partial" if w in ("일부수용", "부분수용") else "rejected" if w in ("불수용", "미수용", "수용불가", "미반영") else "accepted"
    if re.search(r"그대로\s*유지하기로|원안\s*(?:대로\s*)?유지하기로", t) and not re.search(r"일부|다만|단,|수정|추가|반영", t):
        return "rejected"
    return None


_PARTIAL = re.compile(r"(?:부분|일부)\s*(?:수용|반영|채택)|조건부\s*수용")


def decide(reply: str | None) -> str:
    if not reply:
        return "unknown"
    t = re.sub(r"\s+", " ", html.unescape(reply))
    # 12/7 꼬리물기 8차: '부분수용 → GS 인증 제품', '일부 수용'이 '수용'으로 분류됐다
    if _PARTIAL.search(t):
        return "partial"
    # 12/7 꼬리물기 9차: '…솔루션이므로 미수용'이 거절 목록(고정 규칙)에 없어 다른 줄의 '반영'만 보고 수용으로 셌다
    a, r = any(x.search(t) for x in _A), any(x.search(t) for x in _R) or bool(_NOT_ACCEPTED.search(t))
    return "partial" if a and r else "accepted" if a else "rejected" if r else "unknown"


_NOT_ACCEPTED = re.compile(r"미\s*수용|미\s*채택")
# 한 답변에 여러 의견의 답을 몰아 쓴 꼴: '[공개규격] p.65 …', '1. …', '① …'
_ITEM_SPLIT = re.compile(r"(?=\[\s*공개\s*규격\s*\])|(?=[①-⑳])|(?:^|\s)(?=(?:\d{1,2}|[가나다라마바사])[.)]\s)")
_ECHO = re.compile(r"건의\s*사유|요청\s*사유|의견\s*내용|요청\s*드립|해\s*주시기|주셨으면|주시면\s*감사|감사하겠|바랍니다\.?$")


def reply_part(reply: str | None, excerpt: str | None) -> str:
    """12/7 꼬리물기 9차: 여러 의견의 답을 한 칸에 몰아 쓴 답변에서 다른 의견의 답('한반도 명칭 삭제')을 이 의견의 답으로 골랐다.
    항목으로 나뉘면 업체 의견과 낱말이 가장 많이 겹치는 항목만 쓴다."""
    if not reply or not excerpt:
        return reply or ""
    parts = [p for p in _ITEM_SPLIT.split(reply) if p and len(p.strip()) >= 8]
    if len(parts) < 2:
        return reply
    want = set(grams(excerpt))
    return max(parts, key=lambda p: len(want & set(grams(p))))


def reply_gist(reply: str | None, limit: int = 100, excerpt: str | None = None) -> str:
    if not reply:
        return ""
    reply = reply_part(reply, excerpt)
    sents = [s for s in _sentences(mask(reply)) if not _GREETING.search(s)]
    answers = [s for s in sents if not _ECHO.search(s)] or sents
    key = [s for s in answers if any(x.search(s) for x in _A + _R) or _NOT_ACCEPTED.search(s)] or answers
    out = key[0] if key else ""
    return out if len(out) <= limit else out[: limit - 1] + "…"


# ── 검색 ──


def grams(text: str) -> list[str]:
    t = re.sub(r"[^0-9A-Za-z가-힣]", "", text.lower())
    return [t[i : i + 2] for i in range(len(t) - 1)]


_JOSA = re.compile(r"(?:으로|에서|에게|까지|부터|이며|이고|하여|하는|으로서|은|는|이|가|을|를|의|에|도|로|와|과|및)$")


# 어느 이의에나 나오는 말은 고른 이유가 되지 못하므로 보여 주지 않는다
_COMMON = frozenset("이상 이하 미만 초과 업체 최근 경우 관련 해당 대한 위해 요청 사업 입찰 공고 내용 사항 부분 있는 없는 하는 "
                    "있습니다 합니다 바랍니다 것은 것을 수정 검토 다음 같이 따라 기준 필요".split())


# 12/6 꼬리물기 2차: 공고문마다 붙는 법령 인용(상호출자제한기업집단·SW진흥법 제48조 등)만 겹쳐 무관한 이의(경로당 GS 인증 등)가
# '비슷한 사례'로 뽑혔다. 이런 낱말만 겹친 사례는 보여 주지 않는다
BOILERPLATE = frozenset(re.sub(r"\s", "", w) for w in (
    "상호출자제한기업집단 상호출자제한 기업집단 제48조 제48조제4항 소프트웨어 소프트웨어진흥법 진흥법 독점규제 공정거래 제31조 "
    "등록규정 마감일 국가계약법 계약법 시행령 시행규칙 법률 국가 계약 조달청 나라장터 대기업 중소기업 제안서 제안요청서 "
    "사업자 소프트웨어사업자 참여 제한 지침 고시 조항 규정 중소 중소소프트웨어사업자 지원 "
    # 12/7 꼬리물기 10차: '따른·계약·관한·법률', '협상·의한·계약방법·추정가격', '과업심의위원회·계약금액'만 겹친 사례가 비슷한 이의로 나왔다
    "따른 따라 관한 의한 의하여 위한 대한 협상 계약방법 방법 추정가격 계약금액 배정예산 과업심의위원회 과업심의 위원회 "
    "입찰참가자격 컴퓨터관련서비스 컴퓨터 관련서비스 사업관리자 pm 용역 공고문 시스템 정보 운영 유지관리 구축 지방자치단체 "
    "당사자 당사자로 하는 계약에 관한 법률에 행정안전부 예규 낙찰자 결정기준 협상에 의한 "
    # 12/7 꼬리물기 12차: 평가위원 접촉 금지 상투 문구 '입찰자(공동수급체 구성원 포함) 및 … 임직원'만 겹친 사례
    "공동수급체 구성원 평가위원 임직원 입찰자 지자체 제한경쟁").split())


def only_boilerplate(words: list[str] | None) -> bool:
    """고른 이유가 된 낱말이 상투 법령 낱말뿐이면 True(낱말 기록이 없으면 판단하지 않음)."""
    if not words:
        return False
    return all(re.sub(r"\s", "", w.lower()) in BOILERPLATE for w in words)


# 12/7 원인 분석: 쟁점 유형은 같아도 '서비스·인증·예산' 같은 넓은 낱말만 겹친 사례가 뽑혔다(13차 이의 사례 결함 8건)
# 12/7 15차: '작성·예정·협상·의한', '홈페이지', '계약기간' 하나만 겹친 무관 사례(광장 조성, 기간 문의)가 비슷한 사례로 올라왔다
_GENERIC = frozenset(("예산 포함 사전 고려 고려한다 우선 요구 요구사항 제출 내용 경우 조건 기간 항목 사업의 공고의 ai api "
                      "작성 예정 협상 의한 관련 대한 따른 위한 따라 통해 계약 계약기간 사업기간 용역 사업 시스템 운영 구축 홈페이지 "
                      "제안 제안서 평가 기술 업체 수행 기관 발주 참가 입찰 공고 기준 방법 필요 가능 이상 이하 변경 검토 요청 의견").split())


def content_words(query: str, text: str) -> list[str]:
    """고른 이유가 될 수 있는 낱말: 입력과 사례 글에 함께 나오되 상투 법령 낱말·넓은 낱말이 아닌 것."""
    return [w for w in matched_words(query, text, limit=12)
            if re.sub(r"\s", "", w.lower()) not in BOILERPLATE and w.lower() not in _GENERIC]


def weak_match(words: list[str] | None) -> bool:
    """미리 계산해 둔 사례(공고별 저장분)의 겹친 낱말로 같은 기준(related)을 다시 건다. 낱말 기록이 없으면 판단하지 않는다."""
    if not words:
        return False
    return not related([w for w in words if re.sub(r"\s", "", w.lower()) not in BOILERPLATE and w.lower() not in _GENERIC])


def related(words: list[str]) -> bool:
    """사례가 입력과 실제로 같은 내용을 다루는지: 고유한 낱말 2개 이상, 또는 4자 이상 고유 낱말(제품·기술 이름) 하나."""
    return len(words) >= 2 or any(len(w) >= 4 for w in words)


def matched_words(query: str, text: str, limit: int = 4) -> list[str]:
    """입력 문구의 낱말 중 사례 글(가린 발췌·답변 요지)에도 나오는 것. 긴 낱말 먼저, 같으면 입력 순서.

    사례를 고른 이유를 사람이 확인할 수 있게 보여 준다(12/5 KIM). 점수 계산(글자 2-gram BM25)과는 별개이며,
    사례 글에 있는 낱말만 고르므로 가린 글 밖의 내용은 나오지 않는다.
    """
    hay = re.sub(r"\s+", "", text.lower())
    out: list[str] = []
    for w in re.findall(r"[0-9A-Za-z가-힣]+", query.lower()):
        stem = _JOSA.sub("", w)
        for cand in (stem, w):
            if cand in _COMMON or len(stem) < 2:
                break
            if len(cand) >= 2 and not cand.isdigit() and cand in hay:
                if not any(cand in o for o in out):
                    out = [o for o in out if o not in cand] + [cand]
                break
    return sorted(out, key=lambda w: (-len(w), out.index(w)))[:limit]


_STOP_GRAMS = {"요청", "청드", "드립", "립니", "니다", "합니", "습니", "하여", "하는", "사업", "업체", "의견", "검토", "내용", "부탁", "바랍",
               "주시", "시기", "기바", "있습", "없습", "입니", "제안", "규격", "공고", "사항", "관련", "경우", "해당", "본사"}
_KEEP_AS_IS = re.compile(r"원안\s*(?:을|대로)?\s*(?:그대로\s*)?(?:반영|유지|적용)|현행\s*(?:대로\s*)?유지|기존\s*(?:안|내용)?\s*(?:대로\s*)?(?:유지|진행)")


_TAIL = re.compile(r"[:：]\s*(일부\s*수용|부분\s*수용|미\s*수용|불\s*수용|수용\s*불가|수용)(?![가-힣])")
# 기관이 결론으로 쓴 말(끝맺은 꼴만). '수정하여 주시기 바랍니다'처럼 업체 요청을 되풀이한 말은 결론이 아니다(12/8 4차 점검)
_DECIDED_WORD = re.compile(r"(?<!미)(?<!불)수용|채택|(?:반영|삭제|수정|변경|완화|허용|추가|조정|기재|명시|포함|적용)\s*(?:하겠|하였|했|함|됨|되었|하도록|토록|하여\s*(?:추진|공고|진행)|예정)|(?:삭제|수정|변경)\s*\(|내용\s*(?:명시|삭제|추가)$")
# 요청을 받아들이지 않는 말('대가반영은 불필요', '변경이 어렵습니다')
_NEG = re.compile(r"불필요|불\s*가(?!능)|어렵|곤란|할\s*수\s*없|하지\s*않|않습니다|불가능")


def checked_decision(row: dict[str, Any]) -> str:
    """17차: 답변 요지가 비었거나, 업체 의견을 되풀이했거나, 이 의견과 겹치는 말이 하나도 없는데 '수용'으로 셌다
    ('정보통신공사업 삭제' 요청에 '공제료 대가반영 불필요' 답). '원안을 그대로 반영'은 원안 유지다.
    판단 근거가 없으면 '처리 결과 모름'으로 둔다."""
    # 12/8: Claude가 읽고 근거 구절과 함께 판정한 값이 있으면 그것을 쓴다(scripts.apply_ai_labels, 200건 대조에서 규칙보다 정확)
    if row.get("decision_ai") in ("accepted", "partial", "rejected", "unknown"):
        return row["decision_ai"]
    gist = re.sub(r"\s+", " ", row.get("reply_gist") or "").strip()
    decided = stated_decision(gist) or row.get("accepted") or "unknown"
    if not gist:
        return decided
    if _KEEP_AS_IS.search(gist) and not re.search(r"일부\s*(?:수용|반영)|수정하|추가하|삭제하|완화하", gist):
        return "rejected"
    tail = _TAIL.search(gist)
    if tail:  # '… 삭제 : 미수용', '검토결과 : 수용(해당 내용 삭제)'처럼 끝에 적은 결론
        w = re.sub(r"\s", "", tail.group(1))
        return "partial" if w in ("일부수용", "부분수용") else "rejected" if w in ("미수용", "불수용", "수용불가") else "accepted"
    if decided in ("accepted", "partial"):
        said = bool(_DECIDED_WORD.search(gist))
        if _NEG.search(gist) and not said:
            return "rejected"
        reply, opinion = set(grams(gist)) - _STOP_GRAMS, set(grams(row.get("excerpt") or "")) - _STOP_GRAMS
        if opinion and reply and len(reply & opinion) / len(reply) >= 0.7 and not said:
            return "unknown"  # 답변 요지가 업체 의견을 그대로 되풀이
        if opinion and reply and not reply & opinion and not said:
            return "unknown"  # 답변이 이 의견과 겹치는 말이 하나도 없음(다른 의견의 답)
    return decided


class PrecedentIndex:
    """유형별 BM25(글자 2-gram). 같은 입력이면 같은 순서다(점수 → 수용 분명 → 키 순)."""

    K1, B = 1.2, 0.75

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        rows = [r | {"accepted": checked_decision(r)} for r in rows]
        # 12/7 꼬리물기 5차: 만들 때의 가리기가 놓친 이름이 답변 요지에 나갔다. 내보내기 전에 한 번 더 가린다
        rows = [r | {k: mask(r[k]) for k in ("excerpt", "reply_gist") if r.get(k)} for r in rows]
        self.rows = rows
        self.by_key = {r["key"]: r for r in rows}
        # 12/8 4차 점검(원인 6): 상투 문구('검토 부탁드립니다')의 2-gram 이 맞아 쟁점이 다른 사례가 올라왔다.
        # Claude가 읽고 적어 둔 쟁점(issue)이 있으면 그 낱말을 두 번 더 넣어 쟁점이 같은 사례가 먼저 오게 한다
        self.tf = [Counter(grams(r["excerpt"] + " " + r.get("reply_gist", "") + (" " + r.get("issue", "")) * 2 * bool(r.get("issue"))))
                   for r in rows]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1.0
        df: Counter[str] = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(rows)
        self.idf = {g: math.log(1 + (n - f + 0.5) / (f + 0.5)) for g, f in df.items()}
        self.by_type: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(rows):
            for t in r["types"]:
                self.by_type[t].append(i)
        self.rates = {}
        for t, idx in self.by_type.items():
            decided = [self.rows[i]["accepted"] for i in idx if self.rows[i]["accepted"] in ("accepted", "rejected", "partial")]
            self.rates[t] = {"opinions": len(idx), "decided": len(decided),
                             "accepted_rate": round(sum(d in ("accepted", "partial") for d in decided) / len(decided), 4) if decided else None}

    @classmethod
    def load(cls, path: Path = DATA) -> "PrecedentIndex | None":
        if not path.exists():
            return None
        rows = [json.loads(line) for line in gzip.decompress(path.read_bytes()).decode("utf-8").splitlines() if line]
        return cls(rows)

    def _score(self, q: Counter, i: int) -> float:
        tf, size = self.tf[i], self.len[i]
        s = 0.0
        for g, qn in q.items():
            f = tf.get(g)
            if f:
                s += self.idf[g] * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * size / self.avg))
        return s

    def search(self, text: str, k: int = 3) -> tuple[list[str], list[dict[str, Any]]]:
        found = types_of(text)
        if "상표·규격" not in found and _BRAND.search(text):
            found.append("상표·규격")  # 제품·모델 이름만 있는 문구 (예: 'Intel Xeon 6430')
        wanted = [t for t in found if t in self.by_type]
        if not wanted:
            return [], []
        q = Counter(grams(text))
        pool = sorted({i for t in wanted for i in self.by_type[t]})
        scored = [(self._score(q, i), i) for i in pool]
        scored = [x for x in scored if x[0] > 0]
        resolved = {"accepted": 0, "rejected": 0, "partial": 0}
        scored.sort(key=lambda x: (self.rows[x[1]]["accepted"] not in resolved, -round(x[0], 6), self.rows[x[1]]["key"]))
        # 12/7 원인 분석: 고를 때 한 번에 거른다. 고유 낱말이 겹치지 않는 사례, 같은 문장이 키만 달리 들어간 사례는 뺀다
        out, seen = [], set()
        for s, i in scored:
            row = self.rows[i]
            hay = row["excerpt"] + " " + row.get("reply_gist", "")
            if not related(content_words(text, hay)):
                continue
            dup = re.sub(r"\W", "", row["excerpt"])[:120]
            if dup in seen:
                continue
            seen.add(dup)
            out.append(row | {"score": round(s, 4), "matched": matched_words(text, hay)})
            if len(out) == k:
                break
        return wanted, out


def record_key(spec: str, opinion: str) -> str:
    return hashlib.sha256(f"{spec}|{opinion}".encode()).hexdigest()[:16]
