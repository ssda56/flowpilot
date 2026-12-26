from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.deps import (
    ClockDep,
    CsrfSessionDep,
    CurrentSessionDep,
    DbSessionDep,
    require_roles,
)
from backend.app.config import settings
from backend.app.db.models import Department, User, UserSession
from backend.app.infrastructure.security import (
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    generate_session_id,
    verify_password,
)

router = APIRouter(prefix="/api", tags=["auth"])

SESSION_TTL_HOURS = 12
ApproverUserDep = Annotated[User, Depends(require_roles("manager", "hr"))]


class SessionCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserProfileResponse(BaseModel):
    id: str
    username: str
    display_name: str
    email: str
    role: str
    department_id: str
    department_name: str
    manager_id: str | None
    managed_department_ids: list[str]


class MeResponse(UserProfileResponse):
    csrf_token: str
    session_expires_at: datetime


class SessionCreateResponse(BaseModel):
    user: UserProfileResponse
    csrf_token: str
    expires_at: datetime


class ApproverScopeResponse(BaseModel):
    user_id: str
    role: str
    managed_department_ids: list[str]
    can_approve_leave_l1: bool
    can_approve_leave_l2: bool
    can_approve_trip: bool


async def _get_managed_department_ids(db: AsyncSession, user_id: str) -> list[str]:
    stmt = (
        select(Department.id)
        .where(Department.manager_id == user_id)
        .order_by(Department.id.asc())
    )
    return list((await db.execute(stmt)).scalars().all())


def _build_user_profile(user: User, managed_dept_ids: list[str]) -> UserProfileResponse:
    return UserProfileResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role,
        department_id=user.department_id,
        department_name=user.department.name if user.department else user.department_id,
        manager_id=user.manager_id,
        managed_department_ids=managed_dept_ids,
    )


@router.post("/session", response_model=SessionCreateResponse)
async def create_session(
    body: SessionCreateRequest,
    response: Response,
    db: DbSessionDep,
    clock: ClockDep,
) -> SessionCreateResponse:
    stmt = (
        select(User)
        .options(selectinload(User.department))
        .where(or_(User.username == body.username, User.id == body.username))
    )
    user = (await db.execute(stmt)).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    now = clock.now_utc()
    expires_at = now + timedelta(hours=SESSION_TTL_HOURS)
    session_id = generate_session_id()
    csrf_token = generate_csrf_token()

    db_session = UserSession(
        id=session_id,
        user_id=user.id,
        csrf_token=csrf_token,
        expires_at=expires_at,
        revoked_at=None,
        created_at=now,
    )
    db.add(db_session)
    await db.commit()

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        samesite="lax",
        secure=(settings.app_env == "prod"),
        path="/",
        max_age=SESSION_TTL_HOURS * 3600,
    )

    managed_dept_ids = await _get_managed_department_ids(db, user.id)
    return SessionCreateResponse(
        user=_build_user_profile(user, managed_dept_ids),
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


@router.delete("/session")
async def delete_session(
    response: Response,
    user_session: CsrfSessionDep,
    db: DbSessionDep,
    clock: ClockDep,
) -> dict[str, str]:
    user_session.revoked_at = clock.now_utc()
    await db.commit()

    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return {"status": "logged_out"}


@router.get("/me", response_model=MeResponse)
async def get_me(
    user_session: CurrentSessionDep,
    db: DbSessionDep,
) -> MeResponse:
    user = user_session.user
    managed_dept_ids = await _get_managed_department_ids(db, user.id)
    profile = _build_user_profile(user, managed_dept_ids)
    return MeResponse(
        **profile.model_dump(),
        csrf_token=user_session.csrf_token,
        session_expires_at=user_session.expires_at,
    )


@router.get("/me/approver-scope", response_model=ApproverScopeResponse)
async def get_approver_scope(
    user: ApproverUserDep,
    db: DbSessionDep,
) -> ApproverScopeResponse:
    managed_dept_ids = await _get_managed_department_ids(db, user.id)
    return ApproverScopeResponse(
        user_id=user.id,
        role=user.role,
        managed_department_ids=managed_dept_ids,
        can_approve_leave_l1=(user.role == "manager"),
        can_approve_leave_l2=(user.role == "hr"),
        can_approve_trip=(user.role == "manager"),
    )
