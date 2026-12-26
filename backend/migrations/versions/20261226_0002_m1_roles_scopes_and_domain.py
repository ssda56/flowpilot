"""M1 multi-role, HR scopes, calendar visibility, request blocking, drafts, and canonical actions.

Revision ID: 20261226_0002
Revises: 20261226_0001
Create Date: 2026-12-26 11:50:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

# revision identifiers, used by Alembic.
revision: str = "20261226_0002"
down_revision: str | None = "20261226_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    # 1. roles
    op.create_table(
        "roles",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=200), nullable=True),
        sa.PrimaryKeyConstraint("code", name="pk_roles"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 2. user_roles (multi-role stacking, e.g., manager + hr)
    op.create_table(
        "user_roles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("role_code", sa.String(length=32), nullable=False),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["role_code"],
            ["roles.code"],
            name="fk_user_roles_role_code_roles",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_roles_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_roles"),
        sa.UniqueConstraint("user_id", "role_code", name="uq_user_roles_user_role"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_user_roles_user_id", "user_roles", ["user_id"])
    op.create_index("ix_user_roles_role_code", "user_roles", ["role_code"])

    # 3. hr_scopes (HR department jurisdiction)
    op.create_table(
        "hr_scopes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("department_id", sa.String(length=32), nullable=False),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name="fk_hr_scopes_department_id_departments",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_hr_scopes_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_hr_scopes"),
        sa.UniqueConstraint("user_id", "department_id", name="uq_hr_scopes_user_dept"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_hr_scopes_user_id", "hr_scopes", ["user_id"])
    op.create_index("ix_hr_scopes_department_id", "hr_scopes", ["department_id"])

    # 4. users.calendar_visibility (busy/free sharing policy)
    op.add_column(
        "users",
        sa.Column(
            "calendar_visibility",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'busy_only'"),
        ),
    )
    op.create_check_constraint(
        "ck_users_calendar_visibility_valid",
        "users",
        "calendar_visibility IN ('busy_only', 'title_visible', 'private')",
    )

    # 5. requests blocking fields (§2.7)
    op.add_column(
        "requests",
        sa.Column(
            "processing_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'normal'"),
        ),
    )
    op.add_column("requests", sa.Column("blocked_reason", sa.String(length=64), nullable=True))
    op.add_column("requests", sa.Column("blocked_at", UTC_DT, nullable=True))
    op.add_column("requests", sa.Column("blocked_detail", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_requests_processing_status_valid",
        "requests",
        "processing_status IN ('normal', 'blocked', 'terminated')",
    )
    op.create_check_constraint(
        "ck_requests_blocked_reason_valid",
        "requests",
        "blocked_reason IS NULL OR blocked_reason IN ("
        "'calendar_data_missing', 'policy_rule_missing', 'balance_record_missing', "
        "'approver_missing', 'approver_inactive', 'approver_self_conflict')",
    )

    # 6. drafts table
    op.create_table(
        "drafts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("draft_type", sa.String(length=16), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "draft_type IN ('leave', 'trip', 'meeting')",
            name="ck_drafts_draft_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'submitted', 'discarded')",
            name="ck_drafts_status_valid",
        ),
        sa.CheckConstraint("version >= 1", name="ck_drafts_version_positive"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_drafts_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_drafts"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_drafts_user_id", "drafts", ["user_id"])

    # 7. pending_actions: payload_hash + canonical 11 action_type whitelist
    op.add_column(
        "pending_actions",
        sa.Column(
            "payload_hash",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.execute(
        "ALTER TABLE pending_actions DROP CHECK ck_pending_actions_ck_pending_actions_action_type_valid"
    )
    op.create_check_constraint(
        "ck_pending_actions_action_type_valid",
        "pending_actions",
        "action_type IN ('leave.submit', 'trip.submit', 'request.withdraw', "
        "'approval.approve', 'approval.reject', 'meeting.create', 'meeting.move', "
        "'meeting.cancel', 'reschedule.request', 'reschedule.accept', 'reschedule.reject')",
    )


def downgrade() -> None:
    op.execute("ALTER TABLE pending_actions DROP CHECK ck_pending_actions_ck_pending_actions_action_type_valid")
    op.create_check_constraint(
        "ck_pending_actions_action_type_valid",
        "pending_actions",
        "action_type IN ('submit_leave', 'submit_trip', 'create_meeting', "
        "'reschedule_meeting', 'request_reschedule', 'approve_request', "
        "'reject_request', 'withdraw_request', 'respond_reschedule')",
    )
    op.drop_column("pending_actions", "payload_hash")

    op.drop_table("drafts")

    op.execute("ALTER TABLE requests DROP CHECK ck_requests_ck_requests_blocked_reason_valid")
    op.execute("ALTER TABLE requests DROP CHECK ck_requests_ck_requests_processing_status_valid")
    op.drop_column("requests", "blocked_detail")
    op.drop_column("requests", "blocked_at")
    op.drop_column("requests", "blocked_reason")
    op.drop_column("requests", "processing_status")

    op.execute("ALTER TABLE users DROP CHECK ck_users_ck_users_calendar_visibility_valid")
    op.drop_column("users", "calendar_visibility")

    op.drop_table("hr_scopes")
    op.drop_table("user_roles")
    op.drop_table("roles")
