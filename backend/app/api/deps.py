from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.db.models import User, UserSession
from backend.app.infrastructure.clock import Clock, default_clock
from backend.app.infrastructure.security import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    constant_time_equals,
)
from backend.app.services.rbac import get_user_roles


def get_clock(request: Request) -> Clock:
    return getattr(request.app.state, "clock", default_clock)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database session factory is not initialized",
        )
    async with session_factory() as session:
        yield session


DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
ClockDep = Annotated[Clock, Depends(get_clock)]


async def get_current_session(
    request: Request,
    db: DbSessionDep,
    clock: ClockDep,
) -> UserSession:
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    stmt = (
        select(UserSession)
        .options(selectinload(UserSession.user).selectinload(User.department))
        .where(UserSession.id == session_id)
    )
    user_session = (await db.execute(stmt)).scalar_one_or_none()
    if user_session is None or user_session.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session is invalid or revoked",
        )
    if user_session.expires_at <= clock.now_utc():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has expired",
        )
    if not user_session.user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )
    return user_session


CurrentSessionDep = Annotated[UserSession, Depends(get_current_session)]


async def get_current_user(user_session: CurrentSessionDep) -> User:
    return user_session.user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


async def require_csrf(
    request: Request,
    user_session: CurrentSessionDep,
) -> UserSession:
    token = request.headers.get(CSRF_HEADER_NAME)
    if not constant_time_equals(token, user_session.csrf_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid CSRF token",
        )
    return user_session


CsrfSessionDep = Annotated[UserSession, Depends(require_csrf)]


def require_roles(*allowed_roles: str) -> Callable[..., Any]:
    allowed = frozenset(allowed_roles)

    async def _dependency(user: CurrentUserDep, db: DbSessionDep) -> User:
        roles = await get_user_roles(db, user)
        if not roles.intersection(allowed):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions",
            )
        return user

    return _dependency


def can_manage_employee(
    actor: User,
    employee: User,
    managed_department_ids: set[str],
) -> bool:
    if actor.role != "manager":
        return False
    return employee.manager_id == actor.id or employee.department_id in managed_department_ids
