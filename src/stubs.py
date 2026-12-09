"""12/4 빌더 연결 시험용 더미 응답 (SPEC §16.7). 실제 진단이나 통계가 아니다.

- 입력과 출력은 schemas.py 의 최종 형식을 그대로 쓴다. 입력 형식을 바꾸지 않으려고
  시험 옵션은 문자열 값에 표시로 넣는다: "#delay3" 은 3초 뒤 응답, "#size40" 은 40KB 응답.
  둘 다 넣을 수 있고, 표시를 뺀 뒤 입력을 검사한다.
- 더미라는 것이 보이도록 제목과 문장 앞에 MARK 를 붙이고 meta.snapshot_notice 에도 적는다.
- 공고번호, 기관, 법령, 조문은 모두 지어낸 것이다. 실제 공고나 법령 이름을 쓰지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

from src import schemas as s
from src.envelope import Versions, canonical, failure, read_input, success

MARK = "[시험용 더미]"
DELAY_FLAG, DELAY_SECONDS = "#delay3", 3.0
SIZE_FLAG, SIZE_BYTES = "#size40", 40 * 1024
VERSIONS = Versions(
    server_version="0.1.0-stub",
    snapshot_id="stub",
    corpus_version="stub",
    rules_version="stub",
    ontology_version="stub",
    as_of="2026-01-01",
    snapshot_notice=f"{MARK} 빌더 연결 시험용 응답이며 실제 공고, 법령, 통계가 아닙니다.",
)

NOTICE = "STUB0000000001-000"
DOC = "stubdoc"
AUDIT_ID = "aud_000000000000"
URL = "https://example.com/stub"
LOC = {
    "doc_id": DOC,
    "doc_kind": "rfp",
    "file_name": "더미.pdf",
    "page": 1,
    "section_label": f"{MARK} 1. 더미",
}
CITATION = {
    "chunk_id": "STUB:1:1",
    "law_name": f"{MARK} 더미 법령",
    "article_label": "더미 조문",
    "quote": f"{MARK} 더미 조문 문장",
    "effective_date": "2026-01-01",
    "url": URL,
}
BASELINE = {"item_group": "sw", "failed_ratio_pct": None, "avg_participants": None, "n": 0}


def _search(p: s.SearchOpportunitiesInput, pad: str) -> BaseModel:
    item = {
        "$ref": f"Notice:{NOTICE}",
        "notice_no": NOTICE,
        "stage": p.stage,
        "title": f"{MARK} 더미 공고{pad}",
        "agency_code": "STUB",
        "agency_name": f"{MARK} 더미 기관",
        "budget_krw": 100_000_000,
        "budget_basis": "presumed_price",
        "deadline": "2026-01-15T10:00:00",
        "doc_urls": [URL],
    }
    return s.SearchOpportunitiesOutput.model_validate({"count": 1, "items": [item]})


def _stats(p: s.MarketStatsInput, pad: str) -> BaseModel:
    cube = {
        "metric": "avg_competitors",
        "filters_applied": {"note": f"{MARK}{pad}"},
        "rows": [{"group": f"{MARK} 전체", "value": None, "n": 0}],
    }
    return s.MarketStatsOutput.model_validate(
        {
            "$ref": "ItemGroup:sw",
            "sample_size": 0,
            "avg_competitors": None,
            "single_bid_ratio_pct": None,
            "median_award_rate_pct": None,
            "award_rate_iqr": None,
            "market_health_grade": "LOW_PARTICIPATION",
            "rate_sample_size": 0,
            "private_contracts_excluded": 0,
            "switched_to_private": 0,
            "switched_to_private_ratio_pct": None,
            "rates_over_100_excluded": 0,
            "basis_note": f"{MARK} 실제 통계가 아닙니다.",
            "cube": [cube],
        }
    )


def _audit(p: s.AuditInput, pad: str) -> BaseModel:
    finding = {
        "$ref": f"Finding:{AUDIT_ID}:{DOC}:1:STUB-01",
        "rule_id": "STUB-01",
        "category": "AMBIGUOUS_EVALUATION",
        "primary_source": LOC,
        "sources": [LOC],
        "severity": "MEDIUM",
        "quoted_clause": f"{MARK} 더미 문구",
        "guideline_ref": "STUB-01",
        "citations": [CITATION],
        "why_risky": f"{MARK} 실제 진단이 아니다.",
        "suggested_rewrite": f"{MARK} 더미 수정 문구",
    }
    review = {
        "rule_id": "STUB-02",
        "category": "EXCESSIVE_QUALIFICATION",
        "reason": f"{MARK} 확인 필요 예시(점수에 넣지 않음)",
        "quoted_clause": f"{MARK} 더미 문구",
        "sources": [LOC],
    }
    clause = {
        "clause_id": f"{DOC}:2",
        "page": 1,
        "text": f"{MARK} 더미 조항{pad}",
        "signals": ["더미"],
    }
    return s.AuditOutput.model_validate(
        {
            "$ref": f"Audit:{AUDIT_ID}",
            "audit_id": AUDIT_ID,
            "documents": [
                {"$ref": f"Document:{DOC}", "doc_kind": "rfp", "parse_status": "full"}
            ],
            "parsed_pages": 1,
            "risk_score_0_to_100": 15,
            "risk_level": "LOW",
            "findings": [finding],
            "needs_review": [review],
            "clauses_for_review": [clause],
        }
    )


def _brief(p: s.BriefInput, pad: str) -> BaseModel:
    common = {
        "$ref": f"Brief:stub-{p.user_role}",
        "user_role": p.user_role,
        "report_url": None,
        "trace": {"notice_no": p.notice_no, "audit_id": AUDIT_ID, "market_stats_input": {}},
    }
    if p.user_role == "agency":
        role: dict[str, Any] = {
            "summary": f"{MARK} 더미 요약{pad}",
            "failure_risk_assessment": {"level": "LOW", "expected_competitors": None},
            "before_after_clause_table": [
                {
                    "rule_id": "STUB-01",
                    "category": "AMBIGUOUS_EVALUATION",
                    "before": f"{MARK} 수정 전",
                    "after": f"{MARK} 수정 후",
                    "guideline_ref": "STUB-01",
                }
            ],
            "pre_notice_checklist": [{"item": f"{MARK} 더미 항목", "status": "CHECK"}],
            "approval_summary": f"{MARK} 더미 결재 요약",
            "copy_ready_rewrites": f"{MARK} 더미 수정 문구",
        }
    else:
        # 실제 판정으로 오해하지 않도록 GO·NO_GO 대신 CONDITIONAL_GO 로 고정한다
        fit = {"fit_score": 50, "recommendation": "CONDITIONAL_GO"}
        role = {
            "headline": f"{MARK} 실제 판정이 아닙니다{pad}",
            **fit,
            "key_proposal_points": [f"{MARK} 더미 항목"],
            "risk_warnings": [f"{MARK} 더미 경고"],
            "bid_rate_reference": {
                "band": None,
                "median": None,
                "sample_size": 0,
                "source_scope": "item",
            },
        }
        if p.assume_revised:
            role |= {"before": fit, "after": fit}
    return s.ProcurementBriefAdapter.validate_python({**common, **role})


def _law(p: s.LawSearchInput, pad: str) -> BaseModel:
    result = {
        "$ref": "LawArticle:STUB:1:1",
        "chunk_id": "STUB:1:1",
        "law_name": f"{MARK} 더미 법령",
        "article_label": "더미 조문",
        "text": f"{MARK} 더미 조문 문장{pad}",
        "effective_date": "2026-01-01",
        "url": URL,
        "score": 1.0,
    }
    return s.LawSearchOutput.model_validate({"results": [result], "no_evidence": False})


def _history(p: s.ClauseHistoryInput, pad: str) -> BaseModel:
    statement = f"{MARK} 실제 이력이 아닙니다{pad}"
    if p.mode == "agency":
        return s.AgencyHistoryOutput.model_validate(
            {
                "agency": {"$ref": "Agency:STUB", "name": f"{MARK} 더미 기관"},
                "notice_count": 0,
                "agency_stats": {"avg_participants": None, "failed_ratio_pct": None},
                "baseline": BASELINE,
                "statement": statement,
            }
        )
    return s.ClauseHistoryOutput.model_validate(
        {
            "query_clause": {"clause_id": p.clause_id, "norm_text": f"{MARK} 더미 문구"},
            "similar_count": 0,
            "outcomes": {"failed": 0, "awarded": 0, "unknown": 0},
            "avg_participants": None,
            "baseline": BASELINE,
            "statement": statement,
        }
    )


def _object(p: s.OntologyObjectInput, pad: str) -> BaseModel:
    return s.OntologyObjectOutput.model_validate(
        {
            "object": {
                "$ref": p.ref,
                "type": s.parse_ref(p.ref)[0],
                "properties": {"note": f"{MARK} 더미 객체{pad}"},
            },
            "links": {},
            "truncated": {},
        }
    )


def _query(p: s.QueryInput, pad: str) -> BaseModel:
    # 받은 SQL 은 실행하지 않는다
    return s.QueryOutput.model_validate(
        {
            "executed_sql": f"{MARK} 실행하지 않음",
            "row_count": 1,
            "rows": [{"note": f"{MARK} 더미 행{pad}"}],
        }
    )


def _linear(kind: str, params: Any, pad: str) -> BaseModel:
    from src import linear_models as linear

    note = f"{MARK}{pad}"
    if kind == "market":
        return linear.MarketOutlook(notice_no=getattr(params, "notice_no", None), sample_size=0, notes=[note])
    if kind == "spec":
        return linear.SpecPrecedents(notice_no=params.notice_no, sample_size=0, precedents_note=note)
    return linear.ActionPack(user_role=params.user_role, notice_no=params.notice_no, sample_size=0, summary=note)


HANDLERS: dict[str, Callable[[Any, str], BaseModel]] = {
    "search_g2b_opportunities": _search,
    "analyze_bid_market_stats": _stats,
    "audit_rfp_compliance": _audit,
    "generate_procurement_brief": _brief,
    "search_procurement_law": _law,
    "analyze_clause_history": _history,
    "get_ontology_object": _object,
    "run_readonly_query": _query,
    "search_notices": _search,
    "get_market_outlook": lambda p, pad: _linear("market", p, pad),
    "match_spec_precedents": lambda p, pad: _linear("spec", p, pad),
    "build_action_pack": lambda p, pad: _linear("pack", p, pad),
}
WARNINGS: dict[str, s.ToolWarning] = {
    "analyze_bid_market_stats": s.ToolWarning(code="LOW_SAMPLE", message=f"{MARK} 표본 0건"),
    "analyze_clause_history": s.ToolWarning(code="LOW_SAMPLE", message=f"{MARK} 표본 0건"),
    "run_readonly_query": s.ToolWarning(code="AI_QUERY_UNVERIFIED", message=s.AI_QUERY_LABEL),
}


def take_flags(raw: Mapping[str, Any]) -> tuple[dict[str, Any], float, int]:
    """(시험 표시를 뺀 입력, 기다릴 시간(초), 응답 크기). 맨 바깥의 문자열 값만 본다."""
    delay, size, clean = 0.0, 0, {}
    for key, value in raw.items():
        if isinstance(value, str):
            if DELAY_FLAG in value:
                delay = DELAY_SECONDS
            if SIZE_FLAG in value:
                size = SIZE_BYTES
            value = value.replace(DELAY_FLAG, "").replace(SIZE_FLAG, "").strip()
        clean[key] = value
    return clean, delay, size


def respond(tool: str, raw: Mapping[str, Any]) -> tuple[dict[str, Any], float]:
    """(응답, 서버가 기다릴 시간(초)). 기다리는 일은 서버가 하므로 이 함수는 결정적이다."""
    clean, delay, size = take_flags(raw)
    params, warnings = read_input(tool, clean)
    if isinstance(params, s.ToolError):
        return failure(tool, params, VERSIONS, warnings), delay
    if tool in WARNINGS:
        warnings.append(WARNINGS[tool])
    body = success(tool, HANDLERS[tool](params, ""), VERSIONS, warnings)
    # 12/9: 채운 글이 quoted_source(300자까지)에도 옮겨질 수 있어 크기가 맞을 때까지 몇 번 다시 잰다
    pad = 0
    for _ in range(4):
        missing = size - len(canonical(body))
        if missing == 0 or size == 0 or (pad == 0 and missing < 0):
            break
        pad = max(pad + missing, 0)
        body = success(tool, HANDLERS[tool](params, "x" * pad), VERSIONS, warnings)
    return body, delay
