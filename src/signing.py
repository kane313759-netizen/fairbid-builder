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
# 12/9 빌더 1.5.0: 플랫폼 안에서는 요청 주소가 내부 주소(127.0.0.1)이고 공개 주소는 API 키가 있어야 열린다.
# 그래서 링크는 PUBLIC_BASE_URL 이 있을 때만 만들고, 없으면 파일 자체(base64)를 결과에 넣는다


class Signer:
    def __init__(self, secret: str, base_url: str = "") -> None:
        if len(secret) < MIN_SECRET:
            raise ValueError(f"REPORT_SECRET 은 {MIN_SECRET}자 이상이어야 합니다")
        # 비어 있으면 링크를 만들지 않는다(파일은 결과에 base64 로 넣는다)
        if base_url and not base_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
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

    def url(self, params: Mapping[str, str]) -> str | None:
        """서명된 링크. 공개 주소(PUBLIC_BASE_URL)가 없으면 None."""
        base = self.base_url
        if not base:
            return None
        query = {k: params[k] for k in FIELDS if k in params} | {"sig": self.sign(params)}
        return f"{base}/report?{urlencode(query)}"

    def check(self, query: Mapping[str, str]) -> bool:
        """모르는 키가 있거나 서명이 틀리면 False."""
        if set(query) - {*FIELDS, "sig"}:
            return False
        params = {k: query[k] for k in FIELDS if k in query}
        return hmac.compare_digest(self.sign(params), query.get("sig", ""))
