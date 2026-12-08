"""응답에 나가는 공고 문구에서 연락처와 담당자 이름을 가린다.

완전하지 않다. 연락처가 없는 줄에 직급이나 표시 없이 적힌 이름은 찾지 못한다.
그래서 이 처리만 믿고 실제 데이터를 공개하지 않는다(docs/DEPLOY.md §3).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

HIDDEN_LINE = "(연락처가 있어 가린 줄)"
HIDDEN_NAME = "○○○"
# 가리지 않는 값: 법령 인용과 식별자
KEEP = frozenset({"citations", "$ref", "doc_id", "clause_id", "rule_id", "audit_id",
                  "guideline_ref", "disclaimer"})  # fmt: skip

_EMAIL = r"[\w.+-]+\s*@\s*[\w-]+(?:\s*\.\s*[A-Za-z]{2,})+"
_SEP = r"[\s().·∙・~‐-―\-]{0,3}"
_PHONE = rf"(?<!\d)\(?0\d{{1,2}}{_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)"
_SERVICE = rf"(?<!\d)(?:15|16|18)\d{{2}}{_SEP}\d{{4}}(?!\d)"  # 1588-0000 같은 대표번호
_RRN = r"(?<!\d)\d{6}\s*-\s*[1-8]\d{6}(?!\d)"
# 12/7 꼬리물기 5차: 첨부 표에서 '0 7 0 - 4 0 5 6 - 1 2 3 4'처럼 한 글자씩 띄운 번호가 그대로 나갔다
_SPACED_PHONE = r"(?<![\d\s])\(?0(?:\s?\d){1,2}\s?[-)]?\s?(?:\d\s?){3,4}[-.]?\s?(?:\d\s?){3}\d(?!\s?\d)"
# 12/8 공개 DB 검사: 표 칸이 붙어 '02-5690-1596107', '063)713-1273307'처럼 뒤에 숫자가 이어진 담당자 번호가 남았다.
# 지역번호·휴대전화 앞자리로 시작하면 뒤에 숫자가 붙어도 연락처로 본다
_GLUED_PHONE = r"(?<!\d)\(?0(?:2|[3-6][1-5]|10|70)\)?[\s.\-)]{1,2}\d{3,4}[\s.\-]\d{4}"
_CONTACT = re.compile(f"{_EMAIL}|{_PHONE}|{_RRN}|{_SPACED_PHONE}|{_GLUED_PHONE}")
# 대표번호 모양은 금액이나 연도일 수도 있어, 연락처를 뜻하는 말이 있을 때만 본다
_SERVICE_LINE = re.compile(rf"(?:전화|연락처|문의|콜센터|TEL|☎).*{_SERVICE}|☎(?:[\s\d()\-.*]){{7,}}", re.I)
# 12/8 18차: '대 상: 수퍼빈 주식회사 [대표: 홍길동]'처럼 업체 대표 이름이 그대로 나갔다
_LABEL = r"(?:담당자|담당\s*공무원|담당\s*주무관|작성자|성\s*명|이\s*름)"
_SURNAME = (
    "[김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노하곽성차주우구"
    "민류나진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용]"
)
_NAME3 = rf"(?<![가-힣]){_SURNAME}[가-힣]{{2}}(?![가-힣])"  # 성 + 이름 두 글자
# 이름이나 직급 뒤에 오는 조사·호칭. 그 밖의 한글이 이어지면 낱말의 일부로 본다.
_AFTER = r"(?=[은는이가을를의께에도와과님씨]|[^가-힣]|$)"
# 12/8 4차 점검: '담당자 : 대위 홍길동', '담당자 : 주무관 홍길동'에서 직급을 이름으로 가리고 이름은 남겼다. 직급 낱말은 건너뛴다
_RANK_WORD = r"(?:주무관|사무관|서기관|주사보|주사|소위|중위|대위|소령|중령|대령|준위|원사|상사|중사|하사|군무원|행정관|연구관|연구사|팀장|과장|계장|실장)"
_LABELLED = re.compile(rf"({_LABEL}\s*[:：]\s*(?:{_RANK_WORD}\s+)?)(?!{_RANK_WORD}(?![가-힣]))[가-힣](?:\s?[가-힣]){{1,3}}(?![가-힣])")
# 표의 칸은 ' | ' 로 이어져 있다. '성명 | 주소' 같은 머리글을 덜 가리도록 성으로 시작하는 세 글자만 본다.
_TABLE_LABELLED = re.compile(rf"({_LABEL}\s*\|\s*){_NAME3}")
_WITH_RANK = re.compile(rf"(?<![가-힣]){_SURNAME}[가-힣]{{1,2}}(?=\s?(?:주무관|사무관|서기관)(?![가-힣]))")
# 공무원이 아닌 직급 앞의 이름. '정보화 팀장'처럼 이름이 아닌 말도 가릴 수 있다.
_OTHER_RANK = re.compile(
    rf"{_NAME3}(?=\s?(?:팀장|과장|계장|대리|차장|부장|실장|센터장|책임연구원|선임연구원|연구원|"
    rf"교수|박사|대표|담당관|감독관){_AFTER})"
)


# 12/8 17차: 군 공고의 '담당자 : 응용체계담당 대위 홍길동'처럼 군 계급·하위 공무원 직급 뒤 이름이 그대로 나갔다
_MIL = r"중위|소령|중령|대령|준위|중사|하사|군무원|주사보|행정관"
# 12/8 4차 점검: '소위 정량적 평가', '주사 방식', '대위 변제', '상사(上司)'처럼 일반 낱말과 같은 계급은
# 이름 뒤가 괄호·쉼표·줄 끝·연락처일 때만 이름으로 본다
_MIL_AMBIG = r"소위|대위|원사|상사|주사"
_END = r"(?=\s*(?:[(,/|]|$|님|께|각각|연락|전화|☎))"
_WITH_MIL = re.compile(rf"{_NAME3}(?=\s?(?:{_MIL}){_AFTER})|{_NAME3}(?=\s?(?:{_MIL_AMBIG}){_END})")


# 12/7 꼬리물기 5차: 제안요청서 표지의 '팀장 홍길동', '수석 김영희'처럼 직급이 이름 앞에 오면 그대로 나갔다
_RANK_FIRST = re.compile(
    rf"((?<![가-힣])(?:팀장|과장|계장|대리|차장|부장|실장|국장|단장|센터장|수석|책임|선임|주임|주무관|사무관|서기관|연구원|연구관|연구사|담당관|감독관|{_MIL}|\d{{1,2}}\s*급)\s*[:：]?\s+)"
    rf"(?!기술|기능|기획|이상|이하|등급|자격|경력|상주|인력|업무|연구|전문|개발|관리|정보|한정)"
    rf"{_NAME3}{_AFTER}"
    rf"|((?<![가-힣])(?:{_MIL_AMBIG})\s*[:：]?\s+){_NAME3}{_END}"
)


# 업체 대표 이름. '대표자(대표자가 다수인 경우 대표자 전원의 성명…)', '대표자 : 소재지 :' 같은 서식 문구를 가리지 않도록
# '대표:'·'대표자 :'처럼 구분 기호가 있거나 '대표이사 홍길동'일 때만, 이름 뒤가 괄호·쉼표·줄 끝이고 흔한 서식 낱말이 아닐 때 본다
_CEO = re.compile(rf"((?<![가-힣])(?:대표(?:자|이사)?(?:\s*성\s*명)?\s*[:：|]\s*|대표이사\s+))(?!소재지|주소지|대표사|대표자|성명란|직인|인감|날인|서명|명의|위임장|위임자|선임계|전원의)({_NAME3})(?<![의을를은는과와])(?=\s*(?:[])}},/|·]|$))")


def mask_text(text: str) -> str:
    """연락처가 있는 줄은 통째로 가리고(같은 줄의 이름까지), 나머지 줄에서는 이름 표기만 가린다."""
    lines = []
    for line in text.replace("\x00", " ").split("\n"):
        if _CONTACT.search(line) or _SERVICE_LINE.search(line):
            line = HIDDEN_LINE
        else:
            line = _LABELLED.sub(rf"\g<1>{HIDDEN_NAME}", line)
            line = _TABLE_LABELLED.sub(rf"\g<1>{HIDDEN_NAME}", line)
            line = _WITH_RANK.sub(HIDDEN_NAME, line)
            line = _OTHER_RANK.sub(HIDDEN_NAME, line)
            line = _RANK_FIRST.sub(lambda m: (m.group(1) or m.group(2)) + HIDDEN_NAME, line)
            line = _WITH_MIL.sub(HIDDEN_NAME, line)
            line = _CEO.sub(rf"\g<1>{HIDDEN_NAME}", line)
        lines.append(line)
    return "\n".join(lines)


def labelled_names(text: str) -> set[str]:
    """담당자 표시와 함께 적힌 세 글자 이름. 같은 이름이 표시 없이 다른 곳에 나오면 mask_names 로 가린다."""
    found = set()
    for line in text.replace("\x00", " ").split("\n"):
        for rx in (_LABELLED, _TABLE_LABELLED):
            for match in rx.finditer(line):
                name = re.sub(r"\s", "", match.group(0)[len(match.group(1)) :])
                if re.fullmatch(_NAME3, name):
                    found.add(name)
    return found


def mask_names(text: str, names: set[str]) -> str:
    """이미 찾은 이름을 표시가 없는 곳에서도 가린다. 조사가 아닌 한글이 붙어 있으면 낱말의 일부로 보고 두지 않는다."""
    if not names:
        return text
    pattern = "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))
    return re.sub(rf"(?<![가-힣])(?:{pattern}){_AFTER}", HIDDEN_NAME, text)


# 표에서 직급·연락처와 이름이 서로 다른 줄로 나뉜 경우(12/5 첨부 본문 검사: '정보기술사무관' 다음 줄에 이름)
_NAME_LINE = re.compile(rf"\s*{_SURNAME}\s?[가-힣]\s?[가-힣]\s*")
_ROLE_LINE = re.compile(r"(?:주무관|사무관|서기관|연구관|연구사|기술관|감독관|담당관|팀장|과장|계장|실장|국장|센터장|담당자?|"
                        r"성\s*명|작성자|직\s*급|연락처|전화|이메일|E-?mail)\s*[:：|]?\s*$", re.I)


def mask_name_lines(text: str) -> tuple[str, set[str]]:
    """이름만 있는 줄이 직급·담당 줄이나 가린 줄 바로 옆(앞뒤 2줄)에 있으면 가린다. (가린 글, 찾은 이름)."""
    lines = text.split("\n")
    near = [bool(_ROLE_LINE.search(line)) or line == HIDDEN_LINE for line in lines]
    found: set[str] = set()
    for i, line in enumerate(lines):
        if _NAME_LINE.fullmatch(line) and not near[i] and any(near[j] for j in range(max(0, i - 2), min(len(lines), i + 3)) if j != i):
            found.add(re.sub(r"\s", "", line))
            lines[i] = HIDDEN_NAME
    # 공무원 직급 뒤에 오는 이름('주무관 홍길동', '주무관 홍길동, 김철수')
    text = "\n".join(lines)
    for match in _RANK_THEN_NAMES.finditer(text):
        found.update(re.findall(_NAME3, match.group(2)))
    text = _RANK_THEN_NAMES.sub(lambda m: m.group(1) + re.sub(_NAME3, HIDDEN_NAME, m.group(2)), text)
    # '연락처'·'주무관' 같은 낱말이 이름으로 잡히면 본문 전체가 망가지므로 뺀다
    return text, {n for n in found if not _ROLE_LINE.search(n) and n not in _NOT_NAMES}


_RANK_THEN_NAMES = re.compile(rf"((?:주무관|사무관|서기관|연구사|연구관|행정관|기술관)(?:\s+|\s*/\s*))({_NAME3}(?:\s*,\s*{_NAME3})*)")
_NOT_NAMES = frozenset({"연락처", "전화번", "이메일", "주소지", "소속과"})


def rank_names(text: str) -> set[str]:
    """직급 뒤 이름을 mask_text 전에 원문에서 찾는다('담당자: 주무관 홍길동'은 mask_text 가 '주무관'을 먼저 가린다)."""
    found: set[str] = set()
    for match in _RANK_THEN_NAMES.finditer(text):
        found.update(re.findall(_NAME3, match.group(2)))
    return found


def mask(value: Any) -> Any:
    """JSON 값 안의 모든 글을 가린다. 같은 글은 항상 같게 바뀐다."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, Mapping):
        return {k: v if k in KEEP else mask(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v) for v in value]
    return value
