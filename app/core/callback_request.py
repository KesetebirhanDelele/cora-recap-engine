"""
Did the lead ask to be called back on a voice call, and when? (spec/50 addendum 2026-12-16)

Pure and deterministic: no AI call, no I/O. Reads only the LEAD's side of a transcript ("human:" lines; GHL and Synthflow both
label the person that way). GHL splits one sentence over several lines ("Please " / "call me. How are you?"), so the lead's
lines are joined before matching.

`find_request` returns the matched words, or "" when there is no request. `requested_day_clock` returns what the lead said
about WHEN, as a day word and a 24-hour clock for `callback_followup.resolve_day_clock`; a clock without AM/PM (or "in the
morning/afternoon/evening") is never guessed.
"""
from __future__ import annotations

import re

_LEAD_LINE = re.compile(r"^\s*(human|user|lead|caller|customer)\s*:\s*(.*)$", re.I)

# Words that turn "call" into the opposite of a request. Checked on the text just before the match.
_NEGATION = re.compile(
    r"(don'?t|do\s+not|never|stop|no\s+need\s+to|not\s+to|won'?t|shouldn'?t|i'?ll|i\s+will|let\s+me|i\s+can|i'?m\s+going\s+to)"
    r"\s+(\w+\s+){0,2}$", re.I)

_REQUEST = [
    r"\bcall\s+me\s+back\b",
    r"\bcall\s+me\s+(later|tomorrow|tonight|again|in\s+the|after|at|around|on|next|this|when|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday)\b",
    r"\bcall\s+back\s+(later|tomorrow|tonight|another\s+time)\b",
    r"\bplease\s+call(\s+me)?\b",
    r"\b(can|could|would|will)\s+(you|someone|somebody|they|a\s+person)\s+(please\s+)?call\s+me\b",
    r"\bgive\s+me\s+a\s+(call|ring)\b",
    r"\b(have|get|ask)\s+(someone|somebody|a\s+person|them|him|her)\s+(to\s+)?call\s+me\b",
    r"\b(someone|somebody)\s+(can|could|should|to)\s+call\s+me\b",
    r"\bring\s+me\s+back\b",
    r"\bi\s+(want|need|would\s+like|'?d\s+like)\s+(a\s+)?(call\s*back|callback)\b",
    r"\b(speak|talk)\s+(to|with)\s+(a\s+)?(human|human\s+being|real\s+person|person|someone|somebody|representative|"
    r"admissions|an?\s+advisor|an?\s+adviser|an?\s+agent)\b",
]
_REQUEST_RE = [re.compile(p, re.I) for p in _REQUEST]

# A sentence a phone menu or recording says, not the lead ("Please call back and try again", "If you are a new patient and
# would like to speak to someone about our services, press one"). Found on Synthflow phone-menu calls, 2026-11-09..15.
_MACHINE_SENTENCE = re.compile(
    r"\b(press|option|options|extension|try\s+again|if\s+you\s+(are|would|wish|need|know|have)|our\s+(services|office|menu|"
    r"business\s+hours)|para\s+espa|your\s+call\s+is\s+important|record\s+your\s+name|after\s+the\s+tone|leave\s+(a|your)\s+"
    r"message|mailbox|not\s+available|business\s+hours|dial\s+by\s+name)\b", re.I)
_SENTENCE_END = re.compile(r"[.!?]")


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max((m.end() for m in _SENTENCE_END.finditer(text, 0, start)), default=0)
    right = _SENTENCE_END.search(text, end)
    return text[left:right.end() if right else len(text)]

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "eleven": 11, "twelve": 12, "noon": 12}
_MINUTES = {"": 0, "o'clock": 0, "oclock": 0, "fifteen": 15, "thirty": 30, "forty five": 45, "forty-five": 45,
            "half": 30}
_HOUR = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_MIN = r"(?::(\d{2})|[\s-]+(o'?clock|fifteen|thirty|forty[\s-]five))?"
_MERIDIEM = r"[\s.,]*(a\.?\s?m\.?|p\.?\s?m\.?|in\s+the\s+(morning|afternoon|evening)|tonight)"
_CLOCK = re.compile(r"\b" + _HOUR + _MIN + _MERIDIEM, re.I)
_NOON = re.compile(r"\b(noon|midday)\b", re.I)


def lead_text(transcript: str | None) -> str:
    """The lead's side of a transcript, joined into one string (one space between lines)."""
    parts = []
    for line in (transcript or "").splitlines():
        m = _LEAD_LINE.match(line)
        if m and m.group(2).strip() and "unintelligible audio" not in m.group(2).lower():
            parts.append(m.group(2).strip())
    return " ".join(parts)


def find_request(transcript: str | None) -> str:
    """The lead's words that ask for a call back or a person, or "" when there is none."""
    text = lead_text(transcript)
    for rx in _REQUEST_RE:
        for m in rx.finditer(text):
            before = text[max(0, m.start() - 40):m.start()]
            if _NEGATION.search(before):
                continue                       # "don't call me back", "I'll call you back", "let me call..."
            if _MACHINE_SENTENCE.search(_sentence_around(text, m.start(), m.end())):
                continue                       # a phone menu or recording, not the lead
            return m.group(0)
    return ""


def requested_day_clock(transcript: str | None) -> tuple[str, str, str]:
    """(day, 'HH:MM', the lead's words about when) from the lead's side. Empty strings for any part not said clearly.
    day is today | tomorrow | a weekday name, the forms `resolve_day_clock` takes."""
    text = lead_text(transcript)
    low = text.lower()
    day = ""
    m = re.search(r"\b(today|tonight|this\s+(morning|afternoon|evening)|tomorrow|(next\s+)?(" + "|".join(_WEEKDAYS) + r"))\b",
                  low)
    if m:
        word = m.group(0)
        if word.startswith(("today", "tonight", "this")):
            day = "today"
        elif word == "tomorrow":
            day = "tomorrow"
        else:
            day = word.split()[-1]
    clock = ""
    c = _CLOCK.search(text)
    if c:
        raw_h, mm_digits, mm_word, meridiem = c.group(1).lower(), c.group(2), (c.group(3) or "").lower(), c.group(4).lower()
        hour = int(raw_h) if raw_h.isdigit() else _NUMBERS.get(raw_h, 0)
        minute = int(mm_digits) if mm_digits else _MINUTES.get(mm_word.replace("-", " ") if mm_word else "", 0)
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            pm = meridiem.startswith("p") or "afternoon" in meridiem or "evening" in meridiem or meridiem == "tonight"
            if pm and hour != 12:
                hour += 12
            elif not pm and hour == 12:
                hour = 0
            clock = f"{hour:02d}:{minute:02d}"
            if not day and meridiem == "tonight":
                day = "today"
    elif _NOON.search(text):
        clock = "12:00"
    note = ""
    spans = [x for x in (m, c) if x is not None]
    if spans:
        start = max(0, min(x.start() for x in spans) - 30)
        end = min(len(text), max(x.end() for x in spans) + 30)
        note = text[start:end].strip()[:160]
    return day, clock, note
