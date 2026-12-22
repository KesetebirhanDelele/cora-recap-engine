"""explorer_call_insights: what Explorers said on each call, read once per prompt version (spec/60).

New table only; nothing existing changes. Filled by the daily Explorer insights job and by
execution/backfill_explorer_insights.py.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "explorer_call_insights",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("ghl_contact_id", sa.String(64), nullable=False),
        sa.Column("call_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("caller", sa.String(20), nullable=False),
        sa.Column("rep_user_id", sa.String(255), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("rule_reason", sa.String(30), nullable=True),
        sa.Column("real_conversation", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("no_conversation_reason", sa.String(30), nullable=True),
        sa.Column("facts", sa.JSON(), nullable=True),
        sa.Column("final_intent", sa.String(30), nullable=True),
        sa.Column("blocker", sa.String(30), nullable=True),
        sa.Column("open_house", sa.String(30), nullable=True),
        sa.Column("callback_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("asked_to_stop", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("prompt_version", sa.String(20), nullable=True),
        sa.Column("model", sa.String(50), nullable=True),
        sa.Column("analysed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("error", sa.Text(), nullable=True),
        sa.UniqueConstraint("source", "source_id", name="uq_explorer_call_insights_source"),
    )
    op.create_index("idx_explorer_call_insights_contact", "explorer_call_insights", ["ghl_contact_id"])
    op.create_index("idx_explorer_call_insights_call_time", "explorer_call_insights", ["call_time"])


def downgrade() -> None:
    op.drop_index("idx_explorer_call_insights_call_time", table_name="explorer_call_insights")
    op.drop_index("idx_explorer_call_insights_contact", table_name="explorer_call_insights")
    op.drop_table("explorer_call_insights")
