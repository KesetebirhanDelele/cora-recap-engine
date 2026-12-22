"""
Explorer conversation insights - pure logic, no I/O (spec/60).

What the AI reads from a call is FACTS with the Explorer's exact words. Everything that decides something is here and
fixed: the reason a call was not a real conversation, whether a quote really is in the transcript, the person's final
intent, Open House status, the engagement-playbook group and the report totals.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

# ei-v2 (2026-12-22 hand check): called_about_joining only for the current AI program; declined only for the program;
# new fact asked_discontinued_program. A new version makes the job read every call again.
PROMPT_VERSION = "ei-v2"
DEFAULT_MODEL = "gpt-4o"
SINCE = "2026-07-01"
MIN_SECONDS = 60
MIN_TRANSCRIPT_CHARS = 200
EXPLORER_TAGS = ("ai explorer", "ai-explorer")

INTENTS = ("interested", "interested_not_now", "not_interested", "unknown")
INTENT_LABEL = {"interested": "Interested", "interested_not_now": "Interested, not now",
                "not_interested": "Not interested", "unknown": "Unknown"}
REASON_LABEL = {
    "no_answer": "No answer", "busy_or_failed": "Busy / failed / bad number", "voicemail": "Voicemail",
    "too_short": "Too short or dropped (under 1 min)", "no_transcript": "No recording or transcript",
    "existing_student": "Existing student (not a prospect)", "call_screener": "Call screener or phone menu",
    "wrong_person": "Wrong person or number", "barely_spoke": "Explorer barely spoke",
    "language_barrier": "Language barrier", "transfer_or_hold": "Transferred / on hold, no exchange",
    "garbled": "Garbled transcript", "dropped": "Dropped before any exchange", "other": "Other",
    "not_analysed": "Not analysed yet",
}
AI_REASONS = ("voicemail", "call_screener", "wrong_person", "barely_spoke", "language_barrier", "transfer_or_hold",
              "garbled", "dropped", "existing_student", "other")
NEXT_STEPS = ("open_house", "admissions_call", "create_account", "enroll")
BLOCKERS = ("money", "time_commitment", "school", "job_search", "health_personal", "later_period")
OPEN_HOUSE = ("attended", "signed_up_missed", "signed_up", "invited_declined", "not_mentioned")

# Staff outcome tags worth showing beside the AI's reading ("cold lead" is on most contacts: not an outcome).
STAFF_OUTCOME_TAGS = ("warm lead", "not interested", "do not contact", "do not call again", "affordability",
                      "schedule conflict", "enrolled student", "left voicemail", "voicemail box full", "call back")

PROMPT = """You read ONE phone call transcript between Colaberry and an Explorer: someone who signed up for Colaberry's free AI learning platform. The first line says the direction:
- OUTBOUND: Colaberry calls the Explorer (admissions staff such as Rose or Taiwo, or Colaberry's AI voice agent).
- INBOUND: the Explorer calls Colaberry (answered by the AI receptionist or by staff; the receptionist may transfer the call).
There are no speaker labels: infer who is Colaberry (introduces Colaberry, explains programs, transfers) and who is the Explorer.

Do NOT judge or summarise the Explorer's intent. Report FACTS only. Every "quote" must be the Explorer's own words copied exactly from the transcript (a short phrase). If you cannot copy such words, the value is "no" or "none" and the quote is "".

Reply with JSON only:
{"real_conversation": "yes|no",
 "no_conversation_reason": "voicemail|call_screener|wrong_person|barely_spoke|language_barrier|transfer_or_hold|garbled|dropped|existing_student|other|",
 "said_interested": "yes|no", "said_interested_quote": "",
 "next_step": "open_house|admissions_call|create_account|enroll|none", "next_step_quote": "",
 "blocker": "money|time_commitment|school|job_search|health_personal|later_period|none", "blocker_quote": "", "blocker_when": "",
 "declined": "yes|no", "declined_quote": "",
 "called_about_joining": "yes|no", "called_about_joining_quote": "",
 "asked_discontinued_program": "yes|no", "discontinued_program": "",
 "enrollment_under_way": "yes|no", "enrollment_under_way_quote": "",
 "asked_to_stop": "yes|no", "asked_to_stop_quote": "",
 "callback_requested": "yes|no", "callback_when": "",
 "open_house": "attended|signed_up_missed|signed_up|invited_declined|not_mentioned", "open_house_evidence": "",
 "questions": ["cost_payment|time_schedule|job_outcomes|course_content|background_needed|certificate|start_date|other"],
 "questions_detail": "", "needs": "their goal, or empty",
 "priorities": ["cost|time|job|speed|flexibility|credential|other"],
 "objections": ["too_expensive|no_time|unsure_value|bad_timing|other"],
 "quote": "one short Explorer quote that best shows where they stand, no phone numbers or emails"}

Definitions:
- real_conversation "no" when: voicemail (machine or message left, no live reply); call_screener (automated screener or phone menu only); wrong_person; barely_spoke (the Explorer says only a few words and nothing about the program); language_barrier; transfer_or_hold (inbound call transferred or on hold, no real exchange about the program follows); garbled (nonsense or unrelated words); dropped (cut off before any real exchange); existing_student (already a Colaberry student, current or past, talking about their account, coursework, payments, loans or support). Then all other fields are "no"/"none"/empty.
- said_interested "yes" only when the Explorer explicitly says they are interested or want to join, attend or enroll ("I'm interested", "I want to join", "I would like to attend the classes"). "Okay", "sounds good", "thank you" are not enough.
- next_step: what the Explorer AGREED to on this call: open_house (accepts an invitation, is signed up during the call, or confirms they will join one they are signed up for, including "I'll try to make it"), admissions_call (agrees to a meeting about enrolling), create_account (agrees to create an account or log in to get started), enroll (agrees to complete enrollment or payment steps). A call back only to talk later, "send me the details", or agreeing to be SENT instructions or a link (by email or text) is "none"; create_account only when they agree to create the account or log in themselves.
- blocker: ONLY a concrete reason the Explorer gives for not doing the PROGRAM now: money (can't afford it, no income, waiting for finances), time_commitment (no time for a program over the coming weeks or months because of work, school or family), school, job_search, health_personal, later_period (they name a later time: "next year", "after the holidays", "in March"). NOT a blocker: being busy at the moment of the call, "I'll check my schedule", "I need to research", "I'll think about it", "I haven't decided", "send me the details", "I'll call when I'm ready", "I haven't had time to look at the free videos".
- declined "yes" when they clearly say no to the program or to joining ("I'm going to have to decline", "not interested", "this is not for me"). Ending the call because they are annoyed with the caller or the AI agent, or with how it answers, is NOT declining the program: "no".
- called_about_joining "yes" ONLY on an INBOUND call where the Explorer called to ask about joining, getting started, a class start date, the price or enrolling in Colaberry's CURRENT AI program ("getting started", "when does the class start", "I would like to attend the classes"). Returning a missed call without saying why is "no". Asking for a course Colaberry no longer offers is "no". Always "no" on OUTBOUND calls.
- asked_discontinued_program "yes" when the Explorer asks for a course Colaberry no longer offers or that is not the AI program (for example data analytics, data science, Python, Power BI, cloud, cybersecurity); discontinued_program names it in a few words.
- enrollment_under_way "yes" when the call is part of an enrollment already in progress: an enrollment or admissions meeting being held or joined, or the Explorer completing sign-up or payment steps.
- asked_to_stop "yes" when they ask not to be called or contacted, or to be removed from the list.
- callback_requested "yes" when they ask to be called at another time; callback_when is the time they gave.
- open_house: attended = they ALREADY joined one that took place (past tense); signed_up_missed = signed up for a past one, did not join; signed_up = signed up for an upcoming one (before or during this call); invited_declined = invited and declined; not_mentioned.
Use empty lists when nothing applies. Do not invent."""


# ── Calls that were not a real conversation: fixed rules first ───────────────

def staff_rule_reason(row: dict) -> str | None:
    """Reason a GHL call (staff or GHL voice agent) was not a real conversation, or None to let the AI read it."""
    status = (row.get("ghl_call_status") or "").lower()
    if status in ("no-answer", "ringing"):
        return "no_answer"
    if status in ("busy", "failed", "canceled"):
        return "busy_or_failed"
    if status == "voicemail" or row.get("answered_by_human") is False:
        return "voicemail"
    if not row.get("call_connected"):
        return "no_answer"
    if (row.get("duration_seconds") or 0) < MIN_SECONDS:
        return "too_short"
    if len(row.get("transcript_text") or "") < MIN_TRANSCRIPT_CHARS:
        return "no_transcript"
    tags = " ".join(str(t).lower() for t in (row.get("ghl_tags") or []))
    if (row.get("conversation_type") or "") == "support" or "enrolled student" in tags:
        return "existing_student"
    return None


def cora_rule_reason(row: dict) -> str | None:
    """Reason a Cora AI call (call_events) was not a real conversation, or None to let the AI read it."""
    status = (row.get("status") or "").lower()
    end = (row.get("end_call_reason") or "").lower()
    if status in ("hangup_on_voicemail", "voicemail") or end == "voicemail":
        return "voicemail"
    if status == "no-answer":
        return "no_answer"
    if status in ("busy", "failed") or "failed" in end:
        return "busy_or_failed"
    if (row.get("duration_seconds") or 0) < MIN_SECONDS or end in ("dropped_at_pickup", "human_pick_up_cut_off"):
        return "too_short"
    if len(row.get("transcript") or "") < MIN_TRANSCRIPT_CHARS:
        return "no_transcript"
    return None


# ── Quotes and intent ────────────────────────────────────────────────────────

def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+", " ", (text or "").lower())).strip()


# Words only Colaberry's side says. GHL transcripts have no speaker labels, so the AI sometimes quotes the agent.
_COLABERRY_WORDS = re.compile(
    r"advisor will|admissions will|will call you back|will reach out to you|i ?ll register you"
    r"|you re all set|youre all set|i ve booked your|ive booked your")


def quote_in_transcript(quote: str | None, transcript: str | None) -> bool:
    """True when the AI's quote (its first 40 normalised characters) really appears in the transcript and is not
    plainly Colaberry's own words."""
    q = _norm(quote)
    return bool(q) and q[:40] in _norm(transcript) and not _COLABERRY_WORDS.search(q)


# A "time" blocker whose words are about the moment of the call is not a blocker (accuracy checks 1-4, spec/60).
_MOMENT_WORDS = re.compile(
    r"not a good time|bad time|check (?:my |her |his |the )?(?:schedule|calendar)|align\w* with my (?:current )?schedule"
    r"|call (?:me|you) (?:back|later|tomorrow|on|in|at|monday|tuesday|wednesday|thursday|friday|next)"
    r"|right now|at the moment|swamped|in a meeting|driving|at work right|busy today|busy now|no time now|time now",
)


def _yes(facts: dict, key: str) -> bool:
    return str(facts.get(key) or "").strip().lower() == "yes"


def _val(facts: dict, key: str) -> str:
    return str(facts.get(key) or "").strip().lower().strip("|")


def usable_blocker(facts: dict, transcript: str) -> str | None:
    """The blocker the person really named (quoted, in the transcript, not about the moment of the call), else None."""
    b = _val(facts, "blocker")
    if b not in BLOCKERS or not quote_in_transcript(facts.get("blocker_quote"), transcript):
        return None
    if b == "time_commitment" and _MOMENT_WORDS.search(_norm(facts.get("blocker_quote"))):
        return None
    return b


def decide(facts: dict | None, transcript: str) -> dict[str, Any]:
    """Final intent and the fields the report uses, from the AI's facts. Fixed order (spec/60)."""
    f = facts or {}
    out: dict[str, Any] = {"real": _yes(f, "real_conversation"), "intent": "unknown", "no_conversation_reason": None,
                           "blocker": None, "asked_to_stop": False, "callback": _yes(f, "callback_requested"),
                           "open_house": "not_mentioned"}
    if not out["real"]:
        reason = _val(f, "no_conversation_reason")
        out["no_conversation_reason"] = reason if reason in AI_REASONS else "other"
        out["callback"] = False
        return out
    q = lambda k: quote_in_transcript(f.get(k + "_quote"), transcript)  # noqa: E731
    oh = _val(f, "open_house")
    out["open_house"] = "signed_up" if oh in ("signed_up", "signed_up_upcoming", "invited_accepted") else (
        oh if oh in OPEN_HOUSE else "not_mentioned")
    out["blocker"] = usable_blocker(f, transcript)
    out["asked_to_stop"] = _yes(f, "asked_to_stop") and q("asked_to_stop")
    if out["asked_to_stop"]:
        out["intent"] = "not_interested"
    elif _yes(f, "enrollment_under_way") and q("enrollment_under_way"):
        out["intent"] = "interested"
    elif _val(f, "next_step") in NEXT_STEPS and q("next_step") and not (
            _val(f, "next_step") == "create_account" and out["blocker"]):
        out["intent"] = "interested"  # a free account alone does not outweigh a reason they named for not now
    elif _yes(f, "called_about_joining") and q("called_about_joining") and not _yes(f, "asked_discontinued_program"):
        out["intent"] = "interested"
    elif out["blocker"]:
        out["intent"] = "interested_not_now"
    elif _yes(f, "declined") and q("declined"):
        out["intent"] = "not_interested"
    elif _yes(f, "said_interested") and q("said_interested"):
        out["intent"] = "interested"
    return out


def safe_quote(text: str | None, limit: int = 200) -> str:
    """A quote with anything that looks like a phone number or email address removed."""
    t = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[email]", text or "")
    t = re.sub(r"(?:\+?\d[\s().-]?){7,}", "[number]", t)
    return t.strip()[:limit]


# ── Engagement playbook (stage 1: recommendations only) ──────────────────────

PLAYBOOK: tuple[dict[str, str], ...] = (
    {"group": "asked_to_stop", "label": "Asked us to stop", "action": "Nothing, ever.", "when": "-", "owner": "-"},
    {"group": "soft_no", "label": "Not interested (soft)", "action": "No calls for 2 months; email news only; one retry.",
     "when": "after 2 months", "owner": "nurture email"},
    {"group": "interested", "label": "Interested", "action": "Book an admissions call or an Open House seat.",
     "when": "within 2 days", "owner": "Rose"},
    {"group": "attended_open_house", "label": "Attended an Open House", "action": "Follow-up call while interest is high.",
     "when": "within 2 days", "owner": "Rose"},
    {"group": "missed_open_house", "label": "Signed up for an Open House, missed it",
     "action": "Send the recording, then a short call.", "when": "within 3 days", "owner": "Rose"},
    {"group": "callback", "label": "Asked for a call-back", "action": "Call at the time they gave.", "when": "that day",
     "owner": "Rose"},
    {"group": "not_now_money", "label": "Not now: money", "action": "Call about payment plans or scholarships.",
     "when": "the time they named, else 30 days", "owner": "Rose or Taiwo"},
    {"group": "not_now_time", "label": "Not now: time, school, later",
     "action": "Email about the next class start; call near the date they named.", "when": "the date they named",
     "owner": "Rose"},
    {"group": "unknown", "label": "Unclear after a conversation", "action": "One more call, ask about their goal first.",
     "when": "next week", "owner": "Rose"},
    {"group": "never_reached", "label": "Never reached", "action": "Try a text or email, or a different time of day.",
     "when": "next attempt", "owner": "Rose"},
)
PLAYBOOK_BY_GROUP = {p["group"]: p for p in PLAYBOOK}


def playbook_group(person: dict) -> str:
    """One group per person. Safety first: a stop request, a stop tag or DND always wins (spec/60)."""
    if person.get("stop_reason") or person.get("asked_to_stop"):
        return "asked_to_stop"
    if person.get("soft_no_tag") or person.get("intent") == "not_interested":
        return "soft_no"
    if not person.get("had_conversation"):
        return "never_reached"
    if person.get("open_house") == "attended":
        return "attended_open_house"
    if person.get("open_house") == "signed_up_missed":
        return "missed_open_house"
    if person.get("intent") == "interested":
        return "interested"
    if person.get("callback"):
        return "callback"
    if person.get("intent") == "interested_not_now":
        return "not_now_money" if person.get("blocker") == "money" else "not_now_time"
    return "unknown"


# ── Report totals ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Filters:
    caller: str | None = None       # staff | ai
    direction: str | None = None    # outbound | inbound
    stage: str | None = None        # an ent-stage-* tag, or "none"
    intent: str | None = None       # one of INTENTS (filters the theme charts)


def _caller_group(caller: str | None) -> str:
    return "staff" if caller == "staff" else "ai"


def staff_tag_view(tags: Iterable[str]) -> list[str]:
    low = [str(t).strip().lower() for t in tags or []]
    return [t for t in STAFF_OUTCOME_TAGS if t in low]


def disagreement(intent: str, staff_tags: list[str]) -> str | None:
    """A short note when the AI's reading and the staff tags point opposite ways, else None."""
    negative = {"not interested", "do not contact", "do not call again"} & set(staff_tags)
    if intent in ("interested", "interested_not_now") and negative:
        return f"AI: {INTENT_LABEL[intent].lower()}; tag: {sorted(negative)[0]}"
    if intent == "not_interested" and "warm lead" in staff_tags:
        return "AI: not interested; tag: warm lead"
    return None


def build_people(rows: list[dict], contacts: dict[str, dict]) -> list[dict]:
    """One entry per Explorer with at least one call: latest real conversation, Open House, change after attending."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["ghl_contact_id"], []).append(r)
    people = []
    for cid, calls in by.items():
        calls.sort(key=lambda r: r["call_time"])
        real = [r for r in calls if r.get("final_intent") and r.get("real")]
        last = real[-1] if real else None
        c = contacts.get(cid, {})
        oh_seq = [r.get("open_house") for r in real]
        open_house = "attended" if "attended" in oh_seq else (
            "signed_up_missed" if "signed_up_missed" in oh_seq else ("signed_up" if "signed_up" in oh_seq else (
                "invited_declined" if "invited_declined" in oh_seq else "not_mentioned")))
        change = None
        if "attended" in oh_seq:
            i = oh_seq.index("attended")
            before = [r["final_intent"] for r in real[:i]]
            after = [r["final_intent"] for r in real[i:]]
            if before:
                change = {"before": before[-1], "after": after[-1]}
        p = {
            "ghl_contact_id": cid, "name": c.get("name") or next((r.get("lead_name") for r in reversed(calls)
                                                                    if r.get("lead_name")), None),
            "calls": len(calls), "conversations": len(real), "had_conversation": bool(real),
            "first_call": calls[0]["call_time"], "last_call": calls[-1]["call_time"],
            "intent": last["final_intent"] if last else None,
            "last_conversation": last["call_time"] if last else None,
            "blocker": last.get("blocker") if last else None,
            "blocker_when": (last.get("facts") or {}).get("blocker_when") if last else None,
            "callback": bool(last and last.get("callback")),
            "callback_when": (last.get("facts") or {}).get("callback_when") if last and last.get("callback") else None,
            "asked_to_stop": any(r.get("asked_to_stop") for r in real),
            "open_house": open_house, "change_after_open_house": change,
            "quote": safe_quote((last.get("facts") or {}).get("quote")) if last else "",
            "stage": c.get("stage"), "staff_tags": c.get("staff_tags", []), "stop_reason": c.get("stop_reason"),
            "soft_no_tag": c.get("soft_no_tag", False), "link": c.get("link"),
        }
        p["disagreement"] = disagreement(p["intent"], p["staff_tags"]) if p["intent"] else None
        p["group"] = playbook_group(p)
        p["action"] = PLAYBOOK_BY_GROUP[p["group"]]["action"]
        p["action_when"] = PLAYBOOK_BY_GROUP[p["group"]]["when"]
        p["owner"] = PLAYBOOK_BY_GROUP[p["group"]]["owner"]
        people.append(p)
    people.sort(key=lambda p: (p["last_conversation"] or p["last_call"]), reverse=True)
    return people


def _examples(items: list[tuple[str, str]], per: int = 3) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, quote in items:
        q = safe_quote(quote, 160)
        if q and len(out.setdefault(key, [])) < per and q not in out[key]:
            out[key].append(q)
    return out


def build_report(rows: list[dict], contacts: dict[str, dict], f: Filters, lo: datetime, hi: datetime) -> dict:
    """All totals for the tile from analysed call rows (already limited to Explorers) and current contact facts."""
    def keep(r: dict) -> bool:
        if not (lo <= r["call_time"] < hi):
            return False
        if f.caller and _caller_group(r.get("caller")) != f.caller:
            return False
        if f.direction and (r.get("direction") or "outbound") != f.direction:
            return False
        if f.stage:
            st = contacts.get(r["ghl_contact_id"], {}).get("stage") or "none"
            if st != f.stage:
                return False
        return True

    calls = [r for r in rows if keep(r)]
    real = [r for r in calls if r.get("real")]
    reached = [r for r in calls if r.get("no_conversation_reason") not in ("no_answer", "busy_or_failed")]
    reasons = Counter(r.get("no_conversation_reason") or "not_analysed" for r in calls if not r.get("real"))
    people = build_people(calls, contacts)
    talked = [p for p in people if p["had_conversation"]]
    themed = [r for r in real if not f.intent or r.get("final_intent") == f.intent]

    def count_list(key: str) -> list[dict]:
        c = Counter(v for r in themed for v in ((r.get("facts") or {}).get(key) or []) if isinstance(v, str) and v)
        quotes = _examples([(v, (r.get("facts") or {}).get("questions_detail") if key == "questions"
                             else (r.get("facts") or {}).get("quote"))
                            for r in themed for v in ((r.get("facts") or {}).get(key) or []) if isinstance(v, str)])
        return [{"key": k, "count": n, "share": round(n / len(themed), 3) if themed else 0, "examples": quotes.get(k, [])}
                for k, n in c.most_common()]

    blockers = Counter(r.get("blocker") for r in themed if r.get("blocker"))
    groups = Counter(p["group"] for p in people)
    by_month: dict[str, Counter] = {}
    for r in real:
        by_month.setdefault(r["call_time"].strftime("%Y-%m"), Counter())[r["final_intent"]] += 1
    return {
        "funnel": {"calls": len(calls), "reached": len(reached), "conversations": len(real),
                   "people_called": len(people), "people_talked": len(talked),
                   "by_caller": dict(Counter(_caller_group(r.get("caller")) for r in calls)),
                   "by_direction": dict(Counter(r.get("direction") or "outbound" for r in calls))},
        "no_conversation": [{"reason": k, "label": REASON_LABEL.get(k, k), "count": n} for k, n in reasons.most_common()],
        "intent_by_person": {k: sum(1 for p in talked if p["intent"] == k) for k in INTENTS},
        "intent_by_call": {k: sum(1 for r in real if r["final_intent"] == k) for k in INTENTS},
        "intent_by_month": [{"month": m, **{k: c.get(k, 0) for k in INTENTS}} for m, c in sorted(by_month.items())],
        "themes_scope": {"intent": f.intent, "conversations": len(themed)},
        "questions": count_list("questions"), "objections": count_list("objections"),
        "priorities": count_list("priorities"),
        "blockers": [{"key": k, "count": n} for k, n in blockers.most_common()],
        "discontinued_asks": {"conversations": sum(1 for r in themed if _yes(r.get("facts") or {}, "asked_discontinued_program")),
                              "examples": _examples([("x", (r.get("facts") or {}).get("discontinued_program"))
                                                     for r in themed
                                                     if _yes(r.get("facts") or {}, "asked_discontinued_program")], per=8).get("x", [])},
        "callbacks": sum(1 for r in real if r.get("callback")),
        "open_house": {k: sum(1 for p in talked if p["open_house"] == k) for k in OPEN_HOUSE},
        "change_after_open_house": [p for p in talked if p["change_after_open_house"]],
        "disagreements": [p for p in talked if p["disagreement"]],
        "playbook": [{**g, "people": groups.get(g["group"], 0)} for g in PLAYBOOK],
        "people": people,
    }


CALL_CSV_COLUMNS = ("call_time", "ghl_contact_id", "name", "caller", "direction", "duration_seconds", "real",
                    "no_conversation_reason", "final_intent", "blocker", "callback", "open_house", "quote")
PEOPLE_CSV_COLUMNS = ("ghl_contact_id", "name", "link", "stage", "calls", "conversations", "intent", "blocker",
                      "blocker_when", "callback_when", "open_house", "group", "action", "action_when", "owner",
                      "staff_tags", "disagreement", "last_conversation", "quote")
