from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.app.config import settings
from backend.app.db.checkpoints import CheckpointManager
from backend.app.db.models import User
from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.security import CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from backend.app.main import create_app


async def test_session_login_me_csrf_logout_and_expiry(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    clock = FrozenClock(datetime(2027, 3, 1, 2, 0, 0, tzinfo=UTC))
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        clock=clock,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Unauthenticated /api/me -> 401
        r_unauth = await client.get("/api/me")
        assert r_unauth.status_code == 401

        # 2. Wrong password -> 401
        r_bad = await client.post(
            "/api/session",
            json={"username": "E01", "password": "wrong-password"},
        )
        assert r_bad.status_code == 401

        # 3. Valid login -> 200 + HttpOnly cookie + csrf_token
        r_login = await client.post(
            "/api/session",
            json={"username": "E01", "password": "demo-password-E01"},
        )
        assert r_login.status_code == 200
        set_cookie = r_login.headers.get("set-cookie", "")
        assert f"{SESSION_COOKIE_NAME}=" in set_cookie
        assert "httponly" in set_cookie.lower()

        body = r_login.json()
        csrf_token = body["csrf_token"]
        assert body["user"]["id"] == "E01"
        assert body["user"]["role"] == "employee"
        assert body["user"]["department_id"] == "D_RD"
        assert body["user"]["manager_id"] == "M01"

        # 4. Authenticated /api/me -> 200
        r_me = await client.get("/api/me")
        assert r_me.status_code == 200
        assert r_me.json()["id"] == "E01"
        assert r_me.json()["csrf_token"] == csrf_token

        # 5. Logout without CSRF token -> 403
        r_no_csrf = await client.delete("/api/session")
        assert r_no_csrf.status_code == 403

        # 6. Logout with wrong CSRF token -> 403
        r_bad_csrf = await client.delete(
            "/api/session",
            headers={CSRF_HEADER_NAME: "invalid-token"},
        )
        assert r_bad_csrf.status_code == 403

        # 7. Logout with valid CSRF token -> 200 and revokes session
        r_logout = await client.delete(
            "/api/session",
            headers={CSRF_HEADER_NAME: csrf_token},
        )
        assert r_logout.status_code == 200
        assert (await client.get("/api/me")).status_code == 401

        # 8. Session expiry via FrozenClock -> 401
        r_login2 = await client.post(
            "/api/session",
            json={"username": "E01", "password": "demo-password-E01"},
        )
        assert r_login2.status_code == 200
        clock.advance(seconds=13 * 3600)
        assert (await client.get("/api/me")).status_code == 401


async def test_rbac_approver_scope_and_disabled_account(
    seeded_test_db: None,
    test_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
    test_checkpoint_manager: CheckpointManager,
) -> None:
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)

    # Employee E01 denied approver scope (403)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(
            "/api/session",
            json={"username": "E01", "password": "demo-password-E01"},
        )
        assert r.status_code == 200
        assert (await client.get("/api/me/approver-scope")).status_code == 403

    # Manager M01 allowed approver scope for D_RD only
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(
            "/api/session",
            json={"username": "M01", "password": "demo-password-M01"},
        )
        assert r.status_code == 200
        scope_resp = await client.get("/api/me/approver-scope")
        assert scope_resp.status_code == 200
        scope = scope_resp.json()
        assert scope["role"] == "manager"
        assert scope["managed_department_ids"] == ["D_RD"]
        assert scope["can_approve_leave_l1"] is True
        assert scope["can_approve_leave_l2"] is False
        assert scope["can_approve_trip"] is True

    # HR H01 allowed L2 leave approval scope
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(
            "/api/session",
            json={"username": "H01", "password": "demo-password-H01"},
        )
        assert r.status_code == 200
        scope = (await client.get("/api/me/approver-scope")).json()
        assert scope["role"] == "hr"
        assert scope["can_approve_leave_l2"] is True
        assert scope["can_approve_trip"] is False

    # Disabled user cannot log in (403)
    async with test_session_factory() as session:
        await session.execute(update(User).where(User.id == "E02").values(is_active=False))
        await session.commit()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(
            "/api/session",
            json={"username": "E02", "password": "demo-password-E02"},
        )
        assert r.status_code == 403


async def test_health_endpoint_component_probes_and_no_secret_leak(
    test_engine: AsyncEngine,
    test_checkpoint_manager: CheckpointManager,
) -> None:
    app = create_app(
        db_engine=test_engine,
        checkpoint_manager=test_checkpoint_manager,
        use_test_db=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["components"]["mysql"] == "ok"
    assert body["components"]["checkpoints"] == "ok"
    assert body["components"]["redis"] == "ok"
    assert body["components"]["qdrant"] == "ok"
    assert body["components"]["tracing"] == "disabled"

    # Hard security check: never leak credentials, usernames, or hostnames
    raw_text = resp.text
    parsed_mysql = urlparse(settings.mysql_url)
    for sensitive in (
        parsed_mysql.hostname or "",
        unquote(parsed_mysql.password or ""),
        parsed_mysql.password or "",
        unquote(parsed_mysql.username or ""),
        "mysql://",
        "mysql+aiomysql://",
        "redis://",
        "127.0.0.1",
    ):
        if sensitive:
            assert sensitive not in raw_text, f"Health response leaked sensitive token: {sensitive!r}"
