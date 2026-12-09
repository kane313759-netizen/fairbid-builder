"""FairBid MCP 입출력 스키마 (Pydantic v2, SPEC v2.3 §2·§11·§16).

- 도구 입력(_Input)은 모르는 필드를 무시한다. 무시한 필드명은 unknown_fields()로
  구해 UNKNOWN_FIELD_IGNORED 경고에 넣는다. 값 오류만 INVALID_INPUT 이다.
- 출력·내부 모델(_Model)은 extra="forbid".
- 금액은 원 단위 정수. 비율은 소수 2자리, 검색·유사도 점수는 4자리로
  Decimal ROUND_HALF_UP 양자화한다(§3-3, §16.3).
- "$ref" 는 파이썬에서 ref 로 쓰고, 직렬화할 때 by_alias=True 로 "$ref" 가 된다.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

# ── 공통 타입 ────────────────────────────────────────────────


def quantize(value: float | Decimal, places: int) -> float:
    step = Decimal(1).scaleb(-places)
    return float(Decimal(str(value)).quantize(step, rounding=ROUND_HALF_UP))


Pct = Annotated[float, Field(ge=0, le=100), AfterValidator(lambda v: quantize(v, 2))]
Stat = Annotated[float, Field(ge=0), AfterValidator(lambda v: quantize(v, 2))]
Score4 = Annotated[float, AfterValidator(lambda v: quantize(v, 4))]
Score100 = Annotated[int, Field(ge=0, le=100)]
Krw = Annotated[int, Field(ge=0)]
Count = Annotated[int, Field(ge=0)]
Text = Annotated[str, Field(min_length=1)]

ToolName = Literal[
    "search_g2b_opportunities",
    "analyze_bid_market_stats",
    "audit_rfp_compliance",
    "generate_procurement_brief",
    "search_procurement_law",
    "analyze_clause_history",
    "get_ontology_object",
    "run_readonly_query",
    # 12/2 제출용 도구 4개 (src/linear.py)
    "search_notices",
    "get_market_outlook",
    "match_spec_precedents",
    "build_action_pack",
]
Stage = Literal["pre_spec", "bid"]
Severity = Literal["LOW", "MEDIUM", "HIGH"]
MarketHealthGrade = Literal["COMPETITIVE", "NARROW", "LOW_PARTICIPATION"]
Recommendation = Literal["GO", "CONDITIONAL_GO", "NO_GO"]
LawRegime = Literal["national", "local"]
ContractMethod = Literal["negotiation", "lowest_price", "unknown"]
DocKind = Literal["notice", "rfp", "sow", "eval_criteria", "special_terms", "other"]
ParseStatus = Literal["full", "partial", "failed"]
BudgetBasis = Literal["presumed_price", "assigned_vat_incl_est"]
FindingCategory = Literal[
    "BRAND_OR_SPEC_BIAS",
    "EXCESSIVE_QUALIFICATION",
    "UNREALISTIC_TIMELINE",
    "AMBIGUOUS_EVALUATION",
    "SW_PROCEDURE",
]
ErrorCode = Literal[
    "INVALID_INPUT",
    "NOT_FOUND",
    "UNSUPPORTED_FORMAT",
    "EMPTY_TEXT",
    "DOC_FETCH_FAILED",
    "QUERY_REJECTED",
    "ONTOLOGY_UNAVAILABLE",
    "NOT_READY",
]
WarningCode = Literal[
    "UPSTREAM_FALLBACK",
    "DOC_PARSE_PARTIAL",
    "LOW_SAMPLE",
    "AI_FLAG_DROPPED",
    "UNKNOWN_FIELD_IGNORED",
    "INPUT_IGNORED",
    "REF_MISS",
    "NO_EVIDENCE",
    "OUT_OF_SCOPE",
    "DOC_NOT_COLLECTED",
    "LOCAL_LAW_REGIME",
    "PUBLIC_CORP_RULES",
    "AI_QUERY_UNVERIFIED",
    "LATEST_ORDER_USED",
    "RESPONSE_TRUNCATED",
    "PRECOMPUTED",  # 첨부가 서버에 없어 미리 계산한 결과를 줌 (12/2)
]

# 온톨로지 객체 20종 (저장 13 + 가상 1 + 파생 6, ONTOLOGY §3)
OBJECT_TYPES: tuple[str, ...] = (
    "Notice", "Agency", "Item", "Document", "Clause", "RiskRule", "LawArticle",
    "Interpretation", "AwardResult", "Requirement", "SpecOpinion", "BidRecord",
    "Company", "ItemGroup", "Program", "Contract", "Audit", "Finding", "ReviewCandidate", "AIFlag",
    "Brief", "Report",
)  # fmt: skip

DISCLAIMER = (
    "참고 정보이며 법률 자문이 아닙니다. 법령상 예외 사유 해당 여부와 최종 판단은 "
    "발주기관 담당자가 원문으로 확인해야 합니다."
)
AI_QUERY_LABEL = "AI 생성 쿼리 · 검증 안 됨"
AI_FLAG_LABEL = "AI 추정, 검토 필요"
INTERP_LABEL = "참고 해석례 (법적 판단 근거 아님)"

RISK_MEDIUM_THRESHOLD = 40
RISK_HIGH_THRESHOLD = 70


def risk_level_from_score(score: int) -> Severity:
    if score >= RISK_HIGH_THRESHOLD:
        return "HIGH"
    if score >= RISK_MEDIUM_THRESHOLD:
        return "MEDIUM"
    return "LOW"


def parse_ref(ref: str) -> tuple[str, str]:
    """"타입:기본키"를 첫 ':'에서만 나눈다. 등록되지 않은 타입이면 ValueError."""
    type_name, sep, key = ref.partition(":")
    if not sep or not key or type_name not in OBJECT_TYPES:
        raise ValueError(f"알 수 없는 $ref 입니다: {ref[:80]}")
    return type_name, key


def _check_ref(ref: str) -> str:
    parse_ref(ref)
    return ref


Ref = Annotated[str, AfterValidator(_check_ref)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _normalize_text(cls, raw: Any) -> Any:
        """같은 글이면 같은 입력이 되게: 유니코드 NFC, 줄바꿈 LF (12/3 리뷰, 결과 해시가 흔들리지 않게)."""
        if not isinstance(raw, dict):
            return raw
        newline = chr(10)
        return {k: unicodedata.normalize("NFC", newline.join(v.splitlines())) if isinstance(v, str) else v
                for k, v in raw.items()}

    @classmethod
    def unknown_fields(cls, raw: Mapping[str, Any]) -> list[str]:
        return sorted(str(k) for k in raw if k not in cls.model_fields)



class _Paged(_Input):
    """12/9 빌더 1.6.0: 결과가 6,000자 안으로 줄어 빠진 칸(data.more_sections)을 같은 입력에 section·page 를 더해 나눠 받는다."""

    section: str | None = Field(None, max_length=60, description="같은 입력의 결과에서 따로 받을 칸 이름(기본 응답의 data.more_sections 에 있는 이름)")
    page: int = Field(1, ge=1, le=99, description="section 이 여러 쪽일 때 쪽 번호(1부터)")

class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _RefModel(_Model):
    ref: Ref = Field(alias="$ref")


class _Disclaimed(_Model):
    disclaimer: Literal[DISCLAIMER] = DISCLAIMER  # type: ignore[valid-type]


def _ordered(band: tuple[float, float]) -> tuple[float, float]:
    if band[0] > band[1]:
        raise ValueError("[q25, q75] 순서여야 합니다")
    return band


PctBand = Annotated[tuple[Pct, Pct], AfterValidator(_ordered)]


# ── 응답 봉투 (§2.1) ─────────────────────────────────────────


class ToolError(_Model):
    code: ErrorCode
    message: Text
    retryable: bool = False


# 12/3: 이유를 알려 준다 (다른 업종이나 기준일 뒤의 공고는 스냅샷에 없다)
NOTICE_NOT_FOUND = (
    "이 서버의 동결 스냅샷(AI·데이터·SW 용역 공고, 기준일 meta.as_of)에 없는 공고번호입니다. "
    "다른 업종 공고나 기준일 뒤에 올라온 공고는 다루지 않습니다. search_notices 로 먼저 찾아 보세요."
)


class ToolWarning(_Model):
    code: WarningCode
    message: Text


class Meta(_Model):
    tool: ToolName
    server_version: str
    data_mode: Literal["snapshot", "live"]
    source: Literal["snapshot", "live_api", "fallback_snapshot"]
    snapshot_id: str
    corpus_version: str
    rules_version: str
    ontology_version: str
    as_of: date
    snapshot_notice: str
    result_hash: str | None = Field(None, pattern=r"^sha256:[0-9a-f]{64}$")
    assertion_policy: str | None = None  # Tool 3·4·5 (§2.4)
    # 12/6: 보고서(HWPX) 내려받기 링크. 결과 해시에 넣지 않으려고 data 가 아닌 meta 에 둔다(서명 키가 있는 서버에서만)
    report_url: str | None = None
    # 12/2: 모든 응답에 붙이는 해석 규칙 (빌더 LLM 이 인과·위반·의도로 단정하지 않게)
    interpretation_rule: str = (
        "과거 공고의 관찰된 수치와 과거 사례만 전달한다. 인과관계, 법령 위반, 특혜·의도로 단정하지 않는다. "
        "수치를 말할 때는 표본 수와 기준일(as_of)을 함께 말한다."
    )
    warnings: list[ToolWarning] = Field(default_factory=list)


class Envelope(_Model):
    ok: bool
    data: dict[str, Any] | None
    error: ToolError | None
    meta: Meta

    @model_validator(mode="after")
    def _data_xor_error(self) -> "Envelope":
        if self.ok != (self.data is not None) or self.ok != (self.error is None):
            raise ValueError("ok=true 면 data 만, ok=false 면 error 만 있어야 합니다")
        return self


# ── Tool 1. search_g2b_opportunities ─────────────────────────


class SearchOpportunitiesInput(_Paged):
    keyword: str = Field(
        "", max_length=100,
        description="공고명 검색어. 쉼표=OR, 띄어쓰기=모두 포함(AND). AI·인공지능, ISP·정보화전략계획, 행안부·행정안전부처럼 같은 뜻 낱말과 기관 약칭은 함께 찾는다. "
        "공고번호(예: R25BK01234567, 20240101720-000)를 넣으면 기간·금액 조건 없이 그 공고를 바로 찾는다. agency 나 company 를 넣으면 비워도 된다(그 기관·업체의 공고 전체)",
    )
    stage: Stage = "bid"
    min_budget_krw: Krw | None = None
    max_budget_krw: Krw | None = None
    days_back: int = Field(90, ge=1, le=1100, description="as_of 기준 며칠 전까지 (자료는 2024-01부터, 최대 1100일)")
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0, le=10000, description="앞에서 건너뛸 개수(응답의 next_offset 이 다음 쪽의 시작 값)")
    open_only: bool = Field(False, description="true 면 기준일(as_of)에 아직 마감 전이던 공고만")
    agency: str | None = Field(None, max_length=50, description="기관명 일부로 좁힌다(수요기관·공고기관). 예: 행정안전부, 부산광역시, 청주시")
    region: str | None = Field(None, max_length=20, description="지역으로 좁힌다(기관명 기준, 시·도 약칭 가능). 예: 부산, 경남, 충북. 중앙부처는 지역이 없어 빠진다")
    contract_method: str | None = Field(None, max_length=20, description="계약·낙찰 방법으로 좁힌다. 예: 협상, 제한경쟁, 일반경쟁, 수의, 적격심사")
    reissue_only: bool = Field(False, description="true 면 재공고만")
    company: str | None = Field(None, max_length=50, description="낙찰 업체 이름(일부, (주)·주식회사 무관)으로 좁힌다. 그 업체가 낙찰한 공고만 나온다(경쟁사·직전 수행사 이력)")
    agency_type: Literal["central", "local", "public_corp", "other"] | None = Field(
        None, description="기관 유형으로 좁힌다: central(중앙부처·군·소속기관), local(지자체·교육청), public_corp(공기업·준정부기관), other(기타). 예: 중앙부처 공고만 볼 때 central")

    @model_validator(mode="after")
    def _check(self) -> "SearchOpportunitiesInput":
        # 12/7 꼬리물기 9차: 재공고만 전체에서 보려고 reissue_only 만 넣으면 거절됐다. 좁히는 조건이 하나라도 있으면 받는다
        if (not self.keywords and not (self.agency or "").strip() and not (self.company or "").strip() and not self.agency_type
                and not self.reissue_only and not (self.region or "").strip() and not (self.contract_method or "").strip()
                and self.min_budget_krw is None):
            raise ValueError("keyword, agency, company, agency_type, region, contract_method, reissue_only, min_budget_krw 중 하나는 넣어 주세요")
        lo, hi = self.min_budget_krw, self.max_budget_krw
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("min_budget_krw 가 max_budget_krw 보다 클 수 없습니다")
        return self

    @property
    def keywords(self) -> list[str]:
        return [k.strip() for k in self.keyword.split(",") if k.strip()]


class Opportunity(_RefModel):
    notice_no: Text
    stage: Stage
    title: str
    agency_code: str | None = Field(None, description="수요기관 우선, 없으면 공고기관")
    agency_name: str | None = None
    agency_type: Literal["central", "local", "public_corp", "other"] | None = Field(
        None, description="기관 유형(중앙·지자체·공기업·기타). 기타에는 나라장터를 쓰는 민간·기타 수요기관도 들어간다"
    )
    budget_krw: Krw | None = None
    budget_basis: BudgetBasis | None = None
    notice_date: date | None = Field(None, description="공고일")
    deadline: datetime | None = None
    earlier_notice_nos: list[str] = Field(
        default_factory=list, description="이 공고 앞의 공고(나라장터 이전 공고번호 항목을 따라감). 검색 결과에서는 마지막 공고 하나로 묶는다. "
        "연도·차수가 바뀐 지난 회차(다른 공고번호)는 여기 없고, 공고번호로 물을 때 display_text 의 '앞선 같은 사업 공고'와 notice.past_rounds 에 있다"
    )
    result: Literal["awarded", "failed", "cancelled", "unknown"] | None = Field(
        None, description="개찰 결과(낙찰·유찰·모름). 동결 자료(11/30)에 개찰 기록이 없으면 unknown"
    )
    earlier_results: list[str | None] = Field(
        default_factory=list, description="earlier_notice_nos 각각의 개찰 결과(같은 순서)"
    )
    past_rounds: list[dict[str, Any]] = Field(
        default_factory=list, description="공고번호로 물을 때만: display_text 의 '앞선 같은 사업 공고'(지난 회차·재공고)와 같은 목록"
        "(notice_no, notice_date, result, participants, private_contract, winner_name, same_project, similar_name)"
    )
    winner: str | None = Field(None, description="낙찰 업체(공동수급이면 대표사 등 나라장터 낙찰자). 낙찰 기록이 없으면 없음")
    doc_urls: list[str] = Field(default_factory=list)


class SearchOpportunitiesOutput(_Model):
    count: Count
    items: list[Opportunity]
    total_matched: Count | None = Field(None, description="조건에 맞는 전체 공고 수(재공고는 하나로 묶은 뒤)")
    next_offset: int | None = Field(None, description="더 있으면 다음 쪽 offset, 없으면 null")
    display_text: str | None = Field(None, description="공고 표(코드가 만든 것). 답 맨 위에 그대로 보여 준다")
    note: str | None = Field(None, description="검색어를 넓혀 찾았으면 그 사실(예: 낱말 중 하나라도 들어간 공고)")

    @model_validator(mode="after")
    def _count_matches(self) -> "SearchOpportunitiesOutput":
        if self.count != len(self.items):
            raise ValueError("count 와 items 개수가 다릅니다")
        return self


# ── Tool 2. analyze_bid_market_stats ─────────────────────────


class Period(_Input):
    from_: str = Field(alias="from", pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    to: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")

    @model_validator(mode="after")
    def _order(self) -> "Period":
        if self.from_ > self.to:
            raise ValueError("period.from 이 period.to 보다 늦습니다")
        return self


class MarketStatsInput(_Input):
    """metrics·filters·group_by 는 문자열로 받고 허용 목록은 엔진이 검사한다.

    목록 밖 값은 INVALID_INPUT 이 아니라 OUT_OF_SCOPE 경고여야 하기 때문이다.
    """

    agency_code: str | None = None
    category_keyword: str | None = Field(None, max_length=100)
    lookback_months: int = Field(12, ge=1, le=36)
    metrics: list[str] = Field(default_factory=list)
    filters: dict[str, Any] = Field(default_factory=dict)
    group_by: str | None = None
    ai_sql: str | None = Field(None, description="TOOL_PROFILE=compact 에서만 사용")

    @model_validator(mode="after")
    def _need_one(self) -> "MarketStatsInput":
        if not (self.agency_code or self.category_keyword or self.metrics or self.ai_sql):
            raise ValueError("agency_code 또는 category_keyword 중 하나는 필요합니다")
        return self


class CubeRow(_Model):
    group: str
    value: Stat | None
    n: Count


class Cube(_Model):
    metric: str
    filters_applied: dict[str, Any]
    rows: list[CubeRow] = Field(max_length=24)


class MarketStatsOutput(_Model):
    ref: Ref | None = Field(None, alias="$ref")  # 조립식 전용 호출이면 None
    sample_size: Count
    avg_competitors: Stat | None
    single_bid_ratio_pct: Pct | None
    median_award_rate_pct: Pct | None
    award_rate_iqr: PctBand | None
    failed_ratio_pct: Pct | None = None  # 재공고로 확인한 유찰만 센 하한값 (사업 단위)
    failed_sample_size: Count | None = None  # 유찰률을 계산한 사업 수 (12/2)
    market_health_grade: MarketHealthGrade
    # 지표마다 표본이 다르다. sample_size 는 참가업체 수와 등급에 쓴 낙찰 수다 (12/2)
    rate_sample_size: Count
    private_contracts_excluded: Count
    switched_to_private: Count = Field(
        description="경쟁입찰 공고 뒤에 수의계약으로 낙찰된 사업 수. 등급에는 넣지 않는다"
    )
    switched_to_private_ratio_pct: Pct | None = Field(
        description="유찰률을 계산한 사업(failed_sample_size) 중 수의계약으로 바뀐 비율. 그 수가 없으면 경쟁입찰로 시작한 낙찰 중 비율"
    )
    rates_over_100_excluded: Count
    basis_note: Text
    cube: list[Cube] = Field(default_factory=list)
    ai_query: "QueryOutput | None" = None


# ── Tool 3. audit_rfp_compliance ─────────────────────────────


class _DocTarget(_Input):
    notice_no: str | None = None
    doc_url_or_path: str | None = None
    budget_krw: Krw | None = None
    duration_days: int | None = Field(None, ge=1, le=3650)
    law_regime: LawRegime | None = None

    @model_validator(mode="after")
    def _need_target(self) -> "_DocTarget":
        if not self.notice_no and not self.doc_url_or_path:
            raise ValueError("notice_no 또는 doc_url_or_path 중 하나는 필요합니다")
        return self


class AuditInput(_DocTarget):
    contract_method: ContractMethod = "unknown"


class SourceLoc(_Model):
    """출처 5개 필드 고정. page 는 쪽 정보를 믿을 수 있을 때만 채운다."""

    doc_id: Text
    doc_kind: DocKind
    file_name: str
    page: int | None = Field(ge=1)
    section_label: str


class Citation(_Model):
    chunk_id: Text
    law_name: Text
    article_label: str
    quote: Text
    effective_date: date
    url: str


class AuditedDocument(_RefModel):
    doc_kind: DocKind
    parse_status: ParseStatus
    reason: str | None = None


class Finding(_RefModel):
    rule_id: Text
    category: FindingCategory
    primary_source: SourceLoc
    sources: list[SourceLoc] = Field(min_length=1)
    severity: Severity
    quoted_clause: Text
    guideline_ref: Text
    citations: list[Citation] = Field(min_length=1)
    why_risky: str
    suggested_rewrite: str

    @model_validator(mode="after")
    def _primary_in_sources(self) -> "Finding":
        if self.primary_source not in self.sources:
            raise ValueError("primary_source 는 sources[] 중 하나여야 합니다")
        return self


class NeedsReview(_Model):
    rule_id: Text
    category: FindingCategory
    reason: Text
    quoted_clause: str | None = None
    sources: list[SourceLoc] = Field(default_factory=list)


class ClauseForReview(_Model):
    clause_id: Text
    page: int | None = Field(None, ge=1)
    text: str
    signals: list[str]


class RequirementItem(_Model):
    kind: Literal[
        "experience_amount",
        "experience_count",
        "certification",
        "headcount",
        "region",
        "industry",
    ]
    value: Any
    mandatory: bool | None = None
    sources: list[SourceLoc] = Field(default_factory=list)


class AuditOutput(_RefModel, _Disclaimed):
    audit_id: str = Field(pattern=r"^aud_[0-9a-f]{12}$")
    documents: list[AuditedDocument]
    parsed_pages: Count
    # 확정 판정을 낼 수 있는 규칙이 없으면 점수와 등급을 비운다(0점이 "문제없음"으로 보이지 않게)
    risk_score_0_to_100: Score100 | None
    risk_level: Severity | None
    confirmable_rules: Count | None = None
    score_note: str | None = None
    findings: list[Finding] = Field(default_factory=list)
    needs_review: list[NeedsReview] = Field(default_factory=list)
    clauses_for_review: list[ClauseForReview] = Field(default_factory=list, max_length=20)
    requirements: list[RequirementItem] = Field(default_factory=list)
    parse_warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _level_matches_score(self) -> "AuditOutput":
        score = self.risk_score_0_to_100
        if self.risk_level != (None if score is None else risk_level_from_score(score)):
            raise ValueError("risk_level 이 점수와 맞지 않습니다")
        if score is None and not self.score_note:
            raise ValueError("점수를 비우면 score_note 에 이유가 있어야 합니다")
        # 확정 판정이 있어도 점수를 비울 수 있다: 확정 가능한 규칙이 핵심 범주 3개 미만이면 점수를 내지 않고
        # 확정 판정만 보여 준다(12/2 코디네이터 승인). 이때도 score_note 에 이유가 있어야 한다.
        return self


# ── Tool 4. generate_procurement_brief ───────────────────────


class AiFlagInput(_Input):
    quoted_clause: Text
    concern: Text
    category: FindingCategory | None = None
    chunk_ids: list[str] = Field(default_factory=list)


class CompanyProfile(_Input):
    max_single_contract_krw: Krw | None = None
    cumulative_3y_krw: Krw | None = None
    certifications: list[str] = Field(default_factory=list)
    headcount: Count | None = None
    senior_engineers: Count | None = None
    industry_codes: list[str] = Field(default_factory=list)
    hq_region: str | None = None
    is_sme: bool | None = None


class BriefInput(_DocTarget):
    user_role: Literal["agency", "sme"]
    audit_id: str | None = None
    contract_method: ContractMethod | None = None
    ai_flags: list[AiFlagInput] = Field(default_factory=list)
    assume_revised: bool = False
    company_profile: CompanyProfile | None = None


class AiFlag(_Model):
    label: Literal[AI_FLAG_LABEL] = AI_FLAG_LABEL  # type: ignore[valid-type]
    quoted_clause: Text
    concern: Text
    category: FindingCategory | None = None
    reference_citations: list[Citation] = Field(default_factory=list)


class BriefTrace(_Model):
    notice_no: str | None
    audit_id: str
    market_stats_input: dict[str, Any]


class HealthyProfile(_Model):
    """같은 층에서 경쟁이 잘 된 사업(낙찰, 참가 3곳 이상)의 조건 분포."""

    projects: Count
    median_notice_days: float | None = None
    region_requirement_share: float | None = None
    certification_requirement_share: float | None = None
    experience_amount_requirement_share: float | None = None
    joint_contract_ban_share: float | None = None


class PeerBaseline(_Model):
    """유사 공고의 실제 결과 (12/2 데이터 기반, 법적 판단 아님)."""

    group: str
    projects: Count
    failed_rate: float
    private_switch_rate: float | None = None  # 유찰 뒤 같은 사업이 수의계약으로 넘어간 비율
    avg_participants: float | None = None
    participants_n: Count | None = None  # 참가 수를 센 낙찰 사업 수 (12/6: 사업 수와 다르다)
    median_participants: float | None = None
    healthy: HealthyProfile | None = None
    note: str


class _Brief(_RefModel, _Disclaimed):
    report_url: str | None
    trace: BriefTrace
    ai_flags: list[AiFlag] = Field(default_factory=list)
    peer_baseline: PeerBaseline | None = None


class FailureRiskAssessment(_Model):
    level: Severity | None  # 통계가 없으면 정하지 않는다
    expected_competitors: Stat | None
    drivers: list[str] = Field(default_factory=list)


class ClauseRewrite(_Model):
    rule_id: Text
    category: FindingCategory
    before: str
    after: str
    guideline_ref: Text


class ChecklistItem(_Model):
    item: Text
    status: Literal["PASS", "FAIL", "CHECK"]
    reason: str | None = Field(None, description="왜 그 표시인지 한 줄(코드가 확인한 사실). 위반 판정이 아니다")


class AgencyBrief(_Brief):
    user_role: Literal["agency"] = "agency"
    summary: str
    failure_risk_assessment: FailureRiskAssessment
    before_after_clause_table: list[ClauseRewrite]
    pre_notice_checklist: list[ChecklistItem]
    approval_summary: str
    copy_ready_rewrites: str


class EligibilityItem(_Model):
    requirement: str
    required: Any
    company_value: Any
    status: Literal["MET", "NOT_MET", "UNKNOWN"]
    advice: str


class BidRateReference(_Model):
    band: PctBand | None
    median: Pct | None
    sample_size: Count
    source_scope: Literal["agency", "item"]


class FitSnapshot(_Model):
    # 위험 점수나 경쟁 통계가 없으면 판정하지 않는다(12/2 코디네이터 승인, 0점으로 바꾸지 않음)
    fit_score: Score100 | None
    recommendation: Recommendation | None

    @model_validator(mode="after")
    def _both_or_neither(self) -> "FitSnapshot":
        if (self.fit_score is None) != (self.recommendation is None):
            raise ValueError("fit_score 와 recommendation 은 함께 비우거나 함께 채웁니다")
        return self


class SmeBrief(_Brief):
    """판정 필드는 §2.3 순서(headline → … → pre_spec_opinion_draft)를 지킨다."""

    user_role: Literal["sme"] = "sme"
    headline: Text
    recommendation: Recommendation | None
    fit_score: Score100 | None
    score_note: str | None = None
    eligibility: list[EligibilityItem] = Field(default_factory=list)
    key_proposal_points: list[str]
    risk_warnings: list[str] = Field(default_factory=list)
    bid_rate_reference: BidRateReference
    pre_spec_opinion_draft: str | None = None
    before: FitSnapshot | None = None  # assume_revised=true 일 때만
    after: FitSnapshot | None = None

    @model_validator(mode="after")
    def _before_after_pair(self) -> "SmeBrief":
        if (self.before is None) != (self.after is None):
            raise ValueError("before 와 after 는 함께 있어야 합니다")
        if (self.fit_score is None) != (self.recommendation is None):
            raise ValueError("fit_score 와 recommendation 은 함께 비우거나 함께 채웁니다")
        if self.fit_score is None and not self.score_note:
            raise ValueError("판정을 비우면 score_note 에 이유가 있어야 합니다")
        return self


ProcurementBrief = Annotated[Union[AgencyBrief, SmeBrief], Field(discriminator="user_role")]
ProcurementBriefAdapter: TypeAdapter[AgencyBrief | SmeBrief] = TypeAdapter(ProcurementBrief)


# ── Tool 5. search_procurement_law ───────────────────────────


class LawSearchInput(_Input):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(5, ge=1, le=10)
    source_ids: list[str] = Field(default_factory=list)


class LawResult(_RefModel):
    chunk_id: Text
    law_name: Text
    article_label: str
    text: Text
    effective_date: date
    url: str
    score: Score4


class SupportingResult(_RefModel):
    interp_id: Text
    kind: Literal["precedent", "moleg_interp", "pps_interp", "bai_consult"]
    title: str
    decided_at: date | None
    url: str
    linked_articles: list[str] = Field(default_factory=list)
    label: Literal[INTERP_LABEL] = INTERP_LABEL  # type: ignore[valid-type]


class LawSearchOutput(_Disclaimed):
    results: list[LawResult]
    supporting_results: list[SupportingResult] = Field(default_factory=list, max_length=3)
    no_evidence: bool

    @model_validator(mode="after")
    def _no_evidence_is_empty(self) -> "LawSearchOutput":
        if self.no_evidence != (not self.results):
            raise ValueError("no_evidence 는 results 가 비었을 때만 true 입니다")
        if self.no_evidence and self.supporting_results:
            raise ValueError("no_evidence=true 면 supporting_results 도 비어야 합니다")
        return self


# ── Tool 6. analyze_clause_history ───────────────────────────


class ClauseHistoryInput(_Input):
    mode: Literal["clause", "agency"]
    clause_id: str | None = None
    clause_text: str | None = Field(None, max_length=2000)
    agency_code: str | None = None
    lookback_months: int = Field(12, ge=1, le=36)

    @model_validator(mode="after")
    def _need_target(self) -> "ClauseHistoryInput":
        if self.mode == "clause" and not (self.clause_id or self.clause_text):
            raise ValueError("clause 모드에는 clause_id 또는 clause_text 가 필요합니다")
        if self.mode == "agency" and not self.agency_code:
            raise ValueError("agency 모드에는 agency_code 가 필요합니다")
        return self


class HistoryBaseline(_Model):
    item_group: Literal["ai", "data", "sw"]
    failed_ratio_pct: Pct | None
    avg_participants: Stat | None
    n: Count


class QueryClause(_Model):
    clause_id: str | None = None
    norm_text: str


class HistoryOutcomes(_Model):
    failed: Count
    awarded: Count
    unknown: Count


class HistoryExample(_RefModel):
    notice_no: Text
    title: str
    similarity: Score4
    outcome: Literal["failed", "awarded", "unknown"]


class ClauseHistoryOutput(_Model):
    mode: Literal["clause"] = "clause"
    query_clause: QueryClause
    similar_count: Count
    outcomes: HistoryOutcomes
    avg_participants: Stat | None
    baseline: HistoryBaseline
    examples: list[HistoryExample] = Field(default_factory=list, max_length=5)
    statement: str


class AgencyRef(_RefModel):
    name: str


class AgencyPattern(_Model):
    rule_id: Text
    category: FindingCategory
    notices: Count
    ratio_pct: Pct | None


class AgencyStats(_Model):
    avg_participants: Stat | None
    failed_ratio_pct: Pct | None


class AgencyHistoryOutput(_Model):
    mode: Literal["agency"] = "agency"
    agency: AgencyRef
    notice_count: Count
    patterns: list[AgencyPattern] = Field(default_factory=list, max_length=5)
    agency_stats: AgencyStats
    baseline: HistoryBaseline
    statement: str


# ── Tool 7. get_ontology_object ──────────────────────────────


class OntologyObjectInput(_Input):
    ref: Ref
    links: list[str] = Field(default_factory=list)
    limit: int = Field(10, ge=1, le=50)


class OntologyObject(_RefModel):
    type: Literal[OBJECT_TYPES]  # type: ignore[valid-type]
    properties: dict[str, Any]


class OntologyObjectOutput(_Model):
    object: OntologyObject
    links: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    truncated: dict[str, bool] = Field(default_factory=dict)


# ── Tool 8. run_readonly_query ───────────────────────────────


class QueryInput(_Input):
    sql: str = Field(min_length=1, max_length=5000)
    purpose: str | None = Field(None, max_length=500)


class QueryOutput(_Model):
    label: Literal[AI_QUERY_LABEL] = AI_QUERY_LABEL  # type: ignore[valid-type]
    executed_sql: Text
    row_count: Count
    n: Count | None = None
    rows: list[dict[str, Any]] = Field(max_length=500)

    @model_validator(mode="after")
    def _count_matches(self) -> "QueryOutput":
        if self.row_count != len(self.rows):
            raise ValueError("row_count 와 rows 개수가 다릅니다")
        return self


MarketStatsOutput.model_rebuild()

TOOL_INPUTS: dict[str, type[_Input]] = {
    "search_g2b_opportunities": SearchOpportunitiesInput,
    "analyze_bid_market_stats": MarketStatsInput,
    "audit_rfp_compliance": AuditInput,
    "generate_procurement_brief": BriefInput,
    "search_procurement_law": LawSearchInput,
    "analyze_clause_history": ClauseHistoryInput,
    "get_ontology_object": OntologyObjectInput,
    "run_readonly_query": QueryInput,
}


# 12/2 제출용 도구 4개. 입력 모델은 src/linear_models.py 에 있다(순환 import 를 피하려고 맨 끝에서 불러온다)
from src.linear_models import ActionPackInput, MarketOutlookInput, SpecPrecedentsInput  # noqa: E402

TOOL_INPUTS.update({
    "search_notices": SearchOpportunitiesInput,
    "get_market_outlook": MarketOutlookInput,
    "match_spec_precedents": SpecPrecedentsInput,
    "build_action_pack": ActionPackInput,
})
