"""공유용 HTML 리포트 (SPEC §10, §11.4, §16.6). 링크의 값으로 매번 같은 리포트를 다시 만든다.

- 서명이 없거나 틀리면 403, 지금 스냅샷이 아닌 링크는 404 다. 공개 공고만 만든다(초안은 링크가 없다).
- 모든 글은 escape 한다. 외부 스크립트와 글꼴은 쓰지 않는다. 차트는 src/charts.py 의 인라인 SVG 다.
- 회사 정보(company_profile)는 링크에 넣지 않으므로 맞춤 판정은 리포트에 없다.
- 심각도 HIGH 확정 판정이 있으면 기관명을 가린다(12/2 KIM 결정: 심각한 사안이 아니면 공개).
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import Any

from src import schemas as s
from src.briefs import BriefStore, Composed
from src.charts import participants_chart, pct_chart, rate_chart
from src.envelope import Versions, result_hash
from src.history import CAUSE_NOTE, HistoryTool
from src.signing import Signer

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
KIND_LABEL = {"notice": "공고문", "rfp": "제안요청서", "sow": "과업지시서", "eval_criteria": "평가기준",
              "special_terms": "특수조건", "other": "기타 문서"}  # fmt: skip
HIDDEN_AGENCY = "(기관명 비공개: 심각도 HIGH 확정 판정이 있어 가렸습니다)"
LAW_URL = "https://www.law.go.kr/"
STYLE = """
body{font-family:sans-serif;max-width:820px;margin:24px auto;padding:0 16px;color:#222;line-height:1.55}
h1{font-size:22px}h2{font-size:18px;border-bottom:1px solid #ccc;padding-bottom:4px;margin-top:28px}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border:1px solid #ccc;padding:4px 6px;
vertical-align:top;text-align:left}.badge{font-size:12px;background:#f3f3f3;padding:8px;border:1px solid #ddd}
.note{color:#555;font-size:13px}.warn{background:#fff4e5;border-left:4px solid #c8553d;padding:6px 10px}
mark{background:#ffe08a}details{margin:6px 0;border:1px solid #ddd;padding:6px}summary{cursor:pointer}
.chart-empty{color:#555}pre{white-space:pre-wrap;font-family:inherit}
@media print{details{border:none}summary{list-style:none}.noprint{display:none}}
@page{size:A4;margin:14mm}
"""


def _e(value: Any) -> str:
    return escape("" if value is None else str(value))


def _table(head: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return '<p class="note">(없음)</p>'
    out = ["<table><tr>", *[f"<th>{_e(h)}</th>" for h in head], "</tr>"]
    for row in rows:
        out += ["<tr>", *[f"<td>{_e(c)}</td>" for c in row], "</tr>"]
    out.append("</table>")
    return "".join(out)


def _highlight(text: str, quote: str) -> str:
    i = text.find(quote) if quote else -1
    if i < 0:
        return _e(text)
    return f"{_e(text[:i])}<mark>{_e(quote)}</mark>{_e(text[i + len(quote):])}"


def _link(url: str, label: str) -> str:
    if not url.startswith(LAW_URL):
        return _e(label)
    return f'<a href="{_e(url)}" rel="noreferrer noopener">{_e(label)}</a>'


class ReportBuilder:
    def __init__(
        self, briefs: BriefStore, signer: Signer, versions: Versions, history: HistoryTool | None = None
    ) -> None:
        self.briefs, self.signer, self.versions, self.history = briefs, signer, versions, history

    def render(self, query: Mapping[str, str]) -> tuple[int, str]:
        """(HTTP 상태, HTML)."""
        if not self.signer.check(query):
            return 403, self._page("리포트를 열 수 없음", "<p>링크가 올바르지 않습니다.</p>")
        if query.get("v") != self.versions.snapshot_id:
            return 404, self._page("리포트를 열 수 없음", "<p>지금 서버의 스냅샷과 다른 링크입니다.</p>")
        role, fmt = query.get("role"), query.get("format")
        revised = query.get("revised", "0")
        if role not in ("agency", "sme") or revised not in ("0", "1") or fmt not in (None, "approval"):
            return 404, self._page("리포트를 열 수 없음", "<p>링크의 값이 올바르지 않습니다.</p>")
        params = s.BriefInput(user_role=role, notice_no=query.get("notice"), assume_revised=revised == "1")
        composed, _ = self.briefs.compose(params)
        if isinstance(composed, s.ToolError):
            return 404, self._page("리포트를 열 수 없음", f"<p>{_e(composed.message)}</p>")
        if fmt == "approval":
            if role != "agency":
                return 404, self._page("리포트를 열 수 없음", "<p>결재용 요약은 발주기관용만 있습니다.</p>")
            return 200, self._approval(composed)
        return 200, self._full(composed)

    # ── 부분 ──

    def _page(self, title: str, body: str) -> str:
        return (
            f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f"<style>{STYLE}</style></head><body>{body}</body></html>"
        )

    def _badge(self, composed: Composed) -> str:
        data = composed.brief.model_dump(mode="json", by_alias=True)
        v = self.versions
        return (
            f'<div class="badge">스냅샷 {_e(v.snapshot_id)} · 규칙 {_e(v.rules_version)} · '
            f"법령 코퍼스 {_e(v.corpus_version)} · 온톨로지 {_e(v.ontology_version)} · manifest_status: VERIFIED · "
            f"result_hash {_e(result_hash(data))}<br>{_e(v.snapshot_notice)}</div>"
        )

    def _header(self, composed: Composed) -> str:
        record = composed.prepared.record or {}
        agency = record.get("dminsttNm") or record.get("ntceInsttNm") or ""
        if any(f.severity == "HIGH" for f in composed.audit.findings):
            agency = HIDDEN_AGENCY
        notice = composed.brief.trace.notice_no
        return (
            f"<h1>{_e(composed.prepared.ctx.title)}</h1>"
            f"<p>공고번호 {_e(notice)} · 수요기관 {_e(agency)}</p>{self._badge(composed)}"
        )

    def _verdict(self, composed: Composed) -> str:
        brief = composed.brief
        if isinstance(brief, s.AgencyBrief):
            risk = brief.failure_risk_assessment
            out = [f"<h2>요약</h2><p>{_e(brief.summary)}</p>",
                   f"<p>유찰·경쟁 위험 등급: {_e(risk.level or '정하지 않음(통계 없음)')}</p><ul>",
                   *[f"<li>{_e(d)}</li>" for d in risk.drivers], "</ul>",
                   "<h2>공고 전 점검표</h2>",
                   _table(["항목", "결과"], [[c.item, c.status] for c in brief.pre_notice_checklist]),
                   '<p class="note">PASS 는 검증을 마친 규칙에 걸린 것이 없다는 뜻입니다. '
                   "CHECK 는 확인이 필요하다는 뜻이며 문제가 있다는 뜻이 아닙니다.</p>"]  # fmt: skip
            return "".join(out)
        out = [f'<h2>판정</h2><p class="warn">{_e(brief.headline)}</p>']
        if brief.score_note and brief.score_note not in brief.headline:
            out.append(f'<p class="note">{_e(brief.score_note)}</p>')
        if brief.before is not None and brief.after is not None:
            rows = [[name, snap.fit_score if snap.fit_score is not None else "판정 안 함",
                     snap.recommendation or "판정 안 함"]
                    for name, snap in (("수정 전", brief.before), ("수정안 반영 가정", brief.after))]  # fmt: skip
            out.append(_table(["", "적합도", "권고"], rows))
        out += ["<ul>", *[f"<li>{_e(w)}</li>" for w in brief.risk_warnings], "</ul>"]
        return "".join(out)

    def _findings(self, composed: Composed) -> str:
        audit = composed.audit
        out = ["<h2>위험 문구</h2>"]
        if audit.score_note:
            out.append(f'<p class="note">{_e(audit.score_note)}</p>')
        if not audit.findings:
            out.append('<p class="note">확정 판정이 없습니다. 문제없음이라는 뜻이 아닙니다.</p>')
        chunks = self.briefs.audits.book.chunks
        for f in audit.findings:
            src = f.primary_source
            place = f"{src.file_name} · {src.section_label}" + (f" · {src.page}쪽" if src.page else "")
            laws = []
            for c in f.citations:
                full = chunks.get(c.chunk_id, {}).get("raw_text", c.quote)
                laws.append(
                    f"<details><summary>{_link(c.url, f'{c.law_name} {c.article_label}')} "
                    f"(시행 {_e(c.effective_date)})</summary><p>{_highlight(full, c.quote)}</p></details>"
                )
            out.append(
                f"<details><summary><b>{_e(f.severity)} {_e(f.rule_id)}</b> {_e(f.why_risky)}</summary>"
                f"<p>원문 ({_e(place)}): <mark>{_e(f.quoted_clause)}</mark></p>"
                f"<p>수정 제안: {_e(f.suggested_rewrite)}</p><p><b>참고 조문</b></p>{''.join(laws)}"
                f"<details><summary>더 보기</summary><p>참고 해석례: 준비 중입니다.</p>"
                f"<p>근거 경로: 조항 → 위험 규칙 {_e(f.rule_id)} → "
                f"{_e(', '.join(c.chunk_id for c in f.citations))}</p></details></details>"
            )
        out.append("<h2>확인이 필요한 항목</h2>")
        out.append('<p class="note">확정된 문제가 아니며 점수에 넣지 않았습니다.</p>')
        out.append(_table(["규칙", "사유", "문구"],
                          [[r.rule_id, r.reason, r.quoted_clause] for r in audit.needs_review]))  # fmt: skip
        return "".join(out)

    def _market(self, composed: Composed) -> str:
        out = ["<h2>시장 통계</h2>"]
        market = composed.market
        record = composed.prepared.record or {}
        code = record.get("dminsttCd") or record.get("ntceInsttCd")
        if market is None or not code:
            return "".join(out + ['<p class="note">비교할 낙찰 기록이 없습니다.</p>'])
        awards = self.briefs.market.agency_awards(code)
        competed = [a for a in awards if not a.private]
        counts = [a.participants for a in competed if a.participants is not None]
        rates = [a.rate for a in competed if a.rate is not None and a.rate <= 100]
        out.append(_table(
            ["지표", "값", "표본"],
            [["평균 참가업체 수", market.avg_competitors, market.sample_size],
             ["참가 1곳 비율(%)", market.single_bid_ratio_pct, market.sample_size],
             ["경쟁 등급", market.market_health_grade, market.sample_size],
             ["낙찰률 중앙값(%)", market.median_award_rate_pct, market.rate_sample_size],
             ["낙찰률 사분위 범위(%)", market.award_rate_iqr, market.rate_sample_size],
             ["경쟁입찰 뒤 수의계약으로 바뀐 사업", f"{market.switched_to_private}건 "
              f"({market.switched_to_private_ratio_pct}%)", ""]],
        ))  # fmt: skip
        out += [
            participants_chart(counts, market.single_bid_ratio_pct),
            rate_chart(rates, market.award_rate_iqr),
            f'<p class="note">{_e(market.basis_note)}</p>',
            self._history(composed, code),
            '<p class="note">기관 제한 유형 추이는 위험 규칙 2차 검증 뒤에 제공합니다(준비 중).</p>',
        ]
        return "".join(out)

    def _history(self, composed: Composed, code: str) -> str:
        """유찰률 비교 막대와 유사 조항 이력 표 (SPEC §10.2). 문구 원문은 보여 주지 않는다."""
        notice = composed.brief.trace.notice_no
        if self.history is None or not notice:
            return '<p class="note">유찰률 비교와 유사 조항 이력은 준비 중입니다.</p>'
        rows, similar = self.history.notice_history(notice)
        similar_failed, similar_n = self.history.failed_ratio(similar)
        agency_rows, agency_failed, _ = self.history._summary(["g.agency_code = ?"], [code], 12)
        agency_n = len(agency_rows)
        group = (self.history.db.rows("SELECT item_group FROM obj_notice WHERE notice_no = ?", [notice])
                 or [{"item_group": None}])[0]["item_group"] or "sw"  # fmt: skip
        baseline = self.history._baseline(group, 12)
        chart = pct_chart(
            "유찰률(하한값) 비교, 최근 12개월",
            ["비슷한 문구 사업", "해당 기관", f"같은 분야({group})"],
            [similar_failed, agency_failed, baseline.failed_ratio_pct],
            [similar_n, agency_n, baseline.n],
            "재공고로 확인한 유찰만 셉니다. " + CAUSE_NOTE,
        )
        table = _table(
            ["조항(자격요건·신호어)", "비슷한 문구가 쓰인 사업", "유찰(하한)", "낙찰", "미확인"],
            [[f"{KIND_LABEL.get(r['doc_kind'], r['doc_kind'])} {r['section_label']}", r["similar"], r["failed"],
              r["awarded"], r["unknown"]] for r in rows],  # fmt: skip
        )
        return (
            f"<h2>유사 조항 이력</h2>{chart}{table}"
            '<p class="note">이 공고의 자격요건·신호어 조항(최대 10개)마다 최근 12개월에 비슷한 문구가 쓰인 '
            "다른 사업을 셉니다. 다른 공고의 문구 원문은 보여 주지 않습니다. "
            f"{_e(CAUSE_NOTE)}</p>"
        )

    def _full(self, composed: Composed) -> str:
        parts = [self._header(composed), self._verdict(composed), self._findings(composed)]
        brief = composed.brief
        if isinstance(brief, s.AgencyBrief):
            parts += ["<h2>바로 붙여 넣을 수정 문구</h2>", f"<pre>{_e(brief.copy_ready_rewrites)}</pre>"]
        parts += [self._market(composed), f'<p class="note">{_e(s.DISCLAIMER)}</p>']
        return self._page(composed.prepared.ctx.title or "주릅AI 리포트", "".join(parts))

    def _approval(self, composed: Composed) -> str:
        brief = composed.brief
        assert isinstance(brief, s.AgencyBrief)
        body = (
            f"<h1>공고 전 점검 결과 (결재용)</h1><pre>{_e(brief.approval_summary)}</pre>"
            f"{self._badge(composed)}<p class=\"note\">{_e(s.DISCLAIMER)}</p>"
        )
        return self._page("결재용 요약", body)
