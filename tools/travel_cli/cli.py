"""Independent CLI MCP client for verifying Travel MCP over stdio.

Strictly zero dependency on OA backend, SQLAlchemy, MySQL, or LLM.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO_ROOT = Path(__file__).resolve().parents[2]


def _build_server_params(mode: str) -> StdioServerParameters:
    env = dict(os.environ)
    env["TRAVEL_MODE"] = mode
    src_path = str(REPO_ROOT / "travel_mcp" / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "travel_mcp.server"],
        env=env,
        cwd=str(REPO_ROOT),
    )


async def run_cli_command(args: argparse.Namespace) -> dict[str, Any]:
    params = _build_server_params(args.mode)
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
            await session.initialize()
            if args.command == "list-tools":
                result = await session.list_tools()
                return {
                    "tools": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "has_output_schema": t.output_schema is not None,
                        }
                        for t in result.tools
                    ]
                }

            if args.command == "search-places":
                res = await session.call_tool(
                    "search_places",
                    {"city": args.city, "keyword": args.keyword},
                )
                return dict(res.structured_content or {})

            if args.command == "plan-route":
                res = await session.call_tool(
                    "plan_route",
                    {
                        "origin_id": args.origin_id,
                        "destination_id": args.destination_id,
                        "mode": args.route_mode,
                    },
                )
                return dict(res.structured_content or {})

            if args.command == "get-weather":
                res = await session.call_tool(
                    "get_weather",
                    {"city": args.city, "date": args.date},
                )
                return dict(res.structured_content or {})

            raise ValueError(f"Unknown command: {args.command}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="travel-cli",
        description="Independent FlowPilot Travel MCP stdio CLI client (zero OA DB dependency)",
    )
    parser.add_argument("--mode", default="replay", choices=["replay", "live"])
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-tools", help="List tools exposed by Travel MCP Server")

    p_search = sub.add_parser("search-places", help="Search places in a city")
    p_search.add_argument("--city", required=True)
    p_search.add_argument("--keyword", required=True)

    p_route = sub.add_parser("plan-route", help="Plan an intra-city route")
    p_route.add_argument("--origin-id", required=True)
    p_route.add_argument("--destination-id", required=True)
    p_route.add_argument("--route-mode", default="transit", choices=["driving", "transit", "walking"])

    p_weather = sub.add_parser("get-weather", help="Get daily weather forecast")
    p_weather.add_argument("--city", required=True)
    p_weather.add_argument("--date", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    output = asyncio.run(run_cli_command(args))
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
