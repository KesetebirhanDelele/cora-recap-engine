"""staff_call_quality: GHL call status, AI-agent marker and the staff comment linked to each call (spec/59).

Additive only (nullable columns); filled for new calls by the staff call scan and for older calls by
execution/backfill_call_outcomes.py.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("staff_call_quality", sa.Column("ghl_call_status", sa.String(20), nullable=True))
    op.add_column("staff_call_quality", sa.Column("ghl_sub_type", sa.String(20), nullable=True))
    op.add_column("staff_call_quality", sa.Column("staff_note", sa.Text(), nullable=True))
    op.add_column("staff_call_quality", sa.Column("staff_note_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("staff_call_quality", sa.Column("staff_note_user_id", sa.String(255), nullable=True))


def downgrade() -> None:
    for col in ("staff_note_user_id", "staff_note_at", "staff_note", "ghl_sub_type", "ghl_call_status"):
        op.drop_column("staff_call_quality", col)
