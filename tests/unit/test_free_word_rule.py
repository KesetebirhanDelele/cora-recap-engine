"""Kes, 2026-12-04: the word "free" is banned in everything Cora writes or says to a lead (TWC advertising rule for a
licensed career school), except inside the web address training.colaberry.com/start-free. The rule must be stated
clearly in EVERY prompt: the text and email writers, the voicemail follow-ups, the student summary, the GHL shared voice
agent's call steps, the Synthflow call scripts and the GHL texting prompt. This file fails if a prompt loses it.

No network, no database.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.offer import FREE_WORD_RULE

DOCS = Path(__file__).resolve().parents[2] / "docs"

# Prompt families whose output is read or heard by a lead. The classifiers and judges (call analysis, lead stage,
# consent detection, content and date judges) write nothing a lead sees and are left out on purpose.
LEAD_FACING_FAMILIES = ("vm_sms_notice", "vm_followup_generator", "vm_content_generator", "student_summary_generator")

SCRIPTS = (
    "shared-voice-agent-cold-lead-prompt.md",
    "shared-voice-agent-new-lead-prompt.md",
    "synthflow-cold-lead-prompt.md",
    "synthflow-warm-lead-prompt.md",
    "synthflow-inbound-prompt.md",
    "ghl-conversation-ai-cora-prompt.md",
)


def _free_outside_rule_and_address(text: str) -> list[str]:
    rest = text.replace(FREE_WORD_RULE, " ").replace("training.colaberry.com/start-free", " ")
    rest = rest.replace('## Wording rule - never say "free"', " ")
    return re.findall(r"(?i).{0,30}\bfree\b.{0,15}", rest)


def test_the_rule_bans_the_word_and_keeps_the_address():
    assert 'Never say or write the word "free"' in FREE_WORD_RULE
    assert "training.colaberry.com/start-free" in FREE_WORD_RULE
    assert "{" not in FREE_WORD_RULE and "}" not in FREE_WORD_RULE      # safe inside templates that are .format()-ed


@pytest.mark.parametrize("family", LEAD_FACING_FAMILIES)
def test_every_lead_facing_prompt_family_states_the_rule_in_every_version(family):
    import importlib

    from app.prompts.registry import get_prompt, list_versions

    importlib.import_module(f"app.prompts.families.{family}")        # registers the family

    versions = list_versions(family)
    assert versions, family
    for v in versions:
        assert FREE_WORD_RULE in get_prompt(family, v).system_prompt, (family, v)


def test_the_text_and_email_writers_state_the_rule():
    from app.core import ai_message_generator as gen

    ctx = SimpleNamespace(campaign_name="Cold Lead", transcripts=[], outbound_messages=[], ghl_messages=[])
    assert FREE_WORD_RULE in gen._build_sms_prompt(ctx)
    assert FREE_WORD_RULE in gen._build_email_prompt(ctx)


@pytest.mark.parametrize("name", SCRIPTS)
def test_every_call_and_text_script_states_the_rule(name):
    assert FREE_WORD_RULE in (DOCS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [n for n in SCRIPTS if n != "ghl-conversation-ai-cora-prompt.md"])
def test_no_call_script_says_free_outside_the_rule_and_the_address(name):
    """The GHL texting prompt is left out: its older rule lists the banned words on purpose."""
    assert _free_outside_rule_and_address((DOCS / name).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("campaign", ["New Lead", "Cold Lead"])
def test_the_synthflow_prompt_cora_sends_per_call_states_the_rule(campaign):
    from app.adapters.synthflow import _read_campaign_prompt

    assert FREE_WORD_RULE in _read_campaign_prompt(campaign)


@pytest.mark.parametrize("campaign", ["New Lead", "Cold Lead"])
def test_the_ghl_call_steps_cora_sends_state_the_rule(campaign):
    from app.core.shared_voice_content import build_content

    assert FREE_WORD_RULE in build_content(campaign, "Staff on shift now: test line").script
