"""
Admissions call & appointment report (spec/59). Pure, deterministic logic only: no database, no GHL, no AI.

- Staff comments: what a staff member wrote in the GHL conversation right after a call ("OH invite sent. LVM.") ->
  outcome, disposition and failure reason, by fixed wording rules.
- link_comments: which call each comment belongs to.
- call_outcome: one outcome per call, with where it came from (GHL / comment / judge / none).
- Periods: Central time; a week runs Wednesday through Tuesday.
- build_call_report / build_appointment_report: the numbers behind the dashboard tile, and CSV rows.
"""
from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
WEEK_START_WEEKDAY = 2  # Wednesday (Taiwo's report runs Wednesday to Wednesday)
CONNECTED_MIN_SECONDS = 20
COMMENT_BEFORE_CALL = timedelta(minutes=2)  # clocks differ a little; a comment may be stamped just before the call
COMMENT_AFTER_CALL = timedelta(minutes=30)  # sample 2026-12-16: 95% within 6 minutes, max 21

OUTCOME_LABELS: dict[str, str] = {
    "connected": "Connected",
    "lvm": "Left voicemail (LVM)",
    "mbf": "Mailbox full (MBF)",
    "vm_not_setup": "Voicemail not set up",
    "voicemail": "Voicemail (type not recorded)",
    "no_answer": "No answer",
    "busy": "Busy",
    "failed": "Failed",
    "short_unclear": "Under 20 s, unclear",
    "unknown": "Not recorded",
    "answered": "Answered",
    "missed": "Missed",
}
OUTBOUND_OUTCOMES = ("connected", "lvm", "mbf", "vm_not_setup", "voicemail", "no_answer", "busy", "failed",
                     "short_unclear", "unknown")
INBOUND_OUTCOMES = ("answered", "missed")
VOICEMAIL_OUTCOMES = ("lvm", "mbf", "vm_not_setup", "voicemail")
DISPOSITION_LABELS = {"enrolled": "Enrolled", "follow_up": "Needs follow-up", "unsure": "Unsure",
                      "not_interested": "Not interested"}

# ── Staff comments ────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")


def clean_comment(text: str | None) -> str:
    """Plain text: HTML tags removed, entities decoded, whitespace collapsed."""
    t = html.unescape(_TAG_RE.sub(" ", text or ""))
    return re.sub(r"\s+", " ", t).strip()


def _rx(*parts: str) -> re.Pattern[str]:
    return re.compile("|".join(parts), re.I)


# Checked in this order; the first that matches wins.
_OUTCOME_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("failed", _rx(r"failed to connect", r"call failed", r"not in service", r"disconnected", r"invalid (phone )?number",
                   r"wrong number")),
    ("connected", _rx(r"\bconnected call", r"\bconnected with\b", r"\bspoke (to|with)\b", r"\btalked (to|with)\b")),
    ("mbf", _rx(r"\bmbf\b", r"mail ?box (is )?full", r"\bbox is full", r"\bvm (box )?(is )?full\b",
                r"voicemail box (is )?full")),
    ("vm_not_setup", _rx(r"\b(mb|vm|voicemail|mailbox) (is )?not set ?up", r"\bno voicemail\b",
                         r"voicemail (has not|hasn't|not) been set ?up")),
    ("lvm", _rx(r"\blvm\b", r"\blv\b", r"left (a )?(voicemail|voice mail|message|vm)\b")),
    ("busy", _rx(r"\bbusy\b")),
    ("no_answer", _rx(r"no answer", r"did ?n[o']?t answer", r"didn't pick up", r"rings but")),
)

_DISPOSITION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("enrolled", _rx(r"\benrolled\b", r"registered and paid", r"\bpaid\b")),
    ("not_interested", _rx(r"not interested", r"do not call", r"\bdnc\b", r"not a lead")),
    ("unsure", _rx(r"\bunsure\b", r"not sure", r"think about", r"thinking about", r"undecided", r"\bmaybe\b")),
    ("follow_up", _rx(r"follow[ -]?up", r"call ?back", r"call (him|her|them) back", r"reschedul", r"send (more )?info",
                      r"more info", r"\binterested\b")),
)

_FAILURE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Disconnected / not in service", _rx(r"disconnected", r"not in service", r"no longer in service")),
    ("Invalid or wrong number", _rx(r"invalid (phone )?number", r"wrong number", r"incorrect number")),
    ("Blocked / flagged as spam", _rx(r"blocked", r"\bspam\b")),
    # "DnD enabled by customer for SMS" is about texts, not why a call failed: only a call DND / do-not-call counts.
    ("Do-not-call", _rx(r"do not call", r"\bdnc\b", r"\bdnd\b[^.|]*\bcalls?\b", r"\bcall dnd\b")),
)
FAILURE_NOT_RECORDED = "Not recorded by GHL"


def comment_outcome(text: str | None) -> str | None:
    t = clean_comment(text)
    for code, rx in _OUTCOME_RULES:
        if rx.search(t):
            return code
    return None


def comment_disposition(text: str | None) -> str | None:
    t = clean_comment(text)
    for code, rx in _DISPOSITION_RULES:
        if rx.search(t):
            return code
    return None


def failure_reason(text: str | None) -> str:
    t = clean_comment(text)
    for label, rx in _FAILURE_RULES:
        if rx.search(t):
            return label
    return FAILURE_NOT_RECORDED


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass(frozen=True)
class LinkedComment:
    text: str
    at: datetime
    user_id: str


def link_comments(calls: Iterable[dict], comments: Iterable[dict]) -> dict[str, LinkedComment]:
    """Attach staff comments to calls within one conversation.

    calls: {"id", "user_id", "time"}; comments: {"user_id", "time", "body"}. A comment belongs to the latest call by the
    same user that started no more than 2 minutes after it and no more than 30 minutes before it. Comments without a
    user (Cora's own) and comments with no such call are skipped. Several comments on one call are joined in time order.
    """
    by_user: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for c in calls:
        if c.get("user_id") and c.get("time"):
            by_user[c["user_id"]].append((_aware(c["time"]), c["id"]))
    for lst in by_user.values():
        lst.sort()
    picked: dict[str, list[tuple[datetime, str, str]]] = defaultdict(list)
    for m in comments:
        user, at, body = m.get("user_id"), _aware(m.get("time")), clean_comment(m.get("body"))
        if not user or at is None or not body:
            continue
        candidates = [(t, cid) for t, cid in by_user.get(user, []) if t <= at + COMMENT_BEFORE_CALL
                      and at - t <= COMMENT_AFTER_CALL]
        if not candidates:
            continue
        _, call_id = max(candidates)
        picked[call_id].append((at, body, user))
    out: dict[str, LinkedComment] = {}
    for call_id, items in picked.items():
        items.sort()
        out[call_id] = LinkedComment(" | ".join(b for _, b, _ in items), items[0][0], items[0][2])
    return out


# ── One outcome per call ──────────────────────────────────────────────────────

# Cora's own record of an AI voice agent call (call_events.status, set from the transcript by
# shared_voice_result.classify_call): "completed" means the person on the line said something that is not a machine.
CORA_STATUS_OUTCOMES = {"completed": "connected", "voicemail": "voicemail", "hangup_on_voicemail": "voicemail",
                        "left_voicemail": "voicemail", "no-answer": "no_answer", "busy": "busy", "failed": "failed",
                        "cancelled": "no_answer", "canceled": "no_answer"}
CORA_MATCH_WINDOW = timedelta(minutes=2)
CORA_UNANSWERED_PREFIX = "ghlmsg-"  # shared_voice_result.UNANSWERED_ID_PREFIX + the GHL message id


def match_cora_results(rows: list[dict], events: list[dict]) -> dict[str, str]:
    """{ghl_message_id: Cora status} for AI agent calls. events: {"call_id", "ghl_contact_id", "start", "status"}.
    An unanswered call carries the GHL message id in its call id (exact). A connected one matches the same GHL contact
    starting within 2 minutes (the GHL record and the Voice AI log differ by under a second); each event is used once."""
    out: dict[str, str] = {}
    by_contact: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        cid = str(e.get("call_id") or "")
        if cid.startswith(CORA_UNANSWERED_PREFIX):
            out[cid[len(CORA_UNANSWERED_PREFIX):]] = e.get("status") or ""
        elif e.get("ghl_contact_id") and e.get("start"):
            by_contact[e["ghl_contact_id"]].append(e)
    used: set[int] = set()
    for r in sorted(rows, key=lambda r: _aware(r["call_time"])):
        mid = r.get("ghl_message_id")
        if not mid or mid in out or r.get("rep_user_id") or r.get("direction") != "outbound":
            continue
        t = _aware(r["call_time"])
        best = None
        for e in by_contact.get(r.get("ghl_contact_id") or "", []):
            gap = abs(_aware(e["start"]) - t)
            if id(e) not in used and gap <= CORA_MATCH_WINDOW and (best is None or gap < best[0]):
                best = (gap, e)
        if best:
            used.add(id(best[1]))
            out[mid] = best[1].get("status") or ""
    return out


def who_called(row: dict) -> str:
    """'staff' when a GHL user is on the call, 'ai' for the AI voice agent, 'none' for an inbound call nobody took."""
    if row.get("rep_user_id"):
        return "staff"
    if (row.get("ghl_sub_type") or "").upper() == "VOICE_AI" or row.get("direction") == "outbound":
        return "ai"
    return "none"


def call_outcome(row: dict) -> tuple[str, str]:
    """(outcome, source) for one call. Source: 'ghl', 'comment', 'judge' or 'none'. See spec/59."""
    status = (row.get("ghl_call_status") or "").lower()
    duration = int(row.get("duration_seconds") or 0)
    if not status and row.get("call_connected"):
        status = "completed"  # rows from before the status was stored: call_connected implies completed
    completed_long = status == "completed" and duration >= CONNECTED_MIN_SECONDS

    if row.get("direction") == "inbound":
        if completed_long or (not status and row.get("call_connected")):
            return "answered", "ghl"
        return "missed", "ghl" if status else "none"

    if status == "busy":
        return "busy", "ghl"
    if status in ("no-answer", "no_answer", "canceled", "cancelled"):
        return "no_answer", "ghl"
    if status == "failed":
        return "failed", "ghl"
    from_comment = comment_outcome(row.get("staff_note"))
    if from_comment:
        return from_comment, "comment"
    if status == "voicemail":
        return "voicemail", "ghl"
    judged = row.get("answered_by_human")
    if judged is True:
        return "connected", "judge"
    if judged is False:
        return "voicemail", "judge"
    cora = CORA_STATUS_OUTCOMES.get((row.get("cora_status") or "").lower())
    if cora:
        return cora, "cora"
    if status == "completed" and duration < CONNECTED_MIN_SECONDS:
        return "short_unclear", "ghl"
    return "unknown", "none"


# ── Periods ───────────────────────────────────────────────────────────────────

PERIODS = ("day", "week", "month", "year", "custom")


def period_range(kind: str, anchor: date) -> tuple[date, date]:
    """Inclusive (first day, last day) of the period containing `anchor`."""
    if kind == "day":
        return anchor, anchor
    if kind == "week":
        start = anchor - timedelta(days=(anchor.weekday() - WEEK_START_WEEKDAY) % 7)
        return start, start + timedelta(days=6)
    if kind == "month":
        start = anchor.replace(day=1)
        nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start, nxt - timedelta(days=1)
    if kind == "year":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    raise ValueError(f"unknown period {kind!r}")


def previous_range(start: date, end: date, kind: str = "custom") -> tuple[date, date]:
    """The equal period just before. Months and years step by calendar unit; other periods by their length."""
    if kind == "month":
        return period_range("month", start - timedelta(days=1))
    if kind == "year":
        return period_range("year", date(start.year - 1, 1, 1))
    days = (end - start).days + 1
    return start - timedelta(days=days), start - timedelta(days=1)


def utc_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """[start 00:00 Central, day after end 00:00 Central) as UTC."""
    lo = datetime.combine(start, time.min, CENTRAL).astimezone(timezone.utc)
    hi = datetime.combine(end + timedelta(days=1), time.min, CENTRAL).astimezone(timezone.utc)
    return lo, hi


def central_date(dt: datetime) -> date:
    return _aware(dt).astimezone(CENTRAL).date()


# ── Call report ───────────────────────────────────────────────────────────────

def enrich_call(row: dict, staff_names: dict[str, str], first_inbound: dict[str, datetime] | None = None) -> dict:
    """One call row as the report uses it."""
    outcome, source = call_outcome(row)
    when = _aware(row["call_time"])
    who = who_called(row)
    note = clean_comment(row.get("staff_note")) or None
    first_time = None
    if row.get("direction") == "inbound" and first_inbound is not None:
        first = first_inbound.get(row.get("ghl_contact_id") or "")
        first_time = first is not None and _aware(first) >= when
    user = row.get("rep_user_id") or ""
    return {
        "id": row.get("id"),
        "time": when,
        "date": central_date(when),
        "contact_id": row.get("ghl_contact_id"),
        "lead_name": row.get("lead_name") or "",
        "direction": row.get("direction") or "",
        "who": who,
        "staff_id": user or None,
        "staff_name": staff_names.get(user, f"Other staff ({user[:6]})") if user else ("AI voice agent" if who == "ai" else ""),
        "outcome": outcome,
        "outcome_source": source,
        "duration_seconds": int(row.get("duration_seconds") or 0),
        "comment": note,
        "disposition": comment_disposition(note) if note else None,
        "failure_reason": failure_reason(note) if outcome == "failed" else None,
        "first_time": first_time,
        "summary": row.get("summary") or None,
    }


@dataclass
class CallFilters:
    direction: str | None = None   # outbound / inbound
    who: str | None = None         # ai / staff / a staff user id
    outcome: str | None = None
    caller: str | None = None      # first / returning (inbound only)
    disposition: str | None = None

    def keep(self, c: dict) -> bool:
        if self.direction and c["direction"] != self.direction:
            return False
        if self.who:
            if self.who in ("ai", "staff", "none"):
                if c["who"] != self.who:
                    return False
            elif c["staff_id"] != self.who:
                return False
        if self.outcome and c["outcome"] != self.outcome:
            return False
        if self.caller:
            if c["direction"] != "inbound" or c["first_time"] is None:
                return False
            if (self.caller == "first") != bool(c["first_time"]):
                return False
        if self.disposition and c["disposition"] != self.disposition:
            return False
        return True


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def call_kpis(calls: list[dict], days: int) -> dict[str, Any]:
    out = [c for c in calls if c["direction"] == "outbound"]
    inb = [c for c in calls if c["direction"] == "inbound"]
    oc = Counter(c["outcome"] for c in out)
    ic = Counter(c["outcome"] for c in inb)
    staff_answered = sum(1 for c in inb if c["outcome"] == "answered" and c["who"] == "staff")
    first = [c for c in inb if c["first_time"]]
    first_staff = sum(1 for c in first if c["outcome"] == "answered" and c["who"] == "staff")
    first_any = sum(1 for c in first if c["outcome"] == "answered")
    ai_out = sum(1 for c in out if c["who"] == "ai")
    voicemail = sum(oc[k] for k in VOICEMAIL_OUTCOMES)
    return {
        "calls_placed": len(out),
        "calls_placed_per_day": round(len(out) / days, 1) if days else None,
        "calls_received": len(inb),
        "calls_received_per_day": round(len(inb) / days, 1) if days else None,
        "ai_calls": ai_out,
        "staff_calls": len(out) - ai_out,
        "ai_share": _rate(ai_out, len(out)),
        "connected": oc["connected"],
        "connect_rate": _rate(oc["connected"], len(out)),
        "voicemail_reach": _rate(voicemail, len(out)),
        "inbound_answered": ic["answered"],
        "inbound_answered_by_staff": staff_answered,
        "inbound_missed": ic["missed"],
        "inbound_answer_rate": _rate(staff_answered, len(inb)),
        "first_time_callers": len(first),
        "first_time_answered": first_any,
        "first_time_answered_by_staff": first_staff,
        "first_time_missed": len(first) - first_any,
        "first_time_answer_rate": _rate(first_staff, len(first)),
        "failed": oc["failed"],
        "comments_linked": sum(1 for c in calls if c["comment"]),
    }


def outcome_breakdown(calls: list[dict], previous: list[dict]) -> list[dict]:
    rows = []
    for direction, codes in (("outbound", OUTBOUND_OUTCOMES), ("inbound", INBOUND_OUTCOMES)):
        cur = [c for c in calls if c["direction"] == direction]
        prev = [c for c in previous if c["direction"] == direction]
        cc, pc = Counter(c["outcome"] for c in cur), Counter(c["outcome"] for c in prev)
        src = defaultdict(Counter)
        for c in cur:
            src[c["outcome"]][c["outcome_source"]] += 1
        for code in codes:
            if not cc[code] and not pc[code]:
                continue
            rows.append({"direction": direction, "outcome": code, "label": OUTCOME_LABELS[code], "count": cc[code],
                         "pct": _rate(cc[code], len(cur)), "previous": pc[code], "sources": dict(src[code])})
    return rows


def daily_series(calls: list[dict], start: date, end: date) -> list[dict]:
    days: dict[date, Counter] = {start + timedelta(days=i): Counter() for i in range((end - start).days + 1)}
    for c in calls:
        if c["date"] in days:
            if c["direction"] == "inbound":
                days[c["date"]]["inbound"] += 1
            else:
                days[c["date"]]["outbound_" + ("ai" if c["who"] == "ai" else "staff")] += 1
            if c["outcome"] == "failed":
                days[c["date"]]["failed"] += 1
    return [{"date": d.isoformat(), "outbound_ai": n["outbound_ai"], "outbound_staff": n["outbound_staff"],
             "inbound": n["inbound"], "failed": n["failed"]} for d, n in sorted(days.items())]


def by_staff(calls: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for c in calls:
        if c["direction"] == "outbound" or c["who"] == "staff":
            groups[c["staff_name"] or "Nobody"].append(c)
    rows = []
    for name, cs in groups.items():
        out = [c for c in cs if c["direction"] == "outbound"]
        oc = Counter(c["outcome"] for c in out)
        rows.append({"name": name, "outbound": len(out), "inbound": len(cs) - len(out), "connected": oc["connected"],
                     "lvm": oc["lvm"], "mbf": oc["mbf"], "vm_not_setup": oc["vm_not_setup"],
                     "voicemail": oc["voicemail"], "no_answer": oc["no_answer"], "busy": oc["busy"],
                     "failed": oc["failed"], "connect_rate": _rate(oc["connected"], len(out)),
                     "with_comment": sum(1 for c in cs if c["comment"])})
    return sorted(rows, key=lambda r: -r["outbound"])


def failed_calls(calls: list[dict], later_calls: list[dict]) -> dict[str, Any]:
    """Every failed outbound call, with what happened to that lead afterwards (later_calls may reach past the period)."""
    by_contact: dict[str, list[dict]] = defaultdict(list)
    for c in later_calls:
        if c["direction"] == "outbound" and c["contact_id"]:
            by_contact[c["contact_id"]].append(c)
    rows = []
    for c in sorted((c for c in calls if c["outcome"] == "failed"), key=lambda c: c["time"]):
        after = sorted((x for x in by_contact.get(c["contact_id"], []) if x["time"] > c["time"]),
                       key=lambda x: x["time"])
        last = after[-1] if after else None
        rows.append({
            "time": c["time"].isoformat(), "date": c["date"].isoformat(), "lead_name": c["lead_name"],
            "contact_id": c["contact_id"], "who": c["staff_name"], "reason": c["failure_reason"] or FAILURE_NOT_RECORDED,
            "comment": c["comment"], "later_attempts": len(after),
            "last_attempt": last["time"].isoformat() if last else None,
            "latest_outcome": OUTCOME_LABELS[last["outcome"]] if last else None,
            "recovered": any(x["outcome"] == "connected" for x in after),
        })
    reasons = Counter(r["reason"] for r in rows)
    return {
        "count": len(rows),
        "recovered": sum(1 for r in rows if r["recovered"]),
        "recovery_rate": _rate(sum(1 for r in rows if r["recovered"]), len(rows)),
        "by_reason": [{"reason": k, "count": v} for k, v in reasons.most_common()],
        "rows": rows,
    }


def dispositions(calls: list[dict], previous: list[dict]) -> list[dict]:
    cur, prev = Counter(c["disposition"] for c in calls), Counter(c["disposition"] for c in previous)
    return [{"disposition": k, "label": v, "count": cur[k], "previous": prev[k]} for k, v in DISPOSITION_LABELS.items()]


def call_row_out(c: dict) -> dict:
    t = c["time"].astimezone(CENTRAL)
    return {
        "date": t.date().isoformat(), "time": t.strftime("%H:%M"), "lead_name": c["lead_name"],
        "contact_id": c["contact_id"], "direction": c["direction"], "who": c["staff_name"],
        "outcome": c["outcome"], "outcome_label": OUTCOME_LABELS[c["outcome"]], "outcome_source": c["outcome_source"],
        "duration_seconds": c["duration_seconds"], "first_time_caller": c["first_time"],
        "disposition": DISPOSITION_LABELS.get(c["disposition"] or "", ""), "failure_reason": c["failure_reason"] or "",
        "comment": c["comment"] or "",
    }


CALL_CSV_COLUMNS = ("date", "time", "lead_name", "contact_id", "direction", "who", "outcome_label", "outcome_source",
                    "duration_seconds", "first_time_caller", "disposition", "failure_reason", "comment")


def build_call_report(calls: list[dict], previous: list[dict], later: list[dict], start: date, end: date,
                      filters: CallFilters) -> dict[str, Any]:
    cur = [c for c in calls if filters.keep(c)]
    prev = [c for c in previous if filters.keep(c)]
    days = (end - start).days + 1
    return {
        "kpis": call_kpis(cur, days),
        "previous_kpis": call_kpis(prev, days),
        "outcomes": outcome_breakdown(cur, prev),
        "daily": daily_series(cur, start, end),
        "by_staff": by_staff(cur),
        "failed": failed_calls(cur, later),
        "dispositions": dispositions(cur, prev),
        "calls": [call_row_out(c) for c in sorted(cur, key=lambda c: c["time"], reverse=True)],
    }


# ── Appointments ──────────────────────────────────────────────────────────────

# Default appointment scope (Kes 2026-12-16): the Admissions calendars ("Admissions - Schedule a Call", "Aleem - Call
# with an Admissions Advisor", "Taiwo - Schedule a Meeting"). Bookings can land on any calendar, so "all" and single
# calendars stay available as filters.
ADMISSIONS_CALENDAR_RE = re.compile(r"admission|^taiwo\b", re.I)
ALL_CALENDARS = "all"


def calendar_scope(appts: list[dict], calendar: str | None) -> list[dict]:
    """None/"" = Admissions calendars (by name), "all" = every calendar, anything else = that calendar id."""
    if calendar == ALL_CALENDARS:
        return appts
    if calendar:
        return [a for a in appts if a.get("calendar_id") == calendar]
    return [a for a in appts if ADMISSIONS_CALENDAR_RE.search(a.get("calendar") or "")]


APPOINTMENT_STATUSES = ("new", "confirmed", "showed", "noshow", "cancelled", "rescheduled", "invalid")
STATUS_LABELS = {"new": "Scheduled", "booked": "Scheduled", "confirmed": "Confirmed", "showed": "Showed",
                 "noshow": "No-show", "cancelled": "Cancelled", "rescheduled": "Rescheduled", "invalid": "Invalid"}


def parse_ghl_time(raw: Any) -> datetime | None:
    """GHL times: ISO with or without offset (no offset = Central, per spec/57 C7), or epoch milliseconds."""
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit()):
        return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=CENTRAL) if dt.tzinfo is None else dt


def appointment_kpis(appts: list[dict], start: date, end: date, outbound_calls: int) -> dict[str, Any]:
    lo, hi = utc_bounds(start, end)
    live = [a for a in appts if not a.get("deleted")]
    booked = [a for a in live if a["date_added"] and lo <= a["date_added"] < hi]
    held = [a for a in live if a["start"] and lo <= a["start"] < hi]

    def counts(lst: list[dict]) -> dict[str, int]:
        c = Counter(a["status"] for a in lst)
        return {s: c.get(s, 0) for s in APPOINTMENT_STATUSES} | {"total": len(lst)}

    hc = counts(held)
    future = sorted((a for a in booked if a["start"] and a["start"] >= hi), key=lambda a: a["start"])
    return {
        "booked": counts(booked),
        "held": hc,
        "show_rate": _rate(hc["showed"], hc["showed"] + hc["noshow"]),
        "future": [{"title": a["title"], "start": a["start"].isoformat(), "advisor": a["advisor"]} for a in future],
        "calls_per_booked": round(outbound_calls / len(booked), 1) if booked else None,
        "rescheduled_note": "GHL does not mark appointments as rescheduled; a moved appointment keeps its status.",
    }


def appointment_row_out(a: dict) -> dict:
    st = a["start"].astimezone(CENTRAL) if a["start"] else None
    return {
        "lead": a["title"], "date_booked": central_date(a["date_added"]).isoformat() if a["date_added"] else "",
        "appointment_date": st.date().isoformat() if st else "", "weekday": st.strftime("%A") if st else "",
        "time": st.strftime("%H:%M") if st else "", "advisor": a["advisor"], "calendar": a.get("calendar") or "",
        "status": STATUS_LABELS.get(a["status"], a["status"] or ""), "update": a.get("update") or "",
        "update_source": a.get("update_source") or "",
    }


APPOINTMENT_CSV_COLUMNS = ("lead", "date_booked", "appointment_date", "weekday", "time", "advisor", "calendar", "status",
                           "update", "update_source")


def appointments_in_view(appts: list[dict], start: date, end: date) -> list[dict]:
    """Booked or held in the period (the detail table shows both), newest appointment first."""
    lo, hi = utc_bounds(start, end)
    keep = [a for a in appts if not a.get("deleted") and (
        (a["date_added"] and lo <= a["date_added"] < hi) or (a["start"] and lo <= a["start"] < hi))]
    return sorted(keep, key=lambda a: a["start"] or a["date_added"], reverse=True)


def advisor_update(appt_start: datetime | None, advisor_id: str | None, notes: list[dict],
                   comments: list[dict]) -> tuple[str, str]:
    """(text, source): the appointment's own notes first, else the advisor's first comment on the contact within 48
    hours after the start."""
    texts = [clean_comment(n.get("body")) for n in notes if clean_comment(n.get("body"))]
    if texts:
        return " | ".join(texts), "appointment note"
    if appt_start is None or not advisor_id:
        return "", ""
    after = sorted((_aware(c["time"]), clean_comment(c.get("body"))) for c in comments
                   if c.get("user_id") == advisor_id and c.get("time") and clean_comment(c.get("body"))
                   and appt_start <= _aware(c["time"]) <= appt_start + timedelta(hours=48))
    if after:
        return after[0][1], "advisor comment"
    return "", ""
