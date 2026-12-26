"""Standalone Travel MCP Server entrypoint (stdio).

Exposes exactly 3 read-only tools in M2:
- search_places(city, keyword)
- plan_route(origin_id, destination_id, mode)
- get_weather(city, date)

stdout is strictly reserved for MCP JSON-RPC protocol frames; diagnostics go to stderr.
"""
from __future__ import annotations

import sys


def main() -> None:
    print("travel_mcp skeleton ready (implement tools in M2)", file=sys.stderr)


if __name__ == "__main__":
    main()
