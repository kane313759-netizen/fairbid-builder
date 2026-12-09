"""제출용 도구 4개의 입력·출력 모델 (src/linear.py 가 계산한다). 배포 묶음(더미 서버)에도 들어가므로 schemas 만 쓴다."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, PrivateAttr, field_validator, model_validator

from src import schemas as s

INTERPRETATION_RULE = (
    "과거 공고의 관찰된 수치와 과거 사례만 전달한다. 인과관계, 법령 위반, 특혜·의도로 단정하지 않는다. "
    "수치를 말할 때는 표본 수(sample_size)와 기준일(meta.as_of)을 함께 말한다."
)


# ── 입력 ──


class MarketOutlookInput(s._Input):
    notice_no: str | None = None
    agency_code: str | None = None
    agency_name: str | None = Field(None, max_length=50, description="기관 코드를 모를 때 기관명(예: 행정안전부, 청주시). 하나로 정해지지 않으면 후보를 돌려준다")
    lookback_months: int = Field(12, ge=1, le=36)
    rank_by: Literal["failed_rate", "avg_participants", "conditions"] | None = Field(
        None, description="공고 하나가 아니라 순위를 볼 때(12/4): failed_rate=유찰이 잦은 기관, avg_participants=참가 업체가 많은/적은 기관, "
                          "conditions=조건별로 유찰이 늘거나 준 정도. 이때 notice_no·agency_code 는 쓰지 않는다")
    order: Literal["high", "low"] = Field("high", description="기관 순위에서 high=값이 큰 기관부터, low=작은 기관부터")
    agency_type: Literal["central", "local", "public_corp", "other"] | None = Field(None, description="기관 순위(failed_rate·avg_participants)를 해당 기관 유형으로 좁힌다. conditions 표는 전체 기관 하나라 좁히지 않는다")
    top: int = Field(10, ge=1, le=30, description="기관 순위에서 보여 줄 기관 수")
    # 12/7 꼬리물기 4차: 입찰 기업이 물어도 보고서 링크가 늘 발주자용이었다
    user_role: Literal["agency", "sme"] | None = Field(None, description="묻는 사람: agency=발주기관, sme=입찰 기업. 공고번호로 물을 때 보고서를 이 역할용으로 만든다(없으면 발주기관용)")
    # 12/9 빌더 1.5.0: 플랫폼 안에서는 링크를 열 수 없어 보고서 파일 자체를 돌려준다. 응답이 늘 커지지 않게 요청할 때만
    report_file: bool = Field(False, description="true 면 공고번호·주제 보고서를 한글(HWPX) 파일로 만들어 data.report_file(base64)로 함께 준다")
    topic: str | None = Field(None, max_length=30, description="주제별 공고 흐름을 볼 때(12/6): 생성형 AI, AI, 클라우드, 보안, 데이터, 디지털플랫폼정부, 챗봇 또는 "
                                                          "공고명 낱말(같은 뜻 표기·약어도 함께 찾음). 분기별 공고 수·비중·금액·사전규격 수와 연도별 기관 유형·낙찰 방법·유찰률. "
                                                          "rank_by(failed_rate·avg_participants)와 함께 넣으면 그 주제 공고로 좁힌 기관 순위(예: topic=감리)")

    _blank = field_validator("notice_no", "agency_code", "agency_name", "topic", mode="before")(lambda v: _blank_to_none(v))
    _agency = field_validator("agency_type", mode="before")(lambda v: _agency_type(v))

    @model_validator(mode="after")
    def _need(self) -> "MarketOutlookInput":
        if not self.notice_no and not self.agency_code and not self.agency_name and not self.rank_by and not self.topic:
            raise ValueError("notice_no, agency_code, agency_name, rank_by, topic 중 하나는 필요합니다")
        return self


def _blank_to_none(v):
    """빈 문구("", 공백만)는 넣지 않은 것으로 본다. 공고번호와 함께 오면 공고번호로 답한다(12/3 리뷰)."""
    if isinstance(v, str) and re.fullmatch(r"\s*R\d{2}BD\d{6,}(?:-\d{3})?\s*", v, re.I):
        # 12/8 18차: 공고 응답은 사전규격 번호를 'R26BD00225955'로 적는데, 그대로 넣으면 NOT_FOUND였다(검색 표는 'PS-' 붙인 꼴)
        return "PS-" + v.strip().upper().split("-")[0]
    return None if isinstance(v, str) and not v.strip() else v


# 12/6 KIM 빌더 PDF 시험: 에이전트가 계약 방법·기관 유형을 한글로 넣어 입력 오류가 났고, 빼고 다시 불러 기준선이 '기타'로 잡혔다.
# 한글 이름도 받는다. 알아볼 수 없는 값은 오류 대신 넣지 않은 것으로 본다
_AGENCY_KO = ((r"지자체|지방|광역|특별시|도청|시청|군청|구청|교육청|^[가-힣○△□]{1,6}(?:시|군|구|도)$|local", "local"),
              (r"공공기관|공기업|공사|공단|진흥원|연구원|재단|public", "public_corp"),
              (r"중앙|국가|정부|행정기관|[부처청]$|central", "central"),
              (r"기타|민간|비영리|other", "other"))
_METHOD_KO = ((r"협상|negotiation|nego", "negotiation"),
              (r"최저|적격|낙찰\s*하한|lowest", "lowest_price"))


def _agency_type(v):
    import re

    if not isinstance(v, str) or not v.strip() or v in ("central", "local", "public_corp", "other"):
        return _blank_to_none(v)
    return next((code for rx, code in _AGENCY_KO if re.search(rx, v.strip(), re.I)), None)


def _contract_method(v):
    import re

    if not isinstance(v, str) or not v.strip() or v in ("negotiation", "lowest_price", "unknown"):
        return _blank_to_none(v)
    return next((code for rx, code in _METHOD_KO if re.search(rx, v.strip(), re.I)), None)


class SpecPrecedentsInput(s._Input):
    notice_no: str | None = None
    clause_text: str | None = Field(None, max_length=2000)
    _ignored: list[str] = PrivateAttr(default_factory=list)

    _blank = field_validator("notice_no", "clause_text", mode="before")(_blank_to_none)

    @model_validator(mode="after")
    def _need(self) -> "SpecPrecedentsInput":
        # 대화 앞에서 쓴 공고번호가 문구와 함께 딸려 오면 붙여 넣은 문구를 쓴다(12/3 리뷰, INPUT_IGNORED 경고)
        if self.notice_no and self.clause_text:
            self.notice_no = None
            self._ignored.append("notice_no")
        if not self.notice_no and not self.clause_text:
            raise ValueError("notice_no 또는 clause_text 중 하나가 필요합니다")
        return self


DRAFT_MAX = 20_000


class ActionPackInput(s._Input):
    """공고번호(나라장터에 올라간 공고) 또는 공고 전 초안 본문(draft_text) 중 하나 (12/3 초안 입력 추가)."""

    notice_no: str | None = Field(None, min_length=1)
    draft_text: str | None = Field(None, min_length=1, max_length=DRAFT_MAX,
                                   description="공고 전 초안 본문(공고문·제안요청서 문장을 붙여 넣음). 서버에 저장하지 않는다")
    user_role: Literal["agency", "sme"]
    company_profile: s.CompanyProfile | None = None
    # 초안일 때만 쓴다(공고번호면 공고 정보에서 읽는다). 유사 공고 기준선을 고르는 값이다
    budget_krw: s.Krw | None = Field(None, description="초안의 추정가격(부가세 제외, 원)")
    contract_method: s.ContractMethod | None = Field(None, description="초안의 낙찰방법")
    agency_type: Literal["central", "local", "public_corp", "other"] | None = Field(None, description="발주기관 유형")
    question: str | None = Field(None, max_length=300, description=(
        "공고번호와 함께, 첨부(제안요청서·과업지시서 등)의 세부 내용을 물을 때 그 질문(예: '보안 조건', '과업 범위'). "
        "질문에 맞는 첨부 구절을 몇 개 찾아 attachment_passages 로 준다"))
    # 12/9 빌더 1.5.0: 플랫폼 안에서는 링크를 열 수 없어 보고서 파일 자체를 돌려준다. 응답이 늘 커지지 않게 요청할 때만
    report_file: bool = Field(False, description="true 면 공고번호·주제 보고서를 한글(HWPX) 파일로 만들어 data.report_file(base64)로 함께 준다")
    # 12/6 KIM: 도구는 4개 그대로, 행정 서류 초안 한글 파일은 이 도구의 출력 방식 하나로(넣으면 분석 없이 파일만 만든다)
    draft_document: DraftFileInput | None = Field(None, description=(
        "행정 서류 초안(제안요청서 절, 사전규격 공개 준비, 제출 서류 체크리스트, 제안서 목차·초안, 사전규격 의견서)의 절과 근거. "
        "있으면 분석 대신 그 초안을 보고서 디자인의 한글(HWPX) 파일로 만들어 draft_file.download_url(7일)을 준다"))

    _ignored: list[str] = PrivateAttr(default_factory=list)

    _blank = field_validator("notice_no", "draft_text", "question", mode="before")(_blank_to_none)
    _agency = field_validator("agency_type", mode="before")(lambda v: _agency_type(v))
    _method = field_validator("contract_method", mode="before")(lambda v: _contract_method(v))

    @model_validator(mode="after")
    def _need(self) -> "ActionPackInput":
        if self.draft_document is not None:  # 초안 파일만 만든다(notice_no 는 표지에 쓴다)
            return self
        has_draft = bool(self.draft_text and self.draft_text.strip())
        if not has_draft:
            self.draft_text = None
        # 대화 앞에서 쓴 공고번호가 초안과 함께 딸려 오면 초안을 쓴다(12/3 리뷰, INPUT_IGNORED 경고)
        if self.notice_no and has_draft:
            self.notice_no = None
            self._ignored.append("notice_no")
        if not self.notice_no and not has_draft:
            raise ValueError("notice_no 또는 draft_text 중 하나가 필요합니다")
        # 첨부 구절 찾기는 공고번호일 때만 한다(초안은 사용자가 본문을 이미 가지고 있다)
        if self.question and not self.notice_no:
            self.question = None
            self._ignored.append("question")
        # 공고번호면 예산·낙찰방법·기관 유형은 공고 정보에서 읽으므로 넣은 값은 쓰지 않는다
        if self.notice_no:
            for name in ("budget_krw", "contract_method", "agency_type"):
                if getattr(self, name) is not None:
                    setattr(self, name, None)
                    self._ignored.append(name)
        return self


# ── 출력 ──


class NoticeInfo(s._Model):
    """공고번호로 부르면 함께 돌려주는 공고 기본 정보(동결 공고 목록 그대로, 12/3 써 본 평가)."""

    notice_no: str
    title: str
    agency_name: str | None = None  # 수요기관, 없으면 공고기관
    agency_type: str | None = None  # central·local·public_corp·other(민간·비영리 수요기관 포함)
    notice_agency_name: str | None = None  # 공고를 올린 기관(조달청 대행이면 조달청)
    notice_date: str | None = None
    close_date: str | None = None
    budget_krw: s.Krw | None = None  # 추정가격(부가세 제외)
    contract_method: str | None = None
    reissue_of: str | None = None  # 재공고면 직전 공고번호
    # 첨부: read(읽어서 핵심 항목을 뽑음), not_collected(첨부 주소는 있으나 받지 못함), none(공고에 첨부가 없음)
    attachment_status: Literal["read", "not_collected", "none"] | None = None
    # 개찰 결과(12/4 점검: 몇 곳 들어왔나·낙찰률·유찰됐나·개찰일). unknown = 결과 자료를 찾지 못함(유찰로 세지 않음)
    result: Literal["awarded", "failed", "unknown"] | None = None
    participants: s.Count | None = None
    award_rate_pct: float | None = None
    opened_at: str | None = None
    private_contract: bool | None = None
    winner_name: str | None = None  # 낙찰업체 상호(12/4 KIM: 공개). 대표자·주소·전화·사업자번호는 넣지 않는다
    award_amount_krw: s.Krw | None = None
    final_award_date: str | None = None  # 최종낙찰일(나라장터 fnlSucsfDate)
    bids: list[dict[str, Any]] = Field(default_factory=list)  # 투찰 업체(순위·상호·투찰률·평가 점수, 12/6)
    bids_total: int | None = None  # 투찰 자료가 있는 업체 수(목록은 앞 몇 곳만)
    failed_reason: str | None = None  # 나라장터 개찰결과의 유찰 사유(12/7, 예: ‘단독응찰’(=한 곳만 응찰))
    contract: dict[str, Any] | None = None  # 계약(contracted_as, 12/6): 금액·기간·장기계속·공동수급 구성
    # 공고 원자료 칸(12/4 스냅샷 보강)
    open_date: str | None = None  # 개찰(예정) 일시
    competition: str | None = None  # 계약 방법(일반경쟁·제한경쟁·수의계약)
    notice_kind: str | None = None  # 공고 종류(등록공고·변경공고·취소공고)
    urgent: bool | None = None  # 공고명에 '긴급'이 있음
    award_method: str | None = None  # 낙찰 방법(적격심사제·협상에의한계약 등, 나라장터 항목)
    changes: list[str] = []  # 변경공고 차수 사이에 바뀐 값(공고명·마감·개찰·예산)
    consortium: str | None = None  # 공동수급 방식(공동이행·분담이행 등)
    industry_limited: bool | None = None  # 업종 제한 여부
    participation_limited: bool | None = None  # 참가 제한 여부
    tech_price_ratio: str | None = None  # 기술:가격 비율(공고 원자료)
    lower_limit_rate_pct: float | None = None  # 낙찰하한율
    assigned_budget_krw: s.Krw | None = None  # 배정예산
    detail_url: str | None = None  # 나라장터 공고 상세 주소
    attachment_facts: list[str] = Field(default_factory=list)  # 첨부에서 읽은 핵심(참가자격·기업 규모·평가·인력·과업·기간)
    # 지난 회차(12/6 KIM: 연도만 바뀐 같은 사업의 앞 공고와 결과. 같은 기관·같은 사업명, 연도·차수 표기만 다름)
    past_rounds: list[dict[str, Any]] = Field(default_factory=list)
    # 사전규격→본공고(became)와 그 사전규격에 업체가 낸 의견(received_opinion), 12/6
    pre_spec: dict[str, Any] | None = None
    notice_days: int | None = None  # 공고일부터 입찰 마감까지 날 수


class SignalEvidence(s._Model):
    """조건을 무엇에서 잡았는지. 원문 전체가 아니라 잡힌 낱말과 그 앞뒤 일부다."""

    doc_kind: str  # notice·rfp·sow 등 문서 종류
    matched: str
    excerpt: str


class ConditionBadge(s._Model):
    """데이터로 유찰과의 연관이 확인된 공고 조건. 원인이나 위반이 아니라 관찰된 수치다."""

    key: str
    label: str
    present: bool | None  # None = 이 입력으로는 알 수 없음
    outcome: str
    # 층(금액대·낙찰방법·기관 유형)으로 나누지 않은 단순 비율은 섞여 오해를 낳으므로 내지 않는다(12/2 코디네이터)
    with_n: s.Count
    without_n: s.Count
    risk_diff_pp: float
    ci_pp: tuple[float, float]
    # 유지관리 공고인데 유지관리 사업 안에서만 본 구간이 0을 포함하면 그 사실을 적는다(12/3 리뷰). 아니면 None
    caveat: str | None = None
    # 17차: 조건은 '없음'인데 글에 제품·모델 이름이 있을 때 그 이름과 '없음'으로 센 까닭(현행 장비·동등 이상 문맥 등)
    note: str | None = None
    # 이 공고·글에서 조건을 잡은 근거(12/3 써 본 평가). 조건이 없거나 알 수 없으면 비어 있다
    evidence: list[SignalEvidence] = Field(default_factory=list)


class Precedent(s._Model):
    """비슷한 과거 사전규격 이의 (가린 쟁점 발췌와 가린 기관 답변 요지). 업체·담당자는 가렸다."""

    key: str
    year: str
    types: list[str]
    accepted: Literal["accepted", "rejected", "partial", "unknown"]
    excerpt: str
    reply_gist: str
    score: float
    # 입력(또는 공고 첨부) 문구와 이 사례 글에 함께 나오는 낱말. 고른 이유를 확인하는 용도(12/5)
    matched: list[str] = Field(default_factory=list)


class TypeAcceptance(s._Model):
    type: str
    opinions: s.Count
    decided: s.Count  # 답변 문구로 수용·불수용을 판단할 수 있었던 의견
    accepted_rate: float | None


class FigureValue(s._Model):
    scope: str  # 해당 기관 / 유사 공고 / 전체 경쟁입찰
    value: float | None
    n: s.Count | None = None
    count: s.Count | None = None  # 유찰률일 때 유찰 사업 수(분자). n 이 분모
    median: float | None = None  # 평균 참가 업체 수일 때 중앙값(유사 공고)


class KeyFigure(s._Model):
    """한 지표를 해당 기관·유사 공고·전체와 나란히 (12/3 KIM: 수치와 그래프를 앞에)."""

    metric: str
    label: str
    unit: str
    values: list[FigureValue]


class Grade(s._Model):
    """과거 통계의 5단계 상대 위치(매우 낮음~매우 높음, 표본이 모자라면 판단 불가). 위반 점수나 예측이 아니다."""

    name: str
    level: Literal["매우 낮음", "낮음", "보통", "높음", "매우 높음", "판단 불가"]
    scope: str | None = None
    value: float | None = None
    unit: str = ""
    n: s.Count | None = None
    cutoffs: list[float] = Field(default_factory=list)
    rule: str = ""
    why: Literal["small", "scale", "side", "unknown"] | None = Field(None, description="유사 공고 값으로 매긴 까닭: small(해당 기관 표본 적음), scale(본 공고 금액이 해당 기관 공고와 크게 다름), side(감리·컨설팅 공고), unknown(해당 기관 공고 절반 넘게 결과 모름)")
    agency: dict[str, Any] | None = Field(None, description="유사 공고 값으로 매겼을 때 해당 기관 값·표본·그 값으로 매긴 등급(17차)")


class ChartBar(s._Model):
    label: str
    value: float
    n: s.Count | None = None
    count: s.Count | None = None  # 비율 막대의 분자(예: 유찰 사업 수)


class Chart(s._Model):
    """그림 도구로 그릴 막대 차트 하나(코드가 만든 값). 값을 바꾸지 않고 그대로 그린다."""

    title: str
    unit: str
    bars: list[ChartBar]


CHART_NOTE = "그림(차트) 도구가 있으면 chart_data 를 막대 차트로 그려 display_text 와 함께 보여 준다. 값은 바꾸지 않는다"


class RankRow(s._Model):
    """순위 한 줄: 기관(유찰률·평균 참가 업체 수) 또는 조건(유찰 위험차). 과거 통계의 상대 위치이며 평가가 아니다."""

    rank: int
    name: str
    code: str | None = None
    agency_type: str | None = None
    value: float
    unit: str
    n: s.Count
    level: str | None = None
    ci_pp: tuple[float, float] | None = None
    clear: bool | None = Field(None, description="조건 순위: 95% 구간이 0을 포함하지 않고 Holm 보정 p<0.05")


class WinnerRow(s._Model):
    name: str  # 낙찰업체 상호(공개 정보)
    wins: s.Count
    total_krw: s.Krw | None = None
    side_wins: int | None = None  # 그중 감리·영향평가·컨설팅 공고 낙찰 수(12/7)


class AgencyProfile(s._Model):
    """해당 기관의 과거 낙찰 업체와 금액·낙찰률 분포(12/4 KIM: 경쟁사·예산 분포)."""

    agency_code: str
    notices: s.Count  # 해당 기관의 마지막 차수 공고 수
    result_unknown_pct: float | None = None  # 결과 자료를 찾지 못한 공고 비율(유찰로 세지 않음)
    top_winners: list[WinnerRow] = Field(default_factory=list)
    winners_total: s.Count = 0  # 낙찰 업체가 확인된 낙찰 건수
    budget_quartiles_krw: list[int] = Field(default_factory=list)  # 추정가격 25·50·75% 지점
    award_rate_quartiles_pct: list[float] = Field(default_factory=list)  # 낙찰률 25·50·75% 지점
    award_rate_n: int = 0  # 낙찰률을 센 경쟁입찰 낙찰 수(수의계약 제외)
    period: str = ""  # 센 기간(위 기관 통계와 같음)


class MarketOutlook(s._Model):
    notice_no: str | None = None
    notice: NoticeInfo | None = None
    display_text: str | None = Field(None, description="질문에 맞춘 첫 화면(코드가 만든 표·막대). 답 맨 위에 코드 블록으로 그대로 보여 준다")
    chart_data: list[Chart] = Field(default_factory=list, description=CHART_NOTE)
    grades: list[Grade] = Field(default_factory=list)
    grade_table: str | None = Field(None, description="등급을 한 줄씩(●○ 다섯 칸). 답 맨 위에 그대로 보여 준다")
    summary: str | None = Field(None, description="핵심 수치를 비교한 한 줄(코드가 만든 문장)")
    key_figures: list[KeyFigure] = Field(default_factory=list)
    chart_text: str | None = Field(None, description="key_figures 를 글자 막대로 그린 것. 그대로 보여 준다")
    sample_size: s.Count
    market: s.MarketStatsOutput | None = None
    peer_baseline: s.PeerBaseline | None = None
    agency_profile: AgencyProfile | None = None
    ranking: list[RankRow] = Field(default_factory=list, description="rank_by 로 물었을 때의 순위")
    ranking_rule: str | None = None
    topic_trend: dict[str, Any] | None = Field(None, description="topic 으로 물었을 때 분기별·연도별 공고 흐름(공고명 기준 집계)")
    notes: list[str] = Field(default_factory=list)
    interpretation_rule: str = INTERPRETATION_RULE


class SpecPrecedents(s._Model):
    notice_no: str | None = None
    notice: NoticeInfo | None = None
    display_text: str | None = Field(None, description="질문에 맞춘 첫 화면(코드가 만든 표·막대). 답 맨 위에 코드 블록으로 그대로 보여 준다")
    chart_data: list[Chart] = Field(default_factory=list, description=CHART_NOTE)
    sample_size: s.Count
    condition_badges: list[ConditionBadge] = Field(default_factory=list)
    related_conditions: list[RankRow] = Field(default_factory=list, description="붙여 넣은 글에 나온 조건의 전체 통계(조건별 유찰 차이)")
    clause_history: s.ClauseHistoryOutput | None = None
    precedents: list[Precedent] = Field(default_factory=list)
    precedent_types: list[TypeAcceptance] = Field(default_factory=list)
    precedents_note: str | None = None
    pasted_note: str | None = None  # 붙여 넣은 문구에서 짚은 조건(예: 특정 제품명, 12/5)
    # 12/6 기획서 대조: 공고번호로 물었을 때 비슷한 이의와 비교한 공고문 문구가 화면에 없었다(사용법 4번 '공고문 속 문구')
    notice_quotes: list[dict[str, str]] = Field(default_factory=list, description="비슷한 이의 사례와 같은 낱말이 나온 공고 첨부 문구(문서 종류, 문구)")
    interpretation_rule: str = INTERPRETATION_RULE


class ContractRule(s._Model):
    """법령 원문으로 확인한 계약 방법 규칙 한 줄(data/guidelines/procurement_rules.json)."""

    id: str
    text: str
    cite: str  # 법령 조문 (시행일)
    quote: str  # 원문 인용(그대로)


class SimilarContracts(s._Model):
    """유사 공고의 실제 계약방법 분포(동결 공고 목록)."""

    n: s.Count
    scope: str
    methods: list[tuple[str, int]] = Field(default_factory=list)
    median_krw: s.Krw | None = None


class AttachPassage(s._Model):
    """첨부 본문에서 질문에 맞게 찾은 구절(연락처·담당자 이름은 가림, 12/5 KIM)."""

    doc_kind: str
    doc_label: str
    file_name: str
    text: str


class ActionPack(s._Disclaimed):
    user_role: Literal["agency", "sme"]
    notice_no: str | None = None  # 초안이면 None
    notice: NoticeInfo | None = None
    display_text: str | None = Field(None, description="질문에 맞춘 첫 화면(코드가 만든 표·막대). 답 맨 위에 코드 블록으로 그대로 보여 준다")
    agency_record: dict[str, Any] | None = None  # 해당 기관 기록: 유찰률·평균 참가·자주 낙찰한 업체(12/6)
    chart_data: list[Chart] = Field(default_factory=list, description=CHART_NOTE)
    sample_size: s.Count
    summary: str
    draft_file: DraftFile | None = None  # draft_document 를 넣었을 때만(12/6)
    judgment_materials: list[str] = Field(default_factory=list)
    questions_to_raise: list[str] = Field(default_factory=list)  # 사전규격 의견·질의로 물어볼 점
    competition: s.PeerBaseline | None = None
    condition_badges: list[ConditionBadge] = Field(default_factory=list)
    related_conditions: list[RankRow] = Field(default_factory=list, description="붙여 넣은 글에 나온 조건의 전체 통계(조건별 유찰 차이)")
    eligibility: list[s.EligibilityItem] = Field(default_factory=list)
    clause_rewrites: list[s.ClauseRewrite] = Field(default_factory=list)
    review_candidates: list[dict[str, Any]] = Field(default_factory=list)  # 조항→위험 규칙 검토 후보(정확도 표시, 12/6)
    checklist: list[s.ChecklistItem] = Field(default_factory=list)
    # 초안일 때: 초안 조항과 비슷한 과거 사전규격 이의 (공고번호면 match_spec_precedents 로 본다)
    precedents: list[Precedent] = Field(default_factory=list)
    precedent_types: list[TypeAcceptance] = Field(default_factory=list)
    report_url: str | None = None
    contract_guide: list[ContractRule] = Field(default_factory=list, description="금액·기관에 맞는 계약 방법 규칙(법령 조문·시행일)")
    similar_contracts: SimilarContracts | None = None
    attachment_passages: list[AttachPassage] = Field(default_factory=list, description="question 에 맞게 첨부 본문에서 찾은 구절(연락처·이름 가림)")
    attachment_note: str | None = None
    # 붙여 넣은 초안에서 참여 업체를 줄일 수 있는 조건(블라인드 시험: 통계 차이가 작다고 이 점을 빼먹음). 위반 판정이 아니다
    narrowing_notes: list[str] = Field(default_factory=list)
    # 초안의 기술:가격 비율을 최근 12개월 공고 분포와 비교(블라인드 시험 Q04)
    ratio_compare: str | None = None
    # 초안 주제에 맞는 다른 공고의 실제 조항(VM 첨부 본문에서 미리 고른 것, 블라인드 시험 Q31·Q57)
    clause_examples: list[dict[str, str]] = Field(default_factory=list)
    interpretation_rule: str = INTERPRETATION_RULE


# ── 행정 서류 초안 한글 파일 (12/6 KIM: 발주자·기업의 행정 소요를 줄이는 초안을 HWPX로도) ──

DRAFT_KINDS = {"rfp_section": "제안요청서 초안", "prespec_notice": "사전규격 공개 준비", "checklist": "제출 서류 체크리스트",
               "proposal_outline": "제안서 목차·초안", "prespec_opinion": "사전규격 의견서 초안", "other": "행정 서류 초안"}


class DraftSection(s._Input):
    heading: str = Field(..., min_length=1, max_length=80, description="절 제목(예: 8. 보안 요구사항)")
    body: str = Field(..., min_length=1, max_length=4000,
                      description="절 본문. 줄마다 한 문단, '- '로 시작하면 목록, '### '는 소제목, **굵게**, '|칸|칸|' 줄은 표. 채울 곳은 〔 〕")


class DraftFileInput(s._Input):
    kind: Literal["rfp_section", "prespec_notice", "checklist", "proposal_outline", "prespec_opinion", "other"] = Field(
        ..., description="초안 종류: rfp_section=제안요청서 절, prespec_notice=사전규격 공개 준비, checklist=제출 서류 체크리스트, "
                         "proposal_outline=제안서 목차·초안, prespec_opinion=사전규격 의견서, other=그 밖의 행정 서류")
    title: str = Field(..., min_length=1, max_length=80, description="문서 제목(예: 전기요금 구좌분석 AI 에이전트 구축 사업 제안요청서(보안 요구사항))")
    sections: list[DraftSection] = Field(..., min_length=1, max_length=15)
    sources: list[str] = Field(default_factory=list, max_length=15,
                               description="초안에 쓴 숫자·사례의 근거(주릅AI 도구 응답의 값이나 공고번호). 한 줄에 하나")
    notice_no: str | None = Field(None, max_length=40, description="관련 공고번호(있으면 표지에 적는다)")

    @model_validator(mode="after")
    def _total(self) -> DraftFileInput:
        total = sum(len(x.body) for x in self.sections)
        if total > 20000:
            raise ValueError(f"본문이 너무 깁니다({total}자). 2만 자 안으로 나눠 주세요")
        return self


class InlineFile(s._Model):
    """결과에 넣는 파일 자체(12/9 빌더 1.5.0). data_base64 를 풀면 bytes 크기이고 sha256 이 같다."""

    file_name: str
    mime: str = "application/hwp+zip"
    bytes: int
    sha256: str
    data_base64: str
    note: str | None = None


class DraftFile(s._Model):
    kind: str
    title: str
    download_url: str | None = Field(None, description="한글(HWPX) 파일 링크(PUBLIC_BASE_URL 이 있는 서버만). 7일 동안 열 수 있다")
    file: InlineFile | None = Field(None, description="한글(HWPX) 파일 자체(base64)")
    file_name: str
    sections: int
    chars: int
    masked: int = Field(0, description="파일에 넣기 전에 가린 연락처·번호 모양 글자 수")
    display_text: str | None = None
    note: str = ("Claude가 쓴 초안이며 검증된 자료가 아닙니다. 숫자·사례는 sources 의 주릅AI 응답과 대조하고, "
                 "〔 〕 칸을 채운 뒤 기관 서식에 붙여 쓰세요.")


ActionPackInput.model_rebuild()
ActionPack.model_rebuild()
