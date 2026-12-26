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
import socket
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import MemorySaver
from playwright.sync_api import Browser, Page, expect, sync_playwright
from sqlalchemy import func, select, text

from backend.app.config import Settings, settings
from backend.app.db.engine import create_async_db_engine, create_session_factory
from backend.app.db.models import Meeting, MeetingParticipant, WorkCalendar
from backend.app.infrastructure.clock import FrozenClock
from backend.app.main import create_app
from backend.scripts.seed_data import seed_database
from tests.conftest import _MUTABLE_TABLES, assert_safe_test_db

WEB_DIST_DIR = Path(__file__).resolve().parents[2] / "web" / "dist"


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
    frozen_clock = FrozenClock(datetime(2027, 5, 1, 2, 0, tzinfo=UTC))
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


@pytest.fixture(scope="module")
def browser_page(live_workbench_url: str) -> Generator[Page, None, None]:
    with sync_playwright() as p:
        browser = _launch_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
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
    expect(page.get_by_test_id("current-user-info")).to_contain_text(
        expected, timeout=15000
    )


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

    # Switch back to E01 and open AssistantPage
    _switch_header_account(page, "E01")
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
    page.locator(".ant-drawer-close").click()

    # Jump to TracesPage via "查看执行详情"
    page.get_by_test_id("inspect-run-trace-btn").click()
    trace_panel = page.get_by_test_id("trace-detail-panel")
    expect(trace_panel).to_be_visible(timeout=10000)
    expect(trace_panel).to_contain_text("trip")
    expect(trace_panel).to_contain_text("run.completed")


def test_e2e_calendar_common_slots_meeting_and_privacy(browser_page: Page) -> None:
    page = browser_page

    # Open CalendarPage as E01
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
    page.get_by_test_id("use-slot-btn-0").click()

    page.get_by_test_id("create-meeting-title").fill("E2E 跨团队方案对齐")
    page.locator(".ant-modal-footer button.ant-btn-primary").click()

    mtg_card = page.locator('[data-action-type="meeting.create"]').first
    expect(mtg_card).to_be_visible(timeout=10000)
    mtg_card.locator('button:has-text("确认执行")').click()
    expect(mtg_card).to_contain_text("已确认执行", timeout=10000)
