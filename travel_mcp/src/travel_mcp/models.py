from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AdapterStatus = Literal[
    "SUCCESS",
    "PARTIAL",
    "RETRYABLE_ERROR",
    "NON_RETRYABLE_ERROR",
]
RouteMode = Literal["driving", "transit", "walking"]


class PlaceCandidate(BaseModel):
    place_id: str
    name: str
    city: str
    address: str
    lat: float
    lng: float


class SearchPlacesOutput(BaseModel):
    status: AdapterStatus
    provider: str
    city: str
    keyword: str
    places: list[PlaceCandidate] = Field(default_factory=list)
    ttl_seconds: int | None = None
    message: str | None = None


class PlanRouteOutput(BaseModel):
    status: AdapterStatus
    provider: str
    origin_id: str
    destination_id: str
    mode: RouteMode
    duration_minutes: int | None = None
    distance_km: float | None = None
    estimated_fare_cny: str | None = None
    summary: str | None = None
    ttl_seconds: int | None = None
    message: str | None = None


class GetWeatherOutput(BaseModel):
    status: AdapterStatus
    provider: str
    city: str
    date: str
    condition: str | None = None
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    advisory: str | None = None
    ttl_seconds: int | None = None
    message: str | None = None
