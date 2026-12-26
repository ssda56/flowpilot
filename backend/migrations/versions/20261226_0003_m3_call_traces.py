"""M3 call_traces table for sanitized LLM/tool/MCP/RAG execution traces.

Revision ID: 20261226_0003
Revises: 20261226_0002
Create Date: 2026-12-26 13:15:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

# revision identifiers, used by Alembic.
revision: str = "20261226_0003"
down_revision: str | None = "20261226_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = mysql.DATETIME(fsp=6)


def upgrade() -> None:
    op.create_table(
        "call_traces",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("agent_name", sa.String(length=32), nullable=False),
        sa.Column("call_type", sa.String(length=32), nullable=False),
        sa.Column("target_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("input_summary_json", sa.JSON(), nullable=True),
        sa.Column("output_summary_json", sa.JSON(), nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.CheckConstraint(
            "agent_name IN ('office', 'travel', 'workflow')",
            name="ck_call_traces_agent_name_valid",
        ),
        sa.CheckConstraint(
            "call_type IN ('llm', 'tool', 'mcp', 'rag', 'interrupt')",
            name="ck_call_traces_call_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'error', 'budget_exhausted', 'degraded')",
            name="ck_call_traces_status_valid",
        ),
        sa.CheckConstraint("latency_ms >= 0", name="ck_call_traces_latency_non_negative"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_call_traces_run_id_runs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_call_traces"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
        mysql_engine="InnoDB",
    )
    op.create_index("ix_call_traces_run_id", "call_traces", ["run_id"])


def downgrade() -> None:
    op.drop_table("call_traces")
