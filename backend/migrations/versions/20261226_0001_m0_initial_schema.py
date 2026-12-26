"""M0 initial schema with core OA tables, CHECK constraints, and runs.active_slot.

Revision ID: 20261226_0001
Revises:
Create Date: 2026-12-26 11:35:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

# revision identifiers, used by Alembic.
revision: str = "20261226_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    # 1. departments
    op.create_table(
        "departments",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("manager_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_departments"),
        sa.UniqueConstraint("name", name="uq_departments_name"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 2. users
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=160), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("department_id", sa.String(length=32), nullable=False),
        sa.Column("manager_id", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "role IN ('employee', 'manager', 'hr', 'admin')",
            name="ck_users_role_valid",
        ),
        sa.ForeignKeyConstraint(["department_id"], ["departments.id"], name="fk_users_department_id_departments"),
        sa.ForeignKeyConstraint(["manager_id"], ["users.id"], name="fk_users_manager_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_users_department_id", "users", ["department_id"])
    op.create_index("ix_users_manager_id", "users", ["manager_id"])

    # Deferred FK: departments.manager_id -> users.id
    op.create_foreign_key(
        "fk_departments_manager_id_users",
        "departments",
        "users",
        ["manager_id"],
        ["id"],
    )

    # 3. user_sessions
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("csrf_token", sa.String(length=64), nullable=False),
        sa.Column("expires_at", UTC_DT, nullable=False),
        sa.Column("revoked_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_sessions_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_sessions"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_user_expires", "user_sessions", ["user_id", "expires_at"])

    # 4. calendar_locks
    op.create_table(
        "calendar_locks",
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_calendar_locks_version_positive"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_calendar_locks_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_calendar_locks"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 5. work_calendar
    op.create_table(
        "work_calendar",
        sa.Column("cal_date", sa.Date(), nullable=False),
        sa.Column("is_workday", sa.Boolean(), nullable=False),
        sa.Column("day_type", sa.String(length=32), nullable=False),
        sa.Column("holiday_name", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "day_type IN ('workday', 'weekend', 'holiday', 'adjusted_workday')",
            name="ck_work_calendar_day_type_valid",
        ),
        sa.PrimaryKeyConstraint("cal_date", name="pk_work_calendar"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 6. leave_balances
    op.create_table(
        "leave_balances",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("employee_id", sa.String(length=32), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("total_days", sa.Integer(), nullable=False),
        sa.Column("used_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("pending_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint("year >= 2020 AND year <= 2100", name="ck_leave_balances_year_range"),
        sa.CheckConstraint("total_days >= 0", name="ck_leave_balances_total_days_non_negative"),
        sa.CheckConstraint("used_days >= 0", name="ck_leave_balances_used_days_non_negative"),
        sa.CheckConstraint("pending_days >= 0", name="ck_leave_balances_pending_days_non_negative"),
        sa.CheckConstraint(
            "used_days + pending_days <= total_days",
            name="ck_leave_balances_usage_within_total",
        ),
        sa.CheckConstraint("version >= 1", name="ck_leave_balances_version_positive"),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["users.id"],
            name="fk_leave_balances_employee_id_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_leave_balances"),
        sa.UniqueConstraint("employee_id", "year", name="uq_leave_balances_employee_year"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_leave_balances_employee_id", "leave_balances", ["employee_id"])

    # 7. requests
    op.create_table(
        "requests",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("request_type", sa.String(length=16), nullable=False),
        sa.Column("employee_id", sa.String(length=32), nullable=False),
        sa.Column("department_id", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("workdays", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("departure_city", sa.String(length=64), nullable=True),
        sa.Column("destination_city", sa.String(length=64), nullable=True),
        sa.Column("transport_arrival_at", UTC_DT, nullable=True),
        sa.Column("transport_return_at", UTC_DT, nullable=True),
        sa.Column(
            "estimated_cost",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
        sa.Column("budget_limit", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("policy_version", sa.String(length=64), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "request_type IN ('leave', 'trip')",
            name="ck_requests_request_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_manager', 'pending_hr', 'approved', "
            "'rejected', 'withdrawn', 'cancelled')",
            name="ck_requests_status_valid",
        ),
        sa.CheckConstraint("start_date <= end_date", name="ck_requests_date_range_valid"),
        sa.CheckConstraint("workdays >= 0", name="ck_requests_workdays_non_negative"),
        sa.CheckConstraint("estimated_cost >= 0", name="ck_requests_estimated_cost_non_negative"),
        sa.CheckConstraint(
            "budget_limit IS NULL OR budget_limit > 0",
            name="ck_requests_budget_limit_positive",
        ),
        sa.CheckConstraint("version >= 1", name="ck_requests_version_positive"),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name="fk_requests_department_id_departments",
        ),
        sa.ForeignKeyConstraint(["employee_id"], ["users.id"], name="fk_requests_employee_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_requests"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_requests_employee_id", "requests", ["employee_id"])
    op.create_index("ix_requests_department_id", "requests", ["department_id"])
    op.create_index(
        "ix_requests_employee_dates",
        "requests",
        ["employee_id", "start_date", "end_date"],
    )

    # 8. request_approvals
    op.create_table(
        "request_approvals",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("step_order", sa.Integer(), nullable=False),
        sa.Column("approver_role", sa.String(length=16), nullable=False),
        sa.Column("approver_id", sa.String(length=32), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint("step_order IN (1, 2)", name="ck_request_approvals_step_order_valid"),
        sa.CheckConstraint(
            "approver_role IN ('manager', 'hr')",
            name="ck_request_approvals_approver_role_valid",
        ),
        sa.CheckConstraint(
            "decision IN ('pending', 'approved', 'rejected', 'skipped')",
            name="ck_request_approvals_decision_valid",
        ),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["users.id"],
            name="fk_request_approvals_approver_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["requests.id"],
            name="fk_request_approvals_request_id_requests",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_request_approvals"),
        sa.UniqueConstraint("request_id", "step_order", name="uq_request_approvals_step"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_request_approvals_request_id", "request_approvals", ["request_id"])
    op.create_index("ix_request_approvals_approver_id", "request_approvals", ["approver_id"])

    # 9. meetings
    op.create_table(
        "meetings",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("organizer_id", sa.String(length=32), nullable=False),
        sa.Column("start_at", UTC_DT, nullable=False),
        sa.Column("end_at", UTC_DT, nullable=False),
        sa.Column("location", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'scheduled'")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint("start_at < end_at", name="ck_meetings_time_range_valid"),
        sa.CheckConstraint("status IN ('scheduled', 'cancelled')", name="ck_meetings_status_valid"),
        sa.CheckConstraint("version >= 1", name="ck_meetings_version_positive"),
        sa.ForeignKeyConstraint(
            ["organizer_id"],
            ["users.id"],
            name="fk_meetings_organizer_id_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_meetings"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_meetings_organizer_id", "meetings", ["organizer_id"])
    op.create_index("ix_meetings_start_end", "meetings", ["start_at", "end_at"])

    # 10. meeting_participants
    op.create_table(
        "meeting_participants",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("meeting_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column(
            "rsvp_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'accepted'"),
        ),
        sa.CheckConstraint(
            "rsvp_status IN ('accepted', 'tentative', 'declined')",
            name="ck_meeting_participants_rsvp_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["meeting_id"],
            ["meetings.id"],
            name="fk_meeting_participants_meeting_id_meetings",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_meeting_participants_user_id_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_meeting_participants"),
        sa.UniqueConstraint("meeting_id", "user_id", name="uq_meeting_participants_pair"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_meeting_participants_meeting_id", "meeting_participants", ["meeting_id"])
    op.create_index("ix_meeting_participants_user_id", "meeting_participants", ["user_id"])

    # 11. reschedule_requests
    op.create_table(
        "reschedule_requests",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("meeting_id", sa.String(length=64), nullable=False),
        sa.Column("requester_id", sa.String(length=32), nullable=False),
        sa.Column("organizer_id", sa.String(length=32), nullable=False),
        sa.Column("proposed_start_at", UTC_DT, nullable=False),
        sa.Column("proposed_end_at", UTC_DT, nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "proposed_start_at < proposed_end_at",
            name="ck_reschedule_requests_proposed_range_valid",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'withdrawn', 'expired')",
            name="ck_reschedule_requests_status_valid",
        ),
        sa.CheckConstraint("version >= 1", name="ck_reschedule_requests_version_positive"),
        sa.ForeignKeyConstraint(
            ["meeting_id"],
            ["meetings.id"],
            name="fk_reschedule_requests_meeting_id_meetings",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organizer_id"],
            ["users.id"],
            name="fk_reschedule_requests_organizer_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["requester_id"],
            ["users.id"],
            name="fk_reschedule_requests_requester_id_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_reschedule_requests"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_reschedule_requests_meeting_id", "reschedule_requests", ["meeting_id"])
    op.create_index("ix_reschedule_requests_requester_id", "reschedule_requests", ["requester_id"])
    op.create_index("ix_reschedule_requests_organizer_id", "reschedule_requests", ["organizer_id"])

    # 12. policy_documents
    op.create_table(
        "policy_documents",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("visibility", sa.String(length=32), nullable=False, server_default=sa.text("'all'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "category IN ('leave', 'trip', 'meeting', 'general')",
            name="ck_policy_documents_category_valid",
        ),
        sa.CheckConstraint(
            "visibility IN ('all', 'employee', 'manager', 'hr')",
            name="ck_policy_documents_visibility_valid",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from <= effective_to",
            name="ck_policy_documents_effective_range_valid",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_documents"),
        sa.UniqueConstraint("code", name="uq_policy_documents_code"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 13. policy_clauses
    op.create_table(
        "policy_clauses",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("document_id", sa.String(length=64), nullable=False),
        sa.Column("clause_no", sa.String(length=32), nullable=False),
        sa.Column("heading", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("visibility", sa.String(length=32), nullable=False, server_default=sa.text("'all'")),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "visibility IN ('all', 'employee', 'manager', 'hr')",
            name="ck_policy_clauses_visibility_valid",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from <= effective_to",
            name="ck_policy_clauses_effective_range_valid",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["policy_documents.id"],
            name="fk_policy_clauses_document_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_clauses"),
        sa.UniqueConstraint("document_id", "clause_no", name="uq_policy_clauses_doc_no"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_policy_clauses_document_id", "policy_clauses", ["document_id"])

    # 14. policy_rules
    op.create_table(
        "policy_rules",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("rule_key", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("document_id", sa.String(length=64), nullable=True),
        sa.Column("rule_value_json", sa.JSON(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "category IN ('leave', 'trip', 'meeting')",
            name="ck_policy_rules_category_valid",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from <= effective_to",
            name="ck_policy_rules_effective_range_valid",
        ),
        sa.CheckConstraint("version >= 1", name="ck_policy_rules_version_positive"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["policy_documents.id"],
            name="fk_policy_rules_document_id_policy_documents",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_rules"),
        sa.UniqueConstraint("rule_key", name="uq_policy_rules_rule_key"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_policy_rules_document_id", "policy_rules", ["document_id"])

    # 15. policy_index_versions
    op.create_table(
        "policy_index_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("qdrant_collection", sa.String(length=128), nullable=False),
        sa.Column("bm25_snapshot_path", sa.String(length=255), nullable=False),
        sa.Column("embedding_model", sa.String(length=128), nullable=False),
        sa.Column("clause_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'building'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("published_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "status IN ('building', 'ready', 'active', 'archived', 'failed')",
            name="ck_policy_index_versions_status_valid",
        ),
        sa.CheckConstraint(
            "clause_count >= 0",
            name="ck_policy_index_versions_clause_count_non_negative",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_index_versions"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )

    # 16. threads
    op.create_table(
        "threads",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint("revision >= 1", name="ck_threads_revision_positive"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_threads_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_threads"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_threads_user_id", "threads", ["user_id"])

    # 17. runs (with MySQL 8.4 generated stored column active_slot + UNIQUE(thread_id, active_slot))
    op.create_table(
        "runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("route", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'queued'")),
        sa.Column(
            "active_slot",
            mysql.TINYINT(),
            sa.Computed(
                "CASE WHEN status IN ('queued', 'running', 'waiting_interrupt') "
                "THEN 1 ELSE NULL END",
                persisted=True,
            ),
            nullable=True,
        ),
        sa.Column("interrupt_id", sa.String(length=64), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("output_json", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("tracing_degraded", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("started_at", UTC_DT, nullable=True),
        sa.Column("finished_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "route IS NULL OR route IN ('lookup', 'leave', 'meeting', "
            "'leave_with_meetings', 'trip', 'clarify', 'unsupported')",
            name="ck_runs_route_valid",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting_interrupt', "
            "'completed', 'failed', 'cancelled')",
            name="ck_runs_status_valid",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_runs_revision_positive"),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            ["threads.id"],
            name="fk_runs_thread_id_threads",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_runs_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_runs"),
        sa.UniqueConstraint("thread_id", "active_slot", name="uq_runs_thread_active_slot"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_runs_thread_id", "runs", ["thread_id"])
    op.create_index("ix_runs_user_id", "runs", ["user_id"])

    # 18. run_resumes
    op.create_table(
        "run_resumes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("interrupt_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("expected_revision", sa.Integer(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint("expected_revision >= 1", name="ck_run_resumes_expected_revision_positive"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_run_resumes_run_id_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_run_resumes_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_run_resumes"),
        sa.UniqueConstraint("run_id", "interrupt_id", name="uq_run_resumes_run_interrupt"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_run_resumes_run_id", "run_resumes", ["run_id"])

    # 19. run_events
    op.create_table(
        "run_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint("seq >= 1", name="ck_run_events_seq_positive"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_run_events_run_id_runs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_run_events"),
        sa.UniqueConstraint("run_id", "seq", name="uq_run_events_run_seq"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_run_events_run_id", "run_events", ["run_id"])

    # 20. pending_actions
    op.create_table(
        "pending_actions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("actor_id", sa.String(length=32), nullable=False),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("expected_version", sa.Integer(), nullable=True),
        sa.Column("policy_version", sa.String(length=64), nullable=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("expires_at", UTC_DT, nullable=False),
        sa.Column("resolved_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "action_type IN ('submit_leave', 'submit_trip', 'create_meeting', "
            "'reschedule_meeting', 'request_reschedule', 'approve_request', "
            "'reject_request', 'withdraw_request', 'respond_reschedule')",
            name="ck_pending_actions_action_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected', 'expired', 'failed')",
            name="ck_pending_actions_status_valid",
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], name="fk_pending_actions_actor_id_users"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_pending_actions_run_id_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pending_actions"),
        sa.UniqueConstraint("actor_id", "idempotency_key", name="uq_pending_actions_actor_idem"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_pending_actions_run_id", "pending_actions", ["run_id"])
    op.create_index("ix_pending_actions_actor_id", "pending_actions", ["actor_id"])
    op.create_index(
        "ix_pending_actions_actor_status",
        "pending_actions",
        ["actor_id", "status"],
    )

    # 21. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("actor_id", sa.String(length=32), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=64), nullable=False),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="fk_audit_logs_actor_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"])
    op.create_index("ix_audit_logs_resource", "audit_logs", ["resource_type", "resource_id"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("pending_actions")
    op.drop_table("run_events")
    op.drop_table("run_resumes")
    op.drop_table("runs")
    op.drop_table("threads")
    op.drop_table("policy_index_versions")
    op.drop_table("policy_rules")
    op.drop_table("policy_clauses")
    op.drop_table("policy_documents")
    op.drop_table("reschedule_requests")
    op.drop_table("meeting_participants")
    op.drop_table("meetings")
    op.drop_table("request_approvals")
    op.drop_table("requests")
    op.drop_table("leave_balances")
    op.drop_table("work_calendar")
    op.drop_table("calendar_locks")
    op.drop_table("user_sessions")
    op.drop_constraint("fk_departments_manager_id_users", "departments", type_="foreignkey")
    op.drop_table("users")
    op.drop_table("departments")
