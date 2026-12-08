"""온톨로지 DuckDB 를 읽기 전용으로 연다 (SPEC §16.7). 파일이 manifest 와 다르면 서버를 시작하지 않는다."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb

from src.notices import SnapshotMismatch

MEMORY_LIMIT = "1.2GB"


class OntologyDB:
    def __init__(self, folder: Path) -> None:
        self.manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        path = folder / "fairbid.duckdb"
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != self.manifest.get("db_sha256"):
            raise SnapshotMismatch("온톨로지 DB 파일이 manifest 와 다릅니다")
        self.version: str = self.manifest["ontology_version"]
        self.path = path
        self.con = duckdb.connect(str(path), read_only=True)
        # 같은 쿼리는 같은 순서로 답하도록 한 스레드만 쓴다
        self.con.execute("SET threads = 1")
        self.con.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")

    def rows(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        cur = self.con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def pending(self, name: str) -> str | None:
        """아직 채우지 않은 객체·링크의 이유."""
        return self.manifest.get("pending", {}).get(name)
