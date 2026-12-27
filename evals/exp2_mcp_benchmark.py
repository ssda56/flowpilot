"""Experiment 2: Travel MCP protocol overhead, reuse, fault recovery, and contract drift.

Outputs:
- evals/reports/exp2_mcp_report.json
- evals/reports/exp2_mcp_report.md

Usage:
    uv run python evals/exp2_mcp_benchmark.py
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(REPO_ROOT / "travel_mcp" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mcp.types import Tool
from travel_mcp.adapters import ReplayTravelAdapter

from backend.app.config import settings
from backend.app.infrastructure.cache import TravelCacheService
from backend.app.integrations.travel_mcp_client import (
    EXPECTED_TRAVEL_TOOLS,
    MCPContractError,
    TravelMCPGateway,
    validate_tool_schemas,
)

REPORTS_DIR = REPO_ROOT / "evals" / "reports"


async def run_experiment() -> dict[str, Any]:
    # 1. Direct in-process adapter baseline (10 calls)
    direct_adapter = ReplayTravelAdapter()
    direct_ms: list[float] = []
    for _ in range(10):
        t0 = time.perf_counter()
        res = await direct_adapter.plan_route("SH_HONGQIAO_STN", "SH_LUJIAZUI_HQ", "transit")
        assert res.status == "SUCCESS"
        direct_ms.append((time.perf_counter() - t0) * 1000.0)

    # 2. Backend MCP Gateway stdio cold connect + warm calls + Redis cached calls
    scope = uuid.uuid4().hex
    cache = TravelCacheService(redis_url=settings.redis_url, env="eval", version="exp2")
    gw = TravelMCPGateway(mode="replay", cache=cache)
    mcp_warm_ms: list[float] = []
    mcp_cached_ms: list[float] = []
    try:
        t0 = time.perf_counter()
        await gw.connect()
        cold_connect_ms = (time.perf_counter() - t0) * 1000.0

        # Warm uncached calls (distinct scopes to bypass cache)
        for idx in range(10):
            t1 = time.perf_counter()
            r = await gw.call_tool(
                "plan_route",
                {
                    "origin_id": "SH_HONGQIAO_STN",
                    "destination_id": "SH_LUJIAZUI_HQ",
                    "mode": "transit",
                },
                user_task_scope=f"{scope}-uncached-{idx}",
            )
            assert r.status == "SUCCESS" and r.cache_hit is False
            mcp_warm_ms.append((time.perf_counter() - t1) * 1000.0)

        # Warm Redis-cached calls
        for _ in range(10):
            t2 = time.perf_counter()
            r = await gw.call_tool(
                "plan_route",
                {
                    "origin_id": "SH_HONGQIAO_STN",
                    "destination_id": "SH_LUJIAZUI_HQ",
                    "mode": "transit",
                },
                user_task_scope=f"{scope}-uncached-0",
            )
            assert r.status == "SUCCESS" and r.cache_hit is True
            mcp_cached_ms.append((time.perf_counter() - t2) * 1000.0)

        # 3. Fault injection: connection drop & automatic 1x reconnect
        gen_before = gw.generation
        await gw.force_drop_connection()
        t3 = time.perf_counter()
        rec = await gw.call_tool(
            "search_places",
            {"city": "北京", "keyword": "北京南"},
            user_task_scope=f"{scope}-fault",
        )
        reconnect_ms = (time.perf_counter() - t3) * 1000.0
        fault_recovered = rec.status == "SUCCESS" and gw.generation > gen_before
    finally:
        await gw.close()
        await cache.aclose()

    # 4. Independent CLI reuse (zero OA DB)
    t4 = time.perf_counter()
    cli_proc = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "travel_cli" / "cli.py"),
            "plan-route",
            "--origin-id",
            "SH_HONGQIAO_STN",
            "--destination-id",
            "SH_LUJIAZUI_HQ",
            "--route-mode",
            "transit",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    cli_ms = (time.perf_counter() - t4) * 1000.0
    cli_ok = json.loads(cli_proc.stdout).get("status") == "SUCCESS"

    # 5. Contract drift rejection
    valid_schema = {"type": "object", "properties": {"status": {"type": "string"}}}
    base_tools = [
        Tool(name=n, inputSchema={"type": "object"}, outputSchema=valid_schema)
        for n in sorted(EXPECTED_TRAVEL_TOOLS)
    ]
    unregistered_rejected = False
    try:
        validate_tool_schemas(
            [*base_tools, Tool(name="evil_tool", inputSchema={"type": "object"}, outputSchema=valid_schema)]
        )
    except MCPContractError:
        unregistered_rejected = True

    missing_schema_rejected = False
    try:
        validate_tool_schemas(
            [
                Tool(name="search_places", inputSchema={"type": "object"}, outputSchema=None),
                Tool(name="plan_route", inputSchema={"type": "object"}, outputSchema=valid_schema),
                Tool(name="get_weather", inputSchema={"type": "object"}, outputSchema=valid_schema),
            ]
        )
    except MCPContractError:
        missing_schema_rejected = True

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "replay",
        "latency_ms": {
            "direct_adapter_p50": round(statistics.median(direct_ms), 2),
            "mcp_cold_connect": round(cold_connect_ms, 2),
            "mcp_stdio_warm_p50": round(statistics.median(mcp_warm_ms), 2),
            "mcp_redis_cached_p50": round(statistics.median(mcp_cached_ms), 2),
            "cli_oneshot_total": round(cli_ms, 2),
            "fault_reconnect_total": round(reconnect_ms, 2),
        },
        "checks": {
            "cli_reuse_passed": cli_ok,
            "fault_drop_recovered": fault_recovered,
            "unregistered_tool_rejected": unregistered_rejected,
            "missing_output_schema_rejected": missing_schema_rejected,
        },
    }


def _render_markdown(report: dict[str, Any]) -> str:
    lat = report["latency_ms"]
    chk = report["checks"]
    return "\n".join(
        [
            "# 实验二：Travel MCP 协议开销、复用、故障恢复与契约变更报告",
            "",
            f"- 生成时间（UTC）：`{report['generated_at']}`",
            f"- 运行模式：`{report['mode']}`（离线可复现回放）",
            "",
            "## 1. 延迟与协议开销对比",
        "",
        "直调、热调用和缓存命中各测 10 次，取中位数。冷启动、CLI 与重连各测一次。",
        "每轮使用独立的缓存作用域。计时包括本机进程调度，不包含外部地图服务延迟。",
            "",
            "| 场景 | 延迟 (ms) | 说明 |",
            "|---|---:|---|",
            f"| Direct Adapter（进程内直调 P50） | {lat['direct_adapter_p50']} | 无跨进程序列化基线 |",
            f"| MCP stdio 冷启动 + `tools/list` 校验 | {lat['mcp_cold_connect']} | 启动子进程并校验 3 工具 `outputSchema` |",
            f"| MCP stdio 热调用（未命中缓存 P50） | {lat['mcp_stdio_warm_p50']} | 常驻 stdio 连接 JSON-RPC 往返 |",
            f"| MCP + Redis 命中缓存（P50） | {lat['mcp_redis_cached_p50']} | `SUCCESS` 结果缓存 + 作用域重验 |",
            f"| 独立 CLI 单次执行（含冷启动） | {lat['cli_oneshot_total']} | `tools/travel_cli/cli.py` 零 OA DB 复用 |",
            f"| 断连故障重连恢复 | {lat['fault_reconnect_total']} | 代次递增丢弃旧连接并 1 次重连成功 |",
            "",
            "## 2. 复用、容错与契约防漂移校验",
            "",
            f"- 独立 CLI 复用通过：`{chk['cli_reuse_passed']}`",
            f"- 子进程断连自动重连恢复：`{chk['fault_drop_recovered']}`",
            f"- 未登记工具拒绝注册：`{chk['unregistered_tool_rejected']}`",
            f"- 缺失 `outputSchema` 拒绝注册：`{chk['missing_output_schema_rejected']}`",
            "",
        ]
    )


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(run_experiment())
    json_path = REPORTS_DIR / "exp2_mcp_report.json"
    md_path = REPORTS_DIR / "exp2_mcp_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    print(f"Wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
