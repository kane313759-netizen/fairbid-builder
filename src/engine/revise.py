"""assume_revised: 수정안을 모두 반영했다고 가정하고 규칙을 다시 실행한다 (SPEC §2.3 Tool 4, AT-57). 결정적.

- 확정 판정(findings)만 반영한다. needs_review 의 문구는 바꾸지 않는다.
- 있으면 안 되는 문구는 그 조항 전체를 수정안으로 바꾼다. 같은 문구를 합친 판정이면 모든 조항을 바꾼다.
- 두 조항이 함께 걸리는 규칙(QUAL-03)은 짝이 된 조항(지역 제한)을 바꾼다. 그래야 둘 중 하나만 남는다.
- 빠진 문구는 공고문 끝에 덧붙인다. 공고기간은 단축하지 않은 기준 기간으로 바꾼다.
- 규칙에 다시 걸리는지만 본다. 수정안의 조건을 실제로 충족하는지, 조항에 있던 다른 내용이 빠져도 되는지는 보지 않는다.

판정 자체는 바꾸지 않으므로 engine_sha256 에 넣지 않는다.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace

from src import schemas as s
from src.engine.audit import AuditResult, DocInput, _Audit, check_docs
from src.engine.clauses import Clause
from src.engine.notice_context import NoticeContext
from src.engine.rule_engine import RuleBook, render_rewrite


@dataclass
class Revision:
    before: AuditResult
    after: AuditResult
    resolved: list[str]  # 더는 걸리지 않는 규칙
    remaining: list[str]  # 수정안을 반영해도 걸리는 규칙 (확인 필요로 바뀐 것도 포함)
    new: list[str]  # 수정한 뒤 새로 걸린 규칙


def _hit_rules(output: s.AuditOutput) -> set[str]:
    return {f.rule_id for f in output.findings} | {r.rule_id for r in output.needs_review}


def _edit(
    clauses: Sequence[Clause], doc_id: str, changes: dict[str, list[str]], added: dict[str, list[str]]
) -> list[Clause]:
    out: list[Clause] = []
    for clause in clauses:
        texts = changes.get(clause.clause_id)
        if texts is None:
            out.append(clause)
            continue
        for n, text in enumerate(texts, 1):
            out.append(replace(clause, clause_id=f"{clause.clause_id}:r{n}", text=text))
    seq = max((c.seq for c in clauses), default=0)
    for n, text in enumerate(added.get(doc_id, ()), 1):
        label = f"(수정안으로 덧붙인 문구) > 문단 {n}"
        out.append(Clause(f"{doc_id}:0:a{n}", doc_id, seq + n, None, "", label, text))
    return out


def audit_revised(
    book: RuleBook, docs: Sequence[DocInput], ctx: NoticeContext
) -> Revision | s.ToolError:
    """수정 전과 후의 진단. 읽을 수 있는 문서가 하나도 없으면 ToolError."""
    if error := check_docs(docs):
        return error
    first = _Audit(book, docs, ctx)
    before = first.run()

    changes: dict[str, list[str]] = defaultdict(list)  # 조항 → 바꿀 문구
    added: dict[str, list[str]] = defaultdict(list)  # 문서 → 덧붙일 문구
    revised_ctx = first.ctx
    for _, item in sorted(first.findings.items()):
        rule = item["rule"]
        if rule.check_type == "metadata":
            days = first.values["base_days"]
            if days is not None:
                revised_ctx = replace(revised_ctx, notice_days=days)
            continue
        text = render_rewrite(rule, first.values, item["quote"])
        for clause_id in item["edits"]:
            absent = rule.check_type == "absence"
            target = added[clause_id.removesuffix(":root")] if absent else changes[clause_id]
            if text not in target:
                target.append(text)

    second = _Audit(book, docs, revised_ctx)
    second.clauses = {
        doc_id: _edit(clauses, doc_id, changes, added) for doc_id, clauses in second.clauses.items()
    }
    # 수정 전 진단과 ID가 겹치지 않게 한다
    digest = hashlib.sha256(f"{first.audit_id}:revised".encode()).hexdigest()
    second.audit_id = f"aud_{digest[:12]}"
    after = second.run()

    confirmed = {f.rule_id for f in before.output.findings}
    hit_after = _hit_rules(after.output)
    return Revision(
        before=before,
        after=after,
        resolved=sorted(confirmed - hit_after),
        remaining=sorted(confirmed & hit_after),
        new=sorted(hit_after - _hit_rules(before.output)),
    )
