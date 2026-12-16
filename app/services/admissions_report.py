"""
Admissions call & appointment report (spec/59): database and GHL reads around the pure rules in
app/core/admissions_report.py.

- apply_conversation: given one GHL conversation's messages, store GHL's call status / AI marker on the calls Cora
  already has and link each staff comment to its call. Used by the staff call scan every 15 minutes and by the backfill.
- build_report: the whole tile (calls from the database; appointments read live from GHL, cached).
- CSV helpers for the downloads.
"""
from __future__ import annotations

import csv
import io
import logging
import threading
import time as _time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import admissions_report as ar

logger = logging.getLogger(__name__)

APPOINTMENT_CACHE_SECONDS = 300
UPDATE_CACHE_SECONDS = 1800
MAX_UPDATES_PER_REQUEST = 40  # advisor updates cost two GHL reads each; longer periods load the most recent 40
EVENT_WINDOW_DAYS = 190  # calendar reads are split into windows of this size (a 194-day read verified 2026-12-16)
FUTURE_DAYS = 180  # appointments booked in the period may start up to this far after it

_cache_lock = threading.Lock()
_event_cache: dict[tuple, tuple[float, list[dict]]] = {}
_update_cache: dict[str, tuple[float, tuple[str, str]]] = {}


# ── Filling the stored calls ──────────────────────────────────────────────────

def _parse(raw: Any) -> datetime | None:
    return ar.parse_ghl_time(raw)


def apply_conversation(session: Session, conversation_id: str, messages: list[dict]) -> dict[str, int]:
    """Store GHL status / sub type and link staff comments for the calls in this conversation. Idempotent; the caller
    commits. Returns counts of rows changed."""
    from app.models.staff_call_quality import StaffCallQuality

    calls = [m for m in messages if isinstance(m, dict) and (m.get("messageType") or m.get("type")) == "TYPE_CALL"
             and m.get("id")]
    if not calls:
        return {"status": 0, "comments": 0}
    rows = {r.ghl_message_id: r for r in session.scalars(
        select(StaffCallQuality).where(StaffCallQuality.ghl_message_id.in_([m["id"] for m in calls]))).all()}
    if not rows:
        return {"status": 0, "comments": 0}

    status_changed = 0
    for m in calls:
        row = rows.get(m["id"])
        if row is None:
            continue
        status = ((m.get("meta") or {}).get("call") or {}).get("status") or m.get("status")
        sub = m.get("subType") or ""
        if status and row.ghl_call_status != str(status)[:20]:
            row.ghl_call_status = str(status)[:20]
            status_changed += 1
        if row.ghl_sub_type != (sub[:20] or None):
            row.ghl_sub_type = sub[:20] or None

    comments = [{"user_id": m.get("userId"), "time": _parse(m.get("dateAdded")), "body": m.get("body")}
                for m in messages if isinstance(m, dict) and m.get("messageType") == "TYPE_INTERNAL_COMMENT"]
    linked = ar.link_comments(
        [{"id": m["id"], "user_id": m.get("userId"), "time": _parse(m.get("dateAdded"))} for m in calls],
        comments,
    )
    comment_changed = 0
    for message_id, lc in linked.items():
        row = rows.get(message_id)
        if row is not None and row.staff_note != lc.text:
            row.staff_note, row.staff_note_at, row.staff_note_user_id = lc.text, lc.at, lc.user_id
            comment_changed += 1
    return {"status": status_changed, "comments": comment_changed}


# ── Calls ─────────────────────────────────────────────────────────────────────

_CALL_COLUMNS = ("id, ghl_message_id, ghl_contact_id, lead_name, rep_user_id, call_time, duration_seconds, direction, call_connected, "
                 "answered_by_human, ghl_call_status, ghl_sub_type, staff_note, summary")


def _rows(session: Session, sql: str, params: dict) -> list[dict]:
    return [dict(r._mapping) for r in session.execute(text(sql), params)]


def staff_directory(session: Session) -> list[dict]:
    from app.core.callback_followup import DEFAULT_STAFF, parse_directory

    raw = session.execute(text("SELECT value FROM app_config WHERE key = 'staff_directory'")).scalar()
    try:
        return parse_directory(raw) or DEFAULT_STAFF
    except Exception:  # noqa: BLE001 - a bad setting falls back to the built-in list
        return DEFAULT_STAFF


def add_cora_results(session: Session, rows: list[dict], lo: datetime, hi: datetime) -> None:
    """Attach Cora's own result (voicemail / completed / no-answer...) to AI agent calls (spec/59). Failure-safe."""
    if not any(not r.get("rep_user_id") and r.get("direction") == "outbound" for r in rows):
        return
    try:
        events = _rows(session, """
            SELECT call_id, status, raw_payload_json ->> 'ghl_contact_id' AS ghl_contact_id,
                   COALESCE(call_started_at, start_time_utc, created_at) AS start
            FROM call_events
            WHERE COALESCE(call_started_at, start_time_utc, created_at) >= :lo
              AND COALESCE(call_started_at, start_time_utc, created_at) < :hi
              AND (call_id LIKE 'ghlmsg-%' OR raw_payload_json ->> 'ghl_contact_id' IS NOT NULL)
        """, {"lo": lo - ar.CORA_MATCH_WINDOW, "hi": hi + ar.CORA_MATCH_WINDOW})
    except Exception as exc:  # noqa: BLE001 - without Cora's results AI calls fall back to GHL's own record
        session.rollback()
        logger.warning("admissions report: Cora call results not readable: %s", type(exc).__name__)
        return
    found = ar.match_cora_results(rows, events)
    for r in rows:
        r["cora_status"] = found.get(r.get("ghl_message_id") or "")


def load_calls(session: Session, lo: datetime, hi: datetime, staff_names: dict[str, str]) -> list[dict]:
    rows = _rows(session, f"SELECT {_CALL_COLUMNS} FROM staff_call_quality WHERE call_time >= :lo AND call_time < :hi",
                 {"lo": lo, "hi": hi})
    add_cora_results(session, rows, lo, hi)
    contacts = sorted({r["ghl_contact_id"] for r in rows if r["direction"] == "inbound" and r["ghl_contact_id"]})
    first_inbound: dict[str, datetime] = {}
    if contacts:
        for r in session.execute(text(
            "SELECT ghl_contact_id, MIN(call_time) FROM staff_call_quality WHERE direction = 'inbound' "
            "AND ghl_contact_id IN :ids GROUP BY ghl_contact_id"
        ).bindparams(_expanding("ids")), {"ids": contacts}):
            first_inbound[r[0]] = r[1]
    return [ar.enrich_call(r, staff_names, first_inbound) for r in rows]


def _expanding(name: str):
    from sqlalchemy import bindparam

    return bindparam(name, expanding=True)


def load_later_calls(session: Session, contact_ids: list[str], after: datetime, staff_names: dict[str, str]) -> list[dict]:
    if not contact_ids:
        return []
    rows = [dict(r._mapping) for r in session.execute(text(
        f"SELECT {_CALL_COLUMNS} FROM staff_call_quality WHERE call_time > :after "
        "AND direction = 'outbound' AND ghl_contact_id IN :ids").bindparams(_expanding("ids")),
        {"after": after, "ids": contact_ids})]
    add_cora_results(session, rows, after, datetime.now(timezone.utc))
    return [ar.enrich_call(r, staff_names) for r in rows]


# ── Appointments (live from GHL) ──────────────────────────────────────────────

def _cached(key: tuple, loader) -> list[dict]:
    now = _time.monotonic()
    with _cache_lock:
        hit = _event_cache.get(key)
        if hit and now - hit[0] < APPOINTMENT_CACHE_SECONDS:
            return hit[1]
    data = loader()
    with _cache_lock:
        _event_cache[key] = (now, data)
    return data


def fetch_appointments(client, lo: datetime, hi: datetime, directory: list[dict]) -> list[dict]:
    """Every appointment starting in [lo, hi) across all calendars, normalised. Raises when GHL cannot be read."""
    names = {s["ghl_id"]: s["name"] for s in directory if s.get("ghl_id")}

    def load() -> list[dict]:
        cals = client.list_calendars()
        out: dict[str, dict] = {}
        for cal in cals:
            cid = cal.get("id")
            if not cid:
                continue
            w = lo
            while w < hi:
                w_end = min(w + timedelta(days=EVENT_WINDOW_DAYS), hi)
                for e in client.list_calendar_events(cid, int(w.timestamp() * 1000), int(w_end.timestamp() * 1000) - 1):
                    if e.get("id") and e["id"] not in out:
                        out[e["id"]] = {
                            "id": e["id"], "contact_id": e.get("contactId"), "title": e.get("title") or "",
                            "calendar": cal.get("name") or "", "calendar_id": cid,
                            "status": (e.get("appointmentStatus") or e.get("appoinmentStatus") or "").lower(),
                            "advisor_id": e.get("assignedUserId"),
                            "advisor": names.get(e.get("assignedUserId") or "", "Unassigned" if not e.get(
                                "assignedUserId") else "Staff (unlisted)"),
                            "date_added": ar.parse_ghl_time(e.get("dateAdded")),
                            "start": ar.parse_ghl_time(e.get("startTime")),
                            "deleted": bool(e.get("deleted")),
                        }
                w = w_end
        return list(out.values())

    return _cached(("events", lo.isoformat(), hi.isoformat()), load)


def add_updates(client, appts: list[dict], now: datetime) -> int:
    """Fill 'update' on appointments that have started (most recent first, at most MAX_UPDATES_PER_REQUEST). Returns how
    many were left without a lookup."""
    started = sorted((a for a in appts if a["start"] and a["start"] <= now), key=lambda a: a["start"], reverse=True)
    skipped = 0
    for i, a in enumerate(started):
        key = a["id"]
        with _cache_lock:
            hit = _update_cache.get(key)
        if hit and _time.monotonic() - hit[0] < UPDATE_CACHE_SECONDS:
            a["update"], a["update_source"] = hit[1]
            continue
        if i >= MAX_UPDATES_PER_REQUEST:
            a["update"], a["update_source"] = "", "not loaded: choose a shorter period"
            skipped += 1
            continue
        try:
            notes = client.list_appointment_notes(a["id"])
            comments = [{"user_id": n.get("userId"), "time": ar.parse_ghl_time(n.get("dateAdded")), "body": n.get("body")}
                        for n in (client.list_contact_notes(a["contact_id"]) if a.get("contact_id") else [])]
            value = ar.advisor_update(a["start"], a.get("advisor_id"), notes, comments)
        except Exception as exc:  # noqa: BLE001 - one unreadable appointment must not break the report
            logger.warning("admissions report: appointment update not readable: %s", type(exc).__name__)
            value = ("", "could not read GHL")
        a["update"], a["update_source"] = value
        with _cache_lock:
            _update_cache[key] = (_time.monotonic(), value)
    return skipped


# ── The report ────────────────────────────────────────────────────────────────

def build_report(session: Session, settings: Any, start: date, end: date, period: str, filters: ar.CallFilters,
                 calendar: str | None = None, with_appointments: bool = True, now: datetime | None = None,
                 ghl_client=None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    directory = staff_directory(session)
    staff_names = {s["ghl_id"]: s["name"] for s in directory if s.get("ghl_id")}
    pstart, pend = ar.previous_range(start, end, period)
    lo, hi = ar.utc_bounds(start, end)
    plo, phi = ar.utc_bounds(pstart, pend)

    calls = load_calls(session, lo, hi, staff_names)
    previous = load_calls(session, plo, phi, staff_names)
    failed_contacts = sorted({c["contact_id"] for c in calls if c["outcome"] == "failed" and c["contact_id"]})
    later = load_later_calls(session, failed_contacts, lo, staff_names)
    report = ar.build_call_report(calls, previous, later, start, end, filters)

    staff_options = [{"id": s["ghl_id"], "name": s["name"]} for s in directory if s.get("ghl_id")]
    coverage = {
        "with_ghl_status": sum(1 for c in calls if c["outcome_source"] != "none"),
        "calls": len(calls),
        "comments_linked": sum(1 for c in calls if c["comment"]),
        "staff_calls": sum(1 for c in calls if c["who"] == "staff"),
    }
    out: dict[str, Any] = {
        "period": {"kind": period, "start": start.isoformat(), "end": end.isoformat(),
                   "previous_start": pstart.isoformat(), "previous_end": pend.isoformat(), "timezone": "America/Chicago",
                   "week_starts": "Wednesday"},
        "staff": staff_options, "coverage": coverage, **report,
        "outcome_labels": ar.OUTCOME_LABELS, "disposition_labels": ar.DISPOSITION_LABELS,
        "appointments": None, "appointment_error": None,
    }
    if not with_appointments:
        return out

    try:
        own = ghl_client is None
        if own:
            from app.adapters.ghl import GHLClient
            ghl_client = GHLClient(settings=settings)
        try:
            # Whole days, so the 5-minute cache is hit on repeat views (a key with the current time never matched).
            far = (max(hi, now) + timedelta(days=FUTURE_DAYS + 1)).replace(hour=0, minute=0, second=0, microsecond=0)
            appts = fetch_appointments(ghl_client, plo, far, directory)
            all_appts = appts
            appts = ar.calendar_scope(appts, calendar)
            cur_kpis = ar.appointment_kpis(appts, start, end, report["kpis"]["calls_placed"])
            prev_kpis = ar.appointment_kpis(appts, pstart, pend, report["previous_kpis"]["calls_placed"])
            view = ar.appointments_in_view(appts, start, end)
            skipped = add_updates(ghl_client, view, now)
        finally:
            if own:
                ghl_client.close()
        calendars = sorted({(a["calendar_id"], a["calendar"]) for a in all_appts}, key=lambda x: x[1])
        out["appointments"] = {
            "kpis": cur_kpis, "previous_kpis": prev_kpis, "rows": [ar.appointment_row_out(a) for a in view],
            "updates_not_loaded": skipped,
            "calendars": [{"id": c, "name": n} for c, n in calendars],
            "scope": ("All calendars" if calendar == ar.ALL_CALENDARS else "One calendar" if calendar
                      else "Admissions calendars"),
        }
    except Exception as exc:  # noqa: BLE001 - calls still show when GHL appointments cannot be read
        logger.warning("admissions report: appointments not readable: %s", type(exc).__name__)
        out["appointment_error"] = "GHL appointments could not be read just now. Call figures are unaffected."
    return out


def to_csv(rows: list[dict], columns: tuple[str, ...]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in columns})
    return buf.getvalue()
