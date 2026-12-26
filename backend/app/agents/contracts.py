from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RouteName = Literal[
    "lookup",
    "leave",
    "meeting",
    "leave_with_meetings",
    "trip",
    "clarify",
    "unsupported",
]

ALLOWED_ROUTES: frozenset[str] = frozenset(
    {
        "lookup",
        "leave",
        "meeting",
        "leave_with_meetings",
        "trip",
        "clarify",
        "unsupported",
    }
)


class OfficePlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: RouteName
    intent_summary: str = Field(min_length=1, max_length=300)
    constraints: dict[str, Any] = Field(default_factory=dict)
    needs_clarification: bool = False
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    delegate_to_travel: bool = False


class TravelPlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str
    origin_place_id: str | None = None
    destination_place_id: str | None = None
    origin_name: str | None = None
    destination_name: str | None = None
    mode: str = "transit"
    commute_minutes: int = 0
    weather_status: str = "PARTIAL"
    weather_summary: str | None = None
    degraded: bool = False
    notes: list[str] = Field(default_factory=list)


class ActionCandidateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: str
    target_type: str | None = None
    target_id: str | None = None
    expected_version: int | None = None
    snapshot_json: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


class FinalReplyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: RouteName
    summary: str
    evidences: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: dict[str, Any] | None = None
    travel_plan: dict[str, Any] | None = None
    action_candidates: list[ActionCandidateSpec] = Field(default_factory=list)
    degraded_flags: list[str] = Field(default_factory=list)
