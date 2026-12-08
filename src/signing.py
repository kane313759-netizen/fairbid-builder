"""리포트 링크 서명 (SPEC §4 리포트 보안). 같은 입력이면 같은 링크다.

sig = HMAC-SHA256(서버 비밀키, 키 이름순으로 정렬하고 값을 퍼센트 인코딩한 'k=v&k=v'). 비밀키는 환경변수로만 받는다.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from urllib.parse import quote, urlencode

MIN_SECRET = 32
FIELDS = ("format", "id", "notice", "revised", "role", "topic", "v")  # id: 초안 파일(12/6)


class Signer:
    def __init__(self, secret: str, base_url: str) -> None:
        if len(secret) < MIN_SECRET:
            raise ValueError(f"REPORT_SECRET 은 {MIN_SECRET}자 이상이어야 합니다")
        if not base_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ValueError("PUBLIC_BASE_URL 은 https:// 로 시작해야 합니다(이 컴퓨터 주소 제외)")
        self._key = secret.encode("utf-8")
        self.base_url = base_url.rstrip("/")

    @staticmethod
    def _message(params: Mapping[str, str]) -> bytes:
        # 값을 퍼센트 인코딩해서 '&'나 '='가 든 값이 다른 키처럼 읽히지 않게 한다
        pairs = [(k, params[k]) for k in FIELDS if k in params]
        return urlencode(pairs, quote_via=quote, safe="").encode("ascii")

    def sign(self, params: Mapping[str, str]) -> str:
        return hmac.new(self._key, self._message(params), hashlib.sha256).hexdigest()

    def url(self, params: Mapping[str, str]) -> str:
        query = {k: params[k] for k in FIELDS if k in params} | {"sig": self.sign(params)}
        return f"{self.base_url}/report?{urlencode(query)}"

    def check(self, query: Mapping[str, str]) -> bool:
        """모르는 키가 있거나 서명이 틀리면 False."""
        if set(query) - {*FIELDS, "sig"}:
            return False
        params = {k: query[k] for k in FIELDS if k in query}
        return hmac.compare_digest(self.sign(params), query.get("sig", ""))
