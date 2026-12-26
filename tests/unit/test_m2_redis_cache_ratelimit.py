from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from backend.app.config import settings
from backend.app.infrastructure.cache import (
    TravelCacheService,
    build_travel_cache_key,
    compute_effective_ttl,
)
from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.rate_limit import RateLimiter, RateLimitExceededError


def test_cache_key_format_and_min_ttl_calculation_t40() -> None:
    key = build_travel_cache_key(
        env="dev",
        mode="replay",
        tool="plan_route",
        user_task_scope="E01:trip",
        params={"origin_id": "A", "destination_id": "B", "mode": "transit"},
        version="v1",
    )
    parts = key.split(":")
    assert parts[0] == "fp"
    assert parts[1] == "dev"
    assert parts[2] == "replay"
    assert parts[3] == "plan_route"
    assert parts[4] == "E01"
    assert parts[-1] == "v1"

    now = datetime(2027, 3, 1, 0, 0, 0, tzinfo=UTC)
    # plan_route cap is 600s; provider_ttl=900s; valid_until=120s -> min is 120s
    assert (
        compute_effective_ttl(
            tool="plan_route",
            valid_until=now + timedelta(seconds=120),
            provider_ttl_seconds=900,
            now=now,
        )
        == 120
    )
    # search_places cap 86400s vs provider 3600s -> 3600s
    assert (
        compute_effective_ttl(
            tool="search_places",
            valid_until=None,
            provider_ttl_seconds=3600,
            now=now,
        )
        == 3600
    )


async def test_redis_cache_success_only_scope_verification_and_outage_bypass_t40() -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 0, 0, 0, tzinfo=UTC))
    scope = f"test-{uuid.uuid4().hex[:8]}"
    cache = TravelCacheService(redis_url=settings.redis_url, env="test", version="v1", clock=clock)
    params = {"city": "上海", "date": "2027-03-10"}

    try:
        # 1. PARTIAL / error results must NOT be cached
        stored_partial, deg = await cache.set_if_success(
            mode="replay",
            tool="get_weather",
            user_task_scope=scope,
            params=params,
            payload={"status": "PARTIAL", "city": "上海"},
        )
        assert stored_partial is False
        assert deg is False

        # 2. SUCCESS result IS cached and hits on same scope
        stored_ok, deg = await cache.set_if_success(
            mode="replay",
            tool="get_weather",
            user_task_scope=scope,
            params=params,
            payload={"status": "SUCCESS", "city": "上海", "condition": "晴", "ttl_seconds": 1800},
        )
        assert stored_ok is True
        assert deg is False

        hit = await cache.get(mode="replay", tool="get_weather", user_task_scope=scope, params=params)
        assert hit.hit is True
        assert hit.payload is not None
        assert hit.payload["condition"] == "晴"

        # 3. Different scope or version misses
        miss_scope = await cache.get(
            mode="replay", tool="get_weather", user_task_scope="other-user", params=params
        )
        assert miss_scope.hit is False

        # 4. Expired according to FrozenClock misses even if Redis TTL hasn't elapsed
        clock.advance(seconds=1801)
        miss_exp = await cache.get(
            mode="replay", tool="get_weather", user_task_scope=scope, params=params
        )
        assert miss_exp.hit is False
    finally:
        await cache.aclose()

    # 5. Redis outage gracefully bypasses cache without raising
    broken_cache = TravelCacheService(
        redis_url="redis://127.0.0.1:1/0", env="test", version="v1", clock=clock
    )
    try:
        res = await broken_cache.get(
            mode="replay", tool="get_weather", user_task_scope=scope, params=params
        )
        assert res.hit is False
        assert res.degraded is True
    finally:
        await broken_cache.aclose()


async def test_atomic_rate_limiter_429_and_in_process_degradation_t43() -> None:
    scope = f"rl-test-{uuid.uuid4().hex[:8]}"
    limiter = RateLimiter(redis_url=settings.redis_url)
    try:
        d1 = await limiter.enforce(scope, limit=2, window_seconds=30)
        d2 = await limiter.enforce(scope, limit=2, window_seconds=30)
        assert d1.allowed is True and d1.degraded is False
        assert d2.allowed is True and d2.remaining == 0

        with pytest.raises(RateLimitExceededError) as exc_info:
            await limiter.enforce(scope, limit=2, window_seconds=30)
        assert exc_info.value.status_code == 429
    finally:
        await limiter.aclose()

    # Redis unreachable -> conservative in-process fallback (limit=4 -> conservative 2)
    degraded_limiter = RateLimiter(redis_url="redis://127.0.0.1:1/0")
    try:
        fb1 = await degraded_limiter.enforce("fallback-bucket", limit=4, window_seconds=30)
        fb2 = await degraded_limiter.enforce("fallback-bucket", limit=4, window_seconds=30)
        assert fb1.degraded is True
        assert fb2.degraded is True
        with pytest.raises(RateLimitExceededError) as exc_info:
            await degraded_limiter.enforce("fallback-bucket", limit=4, window_seconds=30)
        assert exc_info.value.status_code == 429
    finally:
        await degraded_limiter.aclose()
