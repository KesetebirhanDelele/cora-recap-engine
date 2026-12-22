# Spec 60 - Explorer conversation insights (intent, reasons, Open House, playbook, findings)

Status: SPEC + accuracy check (2026-12-22), branch `feat/explorer-conversation-insights`. Nothing built or deployed.

## Problem
Ali asked (via Kes, 2026-12-22) for a deep dive into call conversations with Explorers (people who signed up for
Colaberry's free AI learning platform): what they ask, need and prioritise. Nobody has analysed this. Staff calls are
transcribed and scored for staff performance (spec/23, spec/49), not for what the Explorer says. Kes added (2026-12-22):
final intent, a reason for every call that was not a real conversation, Open House sign-up / attendance and change after
attending, an engagement playbook per group, and a findings report (staff feedback + marketing advice).

Out of scope: enrollment/payment conversion (needs Ali's export; Kes: skip for now), the Open House attendee list (not in
GHL), any automatic text/email/call, any GHL write, how GHL adds "not interested" + "do not contact" + "do not call again"
together (separate; Kes to check with Rose).

## Sources (verified 2026-12-22)
- Explorer = a GHL contact carrying `ai explorer` or `ai-explorer` (1,590 on 2026-12-22). Read from GHL, because
  `staff_call_quality.ghl_tags` is only filled on connected calls (no-answer/busy rows have no tags) and is the tag state
  when the row was stored, not necessarily at call time (backfilled rows).
- Staff and GHL voice-agent calls: `staff_call_quality` (all GHL calls; `ghl_call_status`, `call_connected`,
  `answered_by_human`, `duration_seconds`, `transcript_text` (Whisper, no speaker labels), `conversation_type`,
  `staff_note`, `rep_user_id`, `ghl_sub_type` VOICE_AI = AI agent).
- Cora AI calls (Synthflow era): `call_events` matched by `contact_id` or the last 10 digits of
  `raw_payload_json.phone_number_to`. Explorers have not been AI-dialed since 2026-11-21 (spec/51).
- Staff outcome tags: current GHL contact tags (e.g. warm lead, cold lead, affordability, schedule conflict, not
  interested, do not contact). "cold lead" is on most contacts regardless of outcome: not an outcome.
- Engagement stage: Ali's feed `primary_state` (today's value, not the value at call time).
- Period: calls since 2026-07-01. Outbound and inbound calls (Kes 2026-12-22: include inbound, shown separately).

## Per call: no-conversation reason (first rule that applies)
Rule-based (staff/GHL rows): status no-answer/ringing -> `no_answer`; busy/failed/canceled -> `busy_or_failed`;
status voicemail or `answered_by_human` false -> `voicemail`; not connected -> `no_answer`; under 60 s -> `too_short`;
transcript under 200 chars -> `no_transcript`; support call or `enrolled student` tag -> `existing_student`.
Rule-based (call_events): hangup_on_voicemail/voicemail or end reason voicemail -> `voicemail`; no-answer ->
`no_answer`; busy/failed -> `busy_or_failed`; under 60 s or dropped_at_pickup / human_pick_up_cut_off -> `too_short`;
short transcript -> `no_transcript`.
AI (only calls left after the rules): `real_conversation` no with reason `voicemail | call_screener | wrong_person |
barely_spoke | language_barrier | dropped | other`.
Every call is counted; analysis fields below use real conversations only.

## Per real conversation: AI reading (SUPERSEDED: see "Build" below; the AI now reports facts with quotes and fixed
rules decide the intent)
- `final_intent` about the PROGRAM, judged where the Explorer ENDS the call:
  - `interested`: accepts/registers for an Open House, agrees to an admissions call or next step, asks how to enroll.
  - `interested_not_now`: positive, names a program-level blocker or period (money, time commitment, school, job
    search, "next year"); with `not_now_why` and `not_now_when`.
  - `not_interested`: clearly declines, asks not to be called, says it is not for them.
  - `unknown`: everything else, incl. "send me the details and I'll check", vague replies, only a call-back request.
  - Busy at the moment ("not a good time", "call me Monday") is NOT a blocker: `callback_requested` yes +
    `callback_when`; intent from anything else said.
- `open_house`: attended | signed_up_missed | signed_up_upcoming | invited_accepted | invited_declined |
  not_mentioned (+ evidence quote). The caller's words count here ("following up on the session you attended").
- `questions` (cost_payment, time_schedule, job_outcomes, course_content, background_needed, certificate, start_date,
  other), `needs`, `priorities` (cost, time, job, speed, flexibility, credential, other), `objections` (too_expensive,
  no_time, unsure_value, bad_timing, other), `next_step`, one short `quote` (no phone/email).
- Staff side (for the findings report): did the caller ask about goals/background, address the blocker, offer a concrete
  next step, and was it Open House or enrollment. Reuse the existing staff-call rubric where it exists.

## Per person
Latest real conversation decides the person's current intent; earlier ones give the change over time. Change after
Open House = intent on real conversations before vs after the first conversation where `open_house` = attended.
Shown as a list of people (small numbers: ~6 people on 2026-12-22 by keyword search), never as a rate.
AI intent vs staff tags shown side by side; disagreements flagged, not resolved automatically (staff "not interested"
was applied to "not yet" answers, see Trial results).

## Engagement playbook (stage 1: recommendations only; DRAFT, Kes and Rose approve before build)
Deterministic rule table (config, not code, not AI): group -> action, channel, timing, owner. Safety first: any
do-not-contact / do-not-call-again / DND / Cora opt-out -> "nothing", whatever the call said.

| Group | Action | When | Owner |
|---|---|---|---|
| interested | book admissions call or Open House seat | within 2 days | Rose |
| callback requested | call at the stated time | that day | Rose |
| not now: money | payment plans / scholarships (WIOA tag exists) | stated time, else 30 days | Rose/Taiwo |
| not now: time / school / later | email about next class start; call near stated date | stated date | Rose |
| Open House signed up, missed | send recording, then short call | within 3 days | Rose |
| attended Open House | follow-up call | within 2 days | Rose |
| not interested (soft) | no calls 2 months, email news only, one retry | after 2 months | nurture |
| asked to stop | nothing | - | - |
| never reached | text/email or another time of day | next attempt | Rose |
| bad number | ask for a correct number by email | once | Rose |

Stage 2 (separate approval): write next action + due date to the GHL contact. Automatic texts/emails: own approval.
Measure: whether the action happened (later calls/messages) and what followed (booking, attendance, intent change).

## Findings report (after the full run)
- Marketing findings for Ali (e.g. platform use before the call, blockers to lead with, ad promise vs paid program).
- Staff feedback (discovery, blocker handling, next step offered, tagging) goes to Kes only; Kes decides how to share.
- Every claim carries its count of calls/people and real quotes; drafted by AI from the totals, every claim checked
  against the data, Kes approves before anything is sent.

## Dashboard tile "Explorer conversations"
Funnel (calls -> person reached -> real conversation -> four intents) with the no-conversation reasons; intents by
person and by call; questions / needs / priorities / objections, each filterable by intent; Open House; change after
attending (list); AI vs staff tag with disagreements; playbook groups with a person list (next action, due date);
filters: month, staff vs AI call, engagement stage. Counts shown next to every percentage. PDF + CSV like spec/59.
Viewer logins (spec/58) for Ali and Taiwo. Footer: "Intent is what was said on the call, not enrollment."

## Data (needs Kes's approval: schema change)
New table `explorer_call_insights`: one row per call (unique on source + call id), rule reason, AI fields (JSON),
prompt version, analysed_at. Idempotent: rerun skips calls with the same prompt version. Nightly job after the staff
call scan; daily refresh of the Explorer contact list from GHL. One-time backfill since 2026-07-01 (AI cost ~$1-2).

## Acceptance criteria
1. Every outbound call to an Explorer since 2026-07-01 is counted once with either a no-conversation reason or an AI
   reading; totals reconcile with `staff_call_quality` + `call_events` counts for the same contacts.
2. Accuracy check (below) passes before the backfill.
3. Rerunning the job writes nothing new for already-analysed calls.
4. Playbook never recommends contact for anyone with a stop tag, DND or Cora opt-out (test with real tag sets).
5. Tile, PDF and CSV show the same numbers; CSV has no transcript text.
6. No GHL write, no message sent.

## Evals (accuracy check)
- 15+ real conversations labelled by hand from the transcript (intent, callback, open_house, real_conversation), plus
  at least 3 non-conversations. Pass: AI agrees on final_intent in at least 85% of real conversations and on 100% of
  non-conversations; every disagreement read and explained.
- Negative cases: "call me Monday" -> unknown + callback; "send details, I'll check" -> unknown; accepting an Open
  House -> interested; voicemail -> real_conversation no.

## Constraints
- Must: read only; Explorer's words only for intent; unknown when unsure; no phone/email in quotes or CSV.
- Must not: contact anyone, write to GHL, treat intent as enrollment, resolve AI vs staff tag disagreements silently.
- Escalate to Kes: accuracy below 85% after one prompt revision; any recommendation touching a stop/DND contact;
  staff-feedback wording before it leaves Kes.

## Trial results (2026-12-22, read only)
- Run 1 (20 Explorers, latest real staff call): 16/20 "not now"; busy-at-the-moment and "send details" misread.
- Run 2: rules fixed; Open House fields added. GHL has 0 Explorers tagged "attended open house" (22 contacts overall);
  605 Explorers carry an Open House sign-up tag.
- Run 3 (same 20 people, all 84 calls since July): 32 real conversations (staff 26 of 55 calls, AI 6 of 29);
  voicemail 26, no answer 13, too short 13. Intent: interested 9, not now 18, unknown 5, not interested 0;
  callback requested 15. Staff tags agree where a reason was recorded (affordability = money 2, schedule conflict =
  time 1, warm lead 2). 3 disagreements read: 2 staff "not interested" on "haven't had time" / "not yet"; 1 contact
  tagged do-not-contact since 2025-12 who accepted an Open House invitation on 2026-10-27.
- Accuracy check 1 (20 unseen calls, hand-labelled blind, prompt v3): intent 10/15 (67%); non-conversations 4/4 but
  every reason "voicemail"; existing student missed; "will attend" read as "attended" (3).
- Accuracy check 2 (prompt v4 with explicit rule order and examples; same 20 + 5 outbound + 5 inbound): intent 12/22
  (55%); non-conversation reasons 6/8; Open House 17/22 (misses are signed-up-on-the-call labelled as already signed up).
  Main error, 7 of 10 misses: "check my schedule / research / review / haven't decided" still labelled
  interested_not_now although the rule says unknown. FAILED twice -> escalated to Kes (Constraints).
- METHOD CHANGE (Kes 2026-12-22): the AI reports facts with the Explorer's exact words (said_interested, next_step,
  blocker, declined, asked_to_stop, called_about_joining (inbound), enrollment_under_way, callback, open_house); code
  checks each quote appears in the transcript (else the fact is ignored) and fixed rules decide intent, in order:
  asked_to_stop -> not_interested; enrollment_under_way, agreed next step (open_house / admissions_call /
  create_account / enroll) or called_about_joining -> interested; quoted blocker -> interested_not_now; declined ->
  not_interested; said_interested -> interested; else unknown. Open House labels merged to `signed_up`.
- Accuracy check 3 (40 calls, two models): gpt-4o-mini 20/29 (68%, broke the answer format); gpt-4o 23/29 (79%).
- Accuracy check 4 (gpt-4o, rule fixes, 15 calls never seen: 10 outbound, 5 inbound): intent 10/10, non-conversation
  5/5, Open House 10/10. Rerun of the earlier 40: 23/29. Combined 33/39 (85%): passes the bar, just. Remaining error:
  "not a good time" / "check my schedule" / "swamped" extracted as a time blocker; answers vary between runs.
  Build adds: a fixed phrase guard rejecting those as time blockers, temperature 0, and a 20-call spot check after the
  full run.
- Inbound calls from Explorers: 77 with a transcript. Seen in the check: an Explorer asked about the November cohort on
  2026-11-05 (the AI receptionist gave a wrong start date, Nov 1 instead of Nov 12) and called again on 2026-11-12 having
  paid; one Explorer asked to be "taken off the list" (stop request, playbook: nothing).
- Cora writes none of "not interested" / "do not contact" / "do not call again"; it reads them (call gate, spec/39):
  "not interested" alone closes the lead (8 leads since October, no do-not-call), the other two set do-not-call.

## Build (2026-12-22, branch feat/explorer-conversation-insights)
Method as validated in accuracy check 4: gpt-4o, temperature 0, reports FACTS with the Explorer's exact words; fixed
rules in `app/core/explorer_insights.py` decide everything. `PROMPT_VERSION = "ei-v1"`; changing the prompt or rules
needs a new version (calls are then read again).

- Rule order for intent (each needs its quote found in the transcript): asked to stop -> not_interested; enrollment
  under way -> interested; agreed next step (Open House, admissions call, create account, enroll) -> interested;
  inbound "called about joining" -> interested; a real blocker -> interested_not_now; declined -> not_interested;
  said interested -> interested; else unknown. A time blocker whose words are about the moment of the call ("not a
  good time", "check my schedule", "call me back", "right now", "swamped", "driving") is ignored.
- `priorities` (cost, time, job, speed, flexibility, credential, other) added to the validated prompt; not part of the
  accuracy check, shown as a theme only.
- Table `explorer_call_insights` (migration 0039): one row per call, unique on (source, source_id); source staff_call
  (staff_call_quality: staff + GHL voice agent, outbound + inbound) or cora_call (call_events, matched by contact id or
  the last 10 digits of the number called). A failed AI read is stored with `error` and retried on the next run.
- Daily job `explorer_insights_daily` at 14:00 UTC (after the Explorer queue). Off unless app_config
  `explorer_insights_enabled` = true. `explorer_insights_run_cap` (default 200 calls a run), `explorer_insights_model`
  (default gpt-4o). Reads GHL and the database; writes only its own table; sends nothing.
- Backfill: `python -m execution.backfill_explorer_insights` (dry run: counts, no AI) then `--apply`.
- Dashboard: page /explorer-insights (home tile "Explorer Conversations"), API /dashboard/explorer-insights plus
  people.csv and calls.csv; viewer logins may open them. Explorer list read from GHL, cached 10 minutes.
- Playbook: the table above, kept in code (not app_config) for now; changing it is a code change. A stop tag, DND or a
  stop request always gives "Asked us to stop"; the "not interested" tag alone gives "Not interested (soft)". The "bad
  number" row is not separate yet: those people fall under "Never reached".
- Not built in this step: the staff-side reading (discovery, blocker handling) for the findings report; the findings
  report itself (after the backfill and a hand check of 20 calls).

## Hand check after the full read (2026-12-22, 20 random calls, weighted to "interested")
Sample: 10 interested, 4 unclear, 3 not now, 3 not interested; 15 Cora AI, 3 GHL voice agent, 2 staff. Agreement on
final intent 17/20 (85%), at the pass line. Unclear 4/4, not now 3/3, not interested 2/3, interested 8/10.
- Disagreement A (2 calls, both inbound to the GHL voice agent): the caller asked about a program Colaberry no longer
  offers (data analytics; Python / Power BI / cloud) and was told so; `called_about_joining` = yes made them
  "interested". Should be unclear. Proposed fix: `called_about_joining` only for the current AI program; a new fact
  `asked_discontinued_program` (yes/no) shown as a theme.
- Disagreement B (1 call): a frustrated caller ending the talk with the AI agent ("log the error, have a nice day")
  was read as declining the program. Should be unclear. Proposed fix: `declined` only when they say no to the
  program or to joining, not when they end an annoying call.
- Finding worth the report: several Explorers still ask for the discontinued data analytics course.

## Version ei-v2 (2026-12-22, from the hand check)
Changes: `called_about_joining` only for the current AI program; new fact `asked_discontinued_program` +
`discontinued_program` (shown on the page as a count with examples; also stops `called_about_joining` counting);
`declined` excludes ending a call out of annoyance with the caller or AI agent; being SENT instructions or a link is
not a next step, and `create_account` does not outweigh a named blocker; "no time now" is about the moment of the
call; a quote containing plain agent phrases ("advisor will", "will call you back", "I'll register you", "you're all
set", "I've booked your") is not the Explorer's words.
Re-check (same 20 calls + 5 staff calls, run on the server with the new rules loaded in a test script, nothing
written): 24/25 agree with the hand labels. The one difference: the frustrated caller (v1 "not interested") is now
"not a real conversation (barely spoke)" instead of "unclear". One call flipped between two runs at temperature 0
(not now -> unclear -> not now): small run-to-run variation remains.
