from __future__ import annotations

import httpx
import pytest

from backend.app.config import settings
from backend.app.main import app
from tests.conftest import assert_safe_test_db


def test_safe_test_db_guard() -> None:
    assert assert_safe_test_db("mysql+aiomysql://u:p@host:3306/flowpilot_test") == "flowpilot_test"
    assert (
        assert_safe_test_db("mysql://u:p@host:3306/flowpilot_test_checkpoints")
        == "flowpilot_test_checkpoints"
    )
    for forbidden in (
        "mysql+aiomysql://u:p@host:3306/other_prod_db",
        "mysql+aiomysql://u:p@host:3306/flowpilot",
        "mysql+aiomysql://u:p@host:3306/",
    ):
        with pytest.raises(RuntimeError):
            assert_safe_test_db(forbidden)


def test_checkpoint_pool_kwargs_unquotes_password() -> None:
    kwargs = settings.get_checkpoint_pool_kwargs(use_test_db=True)
    assert kwargs["autocommit"] is True
    assert kwargs["init_command"] == "SET time_zone = '+00:00'"
    assert kwargs["db"].startswith("flowpilot_test")
    assert "%26" not in kwargs["password"]


async def test_health_endpoint() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in {"ok", "degraded", "unhealthy"}
    assert "modes" in body
    assert "components" in body
