from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass

import redis.asyncio as aioredis
from fastapi import HTTPException, status

# Atomic fixed-window counter: INCR key, set EXPIRE only when count == 1, return {count, ttl}
_ATOMIC_WINDOW_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call('TTL', KEYS[1])
return {current, ttl}
"""


class RateLimitExceededError(HTTPException):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(max(1, retry_after_seconds))},
        )


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    remaining: int
    retry_after_seconds: int
    degraded: bool


class RateLimiter:
    """Atomic Redis window rate limiter with conservative in-process fallback."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_client: aioredis.Redis | None = None,
        key_prefix: str = "fp:rl",
    ) -> None:
        self._redis_url = redis_url
        self._client = redis_client
        self._owns_client = redis_client is None and redis_url is not None
        self._key_prefix = key_prefix
        self._local_windows: dict[str, deque[float]] = {}

    def _get_client(self) -> aioredis.Redis | None:
        if self._client is None and self._redis_url:
            self._client = aioredis.from_url(
                self._redis_url,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
                decode_responses=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _check_local_fallback(
        self,
        bucket: str,
        *,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        # Conservative in-process fallback: half the normal limit (at least 1)
        conservative_limit = max(1, math.floor(limit / 2))
        now = time.monotonic()
        cutoff = now - window_seconds
        q = self._local_windows.setdefault(bucket, deque())
        while q and q[0] <= cutoff:
            q.popleft()

        if len(q) >= conservative_limit:
            retry_after = max(1, math.ceil(q[0] + window_seconds - now))
            return RateLimitDecision(
                allowed=False,
                remaining=0,
                retry_after_seconds=retry_after,
                degraded=True,
            )

        q.append(now)
        return RateLimitDecision(
            allowed=True,
            remaining=max(0, conservative_limit - len(q)),
            retry_after_seconds=0,
            degraded=True,
        )

    async def check(
        self,
        scope_key: str,
        *,
        limit: int = 30,
        window_seconds: int = 60,
    ) -> RateLimitDecision:
        full_key = f"{self._key_prefix}:{scope_key}"
        client = self._get_client()
        if client is None:
            return self._check_local_fallback(
                full_key, limit=limit, window_seconds=window_seconds
            )

        try:
            res = await client.eval(_ATOMIC_WINDOW_LUA, 1, full_key, window_seconds)
            count = int(res[0])
            ttl = int(res[1]) if int(res[1]) > 0 else window_seconds
            if count > limit:
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    retry_after_seconds=ttl,
                    degraded=False,
                )
            return RateLimitDecision(
                allowed=True,
                remaining=max(0, limit - count),
                retry_after_seconds=0,
                degraded=False,
            )
        except Exception:  # noqa: BLE001
            return self._check_local_fallback(
                full_key, limit=limit, window_seconds=window_seconds
            )

    async def enforce(
        self,
        scope_key: str,
        *,
        limit: int = 30,
        window_seconds: int = 60,
    ) -> RateLimitDecision:
        decision = await self.check(scope_key, limit=limit, window_seconds=window_seconds)
        if not decision.allowed:
            raise RateLimitExceededError(decision.retry_after_seconds)
        return decision
