"""
SharedVoiceHandoff - one row per call Cora handed to the GHL shared voice agent (spec/57 C2).

Cora never dials on this path: it writes four fields on the lead's GHL contact and a GHL workflow starts the call, so a
second write is a second call. This row is the duplicate guard.

job_id     the dial job that asked for the call. UNIQUE: a retried job, a restart or two workers can never hand off twice.
reference  the "SVC-..." code appended to the facts (unique per handoff; the GHL agent's prompt recognises this format).
status     'pending'       row claimed BEFORE the GHL write (a crash between claim and write is reconciled by reading GHL)
           'handed_to_ghl' fields written (verified_written says whether the read-back matched)
           'failed'        the write or its checks failed; error holds a short code (never a phone, email or name)
ghl_call_id / result_at: filled later by the after-call reader (C6); unused in C2.
Holds no phone number, email or name.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SharedVoiceHandoff(Base):
    __tablename__ = "shared_voice_handoffs"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_shared_voice_handoffs_job"),
        UniqueConstraint("reference", name="uq_shared_voice_handoffs_reference"),
        UniqueConstraint("ghl_call_id", name="uq_shared_voice_handoffs_ghl_call"),
        Index("idx_shared_voice_handoffs_contact", "contact_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    reference: Mapped[str] = mapped_column(String(40), nullable=False)
    contact_id: Mapped[str] = mapped_column(String(100), nullable=False)      # the GHL contact id the fields were written to
    campaign_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    verified_written: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    written_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ghl_call_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    result_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
