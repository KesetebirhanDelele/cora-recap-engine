"""
Can GHL's shared voice agent dial this number? (spec/57, Kes 2026-12-04). Pure; uses Google's phonenumbers library.

GHL refuses some calls before dialing and records why only in the workflow's execution log, which its API does not
serve to this account (403 "workflow API is not enabled", 2026-12-04). Two refusals seen on 12-04:
  * "Contact has invalid phone number"                                      (a +1 number with area code 162)
  * "Cross-country calling not allowed. Caller country: US, Contact country: CA"  (Canadian area codes 236, 587, 672)
A refused call leaves no trace Cora can read, so Cora checks the number itself and never hands such a call over.

US and Canadian numbers share +1; the region comes from the area code. `allowed` is the list of regions GHL may call
(app_config `shared_agent_callable_countries`, default "US"), so allowing Canada later is a setting, not a code change.
"""
from __future__ import annotations

import phonenumbers

DEFAULT_CALLABLE = "US"
INVALID = "phone_invalid"
OUTSIDE = "phone_outside_callable_countries"


def parse_allowed(raw: str | None) -> frozenset[str]:
    """'US, ca' -> {'US', 'CA'}. Empty or blank means the default (US only), never 'everyone'."""
    regions = {r.strip().upper() for r in (raw or "").split(",") if r.strip()}
    return frozenset(regions or {DEFAULT_CALLABLE})


def not_dialable_reason(phone: str, allowed: frozenset[str]) -> str:
    """'' when GHL can dial the number; otherwise a short code: 'phone_invalid' or
    'phone_outside_callable_countries:<REGION>'. Never returns or logs the number itself."""
    try:
        parsed = phonenumbers.parse(phone or "", "US")
    except phonenumbers.NumberParseException:
        return INVALID
    if not phonenumbers.is_valid_number(parsed):
        return INVALID
    region = phonenumbers.region_code_for_number(parsed) or "unknown"
    return "" if region in allowed else f"{OUTSIDE}:{region}"
