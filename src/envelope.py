"""모든 도구가 쓰는 응답 봉투 (SPEC §2.1). 실행 시각을 넣지 않아 같은 입력이면 같은 응답이 나온다."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from src import schemas as s

# 12/3: 제출용 도구(build_action_pack)에는 citations 가 없으므로 그 경우도 함께 적는다
ASSERTION_POLICY = (
    "법령 위반·적법 여부를 단정하지 않는다. 조문은 응답의 citations 나 contract_guide(계약 방법 안내, 조문 이름과 시행일이 붙음)에 "
    "있는 것만 그대로 인용하고, 둘 다 없거나 no_evidence=true 면 '근거 조문을 찾지 못했다'고 답한다."
)
POLICY_TOOLS = frozenset(
    {"audit_rfp_compliance", "generate_procurement_brief", "search_procurement_law", "build_action_pack"}
)


@dataclass(frozen=True)
class Versions:
    """meta 에 넣는 버전과 데이터 기준일."""

    server_version: str
    snapshot_id: str
    corpus_version: str
    rules_version: str
    ontology_version: str
    as_of: str
    snapshot_notice: str
    data_mode: str = "snapshot"
    source: str = "snapshot"


def _explain(error: ValidationError) -> str:
    """어떤 필드가 왜 틀렸는지만 적는다. 입력값은 다시 보여 주지 않는다."""
    parts = []
    for item in error.errors(include_url=False, include_input=False, include_context=False):
        field = ".".join(str(x) for x in item["loc"]) or "입력"
        # 12/4 점검: 영어 기본 문구 대신 짧은 한국어로
        said = {"string_too_short": "비어 있습니다", "missing": "꼭 넣어야 합니다", "string_too_long": "너무 깁니다",
                "int_parsing": "정수여야 합니다", "greater_than_equal": "너무 작습니다", "less_than_equal": "너무 큽니다",
                "literal_error": "허용된 값이 아닙니다", "enum": "허용된 값이 아닙니다"}.get(item["type"])  # fmt: skip
        msg = said or str(item["msg"]).removeprefix("Value error, ")
        parts.append(f"{field}: {msg}")
    return "; ".join(parts)


def read_input(tool: str, raw: Mapping[str, Any]) -> tuple[Any, list[s.ToolWarning]]:
    """(입력 모델 또는 INVALID_INPUT 오류, 무시한 필드 경고)."""
    model = s.TOOL_INPUTS[tool]
    warnings = []
    if unknown := model.unknown_fields(raw):
        message = "무시한 필드: " + ", ".join(unknown)
        warnings.append(s.ToolWarning(code="UNKNOWN_FIELD_IGNORED", message=message))
    try:
        return model.model_validate(raw), warnings
    except ValidationError as error:
        return s.ToolError(code="INVALID_INPUT", message=_explain(error)), warnings


def canonical(value: Any) -> bytes:
    """키를 정렬하고 공백을 뺀 JSON (UTF-8)."""
    text = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return text.encode("utf-8")


def result_hash(data: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical(data)).hexdigest()


def _meta(
    tool: str, versions: Versions, warnings: Iterable[s.ToolWarning], digest: str | None
) -> s.Meta:
    return s.Meta.model_validate(
        {
            "tool": tool,
            **asdict(versions),
            "result_hash": digest,
            "assertion_policy": ASSERTION_POLICY if tool in POLICY_TOOLS else None,
            "warnings": [w.model_dump() for w in warnings],
        }
    )


def success(
    tool: str, output: BaseModel, versions: Versions, warnings: Iterable[s.ToolWarning] = ()
) -> dict[str, Any]:
    from src.injection import guard

    # 12/9 빌더 보안 검수: 외부 글의 역할 표기·지시 문구를 가리고 원문은 quoted_source 로 따로 둔 뒤 해시한다
    data = guard(output.model_dump(mode="json", by_alias=True))
    meta = _meta(tool, versions, warnings, result_hash(data))
    return s.Envelope(ok=True, data=data, error=None, meta=meta).model_dump(mode="json")


def failure(
    tool: str, error: s.ToolError, versions: Versions, warnings: Iterable[s.ToolWarning] = ()
) -> dict[str, Any]:
    from src.injection import neutralize

    meta = _meta(tool, versions, warnings, None)
    error = error.model_copy(update={"message": neutralize(error.message)[0]})
    return s.Envelope(ok=False, data=None, error=error, meta=meta).model_dump(mode="json")
