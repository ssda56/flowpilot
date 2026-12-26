from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from backend.app.agents.contracts import TravelPlanOutput
from backend.app.integrations.model_gateway import ExecutionBudget, ModelGateway
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.prompts import get_travel_system_prompt

TraceCallback = Callable[[str, str, str, str, int, dict[str, Any], dict[str, Any]], None]

CITY_DEFAULT_ORIGINS: dict[str, str] = {
    "上海": "虹桥",
    "北京": "北京南",
    "深圳": "深圳北",
    "杭州": "杭州东",
}
CITY_DEFAULT_DESTS: dict[str, str] = {
    "上海": "陆家嘴",
    "北京": "中关村",
    "深圳": "南山",
    "杭州": "滨江",
}


class TravelAgent:
    """Constrained Travel Agent: ONLY calls Travel MCP read-only tools under strict budget."""

    def __init__(
        self,
        *,
        model_gateway: ModelGateway,
        mcp_gateway: TravelMCPGateway | None,
    ) -> None:
        self._model = model_gateway
        self._mcp = mcp_gateway

    async def plan_intra_city(
        self,
        *,
        city: str,
        origin_keyword: str | None,
        destination_keyword: str | None,
        target_date: str,
        route_mode: str = "transit",
        user_task_scope: str = "system:trip",
        budget: ExecutionBudget,
        on_trace: TraceCallback | None = None,
    ) -> TravelPlanOutput:
        if self._mcp is None:
            return TravelPlanOutput(
                city=city,
                mode=route_mode,
                degraded=True,
                notes=["Travel MCP gateway not wired"],
            )

        orig_kw = origin_keyword or CITY_DEFAULT_ORIGINS.get(city, "高铁站")
        dest_kw = destination_keyword or CITY_DEFAULT_DESTS.get(city, "科技园")

        # Batch 1 (size 2 <= 3): search origin & destination places in parallel
        budget.consume_mcp_batch(2)
        t0 = time.perf_counter()
        orig_res, dest_res = await asyncio.gather(
            self._mcp.call_tool(
                "search_places",
                {"city": city, "keyword": orig_kw},
                user_task_scope=user_task_scope,
            ),
            self._mcp.call_tool(
                "search_places",
                {"city": city, "keyword": dest_kw},
                user_task_scope=user_task_scope,
            ),
        )
        lat1 = int((time.perf_counter() - t0) * 1000)
        if on_trace:
            on_trace(
                "travel",
                "mcp",
                "search_places",
                "ok" if orig_res.status == "SUCCESS" else "degraded",
                lat1,
                {"city": city, "keywords": [orig_kw, dest_kw]},
                {"orig_status": orig_res.status, "dest_status": dest_res.status},
            )

        orig_places = orig_res.payload.get("places", [])
        dest_places = dest_res.payload.get("places", [])
        orig_id = orig_places[0]["place_id"] if orig_places else None
        orig_name = orig_places[0]["name"] if orig_places else orig_kw
        dest_id = dest_places[0]["place_id"] if dest_places else None
        dest_name = dest_places[0]["name"] if dest_places else dest_kw

        commute_minutes = 0
        weather_status = "PARTIAL"
        weather_summary: str | None = None
        notes: list[str] = []
        degraded = False

        # Batch 2 (size 2 <= 3): plan_route + get_weather in parallel
        t1 = time.perf_counter()
        if orig_id and dest_id:
            budget.consume_mcp_batch(2)
            route_res, weather_res = await asyncio.gather(
                self._mcp.call_tool(
                    "plan_route",
                    {"origin_id": orig_id, "destination_id": dest_id, "mode": route_mode},
                    user_task_scope=user_task_scope,
                ),
                self._mcp.call_tool(
                    "get_weather",
                    {"city": city, "date": target_date},
                    user_task_scope=user_task_scope,
                ),
            )
            if route_res.status == "SUCCESS":
                commute_minutes = int(route_res.payload.get("duration_minutes") or 0)
                if route_res.payload.get("summary"):
                    notes.append(str(route_res.payload["summary"]))
            else:
                degraded = True
                notes.append(str(route_res.payload.get("message") or "Route unavailable"))
        else:
            budget.consume_mcp_batch(1)
            weather_res = await self._mcp.call_tool(
                "get_weather",
                {"city": city, "date": target_date},
                user_task_scope=user_task_scope,
            )
            degraded = True
            notes.append("Origin or destination place could not be resolved")

        weather_status = weather_res.status
        if weather_res.status == "SUCCESS":
            cond = weather_res.payload.get("condition", "")
            tmin = weather_res.payload.get("temp_min_c", "")
            tmax = weather_res.payload.get("temp_max_c", "")
            adv = weather_res.payload.get("advisory", "")
            weather_summary = f"{cond} ({tmin}~{tmax}°C) {adv}".strip()
        else:
            weather_summary = str(weather_res.payload.get("message") or "天气预报暂不可用")

        lat2 = int((time.perf_counter() - t1) * 1000)
        if on_trace:
            on_trace(
                "travel",
                "mcp",
                "plan_route+get_weather",
                "ok" if not degraded else "degraded",
                lat2,
                {"origin_id": orig_id, "destination_id": dest_id, "date": target_date},
                {"commute_minutes": commute_minutes, "weather_status": weather_status},
            )

        plan_dict = {
            "city": city,
            "origin_place_id": orig_id,
            "destination_place_id": dest_id,
            "origin_name": orig_name,
            "destination_name": dest_name,
            "mode": route_mode,
            "commute_minutes": commute_minutes,
            "weather_status": weather_status,
            "weather_summary": weather_summary,
            "degraded": degraded,
            "notes": notes,
        }

        # Structured synthesis via Travel Agent LLM (counts toward Travel <= 5 budget)
        if self._model.provider == "mock":
            # Ensure budget accounting runs even in mock mode
            mock_gw = ModelGateway(
                provider="mock",
                mock_responder=lambda *_args: json.dumps(plan_dict, ensure_ascii=False),
            )
            t2 = time.perf_counter()
            out = await mock_gw.invoke_structured(
                agent="travel",
                schema=TravelPlanOutput,
                system_prompt=get_travel_system_prompt(),
                user_prompt=json.dumps(plan_dict, ensure_ascii=False),
                budget=budget,
            )
            if on_trace:
                on_trace(
                    "travel",
                    "llm",
                    "travel_synthesize",
                    "ok",
                    int((time.perf_counter() - t2) * 1000),
                    {"city": city},
                    {"commute_minutes": out.commute_minutes},
                )
            return out

        t2 = time.perf_counter()
        out = await self._model.invoke_structured(
            agent="travel",
            schema=TravelPlanOutput,
            system_prompt=get_travel_system_prompt(),
            user_prompt=(
                f"请根据以下 Travel MCP 返回的事实数据输出 TravelPlanOutput JSON：\n"
                f"{json.dumps(plan_dict, ensure_ascii=False)}"
            ),
            budget=budget,
        )
        if on_trace:
            on_trace(
                "travel",
                "llm",
                "travel_synthesize",
                "ok",
                int((time.perf_counter() - t2) * 1000),
                {"city": city},
                {"commute_minutes": out.commute_minutes},
            )
        return out
