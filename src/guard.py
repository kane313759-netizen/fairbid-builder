"""인증과 속도 제한 (SPEC §4, 실제 데이터를 밖에 공개하기 전 조건).

- 인증을 먼저 보고 속도 제한을 본다(틀린 토큰이 전체 한도를 쓰지 못하게).
- 인증: MCP_AUTH_TOKEN 이 있으면 /mcp(/sse) 요청에 `Authorization: Bearer <토큰>` 이 있어야 한다.
  비교는 상수 시간으로 한다. /healthz 와 /report(자체 서명 확인)는 토큰 없이 연다.
  빌더가 헤더를 못 넣을 때만 ALLOW_ANONYMOUS=1 로 토큰 없이 연다(속도 제한은 그대로).
- 속도 제한: 접속 주소마다 1분에 RATE_PER_MIN(기본 60)번, 서버 전체 1분에 RATE_GLOBAL_PER_MIN(기본 600)번.
  토큰이 맞는 요청은 주소 한도 없이 전체 한도만 본다(빌더가 공유 주소에서 부를 때, 12/3).
  넘으면 429 와 Retry-After. Caddy 뒤에서만 X-Forwarded-For 의 맨 앞 주소를 믿는다(TRUST_PROXY=1).
- 요청 본문은 Caddy 가 1MB 로 막고, 여기서도 Content-Length 가 1MB 를 넘으면 413.
"""

from __future__ import annotations

import hmac
import json
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

OPEN_PATHS = ("/healthz", "/report")
MAX_BODY = 1 << 20


class Limiter:
    """미끄러지는 1분 창. 같은 입력과 시각이면 같은 결과다(시계를 바꿔 끼워 시험한다)."""

    def __init__(self, per_key: int, total: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_key, self.total, self.clock = per_key, total, clock
        self.hits: dict[str, deque[float]] = {}
        self.all: deque[float] = deque()

    def allow(self, key: str, per_key: int | None = None) -> float:
        """0 이면 허용, 아니면 기다릴 초. per_key 를 주면 그 키는 그 한도를 쓴다."""
        limit = self.per_key if per_key is None else per_key
        now = self.clock()
        if key not in self.hits and len(self.hits) >= 10_000:  # 새 주소를 넣기 전에 1분 지난 기록을 모두 정리
            for k in list(self.hits):
                d = self.hits[k]
                while d and now - d[0] >= 60:
                    d.popleft()
                if not d:
                    del self.hits[k]
            if len(self.hits) >= 10_000:  # 1분 안에 주소가 1만 개를 넘으면 새 주소는 기다리게 한다
                return 60.0
        q = self.hits.setdefault(key, deque())
        for d in (q, self.all):
            while d and now - d[0] >= 60:
                d.popleft()
        if len(q) >= limit:
            return max(1.0, 60 - (now - q[0]))
        if len(self.all) >= self.total:
            return max(1.0, 60 - (now - self.all[0]))
        q.append(now)
        self.all.append(now)
        return 0.0


def settings(env: Mapping[str, str]) -> dict[str, Any]:
    token = env.get("MCP_AUTH_TOKEN", "")
    if token and len(token) < 32:
        raise ValueError("MCP_AUTH_TOKEN 은 32자 이상이어야 합니다")
    return {
        "token": token,
        "anonymous": env.get("ALLOW_ANONYMOUS", "") == "1",
        "per_min": int(env.get("RATE_PER_MIN", "60")),
        "global_per_min": int(env.get("RATE_GLOBAL_PER_MIN", "600")),
        "trust_proxy": env.get("TRUST_PROXY", "") == "1",
    }


class Guard:
    """ASGI 미들웨어."""

    def __init__(self, app: Any, token: str, anonymous: bool, per_min: int, global_per_min: int,
                 trust_proxy: bool, clock: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        if not token and not anonymous:
            raise ValueError("MCP_AUTH_TOKEN 을 정하거나, 토큰 없이 열려면 ALLOW_ANONYMOUS=1 을 정하세요")
        self.app, self.token, self.trust_proxy = app, token.encode(), trust_proxy
        self.limiter = Limiter(per_min, global_per_min, clock)

    def _client(self, scope: dict) -> str:
        if self.trust_proxy:
            for name, value in scope.get("headers", ()):
                if name == b"x-forwarded-for":
                    return value.decode("latin-1").split(",")[0].strip()
        client = scope.get("client")
        return client[0] if client else "unknown"

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "websocket":  # 쓰지 않는 연결 방식은 닫는다
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", ()))
        try:
            if int(headers.get(b"content-length", b"0")) > MAX_BODY:
                return await _reply(send, 413, {"error": "too_large"})
        except ValueError:
            return await _reply(send, 400, {"error": "bad_length"})
        # 토큰이 틀린 요청이 전체 한도를 다 쓰지 못하게 인증을 먼저 본다
        if self.token:
            given = headers.get(b"authorization", b"")
            if not hmac.compare_digest(given, b"Bearer " + self.token):
                return await _reply(send, 401, {"error": "unauthorized"}, [(b"www-authenticate", b"Bearer")])
        # 토큰이 맞으면 주소마다 한도는 보지 않고 전체 한도만 본다. 빌더가 몇 개 안 되는 주소에서 부르면
        # 심사위원 여럿이 동시에 써도 주소 한도(1분 60번)에 막히지 않게 한다(12/3 리뷰)
        if self.token:
            wait = self.limiter.allow("token", per_key=self.limiter.total)
        else:
            wait = self.limiter.allow(self._client(scope))
        if wait:
            return await _reply(send, 429, {"error": "rate_limited"}, [(b"retry-after", str(int(wait)).encode())])
        return await self.app(scope, receive, send)


async def _reply(send: Any, status: int, body: dict, extra: list | None = None) -> None:
    data = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()), *(extra or [])]})
    await send({"type": "http.response.body", "body": data})
