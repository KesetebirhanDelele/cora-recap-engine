"""shared_voice_handoffs (spec/57 C2).

One row per call Cora hands to the GHL shared voice agent, unique per dial job and per reference, so a retry or a second
worker can never hand the same call off twice. Additive only; holds no phone numbers, emails or names.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shared_voice_handoffs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("reference", sa.String(40), nullable=False),
        sa.Column("contact_id", sa.String(100), nullable=False),
        sa.Column("campaign_name", sa.String(40), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("verified_written", sa.Boolean, nullable=True),
        sa.Column("error", sa.String(200), nullable=True),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ghl_call_id", sa.String(60), nullable=True),
        sa.Column("result_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.UniqueConstraint("job_id", name="uq_shared_voice_handoffs_job"),
        sa.UniqueConstraint("reference", name="uq_shared_voice_handoffs_reference"),
        sa.UniqueConstraint("ghl_call_id", name="uq_shared_voice_handoffs_ghl_call"),
    )
    op.create_index("idx_shared_voice_handoffs_contact", "shared_voice_handoffs", ["contact_id", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_shared_voice_handoffs_contact", table_name="shared_voice_handoffs")
    op.drop_table("shared_voice_handoffs")
