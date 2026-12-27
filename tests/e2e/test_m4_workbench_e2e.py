"""M4 Playwright end-to-end tests for FlowPilot v3.1 Workbench.

Strictly isolated against `flowpilot_test` and `flowpilot_test_checkpoints`.
Covers:
1. Session login & quick demo account switch (real POST /api/session + GET /api/me, no hardcoded secrets)
   + Global Header role/dept/health/Replay mode badges.
2. Scenario A: Leave with conflicting meeting -> SSE -> 2 independent PendingActionCards -> confirm ->
   RequestsPage balance/table -> cross-department approval isolation (M02 blocked, M01 approves via card).
3. Scenario B: Travel planning (Shanghai) -> Replay badge + trip.submit card -> TracesPage inspection ->
   Manual Trip Preview budget/conflict calculation.
4. Scenario C: CalendarPage colleague anonymous free-busy privacy + multi-person common slots +
   meeting creation via PendingActionCard.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import mimetypes
import os
import socket
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import MemorySaver
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright
from sqlalchemy import func, select, text

from backend.app.config import Settings, settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import Meeting, MeetingParticipant, WorkCalendar
from backend.app.infrastructure.clock import FrozenClock
from backend.app.main import create_app
from backend.scripts.seed_data import seed_database
from tests.conftest import _MUTABLE_TABLES, assert_safe_test_db

E2E_NOW = datetime(2027, 5, 1, 2, 0, tzinfo=UTC)
WEB_DIST_DIR = Path(__file__).resolve().parents[2] / "web" / "dist"


def _portfolio_capture(page: Page, name: str) -> None:
    """Opt in to screenshots of seeded E2E accounts only."""
    if os.environ.get("FLOWPILOT_CAPTURE") != "1":
        return
    target = WEB_DIST_DIR.parents[1] / "docs" / "assets" / f"{name}.png"
    page.screenshot(path=target, animations="disabled", full_page=True)


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _launch_browser(p: object) -> Browser:
    chromium = p.chromium  # type: ignore[attr-defined]
    try:
        return chromium.launch(headless=True)
    except Exception:
        for channel in ("msedge", "chrome"):
            with contextlib.suppress(Exception):
                return chromium.launch(headless=True, channel=channel)
        raise


async def _prepare_e2e_test_db() -> None:
    assert_safe_test_db(settings.test_mysql_url)
    assert_safe_test_db(settings.test_checkpoint_db_uri)
    engine = create_async_db_engine(settings.test_mysql_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            for table in _MUTABLE_TABLES:
                await conn.execute(text(f"DELETE FROM `{table}`"))
            await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

            # Seeding preserves balances, but the requests backing them were just cleared.
            await conn.execute(
                text(
                    "UPDATE leave_balances SET used_days = 0, pending_days = 0, version = 1 "
                    "WHERE year = 2027"
                )
            )

        sf = create_session_factory(engine)
        async with sf() as session:
            cal_count = (
                await session.execute(select(func.count(WorkCalendar.cal_date)))
            ).scalar_one()
            await seed_database(session, skip_calendar_if_populated=(cal_count >= 365))

            # Seed one conflicting meeting for E01 on 2027-05-11 10:00-11:00 +08:00 (02:00-03:00 UTC)
            now = datetime(2027, 5, 1, 1, 0, tzinfo=UTC)
            mtg = Meeting(
                id="MTG-E2E-CONFLICT",
                title="E01 架构评审例会",
                organizer_id="E01",
                location="线上会议室A",
                start_at=datetime(2027, 5, 11, 2, 0, tzinfo=UTC),
                end_at=datetime(2027, 5, 11, 3, 0, tzinfo=UTC),
                status="scheduled",
                version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(mtg)
            await session.flush()
            session.add_all(
                [
                    MeetingParticipant(meeting_id=mtg.id, user_id="E01"),
                    MeetingParticipant(meeting_id=mtg.id, user_id="E02"),
                ]
            )
            await session.commit()
    finally:
        await engine.dispose()


class _E2ECheckpointManager:
    """In-memory checkpointer for fast browser E2E (real AIOMySQLSaver is verified in M0/M3 tests)."""

    def __init__(self) -> None:
        self.saver = MemorySaver()

    async def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None


@pytest.fixture(scope="module")
def live_workbench_url() -> Generator[str, None, None]:
    if not (WEB_DIST_DIR / "index.html").exists():
        pytest.fail("web/dist/index.html is missing; run `cd web && npm run build` first.")

    asyncio.run(_prepare_e2e_test_db())

    port = _get_free_port()
    test_settings = Settings(
        _env_file=None,
        app_env="dev",
        mysql_url=settings.test_mysql_url,
        checkpoint_db_uri=settings.test_checkpoint_db_uri,
        test_mysql_url=settings.test_mysql_url,
        test_checkpoint_db_uri=settings.test_checkpoint_db_uri,
        redis_url=settings.redis_url,
        qdrant_url=settings.qdrant_url,
        llm_provider="mock",
        agent_mode="delegated",
        travel_mode="replay",
        langfuse_enabled=False,
    )
    frozen_clock = FrozenClock(E2E_NOW)
    app = create_app(
        app_settings=test_settings,
        checkpoint_manager=_E2ECheckpointManager(),  # type: ignore[arg-type]
        clock=frozen_clock,
        use_test_db=True,
    )
    app.mount("/", StaticFiles(directory=str(WEB_DIST_DIR), html=True), name="spa")

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 25.0
    ready = False
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            r = httpx.get(f"{base_url}/api/health", timeout=2.0)
            if r.status_code == 200:
                ready = True
                break
        time.sleep(0.3)

    if not ready:
        server.should_exit = True
        thread.join(timeout=5)
        pytest.fail("Live workbench test server did not become healthy in time")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def browser_page(live_workbench_url: str) -> Generator[Page, None, None]:
    with sync_playwright() as p:
        browser = _launch_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.clock.set_fixed_time(E2E_NOW)
        page.set_default_timeout(20000)
        page.goto(live_workbench_url, wait_until="networkidle")
        try:
            yield page
        finally:
            context.close()
            browser.close()


ACCOUNT_DISPLAY_HINTS: dict[str, str] = {
    "E01": "张伟",
    "E02": "李娜",
    "M01": "陈明",
    "M02": "林岚",
    "H01": "周雪",
}


def _switch_header_account(page: Page, account_id: str) -> None:
    expected = ACCOUNT_DISPLAY_HINTS[account_id]
    cur_text = page.get_by_test_id("current-user-info").inner_text()
    if expected in cur_text:
        return
    page.get_by_test_id("header-switch-account").click()
    page.locator(".ant-dropdown-menu-item", has_text=account_id).click()
    expect(page.get_by_test_id("current-user-info")).to_contain_text(expected, timeout=15000)


def test_e2e_login_leave_with_meetings_and_approval_isolation(browser_page: Page) -> None:
    page = browser_page

    # 1. Login as E01 via quick demo switcher (real POST /api/session, no hardcoded password)
    page.get_by_test_id("demo-login-E01").click()
    expect(page.get_by_test_id("current-user-info")).to_contain_text("张伟（研发工程师）")
    expect(page.get_by_test_id("current-user-info")).to_contain_text("研发部")
    expect(page.get_by_test_id("travel-mode-badge")).to_contain_text("Replay")

    # 2. Scenario A: Leave with conflicting meetings via AssistantPage
    page.get_by_test_id("chat-input").fill("我要在 2027-05-10 到 2027-05-12 请年假并处理冲突会议")
    page.get_by_test_id("chat-send-btn").click()

    # Wait for 2 independent PendingActionCards (leave.submit + meeting.move)
    leave_card = page.locator('[data-action-type="leave.submit"]').first
    move_card = page.locator('[data-action-type="meeting.move"]').first
    expect(leave_card).to_be_visible(timeout=45000)
    expect(move_card).to_be_visible(timeout=45000)

    expect(leave_card).to_contain_text("有效期 10:00")
    _portfolio_capture(page, "05-independent-actions")

    # Confirm ONLY leave.submit independently
    leave_card.locator('button:has-text("确认执行")').click()
    expect(leave_card).to_contain_text("已确认执行", timeout=30000)
    expect(leave_card).to_contain_text("pending_manager")

    # 3. Verify RequestsPage balance & table
    page.locator(".ant-menu-item", has_text="我的申请").click()
    expect(page.get_by_test_id("leave-balance-panel")).to_contain_text("3")
    expect(page.get_by_test_id("requests-table")).to_contain_text("2027-05-10 ~ 2027-05-12")

    # 4. Permission isolation: switch to M02 (Sales Manager) -> must NOT see E01's RD request
    _switch_header_account(page, "M02")
    page.locator(".ant-menu-item", has_text="审批与待办").click()
    expect(page.get_by_text("当前身份下暂无待审批单据")).to_be_visible(timeout=10000)

    # 5. Switch to M01 (RD Manager) -> sees E01's leave request -> approves via PendingActionCard
    _switch_header_account(page, "M01")
    page.locator(".ant-menu-item", has_text="审批与待办").click()
    approvals_table = page.get_by_test_id("approvals-table")
    expect(approvals_table).to_contain_text("张伟", timeout=10000)
    approvals_table.locator('button:has-text("同意")').first.click()

    approve_card = page.locator('[data-action-type="approval.approve"]').first
    expect(approve_card).to_be_visible(timeout=15000)
    approve_card.locator('button:has-text("确认执行")').click()
    expect(approve_card).to_contain_text("已确认执行", timeout=30000)
    expect(approve_card).to_contain_text("pending_hr")


def test_e2e_travel_planning_budget_preview_and_traces(browser_page: Page) -> None:
    page = browser_page

    page.get_by_test_id("demo-login-E01").click()
    page.locator(".ant-menu-item", has_text="办公助手").click()

    # Scenario B: Travel planning (Shanghai)
    page.get_by_test_id("chat-input").fill("帮我规划 2027-06-08 到 2027-06-10 去上海出差")
    page.get_by_test_id("chat-send-btn").click()

    expect(page.get_by_test_id("run-summary-card")).to_contain_text("上海", timeout=45000)
    expect(page.get_by_test_id("run-summary-card")).to_contain_text("Replay")

    trip_card = page.locator('[data-action-type="trip.submit"]').first
    expect(trip_card).to_be_visible(timeout=20000)
    trip_card.locator('button:has-text("确认执行")').click()
    expect(trip_card).to_contain_text("已确认执行", timeout=30000)

    # Manual form drawer: Trip budget & conflict preview
    page.get_by_test_id("open-manual-form-btn").click()
    page.locator(".ant-tabs-tab", has_text="差旅申请与预算试算").click()
    page.get_by_test_id("trip-preview-btn").click()
    expect(page.locator(".ant-drawer")).to_contain_text("试算总费用", timeout=10000)
    fare = page.locator('.ant-tabs-tabpane-active input[id$="ticket_cost"]')
    fare.fill("4500")
    fare.blur()
    expect(page.locator(".ant-drawer")).not_to_contain_text("试算总费用")
    expect(page.locator(".ant-drawer")).to_contain_text("请重新试算")
    page.get_by_test_id("trip-preview-btn").click()
    expect(page.locator(".ant-drawer")).to_contain_text("交通 ¥4500", timeout=10000)
    page.locator(".ant-drawer-close").click()

    # Jump to TracesPage via "查看执行详情"
    page.get_by_test_id("inspect-run-trace-btn").click()
    trace_panel = page.get_by_test_id("trace-detail-panel")
    expect(trace_panel).to_be_visible(timeout=10000)
    expect(trace_panel).to_contain_text("trip")
    expect(trace_panel).to_contain_text("run.completed")


def test_e2e_calendar_common_slots_meeting_and_privacy(browser_page: Page) -> None:
    page = browser_page

    page.get_by_test_id("demo-login-E01").click()
    page.locator(".ant-menu-item", has_text="日历与会议").click()
    expect(page.get_by_test_id("calendar-week-grid")).to_be_visible(timeout=10000)

    # Verify colleague free-busy privacy notice when viewing E02
    page.get_by_test_id("calendar-user-select").click()
    page.locator(".ant-select-item-option", has_text="E02").click()
    expect(page.get_by_text("隐私保护提示")).to_be_visible(timeout=10000)

    # Scenario C: Multi-person common slots query -> select slot -> create meeting via PendingActionCard
    page.get_by_test_id("find-common-slots-btn").click()
    slots_list = page.get_by_test_id("common-slots-list")
    expect(slots_list).to_be_visible(timeout=10000)
    page.get_by_test_id("slot-end-date").fill("2027-05-19")
    expect(slots_list).to_be_hidden()
    page.get_by_test_id("find-common-slots-btn").click()
    page.get_by_test_id("use-slot-btn-0").click()

    page.get_by_test_id("create-meeting-title").fill("E2E 跨团队方案对齐")
    page.locator(".ant-modal-footer button.ant-btn-primary").click()

    mtg_card = page.locator('[data-action-type="meeting.create"]').first
    expect(mtg_card).to_be_visible(timeout=10000)
    mtg_card.locator('button:has-text("确认执行")').click()
    expect(mtg_card).to_contain_text("已确认执行", timeout=10000)

    expect(slots_list).to_be_hidden()


def test_e2e_calendar_e02_distinct_participants(browser_page: Page) -> None:
    page = browser_page
    page.get_by_test_id("demo-login-E02").click()
    page.locator(".ant-menu-item", has_text="日历与会议").click()
    participants = page.get_by_test_id("slot-participants-select")
    expect(participants).to_contain_text("E02")
    expect(participants).to_contain_text("E01")
    page.get_by_test_id("find-common-slots-btn").click()
    expect(page.get_by_test_id("common-slots-list")).to_be_visible(timeout=10000)


def test_e2e_meeting_prompt_restore_and_resume(browser_page: Page) -> None:
    page = browser_page
    page.get_by_test_id("demo-login-E02").click()
    page.get_by_test_id("quick-prompt-多人约会选时段").click()
    prompt = page.get_by_test_id("chat-input").input_value()
    assert "E01" in prompt and "E02" not in prompt
    page.get_by_test_id("chat-send-btn").click()
    expect(page.get_by_test_id("slot-option-0")).to_be_visible(timeout=45000)
    page.reload()
    expect(page.get_by_test_id("slot-option-0")).to_be_visible(timeout=20000)
    _portfolio_capture(page, "06-interrupt-restored")
    page.get_by_test_id("interrupt-resume-btn").click()
    expect(page.locator('[data-action-type="meeting.create"]')).to_be_visible(timeout=45000)
    expect(page.get_by_test_id("interrupt-card")).to_be_hidden()


@pytest.fixture
def offline_page() -> Generator[Page, None, None]:
    """Test built JS with deterministic network faults, independently of the test DB."""
    with sync_playwright() as pw:
        browser = _launch_browser(pw)
        page = browser.new_page()
        page.set_default_timeout(6000)
        user = {
            "id": "E02",
            "csrf_token": "test-session",
            "role": "employee",
            "roles": ["employee"],
            "display_name": "本人",
            "department_name": "研发部",
        }
        responses = {
            "/api/demo/accounts": {"enabled": False, "items": []},
            "/api/me": user,
            "/api/health": {"status": "ok", "components": {}, "modes": {}},
            "/api/directory/users": {"items": [user, {"id": "E09", "display_name": "同事"}]},
            "/api/calendar/events": {"events": []},
            "/api/requests": {"items": []},
        }

        def serve(route: Route) -> None:
            path = urlparse(route.request.url).path
            if path in responses:
                route.fulfill(json=responses[path])
                return
            file = (WEB_DIST_DIR / (path.lstrip("/") or "index.html")).resolve()
            if file.is_relative_to(WEB_DIST_DIR) and file.is_file():
                mime = (
                    "text/javascript"
                    if file.suffix == ".js"
                    else mimetypes.guess_type(str(file))[0]
                )
                route.fulfill(path=file, content_type=mime)
            else:
                route.abort()

        page.route("**/*", serve)
        try:
            page.goto("http://workbench.test/")
            page.get_by_test_id("chat-input").wait_for()
            yield page
        finally:
            browser.close()


def test_e2e_reconnect_after_stream_and_snapshot_failures(offline_page: Page) -> None:
    """Inject deterministic disconnects without relying on network or model latency."""
    page = offline_page
    page.get_by_test_id("chat-input").wait_for()
    cursors: list[str] = []
    snapshots = 0
    events = [
        {"seq": seq, "event_type": name, "payload": {}}
        for seq, name in enumerate(
            ("run.interrupt", "run.resumed", "run.running", "run.completed"), 1
        )
    ]

    def snapshot(route: Route) -> None:
        nonlocal snapshots
        snapshots += 1
        if snapshots == 2:
            route.fulfill(status=503, json={"detail": "temporary outage"})
            return
        done = len(cursors) >= 2
        route.fulfill(
            json={
                "id": "recover",
                "status": "completed" if done else "running",
                "events": events if done else events[: 2 if snapshots == 1 else 3],
                "output_json": {"summary": "任务恢复完成"} if done else {},
                "pending_action_ids": [],
            }
        )

    def stream(route: Route) -> None:
        cursors.append(route.request.url.split("?")[-1])
        if len(cursors) == 1:
            route.abort()
            return
        # Replay a stale interrupt before the new completion.
        body = "".join(
            f"event: {item['event_type']}\ndata: {json.dumps(item)}\n\n"
            for item in (events[0], events[-1])
        )
        route.fulfill(content_type="text/event-stream", body=body)

    page.route("**/api/chat/runs", lambda route: route.fulfill(json={"run_id": "recover"}))
    page.route("**/api/runs/recover", snapshot)
    page.route("**/api/runs/recover/events*", stream)
    page.get_by_test_id("chat-input").fill("模拟断线恢复")
    page.get_by_test_id("chat-send-btn").click()
    expect(page.get_by_test_id("run-summary-card")).to_contain_text("任务恢复完成", timeout=15000)
    assert cursors == ["after_seq=2", "after_seq=3"]
    expect(page.get_by_test_id("chat-input")).to_be_enabled()


def test_e2e_non_demo_dates_and_directory(offline_page: Page) -> None:
    page = offline_page
    page.get_by_test_id("chat-input").wait_for()
    page.clock.set_fixed_time(datetime(2028, 1, 2, 16, 30, tzinfo=UTC))
    with page.expect_response("**/api/directory/users"):
        page.reload()
    page.get_by_test_id("quick-prompt-多人约会选时段").click()
    text = page.get_by_test_id("chat-input").input_value()
    assert "2028-01-04" in text and "E09" in text and "E02" not in text
    page.get_by_test_id("quick-prompt-查询年假余额与制度").click()
    assert "2028 年" in page.get_by_test_id("chat-input").input_value()


def test_e2e_late_trip_preview_is_ignored(offline_page: Page) -> None:
    page = offline_page
    held: list[Route] = []
    page.route("**/api/trips/preview", lambda route: held.append(route))
    page.get_by_test_id("open-manual-form-btn").click()
    page.locator(".ant-tabs-tab", has_text="差旅申请与预算试算").click()
    tab = page.locator(".ant-tabs-tabpane-active")
    tab.locator('input[id$="departure_city"]').fill("北京")
    tab.locator('input[id$="destination_city"]').fill("上海")
    fare = tab.locator('input[id$="ticket_cost"]')
    fare.fill("500")
    with page.expect_request("**/api/trips/preview"):
        page.get_by_test_id("trip-preview-btn").click()
    fare.fill("4500")
    fare.blur()
    expect(tab).to_contain_text("请重新试算")
    with page.expect_response("**/api/trips/preview"):
        held[0].fulfill(
            json={
                "costs": {"grand_total": "1250", "items_total": "500"},
                "conflicts": {"decision": "PASS", "items": []},
            }
        )
    page.wait_for_load_state("networkidle")
    expect(tab).not_to_contain_text("试算总费用")
    expect(tab).to_contain_text("请重新试算")


def test_phase2_manual_form_lifecycle(offline_page: Page) -> None:
    page = offline_page
    scripts = page.evaluate("performance.getEntriesByType('resource').map(e => e.name)")
    assert not any("ManualFormDrawer-" in url or "RunPanel-" in url for url in scripts)
    page.route(
        "**/api/actions",
        lambda route: route.fulfill(
            json={
                "id": "manual",
                "action_type": "leave.submit",
                "status": "pending",
                "snapshot_json": route.request.post_data_json["snapshot_json"],
                "expires_at": "2099-01-01T00:00:00Z",
            }
        ),
    )
    page.get_by_test_id("open-manual-form-btn").click()
    reason = page.locator(".ant-drawer textarea").first
    reason.fill("回家探亲")
    page.locator(".ant-drawer-close").click()
    expect(reason).to_be_hidden()
    page.get_by_test_id("open-manual-form-btn").click()
    expect(reason).to_have_value("回家探亲")
    page.get_by_test_id("manual-leave-submit").click()
    card = page.get_by_test_id("action-card-manual")
    expect(card).to_contain_text("回家探亲")
    page.get_by_role("button", name="返回首页").click()
    expect(page.get_by_text("最近申请", exact=True)).to_be_visible()
    expect(card).to_be_visible()


def test_phase2_expired_session(offline_page: Page) -> None:
    page = offline_page
    page.route(
        "**/api/chat/runs", lambda route: route.fulfill(status=401, json={"detail": "已过期"})
    )
    page.get_by_test_id("chat-input").fill("查询年假")
    page.get_by_test_id("chat-send-btn").click()
    expect(page.get_by_test_id("login-username")).to_be_visible()


def test_phase2_partial_action_recovery(offline_page: Page) -> None:
    page = offline_page
    page.route("**/api/chat/runs", lambda route: route.fulfill(json={"run_id": "partial"}))
    page.route(
        "**/api/runs/partial",
        lambda route: route.fulfill(
            json={
                "id": "partial",
                "status": "completed",
                "events": [],
                "pending_action_ids": ["first", "second"],
                "output_json": {"summary": "已生成操作"},
            }
        ),
    )

    def action(route: Route) -> None:
        route.fulfill(
            json={
                "id": route.request.url.split("/")[-1],
                "status": "pending",
                "action_type": "leave.submit",
                "snapshot_json": {},
                "expires_at": "2099-01-01T00:00:00Z",
            }
        )

    page.route("**/api/actions/*", action)
    page.route("**/api/actions/second", lambda route: route.fulfill(status=503, json={}), times=1)
    page.get_by_test_id("chat-input").fill("请假")
    page.get_by_test_id("chat-send-btn").click()
    expect(page.get_by_test_id("action-card-first")).to_be_visible()
    page.get_by_role("button", name="重新加载确认卡").click()
    expect(page.get_by_test_id("action-card-second")).to_be_visible()
    expect(page.get_by_test_id("action-card-first")).to_be_visible()


def test_phase2_chunk_load_error(offline_page: Page) -> None:
    page = offline_page
    page.route("**/ManualFormDrawer-*.js", lambda route: route.abort())
    page.get_by_test_id("open-manual-form-btn").click()
    expect(page.get_by_text("页面加载失败", exact=True)).to_be_visible()
    expect(page.get_by_test_id("chat-input")).to_be_enabled()
