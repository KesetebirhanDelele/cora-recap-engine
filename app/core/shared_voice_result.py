"""
Turning a GHL Voice AI call log into the call record Cora already processes (spec/57, chunk C6). Pure functions.

Where GHL keeps a finished call (read-only check on a test contact, 2026-12-02): the Voice AI call log has the transcript
("human:" / "bot:" lines, the same shape Cora already reads for Synthflow), the summary, the duration and the agent id.
The conversation holds only a "completed" record and a length. GHL's log says nothing about voicemail or no-answer, so
the status below is a RULE on the transcript and the length. Those rules are UNVERIFIED against many real calls
(voicemail passed on 2 test calls); spec/57 C8 re-checks them.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.intent_detection import human_text, is_voicemail_greeting, lead_words
from app.core.new_lead_dialer import is_cold_lead_campaign
from app.core.shared_voice_actions import booked_executed_actions, parse_actions

# The agent hangs up when it detects voicemail, often before the greeting says anything Cora can read, so a call in
# which the person's side never speaks counts as voicemail (Kes, 2026-12-03). Since 2026-12-08 at any length: the
# longer silent calls were the agent talking into a mailbox, not conversations.

# Recordings and call screeners heard on real shared agent calls (2026-12-03) that no person says: a network "please try
# your call again later" message, a screener's "will try to connect you", and a greeting that only reads a number out.
_MACHINE_MESSAGE = re.compile(r"please\s+try\s+your\s+call\b|try\s+your\s+call\s+again|will\s+try\s+to\s+connect\s+you", re.IGNORECASE)
_NUMBER_READBACK = re.compile(r"\W*(?:for\W+)?(?:(?:\d|zero|oh|one|two|three|four|five|six|seven|eight|nine)\b\W*|\d){7,}", re.IGNORECASE)
_MACHINE_MAX_CHARS = 120      # longer than this is a person talking, whatever words it contains
# A phone's call screener asks, thanks, and may then say the person is not available, while the agent keeps answering it.
# It can also put the REAL PERSON on (real call, 2026-12-04: screener, then a conversation ending "not interested", read
# as voicemail by the first version of this rule). So a screened call is voicemail only when EVERY sentence on the
# person's side is screener wording, voicemail wording or screener filler. One other sentence means somebody came on.
_CALL_SCREENER = re.compile(
    r"if\s+this\s+person\s+is\s+available|this\s+person\s+is\s+not\s+available|leave\s+an\s+additional\s+message|"
    r"trying\s+to\s+reach\s+is\s+not\s+available|recording\s+this\s+call\s+for\s+the\s+person", re.IGNORECASE)
_SCREENER_FILLER = re.compile(
    r"(?:i[’'\s]?m\s+|we\s+are\s+|we[’']re\s+)?sorry|please\s+(?:stay\s+on\s+the\s+line|hold(?:\s+on)?)|good\s*bye|bye(?:\s+bye)?|"
    r"(?:thanks|thank\s+you)(?:[\s,]+(?!no\b|yes\b|stop\b)[a-z’'\-]+)?", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.?!]+")

# Cut-off greetings (real calls, week of 2026-12-07). The agent hangs up on voicemail within a second or two, so the
# transcript holds only a scrap of the greeting: part of a number, "Message for <name>", "Not available. At the tone".
# 78 of the week's 93 "answered" calls were such scraps, screeners or silence; each was analysed as a conversation and
# the lead marked cold (spec/57 correction 2026-12-08). A sentence is judged on its own; see _all_machine.
_NUM = r"(?:\d+|zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_NUMBERS_ONLY = re.compile(rf"(?:(?:your\s+)?message\s+for\s+|for\s+|or\s+)?{_NUM}(?:\W+{_NUM})*", re.IGNORECASE)
_MACHINE_FRAGMENT = re.compile(
    rf"(?:(?:{_NUM}\W+)+|(?:to\s+|you\s+)?reach(?:ed)?\s+|(?:this\s+)?person\s+)?(?:is\s+)?(?:not\s+)?available|"   # "Is available", "…six not available"
    r"(?:your\s+)?message\s+for(?:\s+[\w’'\-]+){0,3}|(?:me\s+)?a\s+message|at\s+the\s+(?:tone|beep)",
    re.IGNORECASE)
_MACHINE_PHRASE = re.compile(
    r"replay\s+your\s+message|after\s+leaving\s+a\s+message|press\s+(?:one|two|pound|star|\d)|"
    r"no\s+one\s+(?:is\s+)?available\s+to\s+take\s+your\s+call|didn[’']?t\s+make\s+it\s+to\s+the\s+phone|"
    r"hasn[’']?t\s+been\s+set\s+up|can[’']?t\s+(?:take\s+|answer\s+)?(?:\w+\s+)?your\s+call|"
    r"get\s+back\s+to\s+you\s+as\s+soon\s+as|reason\s+for\s+calling", re.IGNORECASE)
_ALL_MACHINE_MAX_CHARS = 400   # longer than this, only the screener rule may call it a machine
# An automated payment line (real call, 2026-12-04). Voicemail only when that is the last sentence heard.
_PAYMENT_LINE = re.compile(r"make\s+a\s+payment\s+using\s+(?:an|our)\s+automated\s+system\W*$", re.IGNORECASE)
_PAYMENT_LINE_MAX_CHARS = 300

# The call log is expected within minutes, but GHL holds a second call for a contact until the next day (22 to 25 hours
# seen), so the reader waits this long before telling someone.
MAX_WAIT = timedelta(hours=36)

# Seconds between looks at GHL for one handoff, by attempt number; the last value repeats.
_RETRY_DELAYS = (180, 300, 600, 900, 1800, 3600)

# A call log is matched to a handoff if it was created no earlier than this much before the field write.
CLOCK_SLACK = timedelta(seconds=5)

AGENT_LABEL = "Cora Outbound NewLead - GHL shared voice agent"   # contains "NewLead": Cora reads it as the New Lead agent
COLD_AGENT_LABEL = "Cora Outbound ColdLead - GHL shared voice agent"
DIALER = "shared_voice_agent"


def next_delay_seconds(attempt: int) -> int:
    """Wait before look number `attempt` (0 = the first look after the handoff)."""
    return _RETRY_DELAYS[min(max(attempt, 0), len(_RETRY_DELAYS) - 1)]


def _created(log: dict) -> datetime | None:
    raw = str(log.get("createdAt") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def find_call_log(logs: list[dict], *, since: datetime, taken_ids: set[str] | frozenset[str] = frozenset(),
                  agent_id: str = "") -> dict | None:
    """The EARLIEST call log made after `since` (the field write), not already attached to another handoff, and, when
    `agent_id` is given, made by that agent. A call before the write belongs to something else."""
    floor = (since if since.tzinfo else since.replace(tzinfo=timezone.utc)) - CLOCK_SLACK
    best: tuple[datetime, dict] | None = None
    for log in logs:
        lid = str(log.get("id") or "")
        created = _created(log)
        if not lid or created is None or lid in taken_ids or created < floor:
            continue
        if agent_id and str(log.get("agentId") or "") != agent_id:
            continue
        if best is None or created < best[0]:
            best = (created, log)
    return best[1] if best else None


def _sentence_kind(words: str) -> str:
    """'machine' (screener, greeting or recording wording), 'neutral' (filler, one lone number) or 'person'."""
    if (_CALL_SCREENER.search(words) or _MACHINE_MESSAGE.search(words) or _MACHINE_PHRASE.search(words)
            or is_voicemail_greeting(words) or _MACHINE_FRAGMENT.fullmatch(words)):
        return "machine"
    if _NUMBERS_ONLY.fullmatch(words):
        return "machine" if len(re.findall(_NUM, words, re.IGNORECASE)) >= 2 else "neutral"
    if _SCREENER_FILLER.fullmatch(words):
        return "neutral"
    return "person"


def _all_machine(said: str) -> bool:
    """True when nothing but a screener, greeting or recording was heard: every sentence is machine wording or filler,
    and at least one is machine wording. One sentence a person would say ("Hello?", "Who is this?") means somebody
    came on. A lone "One." or "Thanks, bye." stays a person."""
    kinds = [_sentence_kind(w) for w in (s.strip(" ,;:-") for s in _SENTENCE_END.split(said)) if w]
    return "machine" in kinds and "person" not in kinds


def _is_machine_message(said: str) -> bool:
    if _CALL_SCREENER.search(said):       # first: a screener's own wording can look like a voicemail greeting
        return _all_machine(said)
    if is_voicemail_greeting(said):
        return True
    if len(said) <= _PAYMENT_LINE_MAX_CHARS and _PAYMENT_LINE.search(said):
        return True
    if len(said) <= _MACHINE_MAX_CHARS and bool(_MACHINE_MESSAGE.search(said) or _NUMBER_READBACK.fullmatch(said)):
        return True
    return len(said) <= _ALL_MACHINE_MAX_CHARS and _all_machine(said)


def classify_call(transcript: str | None, duration_seconds: int | None) -> tuple[str, str]:
    """(status, end_call_reason) in the vocabulary Cora's call processing already routes on.

    voicemail  -> what the "person" said is a voicemail greeting or another machine message, or a short call in which
                  only the agent spoke (it hung up on voicemail)         -> voicemail tier path
    no-answer  -> no transcript at all                                    -> logged, no downstream processing
    completed  -> everything else, including any short reply from a person -> call analysis
    """
    text = (transcript or "").strip()
    if not text:
        return "no-answer", ""
    if human_text(text) is None:          # no speaker labels: nothing to judge by
        return "completed", ""
    said = lead_words(text).strip()
    if not said:
        # Nobody spoke: the agent hung up on voicemail, or talked into a mailbox (8 silent calls of 42-67 s, week of
        # 2026-12-07, none with a person). Never a conversation, whatever the length.
        return "voicemail", "voicemail"
    if _is_machine_message(said):
        return "voicemail", "voicemail"
    return "completed", ""


# A call GHL placed that never connected (failed, busy, no answer) gets NO Voice AI call log: it exists only as a call
# record in the contact's GHL conversation, with this status under meta.call.status (live check of 26 such calls,
# 2026-12-04). Cora reads it there and records it the way it recorded Synthflow's unanswered calls.
UNANSWERED_CALL_STATUSES = {"failed": "failed", "busy": "busy", "no-answer": "no-answer",
                            "canceled": "cancelled", "cancelled": "cancelled"}
# Only a call record at least this old is trusted as final: a call that connected has its Voice AI log well before then.
UNANSWERED_SETTLE = timedelta(minutes=10)
UNANSWERED_ID_PREFIX = "ghlmsg-"
# meta.call.status can stay on a non-final value ("ringing") while the message itself says how the call ended
# ("failed"): live case 2026-12-05. Then the message's own status is the result.
NON_FINAL_CALL_STATUSES = frozenset({"", "ringing", "in-progress", "in_progress", "initiated", "queued"})
# A call GHL marks "completed" that lasted only a moment and has NO Voice AI log was dropped at pickup: the voice agent
# never spoke (live case 2026-12-05: 1 second). Recorded as no-answer. Every call that reached the voice agent showed
# 6 seconds or more in its conversation record (60 of 60 checked, 2026-12-06), hence 3. Waits longer than other records,
# so a late Voice AI log is never pre-empted.
DROPPED_MAX_SECONDS = 3
DROPPED_SETTLE = timedelta(minutes=60)
DROPPED_REASON = "dropped_at_pickup"


def _message_time(msg: dict) -> datetime | None:
    raw = str(msg.get("dateAdded") or msg.get("createdAt") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _call_status(msg: dict) -> str:
    call = (msg.get("meta") or {}).get("call") or {}
    status = str(call.get("status") or "").strip().lower()
    if status in NON_FINAL_CALL_STATUSES:
        status = str(msg.get("status") or "").strip().lower() or status
    return status


def _call_seconds(msg: dict) -> int | None:
    try:
        return int(((msg.get("meta") or {}).get("call") or {}).get("duration"))
    except (TypeError, ValueError):
        return None


def _is_dropped(msg: dict) -> bool:
    """A 'completed' call record that lasted DROPPED_MAX_SECONDS or less (only meaningful when no Voice AI log exists)."""
    secs = _call_seconds(msg)
    return _call_status(msg) == "completed" and secs is not None and secs <= DROPPED_MAX_SECONDS


def find_unanswered_call(messages: list[dict], *, since: datetime, now: datetime,
                         taken_ids: set[str] | frozenset[str] = frozenset()) -> dict | None:
    """The FIRST outbound call record in the conversation made after `since` (the field write), when that call never
    connected and is at least UNANSWERED_SETTLE old, or was dropped at pickup (see DROPPED_MAX_SECONDS) and is at least
    DROPPED_SETTLE old. None when the first call connected (its Voice AI log is the result), is too recent, or there is
    no call. A record already attached to another handoff is skipped."""
    floor = (since if since.tzinfo else since.replace(tzinfo=timezone.utc)) - CLOCK_SLACK
    first: tuple[datetime, dict] | None = None
    for msg in messages:
        kind = str(msg.get("messageType") or msg.get("type") or "").upper()
        mid = str(msg.get("id") or "")
        when = _message_time(msg)
        if ("CALL" not in kind or str(msg.get("direction") or "").lower() != "outbound" or not mid or when is None
                or when < floor or UNANSWERED_ID_PREFIX + mid in taken_ids):
            continue
        if first is None or when < first[0]:
            first = (when, msg)
    if first is None:
        return None
    if _call_status(first[1]) in UNANSWERED_CALL_STATUSES:
        return first[1] if now - first[0] >= UNANSWERED_SETTLE else None
    if _is_dropped(first[1]):
        return first[1] if now - first[0] >= DROPPED_SETTLE else None
    return None


def build_unanswered_payload(msg: dict, *, cora_contact_id: str, ghl_contact_id: str, reference: str,
                             campaign_name: str = "New Lead", phone: str = "", lead_name: str = "") -> dict[str, Any]:
    """A Synthflow-shaped payload for a call that never connected. Its status (failed / busy / no-answer / cancelled)
    is one Cora's call processing records with no follow-up, exactly as it did for Synthflow."""
    dropped = _call_status(msg) not in UNANSWERED_CALL_STATUSES and _is_dropped(msg)
    status = "no-answer" if dropped else UNANSWERED_CALL_STATUSES[_call_status(msg)]
    when = _message_time(msg)
    payload: dict[str, Any] = {
        "call_id": UNANSWERED_ID_PREFIX + str(msg.get("id")),
        "contact_id": cora_contact_id,
        "direction": "outbound",
        "call_status": status,
        "status": status,
        "end_call_reason": DROPPED_REASON if dropped else "",
        "transcript": "",
        "duration": 0,
        "duration_seconds": 0,
        "start_time": when.isoformat() if when else "",
        "lead_name": lead_name,
        "Agent": COLD_AGENT_LABEL if is_cold_lead_campaign(campaign_name) else AGENT_LABEL,
        "campaign_name": campaign_name,
        "summary": "",
        "dialer": DIALER,
        "ghl_contact_id": ghl_contact_id,
        "handoff_reference": reference,
        "ghl_result_source": "conversation",
    }
    if phone:
        payload["phone_number_to"] = phone
    return payload


def build_call_payload(log: dict, *, cora_contact_id: str, ghl_contact_id: str, reference: str,
                       campaign_name: str = "New Lead", outcome: dict[str, Any] | None = None, phone: str = "",
                       lead_name: str = "") -> dict[str, Any]:
    """A Synthflow-shaped completed-call payload for `process_call_event`, built from one GHL call log.

    contact_id is CORA's lead id (so the lead state, the launch record and the caps line up), not GHL's. The raw GHL
    transfer/booking actions are kept under their own key and are NOT put in `executed_actions` (Cora reads that key in
    Synthflow's shape; GHL's is different). `outcome` (spec/57 C7) says what those actions led to; only a CONFIRMED
    booking adds an `executed_actions` entry, so reports count it. A call that booked or transferred is a conversation,
    whatever its transcript looks like."""
    transcript = str(log.get("transcript") or "")
    raw_duration = log.get("duration")
    duration = int(raw_duration) if isinstance(raw_duration, (int, float)) else 0
    status, reason = classify_call(transcript, duration)
    booking_ran, transfers = parse_actions(log.get("executedCallActions"))
    if booking_ran or transfers:
        status, reason = "completed", ""
    payload: dict[str, Any] = {
        "call_id": str(log.get("id")),
        "contact_id": cora_contact_id,
        "direction": "outbound",
        "call_status": status,
        "status": status,
        "end_call_reason": reason,
        "transcript": transcript,
        "duration": duration,
        "duration_seconds": duration,
        "start_time": str(log.get("createdAt") or ""),
        "model_id": str(log.get("agentId") or ""),
        "lead_name": lead_name,
        "Agent": COLD_AGENT_LABEL if is_cold_lead_campaign(campaign_name) else AGENT_LABEL,
        "campaign_name": campaign_name,
        "summary": str(log.get("summary") or ""),
        "dialer": DIALER,
        "ghl_contact_id": ghl_contact_id,
        "handoff_reference": reference,
        "ghl_executed_call_actions": log.get("executedCallActions"),
    }
    if phone:
        payload["phone_number_to"] = phone          # the reports count outbound people by this key
    if outcome is not None:
        payload["ghl_outcome"] = outcome
        booked = booked_executed_actions(outcome)
        if booked:
            payload["executed_actions"] = booked
    return payload
