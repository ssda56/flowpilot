from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import redis.asyncio as aioredis

from backend.app.infrastructure.clock import Clock, default_clock

# Maximum TTL caps per tool (seconds)
TOOL_TTL_CAPS: dict[str, int] = {
    "search_places": 24 * 3600,  # 24 hours
    "plan_route": 10 * 60,       # 10 minutes
    "get_weather": 30 * 60,      # 30 minutes
}
DEFAULT_CACHE_VERSION = "v1"


def compute_param_hash(params: dict[str, Any]) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_travel_cache_key(
    *,
    env: str,
    mode: str,
    tool: str,
    user_task_scope: str,
    params: dict[str, Any],
    version: str = DEFAULT_CACHE_VERSION,
) -> str:
    param_hash = compute_param_hash(params)
    return f"fp:{env}:{mode}:{tool}:{user_task_scope}:{param_hash}:{version}"


def compute_effective_ttl(
    *,
    tool: str,
    valid_until: datetime | None = None,
    provider_ttl_seconds: int | None = None,
    now: datetime,
) -> int:
    """Compute TTL as min(tool_cap, valid_until_remaining, provider_ttl)."""
    candidates: list[int] = [TOOL_TTL_CAPS.get(tool, 300)]
    if provider_ttl_seconds is not None and provider_ttl_seconds > 0:
        candidates.append(int(provider_ttl_seconds))
    if valid_until is not None:
        remaining = int((valid_until - now).total_seconds())
        candidates.append(max(0, remaining))
    return max(0, min(candidates))


@dataclass(frozen=True)
class CacheLookupResult:
    hit: bool
    payload: dict[str, Any] | None
    cache_key: str
    degraded: bool = False


class TravelCacheService:
    """Redis cache for SUCCESS-only external travel tool results.

    Bypasses gracefully when Redis is unavailable; never blocks MySQL transactions.
    """

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_client: aioredis.Redis | None = None,
        env: str = "dev",
        version: str = DEFAULT_CACHE_VERSION,
        clock: Clock = default_clock,
    ) -> None:
        self._redis_url = redis_url
        self._client = redis_client
        self._owns_client = redis_client is None and redis_url is not None
        self._env = env
        self._version = version
        self._clock = clock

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

    async def get(
        self,
        *,
        mode: str,
        tool: str,
        user_task_scope: str,
        params: dict[str, Any],
    ) -> CacheLookupResult:
        key = build_travel_cache_key(
            env=self._env,
            mode=mode,
            tool=tool,
            user_task_scope=user_task_scope,
            params=params,
            version=self._version,
        )
        client = self._get_client()
        if client is None:
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=True)

        try:
            raw = await client.get(key)
        except Exception:  # noqa: BLE001
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=True)

        if not raw:
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=False)

        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError:
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=False)

        # Re-verify authorization scope, mode, version, and expiry before returning hit
        if (
            envelope.get("user_task_scope") != user_task_scope
            or envelope.get("mode") != mode
            or envelope.get("version") != self._version
            or envelope.get("tool") != tool
        ):
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=False)

        expires_at_raw = envelope.get("expires_at")
        if expires_at_raw:
            expires_at = datetime.fromisoformat(expires_at_raw)
            if expires_at <= self._clock.now_utc():
                return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=False)

        payload = envelope.get("payload")
        if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
            return CacheLookupResult(hit=False, payload=None, cache_key=key, degraded=False)

        return CacheLookupResult(hit=True, payload=payload, cache_key=key, degraded=False)

    async def set_if_success(
        self,
        *,
        mode: str,
        tool: str,
        user_task_scope: str,
        params: dict[str, Any],
        payload: dict[str, Any],
        valid_until: datetime | None = None,
    ) -> tuple[bool, bool]:
        """Cache payload iff status == 'SUCCESS' and effective TTL > 0.

        Returns (stored, degraded).
        """
        if payload.get("status") != "SUCCESS":
            return False, False

        now = self._clock.now_utc()
        provider_ttl = payload.get("ttl_seconds")
        ttl = compute_effective_ttl(
            tool=tool,
            valid_until=valid_until,
            provider_ttl_seconds=int(provider_ttl) if isinstance(provider_ttl, int) else None,
            now=now,
        )
        if ttl <= 0:
            return False, False

        key = build_travel_cache_key(
            env=self._env,
            mode=mode,
            tool=tool,
            user_task_scope=user_task_scope,
            params=params,
            version=self._version,
        )
        client = self._get_client()
        if client is None:
            return False, True

        envelope = {
            "env": self._env,
            "mode": mode,
            "tool": tool,
            "user_task_scope": user_task_scope,
            "version": self._version,
            "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
            "payload": payload,
        }
        try:
            await client.set(key, json.dumps(envelope, ensure_ascii=False), ex=ttl)
            return True, False
        except Exception:  # noqa: BLE001
            return False, True
