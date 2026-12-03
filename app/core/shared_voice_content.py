"""
What the GHL shared voice agent is told for one New Lead call (spec/57 C5).

The agent reads four GHL fields: organization, purpose, script, facts (the facts are the ONLY thing it may state). The
approved wording lives in `docs/shared-voice-agent-new-lead-prompt.md` - four "## name" sections and nothing else, so
what is in that file is exactly what the agent gets (approved by Kes 2026-12-02; the facts are copied or shortened from
the live New Lead Synthflow script). Two placeholders are filled on every call:

    {{STAFF}}             weekly shifts and who is on shift at call start (app/core/shared_voice_staff.py)
    {{NEXT_ORIENTATION}}  the next orientation date (app/core/orientation.py)

Changing the wording means editing that file; tests pin what must stay in it. A missing section, a placeholder left
unfilled or an over-long field raises, so a broken file can never be sent to a lead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from app.core.orientation import render_placeholders

TEMPLATE_VERSION = "c5-v1"

PROMPT_FILE = Path(__file__).resolve().parents[2] / "docs" / "shared-voice-agent-new-lead-prompt.md"

SECTIONS = ("organization", "purpose", "script", "facts")
STAFF_PLACEHOLDER = "{{STAFF}}"

# GHL's real limit for these fields is UNVERIFIED; the facts field also gets the reference line appended on handoff.
MAX_FIELD_CHARS = 3900


@dataclass(frozen=True)
class CallContent:
    purpose: str
    organization: str
    script: str
    facts: str
    version: str = TEMPLATE_VERSION


@lru_cache(maxsize=1)
def _template() -> dict[str, str]:
    return parse_template(PROMPT_FILE.read_text(encoding="utf-8"))


def parse_template(text: str) -> dict[str, str]:
    """Split the prompt file into its four sections. Anything missing, empty or unexpected is an error."""
    parts = re.split(r"^## +(\w+) *$", text.replace("\r\n", "\n"), flags=re.M)
    if parts[0].strip():
        raise ValueError("prompt file has text before the first section")
    found = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}
    if sorted(found) != sorted(SECTIONS) or not all(found.values()):
        raise ValueError(f"prompt file must have exactly these non-empty sections: {', '.join(SECTIONS)}")
    return found


def build_new_lead_content(staff: str, *, now: datetime | None = None, template: dict[str, str] | None = None) -> CallContent:
    """The four field values for one call. `staff` is the text for {{STAFF}} (see shared_voice_staff.staff_block)."""
    if not staff.strip():
        raise ValueError("the staff block is empty")
    source = template or _template()
    filled = {
        name: render_placeholders(source[name].replace(STAFF_PLACEHOLDER, staff.strip()), now) for name in SECTIONS
    }
    for name, value in filled.items():
        if "{{" in value or "}}" in value:
            raise ValueError(f"unfilled placeholder in the {name} field")
        if len(value) > MAX_FIELD_CHARS:
            raise ValueError(f"the {name} field is longer than {MAX_FIELD_CHARS} characters")
    return CallContent(
        purpose=filled["purpose"], organization=filled["organization"], script=filled["script"], facts=filled["facts"],
    )
