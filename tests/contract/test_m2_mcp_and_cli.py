from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mcp.types import Tool
from travel_mcp.adapters import LiveTravelAdapter

from backend.app.integrations.travel_mcp_client import (
    EXPECTED_TRAVEL_TOOLS,
    MCPContractError,
    TravelMCPGateway,
    validate_tool_schemas,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_travel_mcp_stdio_gateway_tools_and_calls_t19() -> None:
    gw = TravelMCPGateway(mode="replay")
    try:
        tools = await gw.connect()
        assert set(tools.keys()) == EXPECTED_TRAVEL_TOOLS
        for tool in tools.values():
            assert tool.output_schema is not None
        assert gw.generation == 1

        p_res = await gw.call_tool("search_places", {"city": "上海", "keyword": "虹桥"})
        assert p_res.status == "SUCCESS"
        assert p_res.payload["places"][0]["place_id"] == "SH_HONGQIAO_STN"

        r_res = await gw.call_tool(
            "plan_route",
            {
                "origin_id": "SH_HONGQIAO_STN",
                "destination_id": "SH_LUJIAZUI_HQ",
                "mode": "transit",
            },
        )
        assert r_res.status == "SUCCESS"
        assert r_res.payload["duration_minutes"] == 48

        w_res = await gw.call_tool("get_weather", {"city": "上海", "date": "2027-03-10"})
        assert w_res.status == "SUCCESS"
        assert w_res.payload["condition"] == "多云转小雨"

        # Outside replay date -> PARTIAL
        w_partial = await gw.call_tool("get_weather", {"city": "上海", "date": "2027-09-01"})
        assert w_partial.status == "PARTIAL"
    finally:
        await gw.close()


def test_independent_travel_cli_has_zero_oa_db_dependency_and_works_t20() -> None:
    cli_path = REPO_ROOT / "tools" / "travel_cli" / "cli.py"
    tree = ast.parse(cli_path.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])

    for forbidden in ("backend", "sqlalchemy", "aiomysql", "pymysql", "langchain", "langgraph"):
        assert forbidden not in imported_roots

    proc = subprocess.run(
        [
            sys.executable,
            str(cli_path),
            "plan-route",
            "--origin-id",
            "SH_HONGQIAO_STN",
            "--destination-id",
            "SH_LUJIAZUI_HQ",
            "--route-mode",
            "driving",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    out = json.loads(proc.stdout)
    assert out["status"] == "SUCCESS"
    assert out["duration_minutes"] == 40


async def test_live_adapter_no_silent_replay_fallback_and_5day_partial_t21() -> None:
    adapter = LiveTravelAdapter(amap_api_key="", openweather_api_key="")

    # Missing key in live mode must return NON_RETRYABLE_ERROR, never silently switch to replay
    p = await adapter.search_places("上海", "虹桥")
    assert p.status == "NON_RETRYABLE_ERROR"
    assert p.provider == "amap"

    r = await adapter.plan_route("SH_HONGQIAO_STN", "SH_LUJIAZUI_HQ", "transit")
    assert r.status == "NON_RETRYABLE_ERROR"
    assert r.provider == "amap"

    # >5 days out returns PARTIAL
    far_date = (datetime.now(UTC).date() + timedelta(days=10)).isoformat()
    w = await adapter.get_weather("上海", far_date)
    assert w.status == "PARTIAL"
    assert w.provider == "openweather"


def test_mcp_contract_schema_validation_rejects_unregistered_or_missing_schema_t41() -> None:
    valid_schema = {"type": "object", "properties": {"status": {"type": "string"}}}
    base_tools = [
        Tool(name=n, inputSchema={"type": "object"}, outputSchema=valid_schema)
        for n in sorted(EXPECTED_TRAVEL_TOOLS)
    ]
    assert set(validate_tool_schemas(base_tools).keys()) == EXPECTED_TRAVEL_TOOLS

    # Unregistered tool rejected
    with pytest.raises(MCPContractError, match="unapproved"):
        validate_tool_schemas(
            [
                *base_tools,
                Tool(name="drop_database", inputSchema={"type": "object"}, outputSchema=valid_schema),
            ]
        )

    # Missing outputSchema rejected
    with pytest.raises(MCPContractError, match="outputSchema"):
        validate_tool_schemas(
            [
                Tool(name="search_places", inputSchema={"type": "object"}, outputSchema=None),
                Tool(name="plan_route", inputSchema={"type": "object"}, outputSchema=valid_schema),
                Tool(name="get_weather", inputSchema={"type": "object"}, outputSchema=valid_schema),
            ]
        )


async def test_mcp_gateway_reconnects_after_drop_and_tracks_generation_t42() -> None:
    gw = TravelMCPGateway(mode="replay")
    try:
        await gw.connect()
        gen1 = gw.generation
        assert gen1 == 1

        # Simulate subprocess crash / dropped connection
        await gw.force_drop_connection()
        assert gw.generation == 2

        # Next call transparently reconnects on a new generation
        res = await gw.call_tool("search_places", {"city": "北京", "keyword": "北京南"})
        assert res.status == "SUCCESS"
        assert gw.generation == 3
        assert res.generation == 3
    finally:
        await gw.close()
