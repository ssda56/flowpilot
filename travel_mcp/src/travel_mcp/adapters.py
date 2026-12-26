from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from travel_mcp.models import (
    GetWeatherOutput,
    PlaceCandidate,
    PlanRouteOutput,
    RouteMode,
    SearchPlacesOutput,
)

DEFAULT_REPLAY_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "travel_replay" / "travel_replay_data.json"
)


class TravelAdapter(Protocol):
    async def search_places(self, city: str, keyword: str) -> SearchPlacesOutput: ...

    async def plan_route(
        self,
        origin_id: str,
        destination_id: str,
        mode: RouteMode,
    ) -> PlanRouteOutput: ...

    async def get_weather(self, city: str, target_date: str) -> GetWeatherOutput: ...


class ReplayTravelAdapter:
    """Deterministic offline replay adapter backed by fixtures/travel_replay."""

    def __init__(self, fixture_path: Path | None = None) -> None:
        path = fixture_path or Path(os.environ.get("TRAVEL_REPLAY_PATH", str(DEFAULT_REPLAY_PATH)))
        self._data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    async def search_places(self, city: str, keyword: str) -> SearchPlacesOutput:
        city_clean = city.strip()
        kw_clean = keyword.strip()
        if not city_clean or not kw_clean:
            return SearchPlacesOutput(
                status="NON_RETRYABLE_ERROR",
                provider="replay",
                city=city_clean,
                keyword=kw_clean,
                message="city and keyword are required",
            )

        city_places = self._data.get("places", {}).get(city_clean, [])
        matches: list[PlaceCandidate] = []
        for item in city_places:
            haystack = " ".join([item["name"], item["address"], *item.get("keywords", [])])
            if kw_clean in haystack:
                matches.append(
                    PlaceCandidate(
                        place_id=item["place_id"],
                        name=item["name"],
                        city=item["city"],
                        address=item["address"],
                        lat=float(item["lat"]),
                        lng=float(item["lng"]),
                    )
                )

        if not matches:
            return SearchPlacesOutput(
                status="PARTIAL",
                provider="replay",
                city=city_clean,
                keyword=kw_clean,
                places=[],
                ttl_seconds=3600,
                message=f"No replay places matched '{kw_clean}' in {city_clean}",
            )

        return SearchPlacesOutput(
            status="SUCCESS",
            provider="replay",
            city=city_clean,
            keyword=kw_clean,
            places=matches,
            ttl_seconds=86400,
        )

    async def plan_route(
        self,
        origin_id: str,
        destination_id: str,
        mode: RouteMode,
    ) -> PlanRouteOutput:
        if mode not in ("driving", "transit", "walking"):
            return PlanRouteOutput(
                status="NON_RETRYABLE_ERROR",
                provider="replay",
                origin_id=origin_id,
                destination_id=destination_id,
                mode="driving",
                message=f"Unsupported route mode: {mode}",
            )

        for route in self._data.get("routes", []):
            if (
                route["origin_id"] == origin_id
                and route["destination_id"] == destination_id
                and route["mode"] == mode
            ):
                return PlanRouteOutput(
                    status="SUCCESS",
                    provider="replay",
                    origin_id=origin_id,
                    destination_id=destination_id,
                    mode=mode,
                    duration_minutes=int(route["duration_minutes"]),
                    distance_km=float(route["distance_km"]),
                    estimated_fare_cny=str(route["estimated_fare_cny"]),
                    summary=str(route["summary"]),
                    ttl_seconds=600,
                )

        return PlanRouteOutput(
            status="PARTIAL",
            provider="replay",
            origin_id=origin_id,
            destination_id=destination_id,
            mode=mode,
            message=f"No replay route found for {origin_id} -> {destination_id} ({mode})",
        )

    async def get_weather(self, city: str, target_date: str) -> GetWeatherOutput:
        city_clean = city.strip()
        try:
            date.fromisoformat(target_date)
        except ValueError:
            return GetWeatherOutput(
                status="NON_RETRYABLE_ERROR",
                provider="replay",
                city=city_clean,
                date=target_date,
                message="Invalid ISO date format (expected YYYY-MM-DD)",
            )

        city_weather = self._data.get("weather", {}).get(city_clean, {})
        record = city_weather.get(target_date)
        if record is None:
            return GetWeatherOutput(
                status="PARTIAL",
                provider="replay",
                city=city_clean,
                date=target_date,
                message=f"Forecast unavailable for {city_clean} on {target_date} (outside 5-day window)",
            )

        return GetWeatherOutput(
            status="SUCCESS",
            provider="replay",
            city=city_clean,
            date=target_date,
            condition=str(record["condition"]),
            temp_min_c=float(record["temp_min_c"]),
            temp_max_c=float(record["temp_max_c"]),
            advisory=str(record["advisory"]),
            ttl_seconds=1800,
        )


class LiveTravelAdapter:
    """Live external adapter (Amap v3 + OpenWeather 5-day forecast).

    Never silently falls back to replay on errors or missing API keys.
    """

    AMAP_BASE = "https://restapi.amap.com/v3"
    OPENWEATHER_BASE = "https://api.openweathermap.org/data/2.5"

    def __init__(
        self,
        *,
        amap_api_key: str | None = None,
        openweather_api_key: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._amap_key = (
            amap_api_key if amap_api_key is not None else os.environ.get("AMAP_API_KEY", "")
        ).strip()
        self._ow_key = (
            openweather_api_key
            if openweather_api_key is not None
            else os.environ.get("OPENWEATHER_API_KEY", "")
        ).strip()
        self._timeout = timeout

    async def search_places(self, city: str, keyword: str) -> SearchPlacesOutput:
        if not self._amap_key:
            return SearchPlacesOutput(
                status="NON_RETRYABLE_ERROR",
                provider="amap",
                city=city,
                keyword=keyword,
                message="AMAP_API_KEY is not configured for live mode",
            )
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    f"{self.AMAP_BASE}/place/text",
                    params={
                        "key": self._amap_key,
                        "city": city,
                        "keywords": keyword,
                        "citylimit": "true",
                        "offset": 5,
                    },
                )
            if resp.status_code >= 500 or resp.status_code == 429:
                return SearchPlacesOutput(
                    status="RETRYABLE_ERROR",
                    provider="amap",
                    city=city,
                    keyword=keyword,
                    message=f"Amap upstream HTTP {resp.status_code}",
                )
            data = resp.json()
            if data.get("status") != "1":
                return SearchPlacesOutput(
                    status="NON_RETRYABLE_ERROR",
                    provider="amap",
                    city=city,
                    keyword=keyword,
                    message=f"Amap error: {data.get('info', 'unknown')}",
                )
            places: list[PlaceCandidate] = []
            for poi in data.get("pois", [])[:5]:
                loc = str(poi.get("location", "0,0")).split(",")
                lng = float(loc[0]) if len(loc) == 2 else 0.0
                lat = float(loc[1]) if len(loc) == 2 else 0.0
                places.append(
                    PlaceCandidate(
                        place_id=f"{lng},{lat}",
                        name=str(poi.get("name", "")),
                        city=str(poi.get("cityname", city)),
                        address=str(poi.get("address", "")),
                        lat=lat,
                        lng=lng,
                    )
                )
            return SearchPlacesOutput(
                status="SUCCESS" if places else "PARTIAL",
                provider="amap",
                city=city,
                keyword=keyword,
                places=places,
                ttl_seconds=86400,
                message=None if places else "No places found",
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            return SearchPlacesOutput(
                status="RETRYABLE_ERROR",
                provider="amap",
                city=city,
                keyword=keyword,
                message=f"Network error contacting Amap: {type(exc).__name__}",
            )

    async def plan_route(
        self,
        origin_id: str,
        destination_id: str,
        mode: RouteMode,
    ) -> PlanRouteOutput:
        if not self._amap_key:
            return PlanRouteOutput(
                status="NON_RETRYABLE_ERROR",
                provider="amap",
                origin_id=origin_id,
                destination_id=destination_id,
                mode=mode,
                message="AMAP_API_KEY is not configured for live mode",
            )
        endpoint = {
            "driving": "direction/driving",
            "transit": "direction/transit/integrated",
            "walking": "direction/walking",
        }.get(mode)
        if not endpoint:
            return PlanRouteOutput(
                status="NON_RETRYABLE_ERROR",
                provider="amap",
                origin_id=origin_id,
                destination_id=destination_id,
                mode="driving",
                message=f"Unsupported route mode: {mode}",
            )
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    f"{self.AMAP_BASE}/{endpoint}",
                    params={
                        "key": self._amap_key,
                        "origin": origin_id,
                        "destination": destination_id,
                    },
                )
            if resp.status_code >= 500 or resp.status_code == 429:
                return PlanRouteOutput(
                    status="RETRYABLE_ERROR",
                    provider="amap",
                    origin_id=origin_id,
                    destination_id=destination_id,
                    mode=mode,
                    message=f"Amap upstream HTTP {resp.status_code}",
                )
            data = resp.json()
            if data.get("status") != "1":
                return PlanRouteOutput(
                    status="NON_RETRYABLE_ERROR",
                    provider="amap",
                    origin_id=origin_id,
                    destination_id=destination_id,
                    mode=mode,
                    message=f"Amap route error: {data.get('info', 'unknown')}",
                )
            route = data.get("route", {})
            paths = route.get("paths") or route.get("transits") or []
            if not paths:
                return PlanRouteOutput(
                    status="PARTIAL",
                    provider="amap",
                    origin_id=origin_id,
                    destination_id=destination_id,
                    mode=mode,
                    message="No route paths returned",
                )
            best = paths[0]
            duration_min = max(1, int(float(best.get("duration", 0)) // 60))
            distance_km = round(float(best.get("distance", 0)) / 1000.0, 2)
            return PlanRouteOutput(
                status="SUCCESS",
                provider="amap",
                origin_id=origin_id,
                destination_id=destination_id,
                mode=mode,
                duration_minutes=duration_min,
                distance_km=distance_km,
                summary=f"Amap {mode} route ({distance_km} km)",
                ttl_seconds=600,
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            return PlanRouteOutput(
                status="RETRYABLE_ERROR",
                provider="amap",
                origin_id=origin_id,
                destination_id=destination_id,
                mode=mode,
                message=f"Network error contacting Amap: {type(exc).__name__}",
            )

    async def get_weather(self, city: str, target_date: str) -> GetWeatherOutput:
        try:
            target = date.fromisoformat(target_date)
        except ValueError:
            return GetWeatherOutput(
                status="NON_RETRYABLE_ERROR",
                provider="openweather",
                city=city,
                date=target_date,
                message="Invalid ISO date format (expected YYYY-MM-DD)",
            )

        today_utc = datetime.now(UTC).date()
        delta_days = (target - today_utc).days
        if delta_days < 0 or delta_days > 5:
            return GetWeatherOutput(
                status="PARTIAL",
                provider="openweather",
                city=city,
                date=target_date,
                message="Target date is outside OpenWeather 5-day forecast window",
            )

        if not self._ow_key:
            return GetWeatherOutput(
                status="NON_RETRYABLE_ERROR",
                provider="openweather",
                city=city,
                date=target_date,
                message="OPENWEATHER_API_KEY is not configured for live mode",
            )

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    f"{self.OPENWEATHER_BASE}/forecast",
                    params={
                        "q": city,
                        "appid": self._ow_key,
                        "units": "metric",
                        "lang": "zh_cn",
                    },
                )
            if resp.status_code >= 500 or resp.status_code == 429:
                return GetWeatherOutput(
                    status="RETRYABLE_ERROR",
                    provider="openweather",
                    city=city,
                    date=target_date,
                    message=f"OpenWeather upstream HTTP {resp.status_code}",
                )
            if resp.status_code != 200:
                return GetWeatherOutput(
                    status="NON_RETRYABLE_ERROR",
                    provider="openweather",
                    city=city,
                    date=target_date,
                    message=f"OpenWeather HTTP {resp.status_code}",
                )
            data = resp.json()
            matching = [
                entry
                for entry in data.get("list", [])
                if str(entry.get("dt_txt", "")).startswith(target_date)
            ]
            if not matching:
                return GetWeatherOutput(
                    status="PARTIAL",
                    provider="openweather",
                    city=city,
                    date=target_date,
                    message="Date not present in OpenWeather 5-day forecast response",
                )
            temps_min = [float(e["main"]["temp_min"]) for e in matching]
            temps_max = [float(e["main"]["temp_max"]) for e in matching]
            condition = str(matching[0]["weather"][0].get("description", "未知"))
            return GetWeatherOutput(
                status="SUCCESS",
                provider="openweather",
                city=city,
                date=target_date,
                condition=condition,
                temp_min_c=min(temps_min),
                temp_max_c=max(temps_max),
                advisory=f"预报天气：{condition}",
                ttl_seconds=1800,
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            return GetWeatherOutput(
                status="RETRYABLE_ERROR",
                provider="openweather",
                city=city,
                date=target_date,
                message=f"Network error contacting OpenWeather: {type(exc).__name__}",
            )


def build_adapter(mode: str | None = None) -> TravelAdapter:
    resolved = (mode or os.environ.get("TRAVEL_MODE", "replay")).strip().lower()
    if resolved == "live":
        return LiveTravelAdapter()
    return ReplayTravelAdapter()
