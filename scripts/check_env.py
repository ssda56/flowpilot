"""Environment verification script for FlowPilot v3.1.

Checks:
1. Cloud MySQL 8.4 connectivity, existence of all 4 flowpilot* DBs, and UTC session timezone.
2. AIOMySQLSaver import & checkpoint DB connectivity (pool minsize=1, maxsize=3, autocommit=True).
3. Redis PING (REDIS_URL).
4. Qdrant health (QDRANT_URL/healthz).
5. Local embedding model load (BAAI/bge-small-zh-v1.5) and 512-dim output.

Security: Never prints passwords or credential-bearing URIs.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

import aiomysql
import httpx
import redis.asyncio as aioredis
from dotenv import load_dotenv

REQUIRED_DBS = (
    "flowpilot",
    "flowpilot_checkpoints",
    "flowpilot_test",
    "flowpilot_test_checkpoints",
)


def _safe_endpoint(uri: str) -> str:
    parsed = urlparse(uri)
    host = parsed.hostname or "unknown"
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or ""
    return f"{parsed.scheme}://{host}{port}{path}"


async def check_mysql() -> tuple[bool, str]:
    mysql_url = os.environ.get("MYSQL_URL", "")
    if not mysql_url:
        return False, "MYSQL_URL is not set"

    parsed = urlparse(mysql_url)
    conn = await aiomysql.connect(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        autocommit=True,
        connect_timeout=10,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT VERSION()")
            version = (await cur.fetchone())[0]

            await cur.execute("SHOW DATABASES LIKE 'flowpilot%'")
            found_dbs = sorted(row[0] for row in await cur.fetchall())
            missing = [db for db in REQUIRED_DBS if db not in found_dbs]

            await cur.execute("SET time_zone = '+00:00'")
            await cur.execute("SELECT @@session.time_zone")
            tz = (await cur.fetchone())[0]

            if missing:
                return False, f"MySQL {version} missing DBs: {missing}"
            if tz != "+00:00":
                return False, f"MySQL {version} unexpected session timezone: {tz}"
            return (
                True,
                f"MySQL {version} at {_safe_endpoint(mysql_url)}, DBs={found_dbs}, tz={tz}",
            )
    finally:
        conn.close()


async def check_checkpoint_saver() -> tuple[bool, str]:
    from langgraph.checkpoint.mysql.aio import AIOMySQLSaver

    cp_uri = os.environ.get("CHECKPOINT_DB_URI", "")
    if not cp_uri:
        return False, "CHECKPOINT_DB_URI is not set"

    parsed = urlparse(cp_uri)
    pool = await aiomysql.create_pool(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        db=parsed.path.lstrip("/"),
        minsize=1,
        maxsize=3,
        autocommit=True,
        init_command="SET time_zone = '+00:00'",
        connect_timeout=10,
    )
    try:
        saver = AIOMySQLSaver(conn=pool)
        assert saver is not None
        async with pool.acquire() as conn, conn.cursor() as cur:
            await cur.execute("SELECT DATABASE(), @@autocommit, @@session.time_zone")
            db_name, autocommit, tz = await cur.fetchone()
        if autocommit != 1 or tz != "+00:00":
            return False, f"AIOMySQLSaver db={db_name} autocommit={autocommit} tz={tz}"
        return (
            True,
            f"AIOMySQLSaver ready on db={db_name} (pool 1..3, autocommit={autocommit}, tz={tz})",
        )
    finally:
        pool.close()
        await pool.wait_closed()


async def check_redis() -> tuple[bool, str]:
    redis_url = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    client = aioredis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
    try:
        pong = await client.ping()
        if pong:
            return True, f"Redis PING OK at {_safe_endpoint(redis_url)}"
        return False, f"Redis PING returned {pong}"
    finally:
        await client.aclose()


async def check_qdrant() -> tuple[bool, str]:
    qdrant_url = os.environ.get("QDRANT_URL", "http://127.0.0.1:6333").rstrip("/")
    async with httpx.AsyncClient(timeout=3.0) as client:
        resp = await client.get(f"{qdrant_url}/healthz")
        if resp.status_code == 200:
            return True, f"Qdrant healthz OK at {qdrant_url}"
        return False, f"Qdrant healthz returned HTTP {resp.status_code}"


def check_embedding() -> tuple[bool, str]:
    from sentence_transformers import SentenceTransformer

    model_name = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
    model = SentenceTransformer(model_name, local_files_only=True)
    vec = model.encode("FlowPilot 环境自检")
    dim = len(vec)
    if dim != 512:
        return False, f"{model_name} unexpected dimension: {dim} (expected 512)"
    return True, f"{model_name} loaded from local cache, dim={dim}"


async def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    load_dotenv(env_path)

    checks: list[tuple[str, object]] = [
        ("Cloud MySQL 8.4", check_mysql),
        ("AIOMySQLSaver", check_checkpoint_saver),
        ("Redis", check_redis),
        ("Qdrant", check_qdrant),
        ("Embedding Model", check_embedding),
    ]

    all_ok = True
    for name, fn in checks:
        try:
            if asyncio.iscoroutinefunction(fn):
                ok, detail = await fn()
            else:
                ok, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}: {detail}")
        if not ok:
            all_ok = False

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
