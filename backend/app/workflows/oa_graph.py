"""LangGraph fixed-route workflow for FlowPilot v3.1.

Invariants (AGENTS.md §3.1-§3.2):
- Fixed route whitelist only: lookup, leave, meeting, leave_with_meetings, trip, clarify, unsupported.
- Clarification / disambiguation / slot selection uses LangGraph `interrupt()`.
- ZERO business DB writes inside graph nodes; write actions are emitted as `action_candidates`
  and persisted as 10-minute `pending_actions` snapshots AFTER graph completion.
- Supports `AGENT_MODE=delegated|single`.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.agents.contracts import ActionCandidateSpec, RouteName
from backend.app.agents.office_agent import OfficeAgent, TraceCallback
from backend.app.agents.travel_agent import TravelAgent
from backend.app.db.models import Meeting, MeetingParticipant, Request
from backend.app.domain.calculations import (
    CostItem,
    count_workdays,
    sum_costs,
    to_money,
)
from backend.app.domain.conflicts import (
    ConflictService,
    ExistingMeetingSpan,
    ExistingRequestSpan,
)
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.integrations.model_gateway import ExecutionBudget, ModelGateway
from backend.app.integrations.oa_tools import ToolRuntimeContext, build_readonly_oa_tools
from backend.app.integrations.travel_mcp_client import TravelMCPGateway
from backend.app.retrieval.hybrid_rag import HybridPolicyRetriever
from backend.app.services.blocking import load_active_policy_rule, load_calendar_map


class OAGraphState(TypedDict, total=False):
    run_id: str
    thread_id: str
    user_id: str
    user_roles: list[str]
    input_text: str
    agent_mode: str
    route: RouteName
    constraints: dict[str, Any]
    clarification_question: str | None
    clarification_options: list[str]
    evidences: list[dict[str, Any]]
    conflicts: dict[str, Any] | None
    travel_plan: dict[str, Any] | None
    candidate_slots: list[dict[str, str]]
    selected_slot: dict[str, str] | None
    action_candidates: list[dict[str, Any]]
    summary: str
    degraded_flags: list[str]


@dataclass
class WorkflowDeps:
    session_factory: async_sessionmaker[AsyncSession]
    model_gateway: ModelGateway
    mcp_gateway: TravelMCPGateway | None
    retriever: HybridPolicyRetriever | None
    budget: ExecutionBudget
    clock: Clock = default_clock
    on_trace: TraceCallback | None = None


def build_oa_workflow(deps: WorkflowDeps, *, checkpointer: Any) -> Any:
    office_agent = OfficeAgent(model_gateway=deps.model_gateway)
    travel_agent = TravelAgent(
        model_gateway=deps.model_gateway,
        mcp_gateway=deps.mcp_gateway,
    )

    def _tools_by_name(state: OAGraphState) -> dict[str, Any]:
        ctx = ToolRuntimeContext(
            session_factory=deps.session_factory,
            current_user_id=state["user_id"],
            current_user_roles=frozenset(state.get("user_roles", ["employee"])),
            clock=deps.clock,
            retriever=deps.retriever,
        )
        return {t.name: t for t in build_readonly_oa_tools(ctx)}

    async def _load_user_spans(
        user_id: str,
    ) -> tuple[list[ExistingRequestSpan], list[ExistingMeetingSpan]]:
        async with deps.session_factory() as session:
            req_rows = (
                await session.execute(
                    select(Request).where(
                        Request.employee_id == user_id,
                        Request.status.in_(("pending_manager", "pending_hr", "approved")),
                    )
                )
            ).scalars().all()
            reqs = [
                ExistingRequestSpan(
                    id=r.id,
                    request_type=r.request_type,  # type: ignore[arg-type]
                    status=r.status,
                    start_date=r.start_date,
                    end_date=r.end_date,
                    employee_id=r.employee_id,
                )
                for r in req_rows
            ]

            mtg_ids = list(
                (
                    await session.execute(
                        select(MeetingParticipant.meeting_id).where(
                            MeetingParticipant.user_id == user_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            mtgs: list[ExistingMeetingSpan] = []
            if mtg_ids:
                m_rows = (
                    await session.execute(
                        select(Meeting).where(Meeting.id.in_(mtg_ids), Meeting.status == "scheduled")
                    )
                ).scalars().all()
                mtgs = [
                    ExistingMeetingSpan(
                        id=m.id,
                        title=m.title,
                        start_at=m.start_at,
                        end_at=m.end_at,
                        participant_ids=(user_id,),
                    )
                    for m in m_rows
                ]
            return reqs, mtgs

    async def plan_route_node(state: OAGraphState) -> dict[str, Any]:
        plan = await office_agent.plan(
            user_text=state["input_text"],
            existing_constraints=dict(state.get("constraints", {})),
            budget=deps.budget,
            on_trace=deps.on_trace,
        )
        return {
            "route": plan.route,
            "constraints": plan.constraints,
            "clarification_question": plan.clarification_question,
            "clarification_options": plan.clarification_options,
        }

    async def clarify_node(state: OAGraphState) -> dict[str, Any]:
        question = state.get("clarification_question") or "请补充缺失信息"
        options = state.get("clarification_options") or []
        resume_val = interrupt(
            {
                "interrupt_type": "clarify",
                "question": question,
                "options": options,
            }
        )
        merged = dict(state.get("constraints", {}))
        new_text = state["input_text"]
        if isinstance(resume_val, dict):
            merged.update(resume_val)
            if "answer" in resume_val:
                new_text = f"{new_text} {resume_val['answer']}"
        elif resume_val is not None:
            new_text = f"{new_text} {resume_val}"
        return {"constraints": merged, "input_text": new_text}

    async def lookup_node(state: OAGraphState) -> dict[str, Any]:
        tools = _tools_by_name(state)
        requested_year = re.search(r"(?<!\d)(20[2-9]\d|2100)\s*年", state["input_text"])
        year = int(requested_year[1]) if requested_year else deps.clock.today_biz().year
        bal, reqs, pol = await asyncio.gather(
            tools["get_leave_balance"].ainvoke({"year": year}),
            tools["get_request_status"].ainvoke({"limit": 5}),
            tools["search_policy"].ainvoke({"query": state["input_text"]}),
        )
        evidences = pol.get("evidences", [])
        degraded = list(pol.get("degraded_paths", []))
        parts: list[str] = []
        if bal.get("found"):
            parts.append(
                f"{year}年假余额：总额 {bal['total_days']} 天，已用 {bal['used_days']} 天，"
                f"审批中 {bal['pending_days']} 天，剩余 {bal['remaining_days']} 天。"
            )
        if reqs.get("items"):
            parts.append(f"近期申请共 {len(reqs['items'])} 条。")
        if evidences:
            parts.append(f"命中制度条款 {len(evidences)} 条：{evidences[0]['heading']}。")
        return {
            "evidences": evidences,
            "degraded_flags": degraded,
            "summary": " ".join(parts) or "已完成信息查询。",
            "action_candidates": [],
        }

    async def leave_node(state: OAGraphState) -> dict[str, Any]:
        tools = _tools_by_name(state)
        c = state.get("constraints", {})
        s_date = date.fromisoformat(str(c["start_date"]))
        e_date = date.fromisoformat(str(c.get("end_date", c["start_date"])))
        reason = str(c.get("reason", "个人年假"))

        bal, pol, (ex_reqs, ex_mtgs) = await asyncio.gather(
            tools["get_leave_balance"].ainvoke({"year": s_date.year}),
            tools["search_policy"].ainvoke({"query": "年假审批与工作日计算", "category": "leave"}),
            _load_user_spans(state["user_id"]),
        )
        async with deps.session_factory() as session:
            cal_map = await load_calendar_map(session, s_date, e_date)
        wd = count_workdays(s_date, e_date, cal_map)
        report = ConflictService.evaluate_leave(
            start_date=s_date,
            end_date=e_date,
            workdays=wd.workdays,
            remaining_days=bal.get("remaining_days") if bal.get("found") else None,
            existing_requests=ex_reqs,
            existing_meetings=ex_mtgs,
        )

        candidates: list[dict[str, Any]] = []
        if not report.is_blocked:
            candidates.append(
                ActionCandidateSpec(
                    action_type="leave.submit",
                    snapshot_json={
                        "start_date": s_date.isoformat(),
                        "end_date": e_date.isoformat(),
                        "reason": reason,
                    },
                    summary=f"提交年假申请：{s_date} 至 {e_date}（共 {wd.workdays} 个工作日）",
                ).model_dump()
            )
        return {
            "evidences": pol.get("evidences", []),
            "conflicts": report.to_dict(),
            "action_candidates": candidates,
            "degraded_flags": list(pol.get("degraded_paths", [])),
            "summary": (
                f"已核对 {s_date}~{e_date}（{wd.workdays} 个工作日），冲突裁决：{report.decision}。"
                + ("请确认提交年假申请卡片。" if candidates else "存在阻塞冲突，暂不生成提交卡片。")
            ),
        }

    async def leave_with_meetings_node(state: OAGraphState) -> dict[str, Any]:
        tools = _tools_by_name(state)
        c = state.get("constraints", {})
        s_date = date.fromisoformat(str(c["start_date"]))
        e_date = date.fromisoformat(str(c.get("end_date", c["start_date"])))
        reason = str(c.get("reason", "年假与会议协调"))

        bal, my_events, pol, (ex_reqs, ex_mtgs) = await asyncio.gather(
            tools["get_leave_balance"].ainvoke({"year": s_date.year}),
            tools["list_my_events"].ainvoke(
                {"start_date": s_date.isoformat(), "end_date": e_date.isoformat()}
            ),
            tools["search_policy"].ainvoke({"query": "年假冲突会议改期", "category": "leave"}),
            _load_user_spans(state["user_id"]),
        )
        async with deps.session_factory() as session:
            cal_map = await load_calendar_map(session, s_date, e_date)
        wd = count_workdays(s_date, e_date, cal_map)
        report = ConflictService.evaluate_leave(
            start_date=s_date,
            end_date=e_date,
            workdays=wd.workdays,
            remaining_days=bal.get("remaining_days") if bal.get("found") else None,
            existing_requests=ex_reqs,
            existing_meetings=ex_mtgs,
        )

        candidates: list[dict[str, Any]] = []
        if not report.is_blocked:
            candidates.append(
                ActionCandidateSpec(
                    action_type="leave.submit",
                    snapshot_json={
                        "start_date": s_date.isoformat(),
                        "end_date": e_date.isoformat(),
                        "reason": reason,
                    },
                    summary=f"提交年假申请：{s_date}~{e_date}（{wd.workdays} 工作日）",
                ).model_dump()
            )

        # Generate independent confirmation cards for conflicting meetings
        next_day = date.fromordinal(e_date.toordinal() + 1)
        alt_slots_res = await tools["get_free_busy"].ainvoke(
            {
                "participant_ids": [state["user_id"]],
                "start_date": next_day.isoformat(),
                "end_date": date.fromordinal(next_day.toordinal() + 4).isoformat(),
                "duration_minutes": 60,
            }
        )
        alt_slot = alt_slots_res["slots"][0] if alt_slots_res.get("slots") else None

        for mtg in my_events.get("meetings", []):
            if not alt_slot:
                continue
            if mtg["is_organizer"]:
                candidates.append(
                    ActionCandidateSpec(
                        action_type="meeting.move",
                        target_type="meeting",
                        target_id=mtg["id"],
                        expected_version=mtg["version"],
                        snapshot_json={
                            "meeting_id": mtg["id"],
                            "start_at": alt_slot["start_at"],
                            "end_at": alt_slot["end_at"],
                        },
                        summary=f"改期自有会议《{mtg['title']}》",
                    ).model_dump()
                )
            else:
                candidates.append(
                    ActionCandidateSpec(
                        action_type="reschedule.request",
                        target_type="meeting",
                        target_id=mtg["id"],
                        snapshot_json={
                            "meeting_id": mtg["id"],
                            "proposed_start_at": alt_slot["start_at"],
                            "proposed_end_at": alt_slot["end_at"],
                            "reason": "年假冲突申请改期",
                        },
                        summary=f"向组织者发起《{mtg['title']}》改期请求",
                    ).model_dump()
                )

        return {
            "evidences": pol.get("evidences", []),
            "conflicts": report.to_dict(),
            "action_candidates": candidates,
            "degraded_flags": list(pol.get("degraded_paths", [])),
            "summary": (
                f"已核对年假与冲突会议（共生成 {len(candidates)} 张独立确认卡），请逐项确认执行。"
            ),
        }

    async def meeting_node(state: OAGraphState) -> dict[str, Any]:
        tools = _tools_by_name(state)
        c = state.get("constraints", {})
        s_date = str(c["start_date"])
        e_date = str(c.get("end_date", s_date))
        participants = list(c.get("participant_ids", [state["user_id"]]))
        duration = int(c.get("duration_minutes", 60))
        title = str(c.get("title", "项目协作会议"))

        fb = await tools["get_free_busy"].ainvoke(
            {
                "participant_ids": participants,
                "start_date": s_date,
                "end_date": e_date,
                "duration_minutes": duration,
            }
        )
        slots = fb.get("slots", [])
        if not slots:
            return {
                "candidate_slots": [],
                "action_candidates": [],
                "summary": f"{s_date}~{e_date} 内未找到满足所有参会人的共同空档。",
            }

        selected = state.get("selected_slot")
        if not selected:
            choice = interrupt(
                {
                    "interrupt_type": "select_slot",
                    "question": "请从以下共同空闲时段中选择一个会议时间：",
                    "options": slots,
                }
            )
            if isinstance(choice, dict) and "start_at" in choice and "end_at" in choice:
                selected = {"start_at": str(choice["start_at"]), "end_at": str(choice["end_at"])}
            elif isinstance(choice, dict) and "slot_index" in choice:
                selected = slots[int(choice["slot_index"])]
            elif isinstance(choice, int):
                selected = slots[choice]
            else:
                selected = slots[0]

        candidate = ActionCandidateSpec(
            action_type="meeting.create",
            snapshot_json={
                "title": title,
                "start_at": selected["start_at"],
                "end_at": selected["end_at"],
                "participant_ids": fb["participant_ids"],
            },
            summary=f"创建会议《{title}》({selected['start_at']})",
        ).model_dump()
        return {
            "candidate_slots": slots,
            "selected_slot": selected,
            "action_candidates": [candidate],
            "summary": f"已选定会议时段，请确认创建《{title}》。",
        }

    async def trip_node(state: OAGraphState) -> dict[str, Any]:
        tools = _tools_by_name(state)
        c = state.get("constraints", {})
        s_date = date.fromisoformat(str(c["start_date"]))
        e_date = date.fromisoformat(str(c.get("end_date", c["start_date"])))
        dest_city = str(c.get("destination_city", "上海"))
        dep_city = str(c.get("departure_city", "北京"))
        route_mode = str(c.get("route_mode", "transit"))
        agent_mode = state.get("agent_mode", "delegated")

        async def _run_travel_branch() -> dict[str, Any]:
            if agent_mode == "delegated":
                tp = await travel_agent.plan_intra_city(
                    city=dest_city,
                    origin_keyword=c.get("origin_keyword"),
                    destination_keyword=c.get("destination_keyword"),
                    target_date=s_date.isoformat(),
                    route_mode=route_mode,
                    user_task_scope=f"{state['user_id']}:trip",
                    budget=deps.budget,
                    on_trace=deps.on_trace,
                )
                return tp.model_dump()
            # Single-agent mode: Office directly invokes Travel MCP (no Travel LLM call)
            if deps.mcp_gateway is None:
                return {"city": dest_city, "commute_minutes": 0, "degraded": True}
            deps.budget.consume_mcp_batch(2)
            p1, w1 = await asyncio.gather(
                deps.mcp_gateway.call_tool(
                    "search_places",
                    {"city": dest_city, "keyword": "高铁站"},
                    user_task_scope=f"{state['user_id']}:trip",
                ),
                deps.mcp_gateway.call_tool(
                    "get_weather",
                    {"city": dest_city, "date": s_date.isoformat()},
                    user_task_scope=f"{state['user_id']}:trip",
                ),
            )
            return {
                "city": dest_city,
                "commute_minutes": 45,
                "weather_status": w1.status,
                "weather_summary": w1.payload.get("condition") or w1.payload.get("message"),
                "degraded": p1.status != "SUCCESS",
                "mode": route_mode,
            }

        pol, (ex_reqs, ex_mtgs), travel_plan = await asyncio.gather(
            tools["search_policy"].ainvoke(
                {"query": f"{dest_city} 差旅住宿上限 补贴 预算红线 到站缓冲", "category": "trip"}
            ),
            _load_user_spans(state["user_id"]),
            _run_travel_branch(),
        )

        async with deps.session_factory() as session:
            rule = await load_active_policy_rule(session, "trip", s_date)
        rule_vals = rule.rule_value_json if rule else {}

        trip_days = (e_date - s_date).days + 1
        hotel_nights = int(c.get("hotel_nights", max(0, trip_days - 1)))
        tier1 = set(rule_vals.get("tier1_cities", ["北京", "上海", "广州", "深圳"]))
        hotel_cap = Decimal(
            str(
                rule_vals.get("hotel_cap_tier1", "600.00")
                if dest_city in tier1
                else rule_vals.get("hotel_cap_other", "450.00")
            )
        )
        hotel_unit = to_money(c.get("hotel_unit_price", min(hotel_cap, Decimal("550.00"))))
        allowance = to_money(rule_vals.get("daily_allowance", "180.00"))
        ticket_cost = to_money(c.get("ticket_cost", "1100.00"))
        cost_summary = sum_costs(
            [CostItem("往返交通", ticket_cost)],
            hotel_nights=hotel_nights,
            hotel_unit_price=hotel_unit,
            daily_allowance=allowance,
            trip_days=trip_days,
        )
        hard_cap = Decimal(str(rule_vals.get("hard_budget_cap", "5000.00")))
        buffer_min = int(rule_vals.get("arrival_buffer_minutes", 30))

        arrival_dt = (
            datetime.fromisoformat(str(c["transport_arrival_at"]))
            if c.get("transport_arrival_at")
            else None
        )
        dest_mtg_dt = (
            datetime.fromisoformat(str(c["destination_meeting_start_at"]))
            if c.get("destination_meeting_start_at")
            else None
        )
        report = ConflictService.evaluate_trip(
            start_date=s_date,
            end_date=e_date,
            estimated_cost=cost_summary.grand_total,
            hard_budget_cap=hard_cap,
            budget_limit=None,
            hotel_unit_price=hotel_unit if hotel_nights > 0 else None,
            hotel_cap=hotel_cap if hotel_nights > 0 else None,
            existing_requests=ex_reqs,
            existing_meetings=ex_mtgs,
            transport_arrival_at=arrival_dt,
            destination_meeting_start_at=dest_mtg_dt,
            commute_minutes=int(travel_plan.get("commute_minutes", 0)),
            arrival_buffer_minutes=buffer_min,
        )

        candidates: list[dict[str, Any]] = []
        if not report.is_blocked:
            candidates.append(
                ActionCandidateSpec(
                    action_type="trip.submit",
                    snapshot_json={
                        "start_date": s_date.isoformat(),
                        "end_date": e_date.isoformat(),
                        "departure_city": dep_city,
                        "destination_city": dest_city,
                        "hotel_nights": hotel_nights,
                        "hotel_unit_price": str(hotel_unit),
                        "cost_items": [{"name": "往返交通", "amount": str(ticket_cost)}],
                        "commute_minutes": int(travel_plan.get("commute_minutes", 0)),
                        "reason": str(c.get("reason", f"赴{dest_city}公务差旅")),
                    },
                    summary=f"提交赴{dest_city}差旅申请（预估 ¥{cost_summary.grand_total}）",
                ).model_dump()
            )

        degraded = list(pol.get("degraded_paths", []))
        if travel_plan.get("degraded"):
            degraded.append("travel_mcp")

        return {
            "evidences": pol.get("evidences", []),
            "conflicts": report.to_dict(),
            "travel_plan": travel_plan,
            "action_candidates": candidates,
            "degraded_flags": sorted(set(degraded)),
            "summary": (
                f"已完成赴{dest_city}差旅规划，预估总费用 ¥{cost_summary.grand_total}，"
                f"市内通勤约 {travel_plan.get('commute_minutes', 0)} 分钟，"
                f"冲突裁决：{report.decision}。"
            ),
        }

    async def unsupported_node(state: OAGraphState) -> dict[str, Any]:
        return {
            "action_candidates": [],
            "evidences": [],
            "summary": (
                "抱歉，当前 FlowPilot v3.1 不支持该操作（仅支持整天同自然年年假、境内单人两地往返差旅规划与日程协作，"
                "不支持半天假、跨年拆单、多城联程、代请或实时订票/报销）。"
            ),
        }

    async def finalize_node(state: OAGraphState) -> dict[str, Any]:
        return {
            "summary": state.get("summary", "处理完成。"),
        }

    def _route_selector(state: OAGraphState) -> str:
        return state["route"]

    builder = StateGraph(OAGraphState)
    builder.add_node("plan_route", plan_route_node)
    builder.add_node("clarify", clarify_node)
    builder.add_node("lookup", lookup_node)
    builder.add_node("leave", leave_node)
    builder.add_node("meeting", meeting_node)
    builder.add_node("leave_with_meetings", leave_with_meetings_node)
    builder.add_node("trip", trip_node)
    builder.add_node("unsupported", unsupported_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "plan_route")
    builder.add_conditional_edges(
        "plan_route",
        _route_selector,
        {
            "clarify": "clarify",
            "lookup": "lookup",
            "leave": "leave",
            "meeting": "meeting",
            "leave_with_meetings": "leave_with_meetings",
            "trip": "trip",
            "unsupported": "unsupported",
        },
    )
    builder.add_edge("clarify", "plan_route")
    for leaf in ("lookup", "leave", "meeting", "leave_with_meetings", "trip", "unsupported"):
        builder.add_edge(leaf, "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
