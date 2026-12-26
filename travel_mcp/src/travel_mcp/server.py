"""Standalone Travel MCP Server entrypoint (stdio).

Exposes exactly 3 read-only tools with Pydantic outputSchema:
- search_places(city, keyword)
- plan_route(origin_id, destination_id, mode)
- get_weather(city, date)

stdout is strictly reserved for MCP JSON-RPC protocol frames; all logging goes to stderr.
"""

from __future__ import annotations

import logging
import os
import sys

from mcp.server.mcpserver import MCPServer

from travel_mcp.adapters import TravelAdapter, build_adapter
from travel_mcp.models import (
    GetWeatherOutput,
    PlanRouteOutput,
    RouteMode,
    SearchPlacesOutput,
)

# Force all logging to stderr so stdout stays strictly clean for MCP JSON-RPC frames.
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="%(asctime)s [travel_mcp] %(levelname)s %(message)s",
)
logger = logging.getLogger("travel_mcp")


def create_server(adapter: TravelAdapter | None = None) -> MCPServer:
    resolved_adapter = adapter or build_adapter()
    server = MCPServer("flowpilot-travel-mcp")

    @server.tool(
        name="search_places",
        description="Search candidate places/POIs in a Chinese city by keyword (read-only).",
        structured_output=True,
    )
    async def search_places(city: str, keyword: str) -> SearchPlacesOutput:
        return await resolved_adapter.search_places(city, keyword)

    @server.tool(
        name="plan_route",
        description="Plan intra-city route duration and distance between two place IDs (read-only).",
        structured_output=True,
    )
    async def plan_route(
        origin_id: str,
        destination_id: str,
        mode: RouteMode = "transit",
    ) -> PlanRouteOutput:
        return await resolved_adapter.plan_route(origin_id, destination_id, mode)

    @server.tool(
        name="get_weather",
        description="Query daily weather forecast for a city and ISO date YYYY-MM-DD (read-only).",
        structured_output=True,
    )
    async def get_weather(city: str, date: str) -> GetWeatherOutput:
        return await resolved_adapter.get_weather(city, date)

    return server


def main() -> None:
    mode = os.environ.get("TRAVEL_MODE", "replay")
    logger.info("Starting flowpilot-travel-mcp (stdio, mode=%s)", mode)
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
