"""실제 데이터로 답하는 도구. 아직 연결하지 않은 도구는 NOT_READY 를 돌려준다."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from src import schemas as s
from src.audits import AuditStore
from src.briefs import BriefStore
from src.envelope import Versions, failure, read_input, success
from src.market import MarketStore
from src.history import HistoryTool
from src.market_tool import MarketTool
from src.ontology_tool import OntologyTool
from src.readonly_query import QueryTool
from src.ontology_db import OntologyDB
from src.notices import NoticeSearch
from src.report import ReportBuilder
from src.signing import Signer

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data/snapshots/draft"
GUIDELINES = ROOT / "data/guidelines"
CORPUS = ROOT / "data/legal_sources/corpus/law-2026-12-02c"
PARSED = ROOT / "data/parsed"
SCHEMA = ROOT / "ontology/schema.yaml"
ONTOLOGY = ROOT / "data/ontology/draft"
SAMPLES = ROOT / "data/samples"
NOT_LOADED = "not-loaded"
NOT_READY = s.ToolError(
    code="NOT_READY",
    message=(
        "이 도구는 아직 준비 중이라 검색이나 분석을 하지 않았습니다. "
        "'결과 없음', '근거 없음', '문제없음'이라는 뜻이 아닙니다."
    ),
)

Handler = Callable[[Any], tuple[BaseModel | s.ToolError, list[s.ToolWarning]]]


def with_charts(handler: Any) -> Any:
    """응답에 그림 도구용 chart_data 를 붙인다(12/4 KIM). 오류면 그대로."""
    from src.display import chart_data

    def run(p: Any) -> Any:
        out, warnings = handler(p)
        if isinstance(out, s.ToolError) or not hasattr(out, "chart_data"):
            return out, warnings
        return out.model_copy(update={"chart_data": chart_data(out)}), warnings

    return run


# 결과에 넣는 보고서 파일의 최대 크기(base64 40KB = 30KB). 넘으면 차트를 뺀다(12/9 빌더 1.5.0)
REPORT_FILE_MAX = 30 * 1024

class RealTools:
    def __init__(
        self,
        notices: NoticeSearch,
        audits: AuditStore | None = None,
        market: MarketStore | None = None,
        signer: Signer | None = None,
        ontology: OntologyDB | None = None,
    ) -> None:
        as_of = notices.as_of.isoformat()
        self.versions = Versions(
            server_version="1.0.0",
            snapshot_id=notices.snapshot_id,
            corpus_version=audits.book.corpus_version if audits else NOT_LOADED,
            rules_version=audits.book.version if audits else NOT_LOADED,
            ontology_version=ontology.version if ontology else NOT_LOADED,
            as_of=as_of,
            snapshot_notice=(
                f"심사 재현성을 위해 {as_of} 기준 동결 스냅샷(meta.as_of)에서 조회한 결과입니다."
            ),
        )
        self.handlers: dict[str, Handler] = {
            "search_g2b_opportunities": lambda p: (notices.search(p), []),
            "search_notices": lambda p: (notices.search(p), []),  # 12/2 제출용 이름
        }
        if audits:
            self.handlers["audit_rfp_compliance"] = audits.run
        self.report: ReportBuilder | None = None
        self.signer = signer
        self.linear: Any = None
        history: HistoryTool | None = None
        query: QueryTool | None = None
        if ontology:
            query = QueryTool(ontology.path.parent, ontology.manifest.get("query_db_sha256"))
            self.handlers["run_readonly_query"] = lambda p: query.execute(p.sql)
        if ontology and market:
            market_tool = MarketTool(ontology, market, query)
            self.handlers["analyze_bid_market_stats"] = market_tool.run
            if audits:
                history = HistoryTool(market_tool, audits.book)
                self.handlers["analyze_clause_history"] = history.run
        if audits and market:
            briefs = BriefStore(audits, market, signer, notices.snapshot_id)
            self.handlers["generate_procurement_brief"] = briefs.run
            if signer:
                self.report = ReportBuilder(briefs, signer, self.versions, history)
            if ontology and market:
                # 12/2 제출용 도구 4개 (src/linear.py)
                from src.linear import LinearTools

                linear = LinearTools(audits, market_tool, history, briefs)
                linear.notices = notices  # 사전규격 번호로 경쟁 전망을 볼 때(12/4)
                # 가린 첨부 본문(VM 에만 있음). 없으면 구절 찾기 없이 원문 링크만 안내한다(12/5)
                from src.attach_text import AttachText

                linear.attach_text = AttachText.load(os.environ.get("ATTACH_TEXT_DB"))
                self.linear = linear  # 미리 계산 스크립트가 그림 래퍼 없이 쓴다
                from src.display import attach_key_lines, join, notice_block

                _keep = ("notice_no", "notice_date", "result", "participants", "private_contract", "winner_name", "same_project", "similar_name")
                _info: dict[str, Any] = {}

                def info(no: str) -> Any:
                    if no not in _info:
                        if len(_info) > 64:
                            _info.clear()
                        _info[no] = linear._notice_info(no)
                    return _info[no]

                notices.rounds = lambda no: [{k: r[k] for k in _keep if r.get(k) is not None}
                                             for r in (getattr(info(no), "past_rounds", None) or [])]
                notices.detail = lambda no: join(notice_block(info(no)), attach_key_lines(linear.attach_text, no))
                notices.result_of = lambda no: linear._result(no).get("result")
                notices.winner_of, notices.won_by = linear.winner_of, linear.won_by
                # 12/7 원인 분석: 재공고 이력도 기관 통계·주제 흐름과 같은 사업 키(스냅샷 notice_group)로 묶는다
                notices.set_projects({r["notice_no"].rsplit("-", 1)[0].upper(): r["notice_group"] for r in market_tool.db.rows(
                    "SELECT notice_no, notice_group FROM v_notice WHERE stage = 'bid'")})
                self.handlers["get_market_outlook"] = with_charts(linear.market_outlook)
                self.handlers["match_spec_precedents"] = with_charts(linear.spec_precedents)
                self.handlers["build_action_pack"] = with_charts(linear.action_pack)
            # 12/6 KIM: 행정 서류 초안을 한글 파일로(자료를 바꾸지 않음). 서명 키가 있을 때만 링크를 준다
            from src.draft_file import DraftStore, make

            self.drafts = DraftStore()
            if "build_action_pack" in self.handlers:
                pack = self.handlers["build_action_pack"]

                def with_draft(p: Any, pack: Any = pack, signer: Any = signer) -> Any:
                    """draft_document 가 있으면 분석 없이 초안 한글 파일만 만든다(도구는 4개 그대로, 12/6 KIM)."""
                    if p.draft_document is None:
                        return pack(p)
                    from src.linear_models import ActionPack

                    f = make(p.draft_document, self.drafts, self.draft_url if signer else None,
                             known=(lambda no: notices.lookup(no) is not None) if notices is not None else None)
                    return ActionPack(user_role=p.user_role, notice_no=p.draft_document.notice_no, sample_size=0,
                                      summary="행정 서류 초안 한글 파일(분석 없음)", draft_file=f, display_text=f.display_text), []

                self.handlers["build_action_pack"] = with_draft
            if ontology:
                schema = yaml.safe_load(SCHEMA.read_text(encoding="utf-8"))
                baseline = history._baseline if history else None
                self.handlers["get_ontology_object"] = OntologyTool(ontology, schema, briefs, baseline).run

    @classmethod
    def load(
        cls, snapshot: Path = SNAPSHOT, signer: Signer | None = None, ontology_dir: Path = ONTOLOGY
    ) -> RealTools:
        """첨부 목록이 없으면 Tool 3 은 준비 중으로 둔다. 목록이 있는데 다른 자료와 다르면 실패한다.

        signer 가 없으면 리포트 링크를 만들지 않는다(report_url=null, /report 는 404).
        """
        notices = NoticeSearch.load(snapshot)
        if not (snapshot / "doc_bundles.jsonl").exists():
            return cls(notices)
        audits = AuditStore.load(snapshot, GUIDELINES, CORPUS, PARSED, SAMPLES)
        # 낙찰 통계(Tool 2·4)는 온톨로지 DB 에서 읽는다. DB 가 없으면 두 도구는 준비 중이다
        if not (ontology_dir / "fairbid.duckdb").exists():
            return cls(notices, audits, signer=signer)
        ontology = OntologyDB(ontology_dir)
        return cls(notices, audits, MarketStore.from_db(ontology, notices.as_of), signer, ontology)

    def ready(self, tool: str) -> bool:
        return tool in self.handlers

    def respond(self, tool: str, raw: Mapping[str, Any]) -> tuple[dict[str, Any], float]:
        """(응답 봉투, 0초). 더미 서버의 respond 와 모양을 맞춘다."""
        params, warnings = read_input(tool, raw)
        if isinstance(params, s.ToolError):
            return failure(tool, params, self.versions, warnings), 0.0
        if not self.ready(tool):
            return failure(tool, NOT_READY, self.versions, warnings), 0.0
        result, more = self.handlers[tool](params)
        warnings += more
        if isinstance(result, s.ToolError):
            return failure(tool, result, self.versions, warnings), 0.0
        body = success(tool, result, self.versions, warnings)
        query = self.report_query(tool, params)
        if query and self.signer is not None and (url := self.signer.url(query)):
            body["meta"]["report_url"] = url
        # 12/9 빌더 1.5.0: 링크를 열 수 없는 플랫폼을 위해, 요청하면 보고서 파일 자체를 넣는다(결과 해시도 다시 잰다)
        if getattr(params, "report_file", False) and body["ok"]:
            from src.draft_file import inline
            from src.injection import neutralize
            from src.envelope import result_hash

            from src.hwpx_writer import IMAGES

            status, blob, name = self.report_bytes(query) if query else (404, "", "")
            note = None
            if status == 200 and isinstance(blob, bytes) and len(blob) > REPORT_FILE_MAX:
                token = IMAGES.set(False)  # 차트를 뺀 판(숫자 표는 그대로)
                try:
                    status, blob, name = self.report_bytes(query)
                finally:
                    IMAGES.reset(token)
                note = "결과 크기를 줄이려고 차트 그림을 뺀 판입니다. 같은 숫자는 본문 표에 있습니다."
            if status == 200 and isinstance(blob, bytes):
                f = inline(neutralize(name)[0], blob)
                f.note = note
                body["data"]["report_file"] = f.model_dump(mode="json")
            else:
                body["data"]["report_file"] = None
                body["meta"]["warnings"].append({"code": "REPORT_FILE_UNAVAILABLE", "message": "이 질문(순위·초안 글 등)에는 보고서 파일을 만들지 않습니다. 공고번호나 주제로 물을 때 만듭니다."})
            body["meta"]["result_hash"] = result_hash(body["data"])
        return body, 0.0

    def hwpx_url(self, tool: str, params: Any) -> str | None:
        """보고서(HWPX) 링크. 서명 키와 공개 주소가 있을 때만."""
        query = self.report_query(tool, params)
        return self.signer.url(query) if query and self.signer is not None else None

    def report_query(self, tool: str, params: Any) -> dict[str, str] | None:
        """보고서를 만들 값. 공개 공고(번호)나 주제로 물었을 때만(초안·순위는 없음)."""
        if getattr(self, "linear", None) is None:
            return None
        query: dict[str, str] = {"format": "hwpx", "v": self.versions.snapshot_id}
        # 17차: 기관 순위(rank_by)에 topic 을 함께 넣으면 순위가 아닌 주제 흐름 보고서 링크를 줬다. 순위 응답에는 보고서를 주지 않는다
        if tool == "get_market_outlook" and getattr(params, "rank_by", None):
            return None
        if tool == "get_market_outlook" and getattr(params, "topic", None):
            query |= {"topic": params.topic.strip()}
        elif tool in ("get_market_outlook", "build_action_pack") and getattr(params, "notice_no", None) and not getattr(params, "draft_text", None):
            if params.notice_no.strip().upper().startswith("PS-"):
                return None
            query |= {"notice": params.notice_no.strip(), "role": getattr(params, "user_role", None) or "agency"}
        else:
            return None
        return query

    def draft_url(self, key: str) -> str:
        assert self.signer is not None
        return self.signer.url({"format": "draft", "id": key})

    def draft_file(self, query: Mapping[str, str]) -> tuple[int, bytes | str, str]:
        """(HTTP 상태, 초안 HWPX 바이트 또는 오류 글, 파일 이름)."""
        from src.draft_file import file_name, render

        if self.signer is None or not self.signer.check(query):
            return 403, "링크가 올바르지 않습니다.", ""
        data = self.drafts.get(query.get("id", ""))
        if data is None:
            return 404, "초안 파일이 없거나 보관 기간(7일)이 지났습니다. 초안을 다시 만들어 주세요.", ""
        return 200, render(data), file_name(data)

    def hwpx_report(self, query: Mapping[str, str]) -> tuple[int, bytes | str, str]:
        """(HTTP 상태, HWPX 바이트 또는 오류 글, 파일 이름). 같은 링크면 같은 바이트."""

        if self.signer is None or not self.signer.check(query):
            return 403, "링크가 올바르지 않습니다.", ""
        if query.get("format") == "draft":
            return self.draft_file(query)
        return self.report_bytes(query)

    def report_bytes(self, query: Mapping[str, str]) -> tuple[int, bytes | str, str]:
        """서명 검사 없이 보고서 바이트를 만든다(도구 결과에 파일로 넣을 때, 12/9 빌더 1.5.0)."""
        from src.hwpx_report import notice_report, topic_report
        from src.linear_models import ActionPackInput, MarketOutlookInput, SpecPrecedentsInput

        if query.get("v") != self.versions.snapshot_id:
            return 404, "지금 서버의 자료와 다른 링크입니다.", ""
        if self.linear is None:
            return 404, "보고서를 만들 자료가 없습니다.", ""
        if query.get("topic"):
            out, _ = self.handlers["get_market_outlook"](MarketOutlookInput(topic=query["topic"]))
            if isinstance(out, s.ToolError):
                return 404, out.message, ""
            doc = topic_report(out.model_dump(mode="json"))
            return 200, doc.to_bytes(), f"주릅AI_정책흐름_{out.topic_trend['topic']}.hwpx"
        role, notice = query.get("role"), query.get("notice")
        if role not in ("agency", "sme") or not notice:
            return 404, "링크의 값이 올바르지 않습니다.", ""
        mo, _ = self.handlers["get_market_outlook"](MarketOutlookInput(notice_no=notice))
        ap, _ = self.handlers["build_action_pack"](ActionPackInput(notice_no=notice, user_role=role))
        sp, _ = self.handlers["match_spec_precedents"](SpecPrecedentsInput(notice_no=notice))
        if any(isinstance(x, s.ToolError) for x in (mo, ap)):
            return 404, "공고를 찾지 못했습니다.", ""
        sp_data = {} if isinstance(sp, s.ToolError) else sp.model_dump(mode="json")
        doc = notice_report(role, mo.model_dump(mode="json"), ap.model_dump(mode="json"), sp_data)
        kind = "발주기관검토" if role == "agency" else "입찰참여검토"
        return 200, doc.to_bytes(), f"주릅AI_{kind}_{notice}.hwpx"
