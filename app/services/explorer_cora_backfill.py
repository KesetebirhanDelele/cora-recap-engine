"""
One-time catch-up for Ali's `caller` field: Explorers that only CORA reached (spec/49 addendum, Kes 2026-12-01).

Who gets a row (one per GHL contact, for the LATEST call only):
  * the contact is tagged Explorer NOW (the caller passes that set in);
  * Cora reached a live person on a New Lead / Cold Lead call made before CUTOFF;
  * Rose or Taiwo never reached the contact (their rows come from the daily push and always win);
  * that call is also the LAST outbound attempt by anyone (Kes, 2026-12-01). The contact has not enrolled, so a later
    unanswered attempt means a new conversation is still needed: the contact is left out.
Voicemails and no-answers never count and never produce a row.

"Reached" for a Cora call needs both: after dropping call-screener / recording sentences and bare hellos and byes, the
person's side has at least MIN_REAL_WORDS words, AND the LLM judge says a live human took part. A judge failure never counts. Older staff calls that were
never judged are judged here too (in memory only), so a contact staff did reach is not labelled cora_ai.

Pure logic: no database, network or GHL access here. Not used by the daily job.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core.intent_detection import human_text, is_voicemail_greeting
from app.services.explorer_contact_activity import iso_z

CUTOFF = datetime(2026, 11, 29, tzinfo=ZoneInfo("America/Chicago"))  # "contacted by Cora before Sunday"
CALLER = "cora_ai"
COLUMNS = ("ghl_contact_id", "last_connected_call_at", "reached", "call_outcome", "caller")

MIN_REAL_WORDS = 3
_SCREENER = re.compile(
    r"if you record|record(ing)? (your name|this call)|reason (for|you'?re) call|trying to reach|this person is available|"
    r"stay on the line|please hold|who you are and why|call(ing)? assistant|connecting you now|you'?ve reached|"
    r"what you'?re calling about")
_BARE_GREETING = re.compile(
    r"((hello|hi( there)?|hey|bye( bye)?|goodbye|good (morning|afternoon|evening)|thank you|thanks( you)?|if you) ?)+")

CORA_PROMPT = """You label one outbound phone-call transcript. Lines starting "bot:" are our automated AI caller.
Lines starting "human:" are whatever was heard on the lead's end: a person, OR a recording or automated system.
Decide: did a LIVE HUMAN on the lead's end actually answer and take part in the conversation?
- "voicemail": only a greeting/recording/phone system/automated call screener (e.g. "leave a message", "after the tone", "not available", "please state your name and why you are calling", a business greeting or phone menu), with no live reply from a person.
- "human": a real person replied live (answers questions, says not interested, asks to call back, confirms details, says wrong number, etc.), even if the conversation was short or negative.
- "unclear": cannot tell (for example only a single "hello").
Return JSON: {"label": "voicemail"|"human"|"unclear", "reason": "<=12 words"}.

Transcript:
"""


@dataclass(frozen=True)
class CoraCall:
    contact_id: str | None  # whatever the call row holds; only trusted when it is an Explorer's GHL id
    phone: str | None
    at: datetime
    end_reason: str | None
    status: str | None
    transcript: str | None


@dataclass
class BackfillStats:
    explorers_called: int = 0
    excluded_staff_reached: int = 0
    excluded_staff_reached_on_old_calls: int = 0
    excluded_staff_unknown: int = 0
    candidates: int = 0
    calls_judged: int = 0
    judge_failures: int = 0
    skipped_shared_phone: int = 0
    rows: list[dict[str, Any]] = field(default_factory=list)


def _digits(phone: str | None) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def real_speech(transcript: str | None) -> str:
    """What the person's side said once screener / greeting-recording sentences and bare hellos and byes are removed.
    The judge alone accepted screeners and a lone "Hello?" on live data (2026-12-01 review)."""
    kept = []
    for sentence in re.split(r"[.?!]+|--", human_text(transcript) or ""):
        text = sentence.strip().lower().replace("’", "'")
        if not text or _SCREENER.search(text) or _BARE_GREETING.fullmatch(re.sub(r"[^a-z ]+", "", text).strip()):
            continue
        kept.append(sentence.strip())
    return ". ".join(kept)


def may_be_live(call: CoraCall) -> bool:
    """Fixed first gate: not a voicemail, and what is left after screeners and bare greetings is not a machine
    greeting and is at least MIN_REAL_WORDS long."""
    if "voicemail" in (call.end_reason or "").lower() or "voicemail" in (call.status or "").lower():
        return False
    said = real_speech(call.transcript)
    return len(said.split()) >= MIN_REAL_WORDS and not is_voicemail_greeting(said)


def assign_calls(
    calls: Iterable[CoraCall], explorer_ids: set[str], ids_by_phone: dict[str, set[str]],
) -> tuple[dict[str, list[CoraCall]], int]:
    """{Explorer GHL id: their Cora calls before CUTOFF}. Matched by the call's GHL id, else by phone. A phone shared by
    several GHL contacts is skipped (we cannot say whose call it was)."""
    per: dict[str, list[CoraCall]] = {}
    shared = 0
    for call in calls:
        if _utc(call.at) >= CUTOFF:
            continue
        if call.contact_id in explorer_ids:
            per.setdefault(call.contact_id, []).append(call)
            continue
        number = _digits(call.phone)
        owners = ids_by_phone.get(number, set()) if len(number) == 10 else set()
        if not owners & explorer_ids:
            continue
        if len(owners) > 1:
            shared += 1
            continue
        per.setdefault(next(iter(owners)), []).append(call)
    return per, shared


def build_cora_rows(
    per_contact: dict[str, list[CoraCall]], staff_reached: set[str], unjudged_staff: dict[str, list[str]],
    judge_cora: Callable[[str], bool | None], judge_staff: Callable[[str], bool | None],
) -> BackfillStats:
    """unjudged_staff = {contact id: transcripts of connected Rose/Taiwo calls that have no verdict yet}.
    Each contact's Cora calls are judged newest first and stop at the first live one: that is the row."""
    stats = BackfillStats(explorers_called=len(per_contact))
    for cid in sorted(per_contact):
        if cid in staff_reached:
            stats.excluded_staff_reached += 1
            continue
        live = sorted((c for c in per_contact[cid] if may_be_live(c)), key=lambda c: _utc(c.at), reverse=True)
        if not live:
            continue
        stats.candidates += 1
        staff = [judge_staff(t) for t in unjudged_staff.get(cid, [])]
        if any(v is True for v in staff):
            stats.excluded_staff_reached_on_old_calls += 1
            continue
        if any(v is None for v in staff):
            stats.excluded_staff_unknown += 1  # cannot rule out a staff conversation: leave it out
            continue
        for call in live:
            verdict = judge_cora(call.transcript or "")
            stats.calls_judged += 1
            if verdict is None:
                stats.judge_failures += 1
                break  # an older call must not stand in for a newer one we could not judge
            if verdict:
                stats.rows.append({"ghl_contact_id": cid, "last_connected_call_at": iso_z(call.at),
                                   "reached": True, "call_outcome": "reached", "caller": CALLER})
                break
    return stats


def drop_superseded(rows: list[dict[str, Any]], latest_attempt: dict[str, datetime]) -> list[dict[str, Any]]:
    """Keep only rows whose call is still the last outbound attempt by anyone (Cora or any staff member)."""
    keep = []
    for row in rows:
        last = latest_attempt.get(row["ghl_contact_id"])
        if last is None or iso_z(_utc(last)) <= row["last_connected_call_at"]:  # same fixed UTC format
            keep.append(row)
    return keep


def parse_approved_rows(records: Iterable[dict[str, str]]) -> list[dict[str, Any]]:
    """Turn the reviewed CSV back into rows. Strict: Ali rejects a whole batch for one bad value."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in records:
        cid, at = (rec.get("ghl_contact_id") or "").strip(), (rec.get("last_connected_call_at") or "").strip()
        if set(rec) != set(COLUMNS) or not cid or cid in seen:
            raise ValueError("approved file: wrong columns, empty contact id or a repeated contact")
        if rec.get("reached") != "True" or rec.get("call_outcome") != "reached" or rec.get("caller") != CALLER:
            raise ValueError("approved file: every row must be reached=True, call_outcome=reached, caller=cora_ai")
        when = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if when >= CUTOFF:
            raise ValueError("approved file: a call time is not before the cutoff")
        seen.add(cid)
        rows.append({"ghl_contact_id": cid, "last_connected_call_at": at,
                     "reached": True, "call_outcome": "reached", "caller": CALLER})
    return rows
