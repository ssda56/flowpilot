from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.models import Department, HrScope, User, UserRole


async def get_user_roles(session: AsyncSession, user: User) -> set[str]:
    stmt = select(UserRole.role_code).where(UserRole.user_id == user.id)
    roles = set((await session.execute(stmt)).scalars().all())
    roles.add(user.role)
    return roles


async def get_managed_department_ids(session: AsyncSession, user_id: str) -> list[str]:
    stmt = (
        select(Department.id)
        .where(Department.manager_id == user_id)
        .order_by(Department.id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_hr_scope_department_ids(session: AsyncSession, user_id: str) -> list[str]:
    stmt = (
        select(HrScope.department_id)
        .where(HrScope.user_id == user_id)
        .order_by(HrScope.department_id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def is_manager_of_employee(
    session: AsyncSession,
    actor: User,
    employee: User,
) -> bool:
    roles = await get_user_roles(session, actor)
    if "manager" not in roles or not actor.is_active:
        return False
    if actor.id == employee.id:
        return False
    if employee.manager_id == actor.id:
        return True
    managed = set(await get_managed_department_ids(session, actor.id))
    return employee.department_id in managed


async def is_hr_for_department(
    session: AsyncSession,
    actor: User,
    department_id: str,
    *,
    requester_id: str | None = None,
) -> bool:
    roles = await get_user_roles(session, actor)
    if "hr" not in roles or not actor.is_active:
        return False
    if requester_id is not None and actor.id == requester_id:
        return False
    scopes = set(await get_hr_scope_department_ids(session, actor.id))
    return department_id in scopes


async def resolve_l1_manager(
    session: AsyncSession,
    employee: User,
) -> tuple[User | None, str | None, str | None]:
    """Resolve Level-1 manager approver for an employee.

    Returns (approver_user, blocked_reason, blocked_detail).
    """
    manager_id = employee.manager_id
    if not manager_id:
        dept = (
            await session.execute(
                select(Department).where(Department.id == employee.department_id)
            )
        ).scalar_one_or_none()
        manager_id = dept.manager_id if dept else None

    if not manager_id:
        return None, "approver_missing", f"员工 {employee.id} 未配置直属主管或部门主管"

    manager = (
        await session.execute(select(User).where(User.id == manager_id))
    ).scalar_one_or_none()
    if manager is None:
        return None, "approver_missing", f"主管账号 {manager_id} 不存在"

    if not manager.is_active:
        return manager, "approver_inactive", f"一级审批人 {manager.id} 账号已停用"

    if manager.id == employee.id:
        return manager, "approver_self_conflict", f"申请人 {employee.id} 不能自审一级审批"

    return manager, None, None


async def resolve_l2_hr(
    session: AsyncSession,
    employee: User,
) -> tuple[User | None, str | None, str | None]:
    """Resolve Level-2 HR approver covering employee's department.

    Supports multi-role stacking (e.g., manager who also holds 'hr' role + hr_scope).
    Returns (approver_user, blocked_reason, blocked_detail).
    """
    scope_user_ids = list(
        (
            await session.execute(
                select(HrScope.user_id)
                .where(HrScope.department_id == employee.department_id)
                .order_by(HrScope.user_id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not scope_user_ids:
        return None, "approver_missing", f"部门 {employee.department_id} 未配置 HR 审批管辖范围"

    users = list(
        (
            await session.execute(
                select(User).where(User.id.in_(scope_user_ids)).order_by(User.id.asc())
            )
        )
        .scalars()
        .all()
    )
    hr_candidates: list[User] = []
    for u in users:
        roles = await get_user_roles(session, u)
        if "hr" in roles:
            hr_candidates.append(u)

    if not hr_candidates:
        return None, "approver_missing", f"部门 {employee.department_id} 缺少有效 HR 角色审批人"

    active_candidates = [u for u in hr_candidates if u.is_active]
    if not active_candidates:
        return (
            hr_candidates[0],
            "approver_inactive",
            f"部门 {employee.department_id} 的 HR 审批人账号均已停用",
        )

    non_self = [u for u in active_candidates if u.id != employee.id]
    if not non_self:
        return (
            active_candidates[0],
            "approver_self_conflict",
            f"申请人 {employee.id} 为部门 {employee.department_id} 唯一在职 HR，无法自审",
        )

    return non_self[0], None, None
