from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from backend.app.agents.contracts import ALLOWED_ROUTES, OfficePlanOutput
from backend.app.integrations.model_gateway import ExecutionBudget, ModelGateway
from backend.app.prompts import get_office_system_prompt

TraceCallback = Callable[[str, str, str, str, int, dict[str, Any], dict[str, Any]], None]

_DATE_RE = re.compile(r"\b(202\d-\d{2}-\d{2})\b")
_CITIES = ("上海", "北京", "深圳", "杭州", "广州")
_UNSUPPORTED_HINTS = ("半天假", "半天年假", "跨年", "多城联程", "订机票", "订酒店", "报销", "代请")


def deterministic_mock_office_plan(
    user_text: str,
    existing_constraints: dict[str, Any] | None = None,
) -> OfficePlanOutput:
    """Deterministic rule-based mock planner for offline tests & Experiment 1 mock baseline."""
    constraints: dict[str, Any] = dict(existing_constraints or {})
    text = user_text.strip()

    # Extract explicit YYYY-MM-DD dates if present
    dates = _DATE_RE.findall(text)
    if len(dates) >= 2:
        constraints.setdefault("start_date", dates[0])
        constraints.setdefault("end_date", dates[1])
    elif len(dates) == 1:
        constraints.setdefault("start_date", dates[0])
        constraints.setdefault("end_date", dates[0])

    # Extract destination city if present
    for city in _CITIES:
        if city in text:
            constraints.setdefault("destination_city", city)
            break

    # Extract participant IDs (e.g. E02, M01)
    participants = re.findall(r"\b([EMH]\d{2})\b", text)
    if participants:
        constraints["participant_ids"] = sorted(
            set(constraints.get("participant_ids", [])) | set(participants)
        )

    # 1. Unsupported out-of-scope requests
    if any(h in text for h in _UNSUPPORTED_HINTS):
        return OfficePlanOutput(
            route="unsupported",
            intent_summary="超出 FlowPilot v3.1 支持范围的请求",
            constraints=constraints,
        )

    # 2. Trip planning
    if any(k in text for k in ("出差", "差旅")):
        if not constraints.get("destination_city"):
            return OfficePlanOutput(
                route="clarify",
                intent_summary="差旅申请缺少目的地城市",
                constraints=constraints,
                needs_clarification=True,
                clarification_question="请问本次出差的目的地城市是哪里？",
                clarification_options=["上海", "北京", "深圳", "杭州"],
            )
        if not constraints.get("start_date"):
            return OfficePlanOutput(
                route="clarify",
                intent_summary="差旅申请缺少起止日期",
                constraints=constraints,
                needs_clarification=True,
                clarification_question="请问本次出差的起止日期（YYYY-MM-DD）？",
                clarification_options=["2027-03-10", "2027-03-11"],
            )
        return OfficePlanOutput(
            route="trip",
            intent_summary=f"规划前往{constraints['destination_city']}的公务差旅",
            constraints=constraints,
            delegate_to_travel=True,
        )

    # 3. Leave with meetings coordination
    if any(k in text for k in ("请假", "年假")) and any(k in text for k in ("会议", "改期", "冲突")):
        if not constraints.get("start_date"):
            return OfficePlanOutput(
                route="clarify",
                intent_summary="请假并协调会议缺少日期",
                constraints=constraints,
                needs_clarification=True,
                clarification_question="请问您需要请哪几天的年假（YYYY-MM-DD）？",
                clarification_options=["2027-03-08", "2027-03-09"],
            )
        return OfficePlanOutput(
            route="leave_with_meetings",
            intent_summary="申请年假并同步协调冲突会议",
            constraints=constraints,
        )

    # 4. Pure leave
    if any(k in text for k in ("请假", "年假")) and not any(
        k in text for k in ("制度", "规定", "余额", "还剩", "查询", "多少")
    ):
        if not constraints.get("start_date"):
            return OfficePlanOutput(
                route="clarify",
                intent_summary="年假申请缺少起止日期",
                constraints=constraints,
                needs_clarification=True,
                clarification_question="请问您需要请哪几天的年假（YYYY-MM-DD）？",
                clarification_options=["2027-03-08", "2027-03-09"],
            )
        return OfficePlanOutput(
            route="leave",
            intent_summary="提交员工年假申请",
            constraints=constraints,
        )

    # 5. Meeting scheduling
    if any(k in text for k in ("约会", "约个会", "排会", "开会", "创建会议", "安排会议")):
        if not constraints.get("start_date"):
            return OfficePlanOutput(
                route="clarify",
                intent_summary="安排会议缺少目标日期",
                constraints=constraints,
                needs_clarification=True,
                clarification_question="请问希望在哪一天安排会议（YYYY-MM-DD）？",
                clarification_options=["2027-03-02", "2027-03-03"],
            )
        return OfficePlanOutput(
            route="meeting",
            intent_summary="查询多人共同空档并安排会议",
            constraints=constraints,
        )

    # 6. Lookup (policy / balance / request status)
    if any(k in text for k in ("查", "制度", "规定", "余额", "还剩", "状态", "标准", "补贴", "上限")):
        return OfficePlanOutput(
            route="lookup",
            intent_summary="查询个人额度、申请状态或公司制度",
            constraints=constraints,
        )

    # Default clarify
    return OfficePlanOutput(
        route="clarify",
        intent_summary="意图不明确，需要进一步澄清",
        constraints=constraints,
        needs_clarification=True,
        clarification_question="请问您想办理年假申请、差旅规划、安排会议，还是查询公司制度？",
        clarification_options=["年假申请", "差旅规划", "安排会议", "查询制度"],
    )


class OfficeAgent:
    """Office Agent responsible for intent understanding, fixed-whitelist routing, and synthesis."""

    def __init__(self, *, model_gateway: ModelGateway) -> None:
        self._model = model_gateway

    async def plan(
        self,
        *,
        user_text: str,
        existing_constraints: dict[str, Any],
        budget: ExecutionBudget,
        on_trace: TraceCallback | None = None,
    ) -> OfficePlanOutput:
        t0 = time.perf_counter()
        if self._model.provider == "mock":
            mock_out = deterministic_mock_office_plan(user_text, existing_constraints)
            mock_gw = ModelGateway(
                provider="mock",
                mock_responder=lambda *_args: mock_out.model_dump_json(),
            )
            plan = await mock_gw.invoke_structured(
                agent="office",
                schema=OfficePlanOutput,
                system_prompt=get_office_system_prompt(),
                user_prompt=user_text,
                budget=budget,
            )
        else:
            prompt = (
                f"用户输入：{user_text}\n"
                f"已有约束：{json.dumps(existing_constraints, ensure_ascii=False)}\n"
                f"请严格从路由白名单 {sorted(ALLOWED_ROUTES)} 中选择 route 并返回 OfficePlanOutput JSON。"
            )
            plan = await self._model.invoke_structured(
                agent="office",
                schema=OfficePlanOutput,
                system_prompt=get_office_system_prompt(),
                user_prompt=prompt,
                budget=budget,
            )

        if plan.route not in ALLOWED_ROUTES:
            raise ValueError(f"Disallowed route produced by OfficeAgent: {plan.route!r}")

        if on_trace:
            on_trace(
                "office",
                "llm",
                "office_plan",
                "ok",
                int((time.perf_counter() - t0) * 1000),
                {"text_len": len(user_text)},
                {"route": plan.route, "needs_clarification": plan.needs_clarification},
            )
        return plan
