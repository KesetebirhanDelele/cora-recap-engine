"""Unit tests for the Explorer conversation insights decision logic (spec/60)."""
from datetime import datetime, timedelta

from app.core import explorer_insights as ei

TX = ("Hi this is Rose from Colaberry. Yes I'm interested in the data analytics program but I can't afford it "
      "right now, maybe after I get my tax refund in March. I will join the open house on Thursday. "
      "Please take my name off the list. I'm going to have to decline. I already attended the open house last week. "
      "I'm swamped at the moment, call me back later. I would like to attend the classes.")


def facts(**kw):
    base = {"real_conversation": "yes", "next_step": "none", "blocker": "none", "declined": "no",
            "asked_to_stop": "no", "said_interested": "no", "called_about_joining": "no",
            "enrollment_under_way": "no", "callback_requested": "no", "open_house": "not_mentioned"}
    base.update(kw)
    return base


# ── rule reasons ─────────────────────────────────────────────────────────────

def _staff(**kw):
    row = {"ghl_call_status": "completed", "call_connected": True, "answered_by_human": True,
           "duration_seconds": 300, "transcript_text": "x" * 500, "conversation_type": "sales", "ghl_tags": []}
    row.update(kw)
    return row


def test_staff_rule_reasons_in_order():
    assert ei.staff_rule_reason(_staff(ghl_call_status="no-answer")) == "no_answer"
    assert ei.staff_rule_reason(_staff(ghl_call_status="busy")) == "busy_or_failed"
    assert ei.staff_rule_reason(_staff(ghl_call_status="voicemail")) == "voicemail"
    assert ei.staff_rule_reason(_staff(answered_by_human=False)) == "voicemail"
    assert ei.staff_rule_reason(_staff(call_connected=False)) == "no_answer"
    assert ei.staff_rule_reason(_staff(duration_seconds=45)) == "too_short"
    assert ei.staff_rule_reason(_staff(transcript_text="short")) == "no_transcript"
    assert ei.staff_rule_reason(_staff(conversation_type="support")) == "existing_student"
    assert ei.staff_rule_reason(_staff(ghl_tags=["Enrolled Student"])) == "existing_student"


def test_staff_real_call_goes_to_ai():
    assert ei.staff_rule_reason(_staff()) is None
    # answered_by_human unknown (None) is not a voicemail
    assert ei.staff_rule_reason(_staff(answered_by_human=None)) is None


def test_cora_rule_reasons():
    ok = {"status": "completed", "end_call_reason": "", "duration_seconds": 200, "transcript": "y" * 400}
    assert ei.cora_rule_reason(ok) is None
    assert ei.cora_rule_reason({**ok, "status": "hangup_on_voicemail"}) == "voicemail"
    assert ei.cora_rule_reason({**ok, "end_call_reason": "voicemail"}) == "voicemail"
    assert ei.cora_rule_reason({**ok, "status": "no-answer"}) == "no_answer"
    assert ei.cora_rule_reason({**ok, "status": "failed"}) == "busy_or_failed"
    assert ei.cora_rule_reason({**ok, "end_call_reason": "human_pick_up_cut_off"}) == "too_short"
    assert ei.cora_rule_reason({**ok, "duration_seconds": 30}) == "too_short"
    assert ei.cora_rule_reason({**ok, "transcript": "hi"}) == "no_transcript"


# ── quote check ──────────────────────────────────────────────────────────────

def test_quote_check_ignores_case_and_punctuation():
    assert ei.quote_in_transcript("YES, I'm interested!", TX)
    assert not ei.quote_in_transcript("I am ready to pay today", TX)
    assert not ei.quote_in_transcript("", TX)
    assert not ei.quote_in_transcript(None, TX)


# ── intent rules ─────────────────────────────────────────────────────────────

def test_not_real_conversation_is_unknown_with_reason():
    d = ei.decide({"real_conversation": "no", "no_conversation_reason": "call_screener"}, TX)
    assert d["intent"] == "unknown" and d["no_conversation_reason"] == "call_screener" and not d["real"]
    assert ei.decide({"real_conversation": "no", "no_conversation_reason": "weird"}, TX)["no_conversation_reason"] == "other"
    assert ei.decide(None, TX)["no_conversation_reason"] == "other"


def test_asked_to_stop_wins_over_everything():
    d = ei.decide(facts(asked_to_stop="yes", asked_to_stop_quote="take my name off the list",
                        next_step="open_house", next_step_quote="I will join the open house"), TX)
    assert d["intent"] == "not_interested" and d["asked_to_stop"]


def test_invented_stop_quote_is_ignored():
    d = ei.decide(facts(asked_to_stop="yes", asked_to_stop_quote="never call me again"), TX)
    assert d["intent"] == "unknown" and not d["asked_to_stop"]


def test_agreed_next_step_is_interested_even_with_blocker():
    d = ei.decide(facts(next_step="open_house", next_step_quote="I will join the open house on Thursday",
                        blocker="money", blocker_quote="I can't afford it"), TX)
    assert d["intent"] == "interested" and d["blocker"] == "money"


def test_blocker_beats_declined():
    d = ei.decide(facts(blocker="later_period", blocker_quote="maybe after I get my tax refund in March",
                        declined="yes", declined_quote="I'm going to have to decline"), TX)
    assert d["intent"] == "interested_not_now"


def test_declined_alone_is_not_interested():
    d = ei.decide(facts(declined="yes", declined_quote="I'm going to have to decline"), TX)
    assert d["intent"] == "not_interested"


def test_moment_of_call_time_blocker_is_ignored():
    d = ei.decide(facts(blocker="time_commitment", blocker_quote="I'm swamped at the moment, call me back later"), TX)
    assert d["blocker"] is None and d["intent"] == "unknown"


def test_inbound_called_about_joining_is_interested():
    d = ei.decide(facts(called_about_joining="yes", called_about_joining_quote="I would like to attend the classes"), TX)
    assert d["intent"] == "interested"


def test_said_interested_needs_quote():
    assert ei.decide(facts(said_interested="yes", said_interested_quote="Yes I'm interested"), TX)["intent"] == "interested"
    assert ei.decide(facts(said_interested="yes", said_interested_quote="sounds amazing"), TX)["intent"] == "unknown"


def test_open_house_values_normalised():
    assert ei.decide(facts(open_house="attended"), TX)["open_house"] == "attended"
    assert ei.decide(facts(open_house="invited_accepted"), TX)["open_house"] == "signed_up"
    assert ei.decide(facts(open_house="nonsense"), TX)["open_house"] == "not_mentioned"


def test_safe_quote_strips_contact_details():
    q = ei.safe_quote("call me at 214-555-0199 or mail jo.doe@example.com")
    assert "555" not in q and "example.com" not in q


# ── playbook ─────────────────────────────────────────────────────────────────

def test_stop_tag_always_means_nothing():
    p = {"stop_reason": "tag:do not contact", "had_conversation": True, "intent": "interested", "open_house": "attended"}
    assert ei.playbook_group(p) == "asked_to_stop"


def test_playbook_groups():
    assert ei.playbook_group({"had_conversation": False}) == "never_reached"
    assert ei.playbook_group({"soft_no_tag": True, "had_conversation": True, "intent": "interested"}) == "soft_no"
    assert ei.playbook_group({"had_conversation": True, "open_house": "attended", "intent": "unknown"}) == "attended_open_house"
    assert ei.playbook_group({"had_conversation": True, "open_house": "signed_up_missed"}) == "missed_open_house"
    assert ei.playbook_group({"had_conversation": True, "intent": "interested"}) == "interested"
    assert ei.playbook_group({"had_conversation": True, "intent": "unknown", "callback": True}) == "callback"
    assert ei.playbook_group({"had_conversation": True, "intent": "interested_not_now", "blocker": "money"}) == "not_now_money"
    assert ei.playbook_group({"had_conversation": True, "intent": "interested_not_now", "blocker": "school"}) == "not_now_time"
    assert ei.playbook_group({"had_conversation": True, "intent": "unknown"}) == "unknown"


# ── people and report ────────────────────────────────────────────────────────

T0 = datetime(2026, 9, 1, 15, 0)


def _row(cid, days, intent=None, real=True, reason=None, **kw):
    r = {"ghl_contact_id": cid, "call_time": T0 + timedelta(days=days), "caller": "staff", "direction": "outbound",
         "real": real, "final_intent": intent if real else None, "no_conversation_reason": reason,
         "open_house": kw.pop("open_house", "not_mentioned"), "blocker": None, "callback": False,
         "asked_to_stop": False, "facts": kw.pop("facts", {"quote": "hello", "questions": ["cost_payment"],
                                                           "priorities": ["cost"], "objections": []})}
    r.update(kw)
    return r


def test_change_after_open_house_and_latest_intent():
    rows = [_row("a", 0, "interested_not_now"), _row("a", 5, "interested", open_house="attended"),
            _row("a", 9, "interested")]
    p = ei.build_people(rows, {})[0]
    assert p["intent"] == "interested" and p["open_house"] == "attended"
    assert p["change_after_open_house"] == {"before": "interested_not_now", "after": "interested"}
    assert p["group"] == "attended_open_house"


def test_disagreement_with_staff_tag():
    rows = [_row("b", 0, "interested_not_now")]
    p = ei.build_people(rows, {"b": {"staff_tags": ["not interested"], "stop_reason": None}})[0]
    assert p["disagreement"] and "not interested" in p["disagreement"]


def test_report_funnel_reasons_and_filters():
    rows = [_row("a", 0, "interested"), _row("a", 1, real=False, reason="voicemail"),
            _row("b", 2, real=False, reason="no_answer"), _row("c", 3, "not_interested", caller="ghl_voice_ai",
                                                               direction="inbound")]
    lo, hi = T0 - timedelta(days=1), T0 + timedelta(days=30)
    rep = ei.build_report(rows, {}, ei.Filters(), lo, hi)
    assert rep["funnel"]["calls"] == 4 and rep["funnel"]["conversations"] == 2 and rep["funnel"]["reached"] == 3
    assert rep["funnel"]["people_called"] == 3 and rep["funnel"]["people_talked"] == 2
    assert {r["reason"]: r["count"] for r in rep["no_conversation"]} == {"voicemail": 1, "no_answer": 1}
    assert rep["intent_by_person"]["interested"] == 1 and rep["intent_by_person"]["not_interested"] == 1
    assert rep["questions"][0]["key"] == "cost_payment" and rep["questions"][0]["count"] == 2
    groups = {g["group"]: g["people"] for g in rep["playbook"]}
    assert groups["never_reached"] == 1 and groups["soft_no"] == 1 and groups["interested"] == 1
    staff = ei.build_report(rows, {}, ei.Filters(caller="staff"), lo, hi)
    assert staff["funnel"]["calls"] == 3
    inbound = ei.build_report(rows, {}, ei.Filters(direction="inbound"), lo, hi)
    assert inbound["funnel"]["calls"] == 1
    themed = ei.build_report(rows, {}, ei.Filters(intent="interested"), lo, hi)
    assert themed["themes_scope"]["conversations"] == 1


def test_report_date_window_excludes_outside_calls():
    rows = [_row("a", 0, "interested"), _row("a", 40, "interested")]
    rep = ei.build_report(rows, {}, ei.Filters(), T0 - timedelta(days=1), T0 + timedelta(days=10))
    assert rep["funnel"]["calls"] == 1


# ── ei-v2 (hand check 2026-12-22) ────────────────────────────────────────────

TX2 = ("I need to learn a course like Python and Power BI from you guys, so how can we start the process? "
       "Neither. I'm good. Thank you. So thank you for your time, log the error, and have a nice day.")


def test_prompt_version_bumped_and_prompt_has_new_rules():
    assert ei.PROMPT_VERSION == "ei-v2"
    assert "asked_discontinued_program" in ei.PROMPT and "CURRENT AI program" in ei.PROMPT
    assert "annoyed with the caller" in ei.PROMPT


def test_inbound_ask_for_discontinued_course_is_not_interested_signal():
    f = facts(called_about_joining="yes", called_about_joining_quote="how can we start the process",
              asked_discontinued_program="yes", discontinued_program="Python and Power BI")
    assert ei.decide(f, TX2)["intent"] == "unknown"


def test_discontinued_ask_does_not_hide_a_real_next_step():
    f = facts(asked_discontinued_program="yes", next_step="admissions_call",
              next_step_quote="Neither. I'm good")  # quote present in transcript
    assert ei.decide(f, TX2)["intent"] == "interested"


def test_report_counts_discontinued_asks():
    rows = [_row("a", 0, "unknown", facts={"asked_discontinued_program": "yes", "discontinued_program": "data analytics"}),
            _row("b", 1, "interested")]
    rep = ei.build_report(rows, {}, ei.Filters(), T0 - timedelta(days=1), T0 + timedelta(days=30))
    assert rep["discontinued_asks"] == {"conversations": 1, "examples": ["data analytics"]}


TX3 = ("An admissions advisor will call you back soon to discuss how this program might fit your goals. "
       "I have no time now, sorry. I'm going to put that on the back burner for a little bit. "
       "Yeah, that would be great. Thank you.")


def test_agent_words_are_not_the_explorers_quote():
    f = facts(next_step="admissions_call", next_step_quote="An admissions advisor will call you back soon")
    assert ei.decide(f, TX3)["intent"] == "unknown"


def test_no_time_now_is_about_the_moment():
    f = facts(blocker="time_commitment", blocker_quote="I have no time now, sorry")
    assert ei.decide(f, TX3)["blocker"] is None


def test_free_account_does_not_outweigh_a_named_blocker():
    f = facts(next_step="create_account", next_step_quote="Yeah, that would be great",
              blocker="later_period", blocker_quote="put that on the back burner for a little bit")
    assert ei.decide(f, TX3)["intent"] == "interested_not_now"
    f2 = dict(f, next_step="admissions_call")
    assert ei.decide(f2, TX3)["intent"] == "interested"
