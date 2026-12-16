"""dashboard_users + dashboard_login_tokens (spec/58): email sign-in links for the dashboard.

dashboard_users: allowed people (email, name, role). dashboard_login_tokens: emailed sign-in links and browser sessions,
stored as SHA-256 only. Additive only.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dashboard_users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("created_by", sa.String(80), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.String(80), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by", sa.String(80), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("email", name="uq_dashboard_users_email"),
        sa.CheckConstraint("role IN ('viewer', 'operator')", name="ck_dashboard_users_role"),
    )
    op.create_table(
        "dashboard_login_tokens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("dashboard_users.id"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_dashboard_login_tokens_hash"),
        sa.CheckConstraint("kind IN ('link', 'session')", name="ck_dashboard_login_tokens_kind"),
    )
    op.create_index("idx_dashboard_login_tokens_user", "dashboard_login_tokens", ["user_id", "kind", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_dashboard_login_tokens_user", table_name="dashboard_login_tokens")
    op.drop_table("dashboard_login_tokens")
    op.drop_table("dashboard_users")
