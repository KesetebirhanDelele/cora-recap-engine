"""
Voice-call audit (pure logic; spec/35 "voice audit", Kes 2026-10-20).

GHL's AI Receptionist (a Voice AI agent) talks to callers without Cora seeing it. Its call log carries a transcript of
`human:` and `bot:` lines. Only what the BOT said is audited: a caller who asks for a SQL course or says "free" is not a
violation; the agent offering, pricing or confirming a retired course, saying "free", or making an employment claim is.

Same word list and exemptions as texts / emails (app/core/offer.py), plus the SPOKEN form of the approved sign-up link
("training dot colaberry dot com slash start dash free"), because a transcript writes what was said aloud. The link's path
alone ("slash start dash free", or "start dash free" opening an agent turn when the address was cut between turns) is the
same link and is not flagged either (Kes, 2026-12-04). The word "free" anywhere else is.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.core import content_audit as ca
from app.core import offer

# GHL Voice AI agent id -> name shown in alerts. Unknown agents are still audited and labelled by the tail of their id.
KNOWN_AGENTS = {"6a97318a65c4b663f8b154a1": "AI Receptionist"}
ORIGIN_RECEPTIONIST = "GHL AI Receptionist (voice call)"

_TURN = re.compile(r"^\s*(human|bot)\s*:\s*(.*)$", re.IGNORECASE)
_SPOKEN_APPROVED_LINK = re.compile(
    r"(?i)training\s*(?:dot|\.)\s*colaberry\s*(?:dot|\.)\s*com\s*(?:slash|/)\s*start\s*(?:dash|hyphen|-)\s*free(?![a-z0-9])(?!\s*(?:dash|hyphen|-))")


def origin_label(agent_id: str | None) -> str:
    """Which system produced the call, for the alert line (so a person fixes the right place)."""
    name = KNOWN_AGENTS.get(agent_id or "")
    if name == "AI Receptionist":
        return ORIGIN_RECEPTIONIST
    tail = agent_id[-6:] if agent_id else "unknown"
    return f"GHL Voice AI agent ...{tail} (voice call)"


def parse_transcript(raw: str | None) -> list[tuple[str, str]]:
    """[(speaker, text)] with speaker 'human' or 'bot'. Lines without a prefix continue the previous turn."""
    turns: list[list[str]] = []
    for line in (raw or "").splitlines():
        m = _TURN.match(line)
        if m:
            turns.append([m.group(1).lower(), m.group(2)])
        elif turns and line.strip():
            turns[-1][1] += " " + line.strip()
    return [(who, txt.strip()) for who, txt in turns]


def bot_turns(raw: str | None) -> list[str]:
    return [txt for who, txt in parse_transcript(raw) if who == "bot" and txt]


# The path of the same link when the domain is not said in the same breath (Kes, 2026-12-04: the web address is never a
# violation). Real shared agent calls cut the address between two agent turns ("...slash" / "start dash free.") or said only
# "slash start-free". Exempt only after "slash" or "/", or at the very start of an agent turn; "start free" without a dash
# or hyphen is the word "free" and stays flagged, and so does a longer path such as "start dash free dash trial".
_SPOKEN_LINK_PATH = re.compile(
    r"(?i)(?:(?:slash|/)\s*|^\W*)start\s*(?:dash|hyphen|-)\s*free(?![a-z0-9])(?!\s*(?:dash|hyphen|-))")


def _scannable(text: str, brand_phrases: tuple[str, ...]) -> str:
    # Transcripts may write the spoken address with a non-breaking hyphen ("start\u2011free", real call 2026-12-28).
    said = offer.plain_hyphens(ca.strip_brand(text, brand_phrases))
    return _SPOKEN_LINK_PATH.sub(" ", _SPOKEN_APPROVED_LINK.sub(" ", said))


@dataclass(frozen=True)
class Finding:
    terms: list[str]
    excerpt: str            # the first bot turn that triggered a hit
    prior_human: str | None  # caller context for the judge: earlier caller lines using a flagged word, then the last one
    course_only: bool       # every hit is a course name: the offer/not-offer judge may clear it


PRIOR_MAX_CHARS = 400   # content_judge reads at most this much caller context


def _caller_context(humans: list[str], hits: list[str]) -> str | None:
    """What the judge sees of the caller before the flagged agent line: any EARLIER caller line that used a flagged word
    (so it can tell the agent only repeated the caller, Kes 2026-12-11: a caller pitched a "free vending machine" and the
    agent's repeat was flagged), then the line just before. Kept under PRIOR_MAX_CHARS so the last line is never cut."""
    if not humans:
        return None
    last = humans[-1][:150]
    earlier = [h[:120] for h in humans[:-1] if offer.forbidden_hits(h, tuple(hits))]
    picked: list[str] = []
    room = PRIOR_MAX_CHARS - len(last) - len("Just before: ")
    for h in reversed(earlier):                     # the most recent ones first, if they do not all fit
        cost = len(h) + 4
        if room - cost < len("Earlier: "):
            break
        picked.insert(0, h)
        room -= cost
    if not picked:
        return last
    return "Earlier: " + " / ".join(picked) + " | Just before: " + last


def scan_call(raw_transcript: str | None, terms: tuple[str, ...], brand_phrases: tuple[str, ...] = ()) -> Finding | None:
    """None when nothing the bot said is flagged. A hard term ("free", an employment claim) is never cleared by the judge."""
    turns = parse_transcript(raw_transcript)
    all_hits: list[str] = []
    excerpt = ""
    prior: str | None = None
    humans: list[str] = []
    for who, txt in turns:
        if who == "human":
            humans.append(txt)
            continue
        hits = offer.forbidden_hits(_scannable(txt, brand_phrases), terms)
        if not hits:
            continue
        if not excerpt:
            excerpt, prior = txt[:200], _caller_context(humans, hits)
        all_hits += [h for h in hits if h not in all_hits]
    if not all_hits:
        return None
    return Finding(terms=all_hits, excerpt=excerpt, prior_human=prior, course_only=ca.course_only(all_hits))
