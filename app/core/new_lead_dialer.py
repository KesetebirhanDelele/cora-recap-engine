"""
Outbound dialer switches for New Lead and Cold Lead (spec/57).

Each campaign has its own switch and its own test list, so GHL can be turned on or off for one without touching the
other (Kes, 2026-12-03): `new_lead_dialer` / `new_lead_shared_agent_allowlist` and `cold_lead_dialer` /
`cold_lead_shared_agent_allowlist`. The values below are the same for both; they differ only in what an empty list means (Cold Lead: everyone). Inbound
ignores all of it.

New Lead dialer switch (chunks C1 and C3).

One setting, `new_lead_dialer`, says who may place New Lead outbound calls:

  synthflow           today's behaviour (the default)
  shared_voice_agent  the GHL shared voice agent (Cora writes four GHL fields; a GHL workflow starts the call)
  off                 nobody; New Lead jobs are held, not dropped

A second setting, `new_lead_shared_agent_allowlist` (comma-separated contact ids or phone numbers), is the canary list:
when `new_lead_dialer` is `shared_voice_agent`, ONLY leads on the list go to the shared agent; every other New Lead
stays on Synthflow. While ALLOWLIST_EMPTY_MEANS_EVERYONE is False (until spec/57 C8 flips it, with Kes's go) an empty list
means nobody, so choosing the shared agent without naming a lead changes nothing.

Pure helpers only. Values are stored in `app_config` and read through `app.core.mode_flags.get_mode_flags`, so a dashboard
change applies to the next job without a restart.
"""
from __future__ import annotations

import re

SYNTHFLOW = "synthflow"
SHARED_VOICE_AGENT = "shared_voice_agent"
OFF = "off"

ALL_DIALERS = (SYNTHFLOW, SHARED_VOICE_AGENT, OFF)
SELECTABLE_DIALERS = frozenset(ALL_DIALERS)

DEFAULT_DIALER = SYNTHFLOW

# spec/57 section 6: stays False until the real-call verification (C8) is done and Kes says go. With False, an empty
# allowlist sends nobody to the shared agent; flipping it to True makes an empty list mean "every New Lead".
ALLOWLIST_EMPTY_MEANS_EVERYONE = False
# Cold Lead went to production without a test list (Kes, 2026-12-03): an empty Cold Lead list means every Cold Lead.
# A non-empty list still limits the shared agent to the leads on it.
COLD_ALLOWLIST_EMPTY_MEANS_EVERYONE = True

NEW_LEAD, COLD_LEAD = "new lead", "cold lead"

MAX_ALLOWLIST_ENTRIES = 200
_ENTRY_OK = re.compile(r"^[A-Za-z0-9+\-_. ()]{3,40}$")


def normalize_dialer(value: object) -> str:
    """The dialer to act on. Fails SAFE: anything unknown, empty or mistyped means Synthflow (today's behaviour),
    never 'off' and never the new path."""
    if not isinstance(value, str):
        return DEFAULT_DIALER
    cleaned = value.strip().lower()
    return cleaned if cleaned in SELECTABLE_DIALERS else DEFAULT_DIALER


def campaign_key(campaign_name: object) -> str:
    """'new lead', 'cold lead' or '' for anything else, from any spelling in use ("New Lead", "New_Lead", "cold lead")."""
    if not isinstance(campaign_name, str):
        return ""
    cleaned = campaign_name.strip().lower().replace("_", " ")
    return cleaned if cleaned in (NEW_LEAD, COLD_LEAD) else ""


def is_new_lead_campaign(campaign_name: object) -> bool:
    """True for the New Lead campaign in any of the spellings in use."""
    return campaign_key(campaign_name) == NEW_LEAD


def is_cold_lead_campaign(campaign_name: object) -> bool:
    """True for the Cold Lead campaign in any of the spellings in use."""
    return campaign_key(campaign_name) == COLD_LEAD


# ── Canary list ────────────────────────────────────────────────────────────────

def _entry_key(value: str) -> str:
    """A phone number in any format matches by its last 10 digits; anything else (a GHL id) matches exactly."""
    text = value.strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 10 and not re.search(r"[A-Za-z]", text):
        return "tel:" + digits[-10:]
    return "id:" + text


def parse_allowlist(raw: object) -> frozenset[str]:
    """Comma-separated entries -> matching keys. Blank entries are dropped; a non-string reads as empty."""
    if not isinstance(raw, str):
        return frozenset()
    return frozenset(_entry_key(p) for p in raw.split(",") if p.strip())


def validate_allowlist(raw: str) -> str | None:
    """None when the text is acceptable to store, else a plain reason. Used by the dashboard before saving."""
    entries = [p.strip() for p in raw.split(",") if p.strip()]
    if len(entries) > MAX_ALLOWLIST_ENTRIES:
        return f"at most {MAX_ALLOWLIST_ENTRIES} entries"
    for e in entries:
        if not _ENTRY_OK.match(e):
            return "entries must be 3 to 40 characters: letters, digits, + - _ . ( ) and spaces"
    return None


def lead_on_allowlist(allowlist: frozenset[str], *ids: str) -> bool:
    """True when any of the lead's identifiers (Cora contact id, phone number) is on the list."""
    return any(_entry_key(i) in allowlist for i in ids if isinstance(i, str) and i.strip())


def _decide(setting: object, allowlist: frozenset[str], empty_means_everyone: bool, lead_ids: tuple[str, ...]) -> str:
    chosen = normalize_dialer(setting)
    if chosen != SHARED_VOICE_AGENT:
        return chosen
    if not allowlist:
        return SHARED_VOICE_AGENT if empty_means_everyone else SYNTHFLOW
    return SHARED_VOICE_AGENT if lead_on_allowlist(allowlist, *lead_ids) else SYNTHFLOW


def choose_dialer(setting: object, campaign_name: object, allowlist: frozenset[str], *lead_ids: str) -> str:
    """The New Lead switch applied to one call. Never raises. Any other campaign -> Synthflow, whatever the setting.

    New Lead -> the setting, except that the shared agent is only used for a lead on the New Lead test list (or for
    everyone, once ALLOWLIST_EMPTY_MEANS_EVERYONE is switched on and the list is empty).
    """
    if not is_new_lead_campaign(campaign_name):
        return SYNTHFLOW
    return _decide(setting, allowlist, ALLOWLIST_EMPTY_MEANS_EVERYONE, lead_ids)


def choose_cold_dialer(setting: object, campaign_name: object, allowlist: frozenset[str], *lead_ids: str) -> str:
    """The Cold Lead switch applied to one call; same rules with the Cold Lead setting and list."""
    if not is_cold_lead_campaign(campaign_name):
        return SYNTHFLOW
    return _decide(setting, allowlist, COLD_ALLOWLIST_EMPTY_MEANS_EVERYONE, lead_ids)


def dialer_for(flags: object, campaign_name: object, *lead_ids: str) -> str:
    """Who places THIS call, read from the mode flags. Called at dial time, after every other check. Each campaign reads
    only its own switch and list; Inbound and unknown campaigns always use Synthflow."""
    key = campaign_key(campaign_name)
    if key == NEW_LEAD:
        return choose_dialer(getattr(flags, "new_lead_dialer", DEFAULT_DIALER), campaign_name,
                             parse_allowlist(getattr(flags, "new_lead_shared_agent_allowlist", "")), *lead_ids)
    if key == COLD_LEAD:
        return choose_cold_dialer(getattr(flags, "cold_lead_dialer", DEFAULT_DIALER), campaign_name,
                                  parse_allowlist(getattr(flags, "cold_lead_shared_agent_allowlist", "")), *lead_ids)
    return SYNTHFLOW


def off_campaigns(flags: object) -> frozenset[str]:
    """The campaigns whose switch is set to 'off' (their calls are held)."""
    pairs = ((NEW_LEAD, "new_lead_dialer"), (COLD_LEAD, "cold_lead_dialer"))
    return frozenset(key for key, attr in pairs if getattr(flags, attr, DEFAULT_DIALER) == OFF)
