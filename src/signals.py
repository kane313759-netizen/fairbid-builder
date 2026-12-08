"""데이터 신호 조건 (docs/ANALYSIS_PLAN.md "2차 조건", 결과를 보기 전에 정한 정규식). 분석과 Tool 4 가 같이 쓴다."""

from __future__ import annotations

import re

from src.engine.rule_engine import in_qualification

# docs/ANALYSIS_PLAN.md "2차 조건" (결과를 보기 전에 정한 정규식)
SIGNALS = {
    "experience_scope_limited": (re.compile(r"(?:동일|같은)\s*(?:명칭|사업명|용역명)|(?:유사|동종)\s*(?:용역|사업)[^.\n]{0,20}(?:만|에\s*한하여|에\s*한함)"), True, None, ("notice", "rfp", "sow")),
    "telecom_registration": (re.compile(r"정보통신\s*공사업"), True, None, ("notice", "rfp", "sow")),
    "onsite_required": (re.compile(r"상주(?!\s*(?:하지|불필요|원칙\s*아님))"), False, re.compile(r"인력|근무|투입|PM|요원"), ("rfp", "sow")),
    "staff_experience": (re.compile(r"(?:PM|사업\s*관리자|사업\s*책임자|책임\s*기술자)[^.\n]{0,40}\d+\s*년\s*이상"), False, None, ("notice", "rfp", "sow")),
    # 12/7 15차: 'IBMS'(기관 자체 시스템 이름)·'워트인텔리전스'(출처 표기) 같은 낱말 속 글자를 잡지 않도록 영문은 낱말 경계를 둔다
    "brand_named": (re.compile(r"(?<![A-Za-z])(?:Intel|Xeon|AMD|EPYC|NVIDIA|A100|H100|Oracle|Tibero|VMware|Cisco|Dell|Lenovo|IBM|NetApp|Huawei)(?![A-Za-z])"
                               r"|인텔(?!리)|엔비디아|오라클|티베로|화웨이"), False, None, ("rfp", "sow")),
    "subcontract_banned": (re.compile(r"하도급[^.\n]{0,15}(?:불허|불가|허용\s*하지\s*않|금지)"), False, None, ("notice", "rfp", "sow")),
}
# 동등 허용 문구(결과를 보기 전에 정한 원래 목록). '동등 이상 문구가 있다'는 안내(linear._brand_note)도 이것만 쓴다
_BRAND_OK = re.compile(r"동등|동급|이상의\s*성능|호환|기존|현행")
# 요구가 아닌 줄: 현재 장비 현황·보유 목록·출처 인용(12/7 15차 오탐). 안내 문구에는 쓰지 않는다(2차 점검: 출처를 '동등 문구'로 안내)
_NOT_DEMAND = re.compile(r"현황|보유|운영\s*중|운영\s*장비|유지\s*(?:관리|보수)\s*대상|유지\s*보수|출처|보도\s*자료|자료\s*[:：]")
# 문장 경계: 마침표·줄바꿈·세미콜론, '…하며,' '…하고,' 처럼 다른 요구로 넘어가는 이음(‘사용하되, 동등 이상 허용’은 끊지 않는다)
_SENTENCE = re.compile(r"[.。!?]\s+|[\n;]|(?<=하며)[,，]?\s+|(?<=하고)[,，]\s+|(?<=이며)[,，]?\s+")
# 제품 이름이 '요구'로 쓰였는지: 현재 장비 목록·출처 인용처럼 요구 문맥이 없는 줄은 제품 지정으로 보지 않는다(12/7 15차 오탐 9건)
_BRAND_DEMAND = re.compile(r"하여야|해야|할\s*것|필수|요구|지정|납품|공급|구매|도입|설치|구성|사용|적용|기반|제출")


def brand_required(text: str, heading: str = "") -> bool:
    """글(조항)에 특정 제품 이름이 요구 사항으로 적혔는지."""
    # 2차 점검: 표 한 칸(수백 자) 전체에 '기존' 한 낱말만 있어도 실제 상표 강제를 지웠다. 문장마다 판정한다
    rx = SIGNALS["brand_named"][0]
    if not rx.search(text or "") or _NOT_DEMAND.search(heading or ""):
        return False
    for sent in _SENTENCE.split(text or ""):
        if sent and rx.search(sent) and not _BRAND_OK.search(sent) and not _NOT_DEMAND.search(sent) and _BRAND_DEMAND.search(sent):
            return True
    return False


# AI 모델·서비스 이름(12/5 시연 초안: "OpenAI GPT-4o를 사용하여야 한다"를 놓침). 위 brand_named 는 결과를 보기 전에 정한
# 분석 조건이라 통계를 바꾸지 않도록 그대로 두고, 점검표·안내 문장에서만 이 목록을 함께 본다.
MODEL_NAMES = re.compile(
    r"(?:Azure\s*)?OpenAI|Chat\s?GPT|GPT[-\s]?\d(?:\.\d)?[A-Za-z-]*|Claude|Gemini|제미나이|Llama|라마\s?\d|HyperCLOVA\s?X?|"
    r"하이퍼클로바\s?X?|EXAONE|엑사원|Copilot|코파일럿|Bedrock|Mistral|DeepSeek|Midm|AWS|Azure|"
    r"Google\s*Cloud|GCP|네이버\s*클라우드|NCP|KT\s*클라우드|NHN\s*클라우드", re.I)


# 12/6 KIM 빌더 PDF 시험: '형태소 분석기는 특정 상용 제품(△△사 제품) 또는 동등 이상'을 상표 지정으로 못 잡았다.
# 초안 점검에만 쓴다(통계 신호 brand_named 는 그대로)
VENDOR_NAMED = re.compile(r"특정\s*(?:상용\s*)?(?:제품|모델|상표|브랜드)(?:\s*\([^)]{0,20}\))?"
                          r"|(?<![가-힣])([가-힣A-Za-z0-9○△□◇]{1,15})사\s*(?:의\s*)?(?:제품|솔루션|장비|모델)")
_NOT_VENDOR = {"회", "자", "당", "타", "귀", "본", "각", "전", "공", "검", "조", "감", "심", "업", "협력", "참여", "수행", "계약"}


def named_products(text: str) -> list[str]:
    """글에 나온 제품·모델·서비스 이름(중복 없이, 나온 순서). 판정이 아니라 확인할 거리다."""
    found: dict[str, None] = {}
    for rx in (SIGNALS["brand_named"][0], MODEL_NAMES):
        for m in rx.finditer(text or ""):
            found.setdefault(m.group(0).strip(), None)
    for m in VENDOR_NAMED.finditer(text or ""):
        if m.group(1) is None or m.group(1) not in _NOT_VENDOR:
            found.setdefault(m.group(0).strip(), None)
    return list(found)


def _hits(audit, limit: int | None = None):
    """(조건 이름, 문서 종류, 잡힌 낱말, 조항 글). 조건마다 처음 limit 개까지."""
    seen: dict[str, int] = {}
    for doc in audit.docs:
        for clause in audit.clauses.get(doc.doc_id, ()):
            for name, (rx, qual_only, also, kinds) in SIGNALS.items():
                if limit is not None and seen.get(name, 0) >= limit:
                    continue
                if doc.doc_kind not in kinds:
                    continue
                m = rx.search(clause.text)
                if not m:
                    continue
                if qual_only and not in_qualification(clause):
                    continue
                if also is not None and not also.search(clause.text):
                    continue
                if name == "brand_named" and not brand_required(clause.text, getattr(clause, "heading", "") or ""):
                    continue
                seen[name] = seen.get(name, 0) + 1
                yield name, doc.doc_kind, m, clause.text


def signals(audit) -> list[str]:
    return sorted({name for name, *_ in _hits(audit, limit=1)})


def evidence(audit, limit: int = 2, width: int = 30) -> dict[str, list[dict[str, str]]]:
    """조건마다 잡힌 낱말과 앞뒤 width 글자(개인정보는 가림). 원문 전체는 내지 않는다(12/3 써 본 평가)."""
    from src.normalize import clean_text
    from src.precedents import leaks
    from src.privacy import mask_text

    out: dict[str, list[dict[str, str]]] = {}
    for name, kind, m, text in _hits(audit, limit=limit):
        lo, hi = max(0, m.start() - width), min(len(text), m.end() + width)
        excerpt = mask_text(("…" if lo else "") + clean_text(text[lo:hi]) + ("…" if hi < len(text) else ""))
        # 가린 뒤에도 개인정보 검사에 걸리는 발췌는 내지 않는다(잡힌 낱말과 문서 종류만 남긴다)
        if leaks(excerpt):
            excerpt = ""
        matched = "" if leaks(m.group(0)) else m.group(0)
        out.setdefault(name, []).append({"doc_kind": kind, "matched": matched, "excerpt": excerpt})
    return out


class _View:
    """_Audit 과 같은 모양(docs, clauses)으로 문서만 나눠 둔다."""

    def __init__(self, docs) -> None:
        from src.engine.clauses import split_clauses

        self.docs = [d for d in docs if d.parse_status != "failed"]
        self.clauses = {d.doc_id: split_clauses(d.doc_id, d.blocks, is_pdf=d.file_type == "pdf") for d in self.docs}


def signals_from_docs(docs) -> list[str]:
    return signals(_View(docs))


def evidence_from_docs(docs, limit: int = 2) -> dict[str, list[dict[str, str]]]:
    return evidence(_View(docs), limit=limit)


def brand_mention_note(texts: list[str]) -> str | None:
    """17차: 조건 표는 '특정 제품·모델 표기 없음'인데 안내 문장·첨부에는 NVIDIA·오라클 같은 이름이 있어 모순으로 읽혔다.
    통계 조건(고정 목록 + 요구 문맥)은 그대로 두고, 글에 나온 이름과 '없음'으로 센 까닭을 함께 적는다."""
    names: dict[str, None] = {}
    reasons: set[str] = set()
    for text in texts:
        for sent in _SENTENCE.split(text or ""):
            found = named_products(sent)
            if not found:
                continue
            names.update(dict.fromkeys(found))
            if _BRAND_OK.search(sent):
                reasons.add("동등 이상·호환·현행 문구가 함께 있음")
            elif _NOT_DEMAND.search(sent):
                reasons.add("현행 장비·유지보수 대상 목록으로 보임")
            elif not SIGNALS["brand_named"][0].search(sent):
                reasons.add("통계 조건의 고정 제품 목록 밖 이름")
            elif not _BRAND_DEMAND.search(sent):
                reasons.add("요구 문장으로 보이지 않음")
    if not names:
        return None
    shown = ", ".join(list(names)[:5])
    return (f"글에 제품·모델 이름({shown})은 있으나 " + (" · ".join(sorted(reasons)) or "요구 문맥이 아님")
            + "이라 통계 조건으로는 '없음'으로 셈. 특정 제품 지정인지 원문 확인 필요")
