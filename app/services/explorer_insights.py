"""
Explorer conversation insights - orchestration (spec/60).

  run_insights_cycle   finds Explorer calls not yet read with the current prompt version, settles the ones fixed rules
                       can (voicemail, no answer, too short ...), sends the rest to the AI, and stores one row per call
                       in explorer_call_insights. Reads GHL and the database only: no GHL writes, no sends of any kind.
  build_insights       the dashboard report, from stored rows plus the current GHL facts about each Explorer.

Explorer membership comes from GHL (tags "ai explorer" / "ai-explorer"), because staff_call_quality's tag snapshot is
empty on calls that never connected. The job is off unless app_config explorer_insights_enabled is true.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import call_gate as cg
from app.core import explorer_insights as ei

logger = logging.getLogger(__name__)

TRANSCRIPT_LIMIT = 15000
DEFAULT_RUN_CAP = 200
_CACHE_SECONDS = 600
_explorer_cache: dict[str, Any] = {"at": 0.0, "contacts": None}


def _digits10(phone: str | None) -> str:
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 10 else ""


# ── Explorers from GHL ───────────────────────────────────────────────────────

def fetch_explorers(client: Any) -> dict[str, dict]:
    """Every GHL contact carrying an Explorer tag, keyed by contact id (raw GHL records)."""
    out: dict[str, dict] = {}
    for tag in ei.EXPLORER_TAGS:
        search_after = None
        for _ in range(200):  # 200 pages x 100 = 20,000 contacts, far above today's ~1,600
            res = client.search_contacts([{"field": "tags", "operator": "contains", "value": [tag]}],
                                         page_limit=100, search_after=search_after)
            batch = res.get("contacts", []) or []
            for c in batch:
                if c.get("id"):
                    out[c["id"]] = c
            if len(batch) < 100 or not batch[-1].get("searchAfter"):
                break
            search_after = batch[-1]["searchAfter"]
    return out


def contact_facts(raw: dict, location_id: str, block_tags: frozenset[str]) -> dict:
    """What the report needs to know about a person right now: name, stage, staff tags, stop/DND state, link."""
    c = raw.get("contact", raw) or {}
    tags = [str(t).strip().lower() for t in (c.get("tags") or [])]
    hit = cg.blocking_reason(c, block_tags)
    name = " ".join(x for x in (c.get("firstName"), c.get("lastName")) if x) or c.get("contactName") or c.get("name")
    stage = next((t for t in tags if t.startswith("ent-stage-")), None)
    return {
        "name": name,
        "phone10": _digits10(c.get("phone")),
        "stage": stage,
        "staff_tags": ei.staff_tag_view(tags),
        "stop_reason": hit[0] if hit and hit[1] else None,
        "soft_no_tag": bool(hit and not hit[1]),
        "link": f"https://app.gohighlevel.com/v2/location/{location_id}/contacts/detail/{c.get('id')}",
    }


def explorer_contacts(session: Session, settings: Any, client: Any = None, *, use_cache: bool = True) -> dict[str, dict]:
    if use_cache and _explorer_cache["contacts"] is not None and time.time() - _explorer_cache["at"] < _CACHE_SECONDS:
        return _explorer_cache["contacts"]
    from app.core.app_config import get_config_value
    if client is None:
        from app.adapters.ghl import GHLClient
        client = GHLClient(settings=settings)
    tags = cg.parse_tags(get_config_value("call_block_tags", session, settings, cg.DEFAULT_BLOCK_TAGS))
    raw = fetch_explorers(client)
    facts = {cid: contact_facts(c, settings.ghl_location_id, tags) for cid, c in raw.items()}
    _explorer_cache.update(at=time.time(), contacts=facts)
    return facts


# ── Candidate calls ──────────────────────────────────────────────────────────

_STAFF_SQL = text("""
    SELECT s.id, s.ghl_contact_id, s.call_time, lower(coalesce(s.direction, 'outbound')) AS direction,
           s.duration_seconds, s.transcript_text, s.ghl_call_status, s.call_connected, s.answered_by_human,
           s.conversation_type, s.ghl_tags, s.rep_user_id, coalesce(s.ghl_sub_type, '') AS sub_type
      FROM staff_call_quality s
     WHERE s.ghl_contact_id = ANY(:ids) AND s.call_time >= :since
       AND NOT EXISTS (SELECT 1 FROM explorer_call_insights x
                        WHERE x.source = 'staff_call' AND x.source_id = s.id
                          AND x.prompt_version = :pv AND x.error IS NULL)
     ORDER BY s.call_time
     LIMIT :lim
""")

_CORA_SQL = text("""
    SELECT c.id, c.contact_id,
           right(regexp_replace(coalesce(c.raw_payload_json->>'phone_number_to', ''), '[^0-9]', '', 'g'), 10) AS phone10,
           coalesce(c.call_started_at, c.start_time_utc, c.created_at) AS call_time,
           lower(coalesce(c.direction, 'outbound')) AS direction,
           c.status, c.end_call_reason, c.duration_seconds, c.transcript
      FROM call_events c
     WHERE NOT c.report_excluded
       AND coalesce(c.call_started_at, c.start_time_utc, c.created_at) >= :since
       AND (c.contact_id = ANY(:ids)
            OR right(regexp_replace(coalesce(c.raw_payload_json->>'phone_number_to', ''), '[^0-9]', '', 'g'), 10) = ANY(:phones))
       AND NOT EXISTS (SELECT 1 FROM explorer_call_insights x
                        WHERE x.source = 'cora_call' AND x.source_id = c.id
                          AND x.prompt_version = :pv AND x.error IS NULL)
     ORDER BY 4
     LIMIT :lim
""")


def candidate_calls(session: Session, contacts: dict[str, dict], since: str, limit: int) -> list[dict]:
    """Explorer calls not yet read with the current prompt version, oldest first, as uniform dicts."""
    ids = list(contacts)
    if not ids:
        return []
    by_phone = {c["phone10"]: cid for cid, c in contacts.items() if c.get("phone10")}
    params = {"ids": ids, "since": since, "pv": ei.PROMPT_VERSION, "lim": limit}
    out: list[dict] = []
    for r in session.execute(_STAFF_SQL, params).mappings():
        out.append({
            "source": "staff_call", "source_id": r["id"], "ghl_contact_id": r["ghl_contact_id"],
            "call_time": r["call_time"], "direction": "inbound" if r["direction"] == "inbound" else "outbound",
            "caller": "ghl_voice_ai" if r["sub_type"] == "VOICE_AI" else "staff", "rep_user_id": r["rep_user_id"],
            "duration_seconds": r["duration_seconds"], "transcript": r["transcript_text"] or "",
            "rule_reason": ei.staff_rule_reason(dict(r)),
        })
    for r in session.execute(_CORA_SQL, {**params, "phones": list(by_phone)}).mappings():
        cid = r["contact_id"] if r["contact_id"] in contacts else by_phone.get(r["phone10"])
        if not cid:
            continue
        out.append({
            "source": "cora_call", "source_id": r["id"], "ghl_contact_id": cid, "call_time": r["call_time"],
            "direction": "inbound" if r["direction"] == "inbound" else "outbound", "caller": "cora_ai",
            "rep_user_id": None, "duration_seconds": r["duration_seconds"], "transcript": r["transcript"] or "",
            "rule_reason": ei.cora_rule_reason(dict(r)),
        })
    out.sort(key=lambda c: c["call_time"])
    return out[:limit]


# ── Reading a call ───────────────────────────────────────────────────────────

Reader = Callable[[str, str], dict]


def openai_reader(settings: Any, model: str) -> Reader:
    from app.adapters.openai_client import OpenAIClient
    client = OpenAIClient(settings=settings)

    def read(direction: str, transcript: str) -> dict:
        user = f"{direction.upper()}\n{transcript[:TRANSCRIPT_LIMIT]}"
        return client.chat_completion([{"role": "system", "content": ei.PROMPT}, {"role": "user", "content": user}],
                                      model=model, response_format={"type": "json_object"}, max_tokens=900,
                                      temperature=0)
    return read


def analyse_call(call: dict, reader: Reader | None, model: str) -> dict:
    """The stored row for one call. Rules first; the AI only for calls that may be a real conversation."""
    row = {k: call[k] for k in ("source", "source_id", "ghl_contact_id", "call_time", "direction", "caller",
                                "rep_user_id", "duration_seconds")}
    row.update(rule_reason=call["rule_reason"], real_conversation=False, no_conversation_reason=call["rule_reason"],
               facts=None, final_intent=None, blocker=None, open_house=None, callback_requested=False,
               asked_to_stop=False, prompt_version=ei.PROMPT_VERSION, model=None, error=None)
    if call["rule_reason"] or reader is None:
        return row
    try:
        facts = reader(call["direction"], call["transcript"])
    except Exception as exc:  # stored with error; the next run retries it
        row["error"] = f"{type(exc).__name__}: {exc}"[:500]
        row["no_conversation_reason"] = None
        row["model"] = model
        return row
    d = ei.decide(facts, call["transcript"])
    row.update(real_conversation=d["real"], no_conversation_reason=d["no_conversation_reason"],
               facts=facts if isinstance(facts, dict) else None, final_intent=d["intent"] if d["real"] else None,
               blocker=d["blocker"], open_house=d["open_house"], callback_requested=d["callback"],
               asked_to_stop=d["asked_to_stop"], model=model)
    return row


_UPSERT = text("""
    INSERT INTO explorer_call_insights
        (id, source, source_id, ghl_contact_id, call_time, direction, caller, rep_user_id, duration_seconds,
         rule_reason, real_conversation, no_conversation_reason, facts, final_intent, blocker, open_house,
         callback_requested, asked_to_stop, prompt_version, model, analysed_at, error)
    VALUES (:id, :source, :source_id, :ghl_contact_id, :call_time, :direction, :caller, :rep_user_id, :duration_seconds,
         :rule_reason, :real_conversation, :no_conversation_reason, CAST(:facts AS JSON), :final_intent, :blocker,
         :open_house, :callback_requested, :asked_to_stop, :prompt_version, :model, now(), :error)
    ON CONFLICT (source, source_id) DO UPDATE SET
        ghl_contact_id = EXCLUDED.ghl_contact_id, call_time = EXCLUDED.call_time, direction = EXCLUDED.direction,
        caller = EXCLUDED.caller, rep_user_id = EXCLUDED.rep_user_id, duration_seconds = EXCLUDED.duration_seconds,
        rule_reason = EXCLUDED.rule_reason, real_conversation = EXCLUDED.real_conversation,
        no_conversation_reason = EXCLUDED.no_conversation_reason, facts = EXCLUDED.facts,
        final_intent = EXCLUDED.final_intent, blocker = EXCLUDED.blocker, open_house = EXCLUDED.open_house,
        callback_requested = EXCLUDED.callback_requested, asked_to_stop = EXCLUDED.asked_to_stop,
        prompt_version = EXCLUDED.prompt_version, model = EXCLUDED.model, analysed_at = now(), error = EXCLUDED.error
""")


def save_row(session: Session, row: dict) -> None:
    session.execute(_UPSERT, {**row, "id": str(uuid.uuid4()),
                              "facts": json.dumps(row["facts"]) if row["facts"] is not None else None})


def run_insights_cycle(session: Session, settings: Any, *, dry_run: bool = False, cap: int | None = None,
                       client: Any = None, reader: Reader | None = None, contacts: dict[str, dict] | None = None,
                       force: bool = False) -> dict:
    """One pass. Returns counts. dry_run reads and decides by rules only: no AI calls, nothing stored."""
    from app.core.app_config import get_bool, get_int, get_str
    if not force and not dry_run and not get_bool("explorer_insights_enabled", session, settings, False):
        return {"status": "skipped", "reason": "explorer_insights_enabled is off"}
    cap = cap or get_int("explorer_insights_run_cap", session, settings, DEFAULT_RUN_CAP)
    model = get_str("explorer_insights_model", session, settings, ei.DEFAULT_MODEL) or ei.DEFAULT_MODEL
    contacts = contacts if contacts is not None else explorer_contacts(session, settings, client, use_cache=False)
    calls = candidate_calls(session, contacts, ei.SINCE, cap)
    counts = {"status": "completed", "explorers": len(contacts), "calls": len(calls), "settled_by_rules": 0,
              "sent_to_ai": 0, "conversations": 0, "errors": 0, "dry_run": dry_run}
    if dry_run:
        counts["settled_by_rules"] = sum(1 for c in calls if c["rule_reason"])
        counts["sent_to_ai"] = len(calls) - counts["settled_by_rules"]
        return counts
    reader = reader or openai_reader(settings, model)
    for call in calls:
        row = analyse_call(call, reader, model)
        counts["settled_by_rules" if call["rule_reason"] else "sent_to_ai"] += 1
        counts["conversations"] += int(row["real_conversation"])
        counts["errors"] += int(row["error"] is not None)
        save_row(session, row)
        session.commit()  # one call at a time: a crash part-way loses nothing already read
    return counts


# ── Report ───────────────────────────────────────────────────────────────────

_ROWS_SQL = text("""
    SELECT source, source_id, ghl_contact_id, call_time, direction, caller, rep_user_id, duration_seconds,
           real_conversation, no_conversation_reason, facts, final_intent, blocker, open_house,
           callback_requested, asked_to_stop, error
      FROM explorer_call_insights
     WHERE prompt_version = :pv
""")


def load_rows(session: Session) -> list[dict]:
    rows = []
    for r in session.execute(_ROWS_SQL, {"pv": ei.PROMPT_VERSION}).mappings():
        facts = r["facts"]
        if isinstance(facts, str):
            facts = json.loads(facts)
        rows.append({**dict(r), "facts": facts or {}, "real": bool(r["real_conversation"]),
                     "callback": bool(r["callback_requested"]),
                     "no_conversation_reason": r["no_conversation_reason"] or (
                         None if r["real_conversation"] else ("not_analysed" if r["error"] else "other"))})
    return rows


def build_insights(session: Session, settings: Any, filters: ei.Filters, lo: datetime, hi: datetime,
                   contacts: dict[str, dict] | None = None) -> dict:
    contacts = contacts if contacts is not None else explorer_contacts(session, settings)
    rows = [r for r in load_rows(session) if r["ghl_contact_id"] in contacts]
    for r in rows:
        r["lead_name"] = contacts[r["ghl_contact_id"]].get("name")
    rep = ei.build_report(rows, contacts, filters, lo, hi)
    last = session.execute(text("SELECT max(analysed_at) FROM explorer_call_insights")).scalar()
    rep["meta"] = {"explorers": len(contacts), "prompt_version": ei.PROMPT_VERSION, "last_analysed": last,
                   "since": ei.SINCE, "calls_stored": len(rows)}
    rep["_rows"] = rows
    return rep


def call_csv_rows(report: dict) -> Iterable[list]:
    names = {p["ghl_contact_id"]: p["name"] for p in report["people"]}
    for r in sorted(report["_rows"], key=lambda r: r["call_time"]):
        yield [r["call_time"].isoformat(), r["ghl_contact_id"], names.get(r["ghl_contact_id"], ""), r["caller"],
               r["direction"], r["duration_seconds"], "yes" if r["real"] else "no", r["no_conversation_reason"] or "",
               r["final_intent"] or "", r["blocker"] or "", "yes" if r["callback"] else "no", r["open_house"] or "",
               ei.safe_quote((r["facts"] or {}).get("quote"))]


def people_csv_rows(report: dict) -> Iterable[list]:
    for p in report["people"]:
        yield [p["ghl_contact_id"], p["name"] or "", p["link"] or "", p["stage"] or "", p["calls"], p["conversations"],
               p["intent"] or "", p["blocker"] or "", p["blocker_when"] or "", p["callback_when"] or "",
               p["open_house"], p["group"], p["action"], p["action_when"], p["owner"], "; ".join(p["staff_tags"]),
               p["disagreement"] or "", p["last_conversation"].isoformat() if p["last_conversation"] else "", p["quote"]]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
