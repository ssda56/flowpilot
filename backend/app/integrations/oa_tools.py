"""LangChain @tool read-only OA tools with server-injected user identity.

Security invariants (AGENTS.md §3.1, T39):
- Exposes ONLY 7 read-only tools:
    get_leave_balance, get_request_status, resolve_people,
    list_my_events, get_free_busy, search_policy, get_policy_clause.
- All Pydantic v2 args schemas use `extra="forbid"` so model-supplied identity fields
  (e.g. `user_id`, `employee_id`, `role`) are rejected before execution.
- ZERO write, submit, approve, withdraw, or arbitrary SQL tools are registered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import (
    LeaveBalance,
    Meeting,
    MeetingParticipant,
    PolicyClause,
    PolicyDocument,
    Request,
    User,
)
from backend.app.domain.calculations import find_common_slots
from backend.app.domain.conflicts import date_range_to_utc_interval
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.retrieval.hybrid_rag import (
    HybridPolicyRetriever,
    allowed_visibilities_for_roles,
)
from backend.app.services.blocking import load_calendar_map

ALLOWED_OFFICE_TOOLS: frozenset[str] = frozenset(
    {
        "get_leave_balance",
        "get_request_status",
        "resolve_people",
        "list_my_events",
        "get_free_busy",
        "search_policy",
        "get_policy_clause",
    }
)


@dataclass(frozen=True)
class ToolRuntimeContext:
    session_factory: async_sessionmaker[AsyncSession]
    current_user_id: str
    current_user_roles: frozenset[str]
    clock: Clock = default_clock
    retriever: HybridPolicyRetriever | None = None


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetLeaveBalanceArgs(_StrictArgs):
    year: int = Field(default=2027, ge=2020, le=2100)


class GetRequestStatusArgs(_StrictArgs):
    request_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)


class ResolvePeopleArgs(_StrictArgs):
    query: str = Field(min_length=1, max_length=64)


class ListMyEventsArgs(_StrictArgs):
    start_date: str = Field(description="ISO date YYYY-MM-DD")
    end_date: str = Field(description="ISO date YYYY-MM-DD")


class GetFreeBusyArgs(_StrictArgs):
    participant_ids: list[str] = Field(min_length=1, max_length=10)
    start_date: str = Field(description="ISO date YYYY-MM-DD")
    end_date: str = Field(description="ISO date YYYY-MM-DD")
    duration_minutes: int = Field(default=60, ge=15, le=180)


class SearchPolicyArgs(_StrictArgs):
    query: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None)


class GetPolicyClauseArgs(_StrictArgs):
    clause_id: str = Field(min_length=1, max_length=64)


def build_readonly_oa_tools(ctx: ToolRuntimeContext) -> list[BaseTool]:
    """Construct the 7 server-scoped read-only LangChain tools for Office Agent."""

    async def _get_leave_balance(year: int = 2027) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            bal = (
                await session.execute(
                    select(LeaveBalance).where(
                        LeaveBalance.employee_id == ctx.current_user_id,
                        LeaveBalance.year == year,
                    )
                )
            ).scalar_one_or_none()
            if bal is None:
                return {"found": False, "year": year}
            return {
                "found": True,
                "year": bal.year,
                "total_days": bal.total_days,
                "used_days": bal.used_days,
                "pending_days": bal.pending_days,
                "remaining_days": bal.total_days - bal.used_days - bal.pending_days,
            }

    async def _get_request_status(
        request_id: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            stmt = select(Request).where(Request.employee_id == ctx.current_user_id)
            if request_id:
                stmt = stmt.where(Request.id == request_id)
            stmt = stmt.order_by(Request.created_at.desc()).limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            return {
                "items": [
                    {
                        "id": r.id,
                        "request_type": r.request_type,
                        "status": r.status,
                        "processing_status": r.processing_status,
                        "blocked_reason": r.blocked_reason,
                        "start_date": r.start_date.isoformat(),
                        "end_date": r.end_date.isoformat(),
                        "workdays": r.workdays,
                        "estimated_cost": str(r.estimated_cost),
                    }
                    for r in rows
                ]
            }

    async def _resolve_people(query: str) -> dict[str, Any]:
        q = query.strip()
        async with ctx.session_factory() as session:
            stmt = (
                select(User)
                .where(
                    User.is_active.is_(True),
                    or_(
                        User.id == q,
                        User.username.ilike(f"%{q}%"),
                        User.display_name.ilike(f"%{q}%"),
                    ),
                )
                .order_by(User.id.asc())
                .limit(10)
            )
            users = (await session.execute(stmt)).scalars().all()
            return {
                "people": [
                    {
                        "id": u.id,
                        "username": u.username,
                        "display_name": u.display_name,
                        "department_id": u.department_id,
                        "role": u.role,
                    }
                    for u in users
                ]
            }

    async def _list_my_events(start_date: str, end_date: str) -> dict[str, Any]:
        s_date = date.fromisoformat(start_date)
        e_date = date.fromisoformat(end_date)
        w_start, w_end = date_range_to_utc_interval(s_date, e_date)
        async with ctx.session_factory() as session:
            mtg_ids = list(
                (
                    await session.execute(
                        select(MeetingParticipant.meeting_id).where(
                            MeetingParticipant.user_id == ctx.current_user_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            meetings: list[dict[str, Any]] = []
            if mtg_ids:
                rows = (
                    await session.execute(
                        select(Meeting)
                        .where(
                            Meeting.id.in_(mtg_ids),
                            Meeting.status == "scheduled",
                            Meeting.start_at < w_end,
                            Meeting.end_at > w_start,
                        )
                        .order_by(Meeting.start_at.asc())
                    )
                ).scalars().all()
                meetings = [
                    {
                        "id": m.id,
                        "title": m.title,
                        "organizer_id": m.organizer_id,
                        "is_organizer": m.organizer_id == ctx.current_user_id,
                        "start_at": m.start_at.isoformat(),
                        "end_at": m.end_at.isoformat(),
                        "version": m.version,
                    }
                    for m in rows
                ]
            return {"meetings": meetings}

    async def _get_free_busy(
        participant_ids: list[str],
        start_date: str,
        end_date: str,
        duration_minutes: int = 60,
    ) -> dict[str, Any]:
        s_date = date.fromisoformat(start_date)
        e_date = date.fromisoformat(end_date)
        all_ids = sorted(set(participant_ids) | {ctx.current_user_id})
        w_start, w_end = date_range_to_utc_interval(s_date, e_date)
        async with ctx.session_factory() as session:
            busy: list[tuple[Any, Any]] = []
            mtg_ids = list(
                (
                    await session.execute(
                        select(MeetingParticipant.meeting_id)
                        .where(MeetingParticipant.user_id.in_(all_ids))
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            if mtg_ids:
                mtgs = (
                    await session.execute(
                        select(Meeting).where(
                            Meeting.id.in_(mtg_ids),
                            Meeting.status == "scheduled",
                            Meeting.start_at < w_end,
                            Meeting.end_at > w_start,
                        )
                    )
                ).scalars().all()
                busy.extend((m.start_at, m.end_at) for m in mtgs)

            reqs = (
                await session.execute(
                    select(Request).where(
                        Request.employee_id.in_(all_ids),
                        Request.status == "approved",
                        Request.start_date <= e_date,
                        Request.end_date >= s_date,
                    )
                )
            ).scalars().all()
            busy.extend(date_range_to_utc_interval(r.start_date, r.end_date) for r in reqs)

            cal_map = await load_calendar_map(session, s_date, e_date)
            slots = find_common_slots(
                busy,
                s_date,
                e_date,
                duration_minutes,
                cal_map,
                min_start_utc=ctx.clock.now_utc(),
                max_results=3,
            )
            return {
                "participant_ids": all_ids,
                "slots": [
                    {"start_at": s.start_at.isoformat(), "end_at": s.end_at.isoformat()}
                    for s in slots
                ],
            }

    async def _search_policy(query: str, category: str | None = None) -> dict[str, Any]:
        ref_date = ctx.clock.today_biz()
        async with ctx.session_factory() as session:
            if ctx.retriever is not None:
                res = await ctx.retriever.retrieve(
                    session,
                    query,
                    user_roles=set(ctx.current_user_roles),
                    ref_date=ref_date,
                    category=category,
                    enable_reflection=True,
                )
                return {
                    "evidences": [
                        {
                            "clause_id": e.clause_id,
                            "document_code": e.document_code,
                            "clause_no": e.clause_no,
                            "heading": e.heading,
                            "content": e.content,
                        }
                        for e in res.evidences
                    ],
                    "degraded_paths": list(res.degraded_paths),
                    "reflection_triggered": res.reflection_triggered,
                }

            # Fallback direct MySQL keyword filter when no vector/BM25 retriever is wired
            allowed_vis = allowed_visibilities_for_roles(set(ctx.current_user_roles))
            stmt = (
                select(PolicyClause, PolicyDocument)
                .join(PolicyDocument, PolicyClause.document_id == PolicyDocument.id)
                .where(
                    PolicyClause.is_active.is_(True),
                    PolicyDocument.is_active.is_(True),
                    PolicyClause.visibility.in_(allowed_vis),
                    PolicyClause.effective_from <= ref_date,
                )
            )
            if category:
                stmt = stmt.where(PolicyDocument.category == category)
            rows = (await session.execute(stmt)).all()
            matched: list[dict[str, Any]] = []
            for cl, doc in rows:
                if cl.effective_to and cl.effective_to < ref_date:
                    continue
                if any(tok in f"{cl.heading} {cl.content}" for tok in query.split()):
                    matched.append(
                        {
                            "clause_id": cl.id,
                            "document_code": doc.code,
                            "clause_no": cl.clause_no,
                            "heading": cl.heading,
                            "content": cl.content,
                        }
                    )
            return {
                "evidences": matched[:3],
                "degraded_paths": ["qdrant", "bm25"],
                "reflection_triggered": False,
            }

    async def _get_policy_clause(clause_id: str) -> dict[str, Any]:
        ref_date = ctx.clock.today_biz()
        allowed_vis = allowed_visibilities_for_roles(set(ctx.current_user_roles))
        async with ctx.session_factory() as session:
            row = (
                await session.execute(
                    select(PolicyClause, PolicyDocument)
                    .join(PolicyDocument, PolicyClause.document_id == PolicyDocument.id)
                    .where(PolicyClause.id == clause_id)
                )
            ).one_or_none()
            if row is None:
                return {"found": False}
            cl, doc = row
            if (
                not cl.is_active
                or not doc.is_active
                or cl.visibility not in allowed_vis
                or doc.visibility not in allowed_vis
                or cl.effective_from > ref_date
                or (cl.effective_to is not None and cl.effective_to < ref_date)
            ):
                return {"found": False}
            return {
                "found": True,
                "clause_id": cl.id,
                "document_code": doc.code,
                "clause_no": cl.clause_no,
                "heading": cl.heading,
                "content": cl.content,
            }

    tools: list[BaseTool] = [
        StructuredTool.from_function(
            coroutine=_get_leave_balance,
            name="get_leave_balance",
            description="Read the current authenticated user's annual leave balance for a year.",
            args_schema=GetLeaveBalanceArgs,
        ),
        StructuredTool.from_function(
            coroutine=_get_request_status,
            name="get_request_status",
            description="Read the current authenticated user's leave/trip request statuses.",
            args_schema=GetRequestStatusArgs,
        ),
        StructuredTool.from_function(
            coroutine=_resolve_people,
            name="resolve_people",
            description="Search active employees by name, username, or ID (directory info only).",
            args_schema=ResolvePeopleArgs,
        ),
        StructuredTool.from_function(
            coroutine=_list_my_events,
            name="list_my_events",
            description="List the current authenticated user's scheduled meetings in a date range.",
            args_schema=ListMyEventsArgs,
        ),
        StructuredTool.from_function(
            coroutine=_get_free_busy,
            name="get_free_busy",
            description="Find up to 3 common free meeting slots without leaking private titles.",
            args_schema=GetFreeBusyArgs,
        ),
        StructuredTool.from_function(
            coroutine=_search_policy,
            name="search_policy",
            description="Search company policies using hybrid RAG with MySQL verification.",
            args_schema=SearchPolicyArgs,
        ),
        StructuredTool.from_function(
            coroutine=_get_policy_clause,
            name="get_policy_clause",
            description="Fetch a single verified policy clause by ID subject to visibility/date.",
            args_schema=GetPolicyClauseArgs,
        ),
    ]

    names = {t.name for t in tools}
    assert names == ALLOWED_OFFICE_TOOLS, f"Tool whitelist mismatch: {names}"
    return tools
