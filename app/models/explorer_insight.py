"""
Explorer conversation insights (spec/60): one row per Explorer call that has been read.

source + source_id point back at the call: staff_call (staff_call_quality.id, staff and GHL voice-agent calls,
outbound and inbound) or cora_call (call_events.id, Cora's own AI calls). A call is read once per prompt version;
rule_reason is set when fixed rules settled the call without the AI. facts holds what the AI copied from the call
(the Explorer's own words); final_intent, open_house and the rest are decided by app/core/explorer_insights.py.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.models.base import Base


class ExplorerCallInsight(Base):
    __tablename__ = "explorer_call_insights"
    __table_args__ = (
        UniqueConstraint("source", "source_id", name="uq_explorer_call_insights_source"),
        Index("idx_explorer_call_insights_contact", "ghl_contact_id"),
        Index("idx_explorer_call_insights_call_time", "call_time"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False)          # staff_call | cora_call
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ghl_contact_id: Mapped[str] = mapped_column(String(64), nullable=False)
    call_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)       # outbound | inbound
    caller: Mapped[str] = mapped_column(String(20), nullable=False)          # staff | ghl_voice_ai | cora_ai
    rep_user_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rule_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    real_conversation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    no_conversation_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    facts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    final_intent: Mapped[str | None] = mapped_column(String(30), nullable=True)
    blocker: Mapped[str | None] = mapped_column(String(30), nullable=True)
    open_house: Mapped[str | None] = mapped_column(String(30), nullable=True)
    callback_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    asked_to_stop: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prompt_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model: Mapped[str | None] = mapped_column(String(50), nullable=True)
    analysed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<ExplorerCallInsight {self.source}:{self.source_id} intent={self.final_intent!r}>"
