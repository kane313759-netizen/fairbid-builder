"""Tool 7 `get_ontology_object` (SPEC §2.3 Tool 7, ONTOLOGY §3.2·§7). `$ref` 로 객체 하나와 바로 연결된 객체를 준다.

- 깊이는 1단계. 링크는 schema.yaml 에 정의된 이름만 받고, 이 타입에서 나가는 링크와 들어오는 링크 모두 쓴다.
- 링크 끝의 객체는 기본키 오름차순으로 limit 개까지, 넘으면 truncated 에 표시한다.
- 파생 객체: Brief 는 기본키(역할|공고번호|rev=0/1)로 다시 계산해 공개 판정만 준다. 사전 계산 진단(Audit·Finding·
  ReviewCandidate)은 2차 규칙 검증 뒤에 채우므로 지금은 NOT_FOUND 다. 초안 진단·AIFlag·Report 도 NOT_FOUND 다.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from src import schemas as s
from src.ontology_db import OntologyDB

TABLE_PREFIX = "obj_"
# 링크 끝 객체에 함께 보여 줄 요약 속성
SUMMARY = {
    "Notice": ("title", "notice_date", "stage"),
    "Agency": ("name", "agency_type"),
    "Item": ("name", "keyword_group"),
    "Document": ("doc_kind", "file_name", "parse_status"),
    "Clause": ("doc_kind", "section_label"),
    "RiskRule": ("category", "severity", "status"),
    "LawArticle": ("law_name", "article_label", "effective_date"),
    "Interpretation": ("kind", "title", "decided_at"),
    "AwardResult": ("status", "participants", "award_rate_pct"),
    "Requirement": ("kind", "value"),
    "SpecOpinion": ("category", "resolution"),
    "BidRecord": ("is_winner",),
    "Company": ("name",),
    "Finding": ("severity",),
}
PRECOMPUTED = "사전 계산 진단은 진단 규칙 2차 검증 뒤에 채웁니다(준비 중). 지금은 조회할 수 없습니다."
RUNTIME = "다시 만들 수 없는 실행 결과(초안 진단, AI 추정, 리포트)라 조회할 수 없습니다."


def table_name(object_name: str) -> str:
    import re

    return TABLE_PREFIX + re.sub(r"(?<!^)(?=[A-Z])", "_", object_name).lower()


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


class OntologyTool:
    def __init__(self, db: OntologyDB, schema: dict[str, Any], briefs: Any = None, baseline: Any = None) -> None:
        self.db, self.schema = db, schema
        self.briefs = briefs  # BriefStore (Brief 재계산)
        self.baseline = baseline  # HistoryTool._baseline (ItemGroup)

    def _links_for(self, type_name: str) -> dict[str, tuple[str, list[str]]]:
        """{링크 이름: (방향, 상대 타입들)}. 방향은 out(이 타입이 from) 또는 in(이 타입이 to)."""
        out = {}
        for name, link in self.schema["links"].items():
            if link["from"] == type_name:
                out[name] = ("out", list(link["to"]))
            elif type_name in link["to"]:
                out[name] = ("in", [link["from"]])
        return out

    def _row(self, type_name: str, key: str) -> dict[str, Any] | None:
        obj = self.schema["objects"][type_name]
        rows = self.db.rows(f"SELECT * FROM {table_name(type_name)} WHERE {obj['pk']} = ?", [key])
        return {k: _plain(v) for k, v in rows[0].items()} if rows else None

    def _linked(
        self, link: str, direction: str, others: list[str], key: str, limit: int, me: str
    ) -> tuple[list[dict[str, Any]], bool]:
        mine, theirs = ("from_id", "to_id") if direction == "out" else ("to_id", "from_id")
        targets = self.schema["links"][link]["to"]
        multi = direction == "out" and len(others) > 1
        type_col = ", to_type" if multi else ""
        # 여러 타입을 가리키는 링크(about)로 들어올 때는 이 타입을 가리킨 것만 고른다
        only_me = " AND to_type = ?" if direction == "in" and len(targets) > 1 else ""
        params = [key] + ([me] if only_me else []) + [limit + 1]
        rows = self.db.rows(
            f"SELECT {theirs} AS id{type_col} FROM link_{link} WHERE {mine} = ?{only_me} "
            f"ORDER BY {theirs} LIMIT ?",
            params,
        )
        items = []
        for r in rows[:limit]:
            other = r.get("to_type") if multi else others[0]
            item: dict[str, Any] = {"$ref": f"{other}:{r['id']}"}
            fields = SUMMARY.get(other, ())
            if fields and self.schema["objects"][other]["kind"] == "stored":
                found = self._row(other, r["id"])
                if found:
                    item |= {f: found.get(f) for f in fields}
            items.append(item)
        return items, len(rows) > limit

    def run(self, params: s.OntologyObjectInput) -> tuple[s.OntologyObjectOutput | s.ToolError, list[s.ToolWarning]]:
        type_name, key = s.parse_ref(params.ref)
        obj = self.schema["objects"][type_name]
        if obj["kind"] == "virtual":
            return self._item_group(params, key)
        if obj["kind"] == "derived":
            return self._derived(params, type_name, key)
        defined = self._links_for(type_name)
        unknown = sorted(set(params.links) - set(defined))
        if unknown:
            message = f"{type_name} 에 정의되지 않은 링크입니다: {unknown}. 쓸 수 있는 링크: {sorted(defined)}"
            return s.ToolError(code="INVALID_INPUT", message=message), []
        row = self._row(type_name, key)
        if row is None:
            return s.ToolError(code="NOT_FOUND", message=f"온톨로지에 없는 객체입니다: {params.ref}"), []
        links, truncated, warnings = {}, {}, []
        for name in params.links or sorted(defined):
            direction, others = defined[name]
            if (reason := self.db.pending(name)) is not None and not self._has_rows(name):
                warnings.append(s.ToolWarning(code="OUT_OF_SCOPE", message=f"{name}: {reason}"))
            links[name], truncated[name] = self._linked(name, direction, others, key, params.limit, type_name)
        return s.OntologyObjectOutput(
            object=s.OntologyObject(**{"$ref": params.ref}, type=type_name, properties=row),
            links=links, truncated=truncated,
        ), warnings  # fmt: skip

    def _has_rows(self, link: str) -> bool:
        return bool(self.db.rows(f"SELECT 1 AS x FROM link_{link} LIMIT 1"))

    def _item_group(self, params: s.OntologyObjectInput, key: str) -> tuple[Any, list[s.ToolWarning]]:
        names = {"ai": "AI", "data": "데이터", "sw": "소프트웨어"}
        if key not in names:
            return s.ToolError(code="NOT_FOUND", message="품목군은 ai, data, sw 중 하나입니다."), []
        if params.links:
            return s.ToolError(code="INVALID_INPUT", message="ItemGroup 에는 링크가 없습니다."), []
        baseline = self.baseline(key, 12).model_dump(mode="json") if self.baseline else None
        properties = {"group_code": key, "name": names[key], "baseline": baseline}
        return s.OntologyObjectOutput(
            object=s.OntologyObject(**{"$ref": params.ref}, type="ItemGroup", properties=properties)
        ), []

    def _derived(self, params: s.OntologyObjectInput, type_name: str, key: str) -> tuple[Any, list[s.ToolWarning]]:
        if type_name in ("Audit", "Finding", "ReviewCandidate"):
            return s.ToolError(code="NOT_FOUND", message=PRECOMPUTED), []
        if type_name != "Brief" or self.briefs is None:
            return s.ToolError(code="NOT_FOUND", message=RUNTIME), []
        parts = key.split("|")
        if len(parts) != 3 or parts[0] not in ("agency", "sme") or parts[2] not in ("rev=0", "rev=1"):
            return s.ToolError(code="NOT_FOUND", message="Brief 기본키는 '역할|공고번호|rev=0 또는 1' 형식입니다."), []
        role, notice, rev = parts
        brief, warnings = self.briefs.run(
            s.BriefInput(user_role=role, notice_no=notice, assume_revised=rev == "rev=1")
        )
        if isinstance(brief, s.ToolError):
            return brief, warnings
        # 회사 정보와 AI 추정은 대화에서만 쓰는 값이라 Brief 객체에 넣지 않는다(ONTOLOGY §3.2)
        body = brief.model_dump(mode="json", by_alias=True, exclude={"eligibility", "ai_flags"})
        return s.OntologyObjectOutput(
            object=s.OntologyObject(**{"$ref": params.ref}, type="Brief", properties=body)
        ), warnings
