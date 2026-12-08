"""Tool 3: 공고번호로 첨부 묶음을 찾아 진단하고, 응답에 맞게 정리한다 (SPEC §2.3 Tool 3).

진단은 src/engine/audit.py 가 한다. 여기서는 자료를 찾고, 개인정보를 가리고, 점수가 잘못 읽히지 않게 한다.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src import schemas as s
from src.engine.audit import AuditResult, DocInput, audit
from src.engine.doc_parser import PARSER_VERSION, classify, doc_id, parse_document
from src.engine.notice_context import NoticeContext, from_record
from src.engine.revise import audit_revised
from src.engine.rule_engine import RuleBook, load_rulebook
from src.envelope import canonical
from src.notices import SnapshotMismatch
from src.privacy import mask

MAX_BODY = 45_000  # 봉투(meta)를 더해도 50KB 를 넘지 않게 한다 (AT-53)
NO_RULES_NOTE = (
    "검증을 통과해 확정 판정을 낼 수 있는 규칙이 0개라서 위험 점수를 계산하지 않았습니다. "
    "'문제없음'이라는 뜻이 아닙니다. needs_review 의 항목도 확정된 문제가 아니며 확인이 필요합니다."
)
SOME_RULES_NOTE = (
    "위험 점수에는 검증을 통과한 규칙 {ready}개(전체 {total}개)의 확정 판정만 들어갑니다. "
    "점수가 낮거나 0점이어도 문제가 없다는 뜻이 아닙니다."
)
# 점수를 켜는 조건 (12/2 코디네이터 승인, 측정 결과를 보기 전에 정한 그대로):
# 핵심 범주 5개 가운데 3개 이상에 확정할 수 있는 규칙이 있을 때만 위험 점수를 낸다.
# 그 전에는 점수와 등급, Tool 4 의 적합도와 권고를 비우고 확정 판정만 보여 준다.
# 범주는 규칙의 category 로 센다 (예: 공동계약 불허 JOINT-02 는 참가자격 제한이라 QUAL)
SCORE_CATEGORIES = {
    "EXCESSIVE_QUALIFICATION": "QUAL",
    "BRAND_OR_SPEC_BIAS": "BRAND",
    "AMBIGUOUS_EVALUATION": "EVAL",
    "UNREALISTIC_TIMELINE": "TIME",
    "SW_PROCEDURE": "SW",
}
MIN_SCORE_CATEGORIES = 3
FEW_RULES_NOTE = (
    "확정 판정을 낼 수 있는 규칙이 {ready}개(전체 {total}개)이고, 핵심 범주 5개 중 {categories}개만 덮어 "
    "위험 점수를 계산하지 않았습니다(범주 {need}개 이상일 때 계산). 'findings'의 확정 판정은 그대로 확인하세요. "
    "'문제없음'이라는 뜻이 아닙니다. needs_review 의 항목도 확정된 문제가 아니며 확인이 필요합니다."
)
NOT_AUDITED ="진단하지 않았으며 '문제없음'이라는 뜻이 아닙니다."
SAMPLES = "data/samples/"
MAX_DRAFT_BYTES = 20_000_000
# 폴더와 파일 이름만 받는다. ':'(드라이브·스트림·URL), '..', 절대 경로, 네트워크 경로는 받지 않는다.
_DRAFT_PATH = re.compile(r"data/samples(?:/[^/\\:*?\"<>|\x00-\x1f]+)+")
DRAFT_NOTES = (
    "공고 전 초안 문서 1개만 진단했습니다. 공고문과 다른 첨부는 보지 않았습니다.",
    "공고일과 기관 정보가 없어 고시금액, 공고기간, SW사업 여부는 판단하지 않았습니다.",
)


@dataclass(frozen=True)
class Prepared:
    """진단에 넣을 문서와 공고 정보. Tool 3 과 Tool 4 가 같은 것을 쓴다."""

    docs: list[DocInput]
    ctx: NoticeContext
    notes: list[str]
    record: dict[str, Any] | None  # 공고 (초안이면 None)


@dataclass
class Presented:
    output: s.AuditOutput
    warnings: list[s.ToolWarning]


def _negotiation(params: s.AuditInput) -> bool | None:
    return {"negotiation": True, "lowest_price": False}.get(params.contract_method)


def check_corpus(corpus: Path) -> None:
    """규칙이 인용하는 법령 본문이 manifest 와 같은지 본다 (AT-14)."""
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    for name, info in manifest["files"].items():
        if hashlib.sha256((corpus / name).read_bytes()).hexdigest() != info["sha256"]:
            raise SnapshotMismatch(f"법령 본문이 manifest 와 다릅니다: {name}")


class AuditStore:
    def __init__(
        self,
        book: RuleBook,
        records: dict[str, dict[str, Any]],
        bundles: dict[str, list[dict[str, Any]]],
        read_body: Callable[[str], bytes],
        samples: Path | None = None,
    ) -> None:
        self.book, self.records, self.bundles = book, records, bundles
        self.samples = samples  # 초안은 이 폴더 안의 파일만 읽는다
        self._read_body = read_body
        self.latest: dict[str, str] = {}
        for notice, record in records.items():
            if record["is_latest"]:
                self.latest[record["bidNtceNo"]] = notice
        self.ready_rules = sum(rule.verified for rule in book.rules)
        self.ready_categories = sorted({SCORE_CATEGORIES[rule.raw["category"]] for rule in book.rules if rule.verified})
        self.scored = len(self.ready_categories) >= MIN_SCORE_CATEGORIES

    @classmethod
    def load(
        cls,
        snapshot: Path,
        guidelines: Path,
        corpus: Path,
        parsed: Path,
        samples: Path | None = None,
    ) -> AuditStore:
        manifest = json.loads((snapshot / "doc_bundles.manifest.json").read_text(encoding="utf-8"))
        data = (snapshot / "doc_bundles.jsonl").read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest["sha256"]:
            raise SnapshotMismatch("첨부 목록이 manifest 와 다릅니다")
        if manifest["parser_version"] != PARSER_VERSION:
            raise SnapshotMismatch("첨부를 읽은 파서의 버전이 다릅니다")
        check_corpus(corpus)
        bundles = {}
        for line in data.decode("utf-8").splitlines():
            row = json.loads(line)
            bundles[row["notice_no"]] = row["docs"]
        records = {}
        # bid_notices.jsonl 의 sha256 은 NoticeSearch.load 가 먼저 확인한다
        for line in (snapshot / "bid_notices.jsonl").read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            records[f"{record['bidNtceNo']}-{record['bidNtceOrd']}"] = record
        docs = parsed / PARSER_VERSION / "docs"

        def read_body(doc_id: str) -> bytes:
            return (docs / doc_id[:2] / f"{doc_id}.json.gz").read_bytes()

        return cls(load_rulebook(guidelines, corpus), records, bundles, read_body, samples)

    # ── 자료 찾기 ──

    def _find(self, text: str) -> tuple[str | None, bool]:
        """(공고번호-차수, 차수가 없어 마지막 차수로 정했는지)."""
        if text in self.records:
            return text, False
        return self.latest.get(text), text in self.latest

    def _blocks(self, doc: dict[str, Any]) -> list[Any]:
        if doc["body_sha256"] is None:
            return []
        data = self._read_body(doc["doc_id"])
        if hashlib.sha256(data).hexdigest() != doc["body_sha256"]:
            raise SnapshotMismatch(f"파싱된 본문이 목록과 다릅니다: {doc['doc_id'][:12]}")
        return json.loads(gzip.decompress(data))["blocks"]

    def _inputs(self, notice: str) -> list[DocInput]:
        names = ("doc_id", "file_name", "doc_kind", "file_type", "parse_status", "reason",
                 "pages", "origin")  # fmt: skip
        return [
            DocInput(**{n: doc[n] for n in names}, blocks=self._blocks(doc))
            for doc in self.bundles[notice]
        ]

    @staticmethod
    def _context(
        record: dict[str, Any], params: s.AuditInput
    ) -> tuple[NoticeContext, list[str]]:
        """공고에 없는 값만 입력값으로 채운다. 공고 값과 다르면 공고 값을 쓰고 알린다."""
        ctx, notes = from_record(record), []
        wanted: dict[str, Any] = {
            "budget_krw": params.budget_krw or None,
            "duration_days": params.duration_days,
            "is_negotiation": _negotiation(params),
        }
        for name, value in wanted.items():
            current = getattr(ctx, name)
            if value is None or value == current:
                continue
            if current is None:
                ctx = ctx.with_overrides(**{name: value})
                notes.append(f"{name}: 공고에 값이 없어 입력값을 썼습니다(공식 값이 아님).")
            else:
                notes.append(f"{name}: 입력값이 공고와 달라 공고 값을 썼습니다.")
        if params.law_regime and params.law_regime != ctx.law_regime:
            notes.append("law_regime: 공고가 있으면 기관 유형으로 정하므로 입력값을 쓰지 않았습니다.")
        return ctx, notes

    # ── 공고 전 초안 ──

    def _read_draft(self, text: str) -> tuple[str, bytes] | s.ToolError:
        """(파일 이름, 내용). 경로 글자를 먼저 검사하고, 통과한 경로만 파일 시스템에서 찾는다."""
        if "://" in text:
            message = f"NOT_IN_SNAPSHOT: 스냅샷에 없는 주소라 내려받지 않았습니다. {NOT_AUDITED}"
            return s.ToolError(code="DOC_FETCH_FAILED", message=message)
        # 폴더 밖인지 파일이 없는지 구분해서 알려 주지 않는다
        missing = s.ToolError(
            code="DOC_FETCH_FAILED",
            message=f"{SAMPLES} 안에서 읽을 수 있는 파일을 찾지 못했습니다. {NOT_AUDITED}",
        )
        parts = text.split("/")
        # Windows 는 이름 끝의 점과 공백을 무시하므로 '..' 처럼 쓰일 수 있는 이름도 막는다
        if self.samples is None or not _DRAFT_PATH.fullmatch(text):
            return missing
        if any(part != part.strip(" .") for part in parts):
            return missing
        try:
            root = self.samples.resolve(strict=True)
            path = root.joinpath(*parts[2:]).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                return missing
            with path.open("rb") as file:
                data = file.read(MAX_DRAFT_BYTES + 1)
        except (OSError, ValueError):
            return missing
        if len(data) > MAX_DRAFT_BYTES:
            message = f"파일이 20MB 를 넘습니다. {NOT_AUDITED}"
            return s.ToolError(code="DOC_FETCH_FAILED", message=message)
        return path.name, data

    def _draft(
        self, params: s.AuditInput
    ) -> tuple[DocInput, NoticeContext, list[str]] | s.ToolError:
        assert params.doc_url_or_path
        found = self._read_draft(params.doc_url_or_path)
        if isinstance(found, s.ToolError):
            return found
        name, data = found
        parsed = parse_document(data)
        if parsed.status == "failed":
            code = "EMPTY_TEXT" if parsed.reason == "EMPTY_TEXT" else "UNSUPPORTED_FORMAT"
            message = f"문서를 읽지 못했습니다({parsed.reason}). {NOT_AUDITED}"
            return s.ToolError(code=code, message=message)
        doc = DocInput(
            doc_id=doc_id(data),
            file_name=name,
            doc_kind=classify(name, parsed.blocks[0][0]),
            file_type=parsed.file_type,
            parse_status=parsed.status,
            reason=parsed.reason,
            pages=parsed.pages,
            blocks=parsed.blocks,
        )
        ctx = NoticeContext(
            law_regime=params.law_regime or "national",
            budget_krw=params.budget_krw or None,
            duration_days=params.duration_days,
            is_negotiation=_negotiation(params),
        )
        notes = list(DRAFT_NOTES)
        if not params.law_regime:
            notes.append("law_regime: 입력값이 없어 국가계약(national) 기준으로 진단했습니다.")
        if ctx.budget_krw:
            notes.append("budget_krw: 입력값을 추정가격(부가가치세 제외)으로 보았습니다.")
        return doc, ctx, notes

    def prepare_text(
        self, text: str, budget_krw: int | None, contract_method: str | None, agency_type: str | None,
    ) -> Prepared | s.ToolError:  # fmt: skip
        """붙여 넣은 초안 본문(12/3). 줄마다 문단 하나로 읽는다. 본문은 저장하지 않고 이 요청 안에서만 쓴다."""
        lines = [line.strip() for line in text.splitlines()]
        blocks = [(line, None, False) for line in lines if line]
        if not blocks:
            return s.ToolError(code="EMPTY_TEXT", message=f"초안 본문에 글자가 없습니다. {NOT_AUDITED}")
        doc = DocInput(
            doc_id=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            file_name="붙여 넣은 초안",
            doc_kind="rfp",  # 공고문·제안요청서 문장으로 본다(문서 종류를 묻지 않는다)
            file_type="text",
            parse_status="full",
            blocks=blocks,
        )
        negotiation = {"negotiation": True, "lowest_price": False}.get(contract_method or "")
        ctx = NoticeContext(budget_krw=budget_krw or None, is_negotiation=negotiation, agency_type=agency_type)  # type: ignore[arg-type]
        notes = list(DRAFT_NOTES)
        notes.append("law_regime: 초안이라 국가계약(national) 기준으로 보았습니다.")
        if budget_krw:
            notes.append("budget_krw: 입력값을 추정가격(부가가치세 제외)으로 보았습니다.")
        return Prepared([doc], ctx, notes, None)

    def run_prepared(self, prepared: Prepared) -> tuple[s.AuditOutput | s.ToolError, list[s.ToolWarning]]:
        result = audit(self.book, prepared.docs, prepared.ctx)
        if isinstance(result, s.ToolError):
            return result, []
        shown = self.present(result, prepared.notes)
        return shown.output, shown.warnings

    # ── 진단 ──

    def prepare(self, params: s.AuditInput) -> tuple[Prepared | s.ToolError, list[s.ToolWarning]]:
        if params.doc_url_or_path:
            if params.notice_no:
                message = f"notice_no 와 doc_url_or_path 중 하나만 넣으세요. {NOT_AUDITED}"
                return s.ToolError(code="INVALID_INPUT", message=message), []
            draft = self._draft(params)
            if isinstance(draft, s.ToolError):
                return draft, []
            doc, ctx, notes = draft
            return Prepared([doc], ctx, notes, None), []
        assert params.notice_no
        warnings: list[s.ToolWarning] = []
        notice, assumed = self._find(params.notice_no)
        if notice is None:
            return s.ToolError(code="NOT_FOUND", message=s.NOTICE_NOT_FOUND), []
        if assumed:
            message = f"차수가 없어 마지막 차수({notice})로 진단했습니다."
            warnings.append(s.ToolWarning(code="LATEST_ORDER_USED", message=message))
        if notice not in self.bundles:
            message = "공고는 있지만 첨부를 확보하지 못해 진단하지 않았습니다. 문제없음이라는 뜻이 아닙니다."
            return s.ToolError(code="NOT_FOUND", message=message), warnings
        record = self.records[notice]
        ctx, notes = self._context(record, params)
        return Prepared(self._inputs(notice), ctx, notes, record), warnings

    def run(
        self, params: s.AuditInput
    ) -> tuple[s.AuditOutput | s.ToolError, list[s.ToolWarning]]:
        prepared, warnings = self.prepare(params)
        if isinstance(prepared, s.ToolError):
            return prepared, warnings
        result = audit(self.book, prepared.docs, prepared.ctx)
        if isinstance(result, s.ToolError):
            return result, warnings
        shown = self.present(result, prepared.notes)
        return shown.output, warnings + shown.warnings

    def revised(self, prepared: Prepared) -> tuple[Presented, Presented, Any] | s.ToolError:
        """(수정 전, 수정 후, Revision). 수정 전은 run 과 같은 결과다."""
        revision = audit_revised(self.book, prepared.docs, prepared.ctx)
        if isinstance(revision, s.ToolError):
            return revision
        before = self.present(revision.before, prepared.notes)
        after = self.present(revision.after, prepared.notes)
        return before, after, revision

    def present(self, result: AuditResult, notes: list[str]) -> Presented:
        output, cut = self._present(result.output, notes)
        warnings = list(result.warnings)
        if cut:
            message = "응답이 너무 길어 일부 목록을 줄였습니다: " + ", ".join(cut)
            warnings.append(s.ToolWarning(code="RESPONSE_TRUNCATED", message=message))
        return Presented(output, warnings)

    def _present(self, output: s.AuditOutput, notes: list[str]) -> tuple[s.AuditOutput, list[str]]:
        data = mask(output.model_dump(mode="json", by_alias=True))
        data["parse_warnings"] += notes
        data["confirmable_rules"] = self.ready_rules
        if self.scored:
            total = len(self.book.rules)
            data["score_note"] = SOME_RULES_NOTE.format(ready=self.ready_rules, total=total)
        else:
            # 0점이 "문제없음"으로 보이지 않게 점수와 등급을 비운다. 확정 판정(findings)은 그대로 보여 준다
            data["risk_score_0_to_100"] = data["risk_level"] = None
            if self.ready_rules:
                data["score_note"] = FEW_RULES_NOTE.format(
                    ready=self.ready_rules, total=len(self.book.rules),
                    categories=len(self.ready_categories), need=MIN_SCORE_CATEGORIES)  # fmt: skip
            else:
                data["score_note"] = NO_RULES_NOTE
        cut = shorten(data)
        return s.AuditOutput.model_validate(data), cut


def shorten(data: dict[str, Any]) -> list[str]:
    """덜 중요한 목록부터 뒤에서 줄인다. 확정 판정(findings)은 줄이지 않는다."""
    cut = []
    for name in ("clauses_for_review", "requirements", "needs_review"):
        before = len(data[name])
        while data[name] and len(canonical(data)) > MAX_BODY:
            data[name].pop()
        if len(data[name]) < before:
            cut.append(f"{name} {before}개 중 {len(data[name])}개")
    return cut
