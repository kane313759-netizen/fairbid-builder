"""Tool 8 `run_readonly_query` (SPEC §2.3 Tool 8). 빌더 LLM 이 쓴 SELECT 를 검사하고 허용 뷰만 든 DB 에서 실행한다.

서버는 SQL 을 쓰지 않는다. 여러 겹으로 막는다(12/2 보안 검토 반영).
1. 데이터: Tool 8 전용 DB(query.duckdb)에는 허용 뷰 6개의 내용만 테이블로 들어 있다. 원본 테이블이 없으므로
   검사를 우회해도 뷰 밖의 열과 행은 읽을 수 없다.
2. 검사(sqlglot 구문 트리): 문장 하나, SELECT(WITH, UNION 포함)만. FROM·JOIN 대상은 허용 뷰이거나, 그 위치를 감싸는
   WITH 에서 정의한 이름이어야 한다(범위 해석. 하위 쿼리 안의 CTE 이름으로 바깥 테이블을 가릴 수 없음).
   PIVOT·UNPIVOT, 내부 테이블 접두어(obj_, link_, clause_)의 CTE, 파일·설정 함수, 메모리를 크게 잡는 함수
   (repeat, generate_series, range, list_resize, lpad, rpad, printf 등)는 거부한다. ORDER BY 없는 LIMIT 도 거부한다.
3. 실행: 검사한 트리에서 다시 만든 SQL 을 별도 프로세스에서 실행한다. 그 프로세스는 외부 접근을 끄고 설정을 잠갔다.
   Linux 에서는 RLIMIT_AS(기본 4,096MB)로 메모리를 묶고 oom_score_adj 를 1000 으로 올려 먼저 끝나게 한다.
   2초가 지나거나 프로세스가 죽으면 끝내고 새로 띄운다.
결과는 점수·판정·결재 1쪽·리포트에 쓰지 않는다. 항상 'AI 생성 쿼리 · 검증 안 됨'과 함께 준다.
"""

from __future__ import annotations

import hashlib
import multiprocessing as mp
import os
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from src import schemas as s

VIEWS = ("v_notice", "v_notice_group", "v_award", "v_rule_hit", "v_agency", "v_item_group")
MAX_ROWS = 500
TIMEOUT_SECONDS = 2.0
# 쿼리 프로세스의 주소 공간 상한 (Linux). DuckDB 가 가상 주소 공간을 크게 예약하므로 1,536MB 에서는 정상 쿼리도
# 무작위로 실패했다(12/2 코디네이터 재검증). 4,096MB 에서는 모두 통과했다.
MEMORY_MB = int(os.environ.get("QUERY_MEMORY_MB", "4096"))
INTERNAL_PREFIXES = ("obj_", "link_", "clause_", "duckdb_", "sqlite_", "pg_", "information_schema")
FORBIDDEN_NODES = tuple(
    getattr(exp, name)
    for name in ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Command", "Set",
                 "Pragma", "Copy", "Attach", "Detach", "Use", "Transaction", "Commit", "Rollback",
                 "Into", "Install", "Load", "Describe", "Pivot", "PivotAlias", "Unpivot", "UnpivotColumns",
                 "Lateral", "TableSample", "Summarize", "Show")  # fmt: skip
    if hasattr(exp, name)
)
# 파일·설정에 닿거나 메모리를 크게 잡을 수 있는 함수 이름(앞부분이나 일부가 같으면 거부)
FORBIDDEN_FUNCTIONS = (
    "read_", "glob", "query", "sniff", "getenv", "current_setting", "duckdb_", "pragma_", "parquet_",
    "iceberg", "delta_scan", "sqlite_", "postgres_", "mysql_", "httpfs", "load_", "install_", "file",
    "secret", "repeat", "generate_series", "range", "list_resize", "array_resize", "lpad", "rpad",
    "printf", "format", "bar", "pad", "list_fill", "array_fill", "unpivot", "pivot", "summarize", "checkpoint",
    "enable_", "disable_", "set_", "union_by_name",
)


class Rejected(ValueError):
    """검사에서 거부한 SQL. 메시지는 사용자에게 그대로 보여 준다."""


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).lower()
    names = [type(node).__name__.lower(), str(node.key).lower()]
    if hasattr(node, "sql_name"):
        names.append(node.sql_name().lower())
    return " ".join(names)


def _cte_in_scope(table: exp.Table, name: str) -> bool:
    """이 테이블 위치를 감싸는 WITH 에 같은 이름의 CTE 가 있는지. 하위 쿼리 안의 CTE 는 바깥에서 보이지 않는다."""
    node: exp.Expression | None = table
    while node is not None:
        is_query = isinstance(node, (exp.Select, exp.Union, exp.Intersect, exp.Except))
        # sqlglot 버전에 따라 WITH 를 담는 키 이름이 다르다(with / with_)
        with_ = (node.args.get("with") or node.args.get("with_")) if is_query else None
        if with_ is not None and any(cte.alias_or_name.lower() == name for cte in with_.expressions):
            return True
        node = node.parent
    return False


def check(sql: str) -> str:
    """검사를 통과하면 실행할 SQL(트리에서 다시 만든 것)을 돌려준다."""
    try:
        trees = sqlglot.parse(sql, read="duckdb")
    except sqlglot.errors.ParseError as error:
        raise Rejected("SQL 을 읽지 못했습니다.") from error
    trees = [t for t in trees if t is not None]
    if len(trees) != 1:
        raise Rejected("문장은 하나만 보낼 수 있습니다.")
    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise Rejected("SELECT 문만 실행합니다.")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise Rejected(f"허용하지 않는 구문이 들어 있습니다: {type(node).__name__}")
        if isinstance(node, exp.Func):
            name = _function_name(node)
            if any(word in name for word in FORBIDDEN_FUNCTIONS):
                raise Rejected(f"허용하지 않는 함수입니다: {name.split()[-1]}")
    for cte in tree.find_all(exp.CTE):
        alias = cte.alias_or_name.lower()
        if alias.startswith(INTERNAL_PREFIXES):
            raise Rejected(f"이 이름은 WITH 이름으로 쓸 수 없습니다: {alias}")
    for source in tree.find_all(exp.From, exp.Join):
        target = source.this
        if isinstance(target, exp.Subquery):
            continue
        if not isinstance(target, exp.Table) or not isinstance(target.this, exp.Identifier):
            raise Rejected("FROM·JOIN 에는 허용된 뷰 이름만 쓸 수 있습니다(테이블 함수 금지).")
    for table in tree.find_all(exp.Table):
        if table.args.get("db") or table.args.get("catalog"):
            raise Rejected("스키마나 데이터베이스 이름은 쓸 수 없습니다.")
        name = table.name.lower()
        if name in VIEWS or (not name.startswith(INTERNAL_PREFIXES) and _cte_in_scope(table, name)):
            continue
        raise Rejected(f"허용된 뷰가 아닙니다: {table.name}. 허용 뷰: {', '.join(VIEWS)}")
    for select in tree.find_all(exp.Select, exp.Union, exp.Intersect, exp.Except):
        if select.args.get("limit") and not select.args.get("order"):
            raise Rejected("ORDER BY 없이 LIMIT 을 쓸 수 없습니다(결과가 실행마다 달라질 수 있음).")
        if select.args.get("offset") and not select.args.get("order"):
            raise Rejected("ORDER BY 없이 OFFSET 을 쓸 수 없습니다.")
        _add_tiebreakers(select)
    return tree.sql(dialect="duckdb")


def _add_tiebreakers(select: exp.Expression) -> None:
    """동점이 있어도 LIMIT 이 같은 행을 고르도록, 고른 열 전체를 뒤 정렬 기준으로 덧붙인다(AT-58).

    열을 하나하나 적은 SELECT 에만 한다. SELECT * 는 열 수를 모르므로 두되, 한 스레드로 실행한다.
    """
    order = select.args.get("order")
    if not order or not select.args.get("limit") or not isinstance(select, exp.Select):
        return
    columns = select.expressions
    if any(isinstance(c, exp.Star) or (isinstance(c, exp.Column) and isinstance(c.this, exp.Star)) for c in columns):
        return
    keys = list(order.expressions)
    keys += [exp.Ordered(this=exp.Literal.number(i)) for i in range(1, len(columns) + 1)]
    order.set("expressions", keys)


def top_ordered(sql: str) -> bool:
    return bool(sqlglot.parse_one(sql, read="duckdb").args.get("order"))


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return value


def _worker(conn: Any, db_path: str, memory_mb: int) -> None:
    """쿼리 전용 프로세스. 메모리를 묶고, 허용 뷰만 든 DB 를 읽기 전용으로 연 뒤 외부 접근을 끄고 설정을 잠근다."""
    try:
        import resource

        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        pass  # Windows 에는 RLIMIT 가 없다. 시간 제한과 프로세스 분리만 적용된다
    try:
        # 컨테이너 메모리 한도에 걸리면 서버가 아니라 이 쿼리 프로세스가 먼저 끝나게 한다 (Linux)
        with open("/proc/self/oom_score_adj", "w") as fh:
            fh.write("1000")
    except OSError:
        pass
    import duckdb

    con = duckdb.connect(db_path, read_only=True)
    for statement in ("SET enable_external_access = false", "SET threads = 1",
                      "SET memory_limit = '512MB'", "SET lock_configuration = true"):  # fmt: skip
        con.execute(statement)
    conn.send(("ready", None, None))
    while True:
        sql = conn.recv()
        if sql is None:
            return
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description]
            rows = [[_plain(v) for v in row] for row in cur.fetchall()]
            conn.send(("ok", cols, rows))
        except MemoryError:
            conn.send(("error", "메모리 한도를 넘었습니다.", None))
        except Exception as error:  # noqa: BLE001  오류 종류만 돌려준다
            conn.send(("error", f"실행하지 못했습니다: {type(error).__name__}", None))


class QueryTool:
    def __init__(self, folder: Path, expected_sha256: str | None = None) -> None:
        self.path = folder / "query.duckdb"
        if expected_sha256 is not None:
            if hashlib.sha256(self.path.read_bytes()).hexdigest() != expected_sha256:
                from src.notices import SnapshotMismatch

                raise SnapshotMismatch("쿼리 전용 DB 가 manifest 와 다릅니다")
        self.ctx = mp.get_context("spawn")  # DuckDB 를 연 부모를 fork 하지 않는다
        self.lock = threading.Lock()
        self.process: Any = None
        self._start()

    def _start(self) -> None:
        self.conn, child = self.ctx.Pipe()
        self.process = self.ctx.Process(target=_worker, args=(child, str(self.path), MEMORY_MB), daemon=True)
        self.process.start()
        child.close()
        if not self.conn.poll(30) or self.conn.recv()[0] != "ready":
            self._kill()
            raise RuntimeError("쿼리 프로세스를 시작하지 못했습니다")

    def _kill(self) -> None:
        if self.process is not None and self.process.is_alive():
            self.process.kill()
        if self.process is not None:
            self.process.join(5)
        self.conn.close()

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.send(None)
            except (OSError, EOFError):
                pass
            self._kill()

    def _run(self, sql: str) -> tuple[str, Any, Any]:
        try:
            self.conn.send(sql)
            if self.conn.poll(TIMEOUT_SECONDS):
                return self.conn.recv()
            reason = f"{TIMEOUT_SECONDS:g}초 안에 끝나지 않아 멈췄습니다."
        except (EOFError, OSError):
            reason = "쿼리 프로세스가 끝났습니다(메모리 한도를 넘었을 수 있음)."
        self._kill()
        self._start()
        return "error", reason, None

    def execute(self, sql: str) -> tuple[s.QueryOutput | s.ToolError, list[s.ToolWarning]]:
        warnings = [s.ToolWarning(code="AI_QUERY_UNVERIFIED", message=s.AI_QUERY_LABEL)]
        try:
            safe = check(sql)
        except Rejected as error:
            return s.ToolError(code="QUERY_REJECTED", message=str(error)), warnings
        # 사용자가 순서를 정했으면 그 순서를 지키고(한 스레드라 순서가 유지된다), 아니면 모든 열로 정렬한다
        order = "" if top_ordered(safe) else " ORDER BY ALL"
        wrapped = f"SELECT * FROM ({safe}) AS q{order} LIMIT {MAX_ROWS + 1}"
        with self.lock:
            status, cols, rows = self._run(wrapped)
        if status != "ok":
            return s.ToolError(code="QUERY_REJECTED", message=cols), warnings
        if len(cols) != len(set(cols)):
            return s.ToolError(code="QUERY_REJECTED", message="열 이름이 겹칩니다. 별칭(AS)을 붙여 주세요."), warnings
        if len(rows) > MAX_ROWS:
            rows = rows[:MAX_ROWS]
            warnings.append(s.ToolWarning(code="RESPONSE_TRUNCATED", message=f"결과를 {MAX_ROWS}행까지만 보여 줍니다."))
        data = [dict(zip(cols, row, strict=True)) for row in rows]
        n = len({r["notice_no"] for r in data}) if "notice_no" in cols else None
        return s.QueryOutput(executed_sql=safe, row_count=len(data), n=n, rows=data), warnings


def view_catalog(schema: dict[str, Any]) -> str:
    """도구 설명에 넣을 뷰 목록 (SPEC §16.5). 열 이름과 타입, enum 값."""
    enums = schema["enums"]
    parts = []
    for view, cols in schema["views"].items():
        described = []
        for col, kind in cols.items():
            base = kind.removesuffix("?")
            text = f"{col}:{base}"
            if base in enums:
                text += "(" + "|".join(enums[base]) + ")"
            described.append(text)
        parts.append(f"{view}({', '.join(described)})")
    return "허용 뷰: " + "; ".join(parts)
