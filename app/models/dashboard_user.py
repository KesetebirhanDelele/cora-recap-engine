"""
Dashboard access (spec/58): who may sign in, and their sign-in links / sessions.

DashboardUser: one row per allowed person (email, name, role 'viewer' | 'operator'). Removing a person sets removed_at,
which ends every session at once; adding the same email again reactivates the row.

DashboardLoginToken: kind 'link' (emailed, single use, 15 minutes) or 'session' (browser cookie, 30 days). Only the
SHA-256 of each token is stored.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DashboardUser(Base):
    __tablename__ = "dashboard_users"
    __table_args__ = (UniqueConstraint("email", name="uq_dashboard_users_email"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)  # stored lower-case
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DashboardLoginToken(Base):
    __tablename__ = "dashboard_login_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_dashboard_login_tokens_hash"),
        Index("idx_dashboard_login_tokens_user", "user_id", "kind", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("dashboard_users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
