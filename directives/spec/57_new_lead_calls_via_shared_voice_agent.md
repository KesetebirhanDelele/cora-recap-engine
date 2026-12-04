# Spec 57 - New Lead outbound calls placed by the GHL shared voice agent

Status: C1 to C7 deployed with the dialer on Synthflow; C8 remains; see the chunk status notes (written 2026-12-02). Decision: Kes, 2026-12-01 to 2026-12-02 (design below). Related: spec/39 (failed transfer, off-shift rule), spec/33 (daily cap), spec/51 (Explorer), spec/52 (GHL workflows), spec/53 (shared agent test plan), spec/54 (attempt cap), spec/56 (calling hours, holiday pause). The other repository is `C:\Users\keset\sharedvoiceagent` (reference caller, imports nothing from Cora; read on 2026-12-01).

## 1. Problem statement
**Goal.** Move Cora's New Lead outbound calls from Synthflow to a GHL Voice AI agent (the "shared voice agent"), and keep the ability to go back to Synthflow, or stop calling, from Cora alone.

**How a call works on the new path.** Cora decides to call, runs every check, then writes four fields on the lead's GHL contact (`call_purpose`, `call_organization`, `call_script`, `call_facts`; `call_facts` last, with a unique reference). A GHL workflow reacts to the change in `call_facts` and starts the Voice AI call. Cora never dials. After the call, Cora reads the result from GHL (conversation, notes, Voice AI call log) and processes it like any other call. (Mechanism read from the reference caller's SPEC.md, WORKFLOW.md and code; the workflow itself lives only in GHL.)

**Who controls what (Kes's decisions).**
- On/off is at Cora only: Cora either sends a call request or does not. The GHL workflow stays published.
- Cora runs all checks, safeguards and lead protection BEFORE a call.
- Cora reads GHL conversation and notes AFTER the call to learn what was said and what happened.
- Transfers and appointment bookings are required on the new path. The GHL agent already has five transfer actions (admissions, payments/IPBC, three support lines) and one booking action (screenshot from Kes, 2026-12-01; not tested).
- Callback rule: book a callback when the requested person is not on shift, or when a transfer does not work or fails.

**Systems and files (Cora).** `app/core/campaigns.py` (`enter_campaign`), `app/worker/jobs/outbound_jobs.py` (`launch_outbound_call_job`, the only place that calls Synthflow), `app/core/mode_flags.py` and `app_config` (switches), `app/core/staff_availability.py` and `outbound_jobs._availability_note` (who is on shift), `app/core/transfer_recovery.py` and `app/services/transfer_alert.py` (failed transfers), `app/services/call_gate.py`, `app/core/attempt_cap.py`, `app/core/call_policy.py`, `app/core/campaign_schedule.py`, the student, Explorer and escalation guards, `app/adapters/ghl.py` (GHL client), `app/api/routes/dashboard_v2.py` (System Controls).

**Inputs and outputs.** In: a due `launch_outbound_call` job for campaign "New Lead" (payload: contact id, phone, campaign name, source). Out on the new path: four GHL field writes and one handoff record. Later in: one finished-call record per call, taken from GHL.

**Out of scope.** Cold Lead and Inbound (stay on Synthflow); the GHL agent prompt (lives in GHL; copy kept in the other repo); Ali's TypeScript backend port; buying numbers; Explorer calls (never AI-dialed, spec/51).

**Known edge cases (from the reference caller's test log).** GHL allows one call per contact per day across ALL agents in the location; a second request is held and dialed about 22 to 25 hours later. The workflow window was reported as 10 AM to 8 PM Central (Kes, 2026-11-29), narrower than Cora's 8 AM to 8 PM contact-local window. Saturday was not enabled for the agent (Kes, 2026-11-28). Voicemail hang-up worked in 2 of 2 tests; wrong-person goodbye worked but the agent then asked "are you still there?" (2026-11-29); stop-request not tested.

## 2. The switch (Cora level only)
One setting, `new_lead_dialer`, in `app_config`, editable on System Controls with the same audit-log entry the pause switches write:

| Value | Meaning |
|---|---|
| `synthflow` | Default. Today's behaviour, unchanged. |
| `shared_voice_agent` | New Lead calls go through the shared voice agent. |
| `off` | New Lead is stopped: no New Lead call is booked and none is placed (changed 2026-12-04, see the correction below section 2). |

- Read at dial time, once per job, in `launch_outbound_call_job`. Two places (changed from the first draft, 2026-12-02): the `off` hold sits next to the existing pause switches, BEFORE the checks that read GHL, so a held job costs no GHL lookups every 60 seconds; the choice of the shared agent (C3) happens AFTER every existing check, just before the place where `SynthflowClient` is called. Exactly one dialer is chosen per job; the choice is stored on the job's record.
- The campaign is read the way the dial code reads it (payload first, then the lead's stored campaign), because voicemail retries and requeued jobs can lack `campaign_name` in the payload; otherwise `off` would miss them.
- Until C3, `shared_voice_agent` is not selectable: the dashboard refuses it (422 "not available yet") and a stored value of it reads as `synthflow`, so no click can leave New Lead calls silently on the wrong dialer.
- Applies to campaign "New Lead" only. Cold Lead and Inbound ignore it.
- Fails SAFE: an unreadable or unknown value means `synthflow`.
- Canary list `new_lead_shared_agent_allowlist` (contact ids or phone numbers, comma-separated, edited on System Controls). When `new_lead_dialer` is `shared_voice_agent`, only leads on the list go to the shared agent; every other New Lead stays on Synthflow. CHANGED from the first draft (2026-12-02): an EMPTY list means NOBODY, not everyone, until the real-call verification (C8) is done and Kes says go; then one constant (`ALLOWLIST_EMPTY_MEANS_EVERYONE` in `app/core/new_lead_dialer.py`) is switched on. Reason: C3 to C7 are not finished, so choosing the shared agent must not be able to send every New Lead to it.
- Existing switches keep working and outrank this one: `system_paused`, `outbound_campaigns_paused`, `shadow_mode_enabled`.
- `off` holds the job (released to pending, retry in 60 seconds, as the existing pause does) so no lead is dropped. DECIDED by Kes, 2026-12-02: a call never expires, it has to be placed. A held New Lead job waits as long as needed, with no maximum age. Known consequence: switching back from `off` after a long hold makes all held jobs due at once. Each one re-runs every check at dial time (calling window, daily cap, attempt cap, do-not-call and the rest, verified in the job code), but whether the existing 75-second call spacing is kept for released jobs was NOT checked; verify before relying on it, and consider a release-rate limit if many jobs can pile up.
- Because the GHL workflow stays published, ANY write to the four fields starts a call. Only Cora's request path may write them. Must: no other code, script or person writes these fields on a real lead (see 6).

**CORRECTION 2026-12-04 (Kes): `off` stops New Lead, it no longer holds calls.** What happened: with New Lead off since 12-03, new leads kept being booked and every held call was put back in the queue every 60 seconds. The held calls bunched into the same 5-minute slots; the call-slot rebalancer (`slot_rebalancer.py`, unchanged since 2026-10-26) counts every pending call, so it kept pushing Cold Lead calls later. No Cold Lead call reached GHL from 13:30 to 14:31 Central on 12-04 (dry run: 105 Cold Lead calls would be moved with the 21 held New Lead calls present, 0 without). The 22 held New Lead calls were cancelled with Kes's approval (ids kept in `/root/backups/new-lead-cancelled-20261204*.txt` on the server). New rule, replacing "a held call never expires" FOR NEW LEAD:
- `enter_campaign` books nothing for New Lead while `new_lead_dialer` is `off`; the lead is not moved into New Lead and an audit row `campaign_entry_skipped` with reason `new_lead_off` records why. No call means no texts or emails either (they follow from the call).
- At dial time a New Lead call that still arrives (an older retry or follow-up) is CANCELLED with an audit row `new_lead_call_cancelled`, never held and never handed to a dialer. Removing the hold without this would have sent such calls to Synthflow (`_decide` returns `off`, which is not the shared agent, so the code fell through to the Synthflow path).
- Switching New Lead back on books and dials new arrivals the normal way; leads that arrived while it was off are NOT called (no catch-up). With `shared_voice_agent` and an empty New Lead list, New Lead calls go to Synthflow (`ALLOWLIST_EMPTY_MEANS_EVERYONE = False`).
- Cold Lead `off` is unchanged (still holds). Known edge: a Cold Lead person who re-engages is switched to New Lead (`apply_campaign_switch`); while New Lead is off, that person's later calls are cancelled (before this change they were held, so they were not called either).

## 3. Acceptance criteria
| # | Behaviour | Proof (test to write) |
|---|---|---|
| 1 | Default and unknown values route to Synthflow; nothing changes for Cold Lead or Inbound | routing table test |
| 2 | `shared_voice_agent`: a New Lead job that passes every check writes the four fields (facts last, unique reference), reads the value back, records the handoff, completes the job; Synthflow is not called | adapter test with a mock GHL |
| 3 | `off`: no Synthflow call, no GHL field write; no call is booked at entry and a call that still arrives is cancelled (2026-12-04) | test |
| 4 | Every existing check still runs first and still wins: do-not-call, spam-likely tag, call gate (DND, opt-out tags), escalation, attempt cap, student, Explorer, hours, holiday, daily cap, blocked numbers | one test per check, shared agent selected, assert no write |
| 5 | A job is handed to GHL at most once even if the worker retries or two workers claim it (unique handoff record per job id; the write is skipped when a record exists) | concurrency/replay test |
| 6 | Not allowlisted contact while the allowlist is non-empty: goes to Synthflow | test |
| 7 | No request is sent for a contact that already has an outstanding shared-agent call, or a Voice AI call logged in GHL in the last 24 hours (any agent); the job is moved to the next legal window instead | test |
| 8 | A request is sent only inside both windows: contact-local 8 AM to 8 PM (existing) AND the workflow window (settings `shared_agent_active_start_hour` and `shared_agent_active_end_hour`, default 10 and 20 Central, confirmed against the GHL workflow screenshot of 2026-12-02) and only on days the agent is enabled (`shared_agent_active_days`, ISO numbers 0 = Monday, default all seven days, as the GHL workflow has them ticked); all three are on the Settings page | test |
| 9 | Off-shift rule: the availability note (spec/39) is placed in the script field; a person or team not listed available is never offered a transfer, a callback is booked instead | prompt-content test plus real call |
| 10 | Failed or unavailable transfer: a callback is booked in the call; if booking also fails the agent takes name and number, and Cora creates the "CALL BACK NOW" task (existing recovery) | after-call tests, real calls |
| 11 | After-call reader ingests each call once (key = GHL call id), tolerates results up to 36 hours late, and creates a finished-call record in the same form the existing processing and reports use, marked `dialer = shared_voice_agent` | replay and late-arrival tests |
| 12 | Attempt cap and daily cap count shared-agent calls (they read the finished-call records) | test |
| 13 | Stop request or wrong number heard on a call: Cora sets do-not-call and the GHL opt-out tag; no further request is ever sent for that person | test |
| 14 | Alerts follow existing rules: one alert per problem; a failed transfer with a callback booked never alerts; a handoff that produces no call result within 36 hours raises one alert | test |
| 15 | Switching the setting changes behaviour on the next job without a restart | test |

## 4. Constraint architecture
**Musts**
- Cora is the only requester; one dialer per call; decision recorded.
- All checks before the write, in Cora. The write is the call, so a write that passes no check is a real call.
- Facts and script are built from fixed templates filled with Cora's own data. No free text from outside Cora goes into the four fields.
- The facts contain only what the agent may say; the unique reference stays last and is never read aloud.
- Contact is found by id or exact phone or email, and must already exist in GHL; nothing is created.
- Secrets and phone numbers never printed or stored in new logs; handoff records hold contact id, job id and reference only.
- Idempotent and safe under several workers (CLAUDE.md concurrency rules).

**Must-nots**
- No change to the GHL workflow as the on/off control (Kes's decision).
- No call to a contact that fails any existing Cora check, on either dialer.
- No redial after a failed transfer (spec/39 rule stays).
- No import from the other repository. Cora gets its own adapter that follows the same contract (see 7, decision 2).

**Preferences**
- Reuse existing flags, audit log, alert and task code rather than parallel versions.
- Keep the shared-agent adapter small and pure enough to test without the network.

**Escalation (stop and tell Kes and Ali)**
- A call goes out that a check should have blocked.
- Two dialers call the same lead on the same day.
- A held call dials hours late and names someone who is off shift.
- Details are spoken to a wrong person or on a voicemail.
- The reference is read aloud.
- Any change to the approved checks, the attempt cap, or the opt-out tag list.

## 5. Decomposition (each piece testable alone)
| Chunk | Purpose | Depends on | Done when |
|---|---|---|---|
| C1 | `new_lead_dialer` setting, System Controls control, audit entry, safe fallback | none | criteria 1, 3, 15 |
| C2 | Cora-side GHL adapter: find contact, write four fields facts last, read back, handoff record (needs a table: schema change, approval first) | C1 | criteria 2, 5 |
| C3 | Routing at the dial step, after all checks; canary list | C1, C2 | criteria 1 to 4, 6 |
| C4 | Pre-request rules: windows, enabled days, one-call-per-day read of GHL logs | C3 | criteria 7, 8 |
| C5 | Templates for purpose, organization, script, facts, with the availability note and the callback rule | C3 | criteria 9, 10 (prompt content) |
| C6 | After-call reader: GHL conversation, notes, call log into the finished-call record | C2 | criteria 11, 12, 13 |
| C7 | Transfer and booking outcome reading, recovery task, alert wiring | C6 | criteria 10, 14 |
| C8 | Real-call verification and staged rollout (below) | all | checklist below |

**C1 status (2026-12-02):** built on branch `feat/shared-voice-agent-new-lead-calls`, NOT committed or deployed. `app/core/new_lead_dialer.py`, flag in `mode_flags.py`, validation and audit in `dashboard_v2.py` (the existing `POST /dashboard/mode`), the hold in `outbound_jobs.py`, a "New Lead Dialer" card on System Controls, `tests/unit/test_new_lead_dialer.py` (39). Covers criteria 1, 3 and 15 for the values `synthflow` and `off`; the shared-agent value arrives with C3.

**C2 status (2026-12-02):** built, NOT committed or deployed, and connected to nothing (C3 wires it). Table design approved by Kes 2026-12-02. `shared_voice_handoffs` (migration 0036, model `SharedVoiceHandoff`): unique per job id and per reference, no phone, email or name stored; optional `ghl_call_id` and `result_at` are for C6. `GHLClient.find_contact_exact` (exact phone or email through GHL's duplicate check). `app/services/shared_voice_handoff.py`: `hand_off_call` writes the four fields (facts last, reference line appended, format `SVC-<UTC stamp>-<6 hex>` kept because the GHL agent's prompt recognises it) and reads the value back. Rules built in: (1) refuses unless `shadow_mode_enabled` is false AND `ghl_writes_enabled` (the write is the call); (2) a row is claimed and committed BEFORE the write; (3) replay of a handed-off job never writes again, even if a newer call overwrote the facts; (4) a pending row younger than 120 seconds belongs to a live worker and is left alone; an older pending or failed row is reconciled by reading GHL for its reference and re-written, with the same reference, only if it is not there; (5) Cora's phone-shaped contact ids (`+1...`) are looked up by exact phone, a GHL id is used directly, and a phone that disagrees with the contact is refused; (6) a read-back that does not match is reported (`verified_written` false, code `readback_mismatch`) and is an escalation trigger for the caller; (7) only a short error code is stored, never response text. Tests: `tests/unit/test_shared_voice_handoff.py` (43). Migration checked on the local Postgres: upgrade, downgrade, upgrade. Not yet checked: the exact-match lookup against the real GHL account through Cora's client; a live write (none has been made).

**C3 status (2026-12-02):** built, NOT committed or deployed. `shared_voice_agent` is now selectable (the dashboard refuses it when `GHL_API_KEY` is not set); the canary list is editable on System Controls and validated (3 to 40 characters per entry, at most 200). At the dial step, after every existing check and the shadow-mode block, `choose_dialer` picks the dialer: Cold Lead and Inbound always Synthflow; New Lead to the shared agent only for a lead on the list. The job then calls `hand_off_call` (C2) and ends the job by outcome: handed off or already handed off = completed (a read-back mismatch also raises a critical exception); another worker holds it = released for 60 seconds; GHL writes not live = held 300 seconds, never Synthflow; refused (no contact, no phone, mismatch) = warning exception and failed job, no retry; GHL failure or crash = critical exception, failed job, re-raised so the queue retries (C2 reconciles). The call content is an INTERIM bare template (`app/core/shared_voice_content.py`, version `interim-c3`): it says only that this is a first call from the organization and that a team member will follow up, with no program, price or date. Real wording and the on-shift list are C5 and need Kes's approval before any canary call. Not yet done (later pieces): the daily cap and attempt cap do not count shared-agent calls until C6 creates call records; no calling-window or one-call-per-day pre-check (C4); transfers, bookings and the callback rule are not in the content (C5, C7). Tests: `tests/unit/test_new_lead_shared_agent_routing.py` (38) plus the updated C1 tests (48); three deliberate bugs were caught (list ignored, empty means everyone, no return after the handoff).

**C6 status (2026-12-02):** built, NOT committed or deployed; approved by Kes the same day. Findings that shaped it (read-only, Kes's test contact, metadata only): the GHL conversation holds only a "completed" call record (subType VOICE_AI, a duration, no transcript, no summary); the Voice AI call log, fetched per contact with the normal key, holds the transcript ("human:" / "bot:" lines, the same shape Cora already reads), summary, duration, agent id and `executedCallActions` (a list; shapes for transfers and bookings not yet seen); it matches the conversation record to within a second. GHL notes were not checked. The shared agent's id is `6b039903795bad597568a7ca` (inferred: the five documented shared-agent test calls carry it, the interview agent's call carries another); the reader accepts only that agent's logs once `GHL_SHARED_VOICE_AGENT_ID` is set (documented in `.env.example`; id CONFIRMED by Kes against the agent in GHL on 2026-12-02; NOT yet set in the server's `.env`, set it at deploy). Design: no global scheduler. Handing a call off schedules ONE reader job (`ingest_shared_voice_call`, in the same transaction that records the handoff; a replay of the dial job restores a lost one). The reader looks 3 minutes later, then at growing intervals (3, 5, 10, 15, 30, then hourly), for up to 36 hours (GHL held second calls 22 to 25 hours), then raises one warning `shared_voice_no_result`. It takes the EARLIEST call log after the field write that no other handoff owns, attaches its id to the handoff row (unique) and schedules Cora's normal `process_call_event` in the same transaction, with a Synthflow-shaped payload: contact id is Cora's lead id, campaign New Lead, agent label contains "NewLead", `dialer` = `shared_voice_agent`, raw GHL actions kept under `ghl_executed_call_actions` (not in Synthflow's `executed_actions`; C7). Status is a RULE (GHL does not say): a short person-side voicemail greeting = `voicemail` (existing voicemail path); nothing said by a person and 5 seconds or less = `no-answer`; otherwise `completed` (existing analysis path). Those rules are UNVERIFIED beyond 2 voicemail and 3 normal test calls; C8 re-checks them. A GHL read error is "look again", never "no call". Tests: `tests/unit/test_shared_voice_result.py` (55); seven deliberate bugs were caught (one needed an extra test). Not verified: a real call end to end through the worker, the real transcript for a no-answer or a carrier recording, and the existing pipeline beyond storing the call record (analysis, voicemail tiers, caps) with these payloads.

**C4 status (2026-12-02):** built, NOT committed or deployed. Pure rules in `app/core/shared_agent_schedule.py` (window and enabled days in Central time, daylight saving handled; unusable settings fall back to the NARROW default, never to always open); `app/services/shared_agent_preflight.py` runs in the dial job just before the handoff and can only HOLD, never cancel: (1) GHL window and days; (2) another handoff for the same lead outstanding or within 24 hours (database); (3) a Voice AI call to the contact in the last 24 hours by ANY agent (one GHL read; a read error holds the job for 10 minutes, it never sends). A held job is released to pending until the moment the rule allows (at least 60 seconds), re-runs every check when it comes back, and never expires (Kes, 2026-12-02). A replay of a job already handed off is never held (its own call must not block itself); a retry after a failed write skips the contact checks but keeps the window. The three window settings are on the Settings page ("GHL Shared Voice Agent - Calling Window") and are validated on save. Tests: `tests/unit/test_shared_agent_preflight.py` (66); seven deliberate bugs were caught. Window CONFIRMED by Kes's screenshot of the GHL workflow `Shared_Voice_Agent` Settings (2026-12-02): Time window "Specific time", 10:00 AM to 8:00 PM (Central, per Kes), all seven days ticked. DECIDED by Kes the same day: the voice agent itself runs 24/7, so the WORKFLOW window is the only GHL limit and decides whether a call is placed; the code default is therefore every day, 10 to 20 Central (an earlier draft defaulted to Mon to Fri because the agent's own enabled days had not been seen; that doubt is closed by Kes's statement, not by a Saturday test call, which C8 can still include). The Settings page changes the days and hours without code. Not verified: GHL's real behaviour for a request outside its window or for a second call in a day (the 22 to 25 hour hold was seen on 23 to 25 Nov), and whether a stored GHL call log can be missing for a call GHL has already placed.

**C5 status (2026-12-02):** built, NOT committed or deployed; Kes approved the wording and confirmed the facts the same day. The wording lives in `docs/shared-voice-agent-new-lead-prompt.md` (four `## name` sections and nothing else, so the file is exactly what the agent gets), read by `app/core/shared_voice_content.py` (version `c5-v1`; replaces the interim `interim-c3` text). Placeholders filled per call: `{{STAFF}}` (`app/core/shared_voice_staff.py`: every team's weekly shifts plus an `At call start` line; a person counts as on shift only with at least 15 minutes left; names and support shifts from the dashboard, the payments person from `ipbc_payment_assistants`; Admissions and IPBC/payments Mon to Fri 9 to 5 Central) and `{{NEXT_ORIENTATION}}`. Transfer rule on this agent (Kes): anyone on shift can take a live transfer or a callback; the Synthflow callback-only rules are unchanged. A broken file, an unfilled placeholder or a field over 3,900 characters raises a critical exception and nothing is sent. Tests: `tests/unit/test_shared_voice_content.py` (65); five deliberate bugs were caught. NOT verified: whether the GHL agent knows the current time during a call (its Timezone setting was not seen); how the wording behaves with the live GHL agent prompt; the real field length limit; the wording inside a built image (the file is copied by the Dockerfile's `docs/` line). The five transfer actions and the booking action are still untested (C7, C8).

**Booking action and calendars (2026-12-02):** Kes's screenshots of the agent's Appointment Booking Action: five calendars selected (Admissions - Schedule a Call, Taiwo - Schedule a Meeting, Balakrishna, Customer Support - Farhat, Balamurali Kasula: the same five ids Cora's callback booking holds); the intent text routes Admissions to program overview calls, Taiwo to IPBC or payment, the three support people to technical or account support; it collects email, phone, full name and notes; the scheduling-window part and the per-calendar trigger keywords were not shown. Kes states the agent's time zone is CST (Central). Free slots read the same day (read-only, Central): Rose 9:00 to 17:00 (matches); Taiwo includes a 17:00 start (past a 9-5 day); Balakrishna 03:30 to 11:30 (shift 04:30 to 12:30: one hour early); Farhat 12:00 to 20:00 (shift 14:00 to 22:00: two hours early); Balamurali weekdays 17:00 to 01:00 and Saturday from 08:00 (shift 18:00 to 02:00 and 09:00 to 01:00: one hour early). So the booking tool can book support callbacks when the person is off shift until those calendars are corrected in GHL (cause not verified). Also to verify: the agent's live prompt may still carry the locked rule 'never ask for email' (planned copy `agent_prompt.md`, live prompt not read), which would clash with the booking action collecting it.

**Calendars FIXED and verified (2026-12-03):** after Kes corrected the schedules in GHL, free slots read for 7 to 13 Dec (read-only, Central) match the shifts for all five: Rose 9:00 to 16:30 starts; Taiwo last start 16:00 (one-hour meetings, ends 17:00); Balakrishna 04:30 to 12:00; Farhat 14:00 to 21:30; Balamurali weekdays 18:00 to 23:00 and 00:00 to 01:30, Saturday 09:00 to 23:00 (the 23:30 slot is lost to the 23:55 end time). Schedules are in US/Central, so they follow daylight saving; the two staff in India set only their viewing time zone (Kes; not verified). The earlier mismatch note above is superseded.

**Fix (2026-12-03, DEPLOYED 12:59 PM Central): shared agent calls are judged on the lead's words only.** First real test calls: the agent's opening line ("You can say 'stop calling' at any time") made Cora label every connected call `do_not_call`. For calls tagged `dialer = shared_voice_agent`, `detect_intent(..., lead_words_only=True)` matches every wording pattern against the person's lines only (unlabelled lines continue the previous speaker, because GHL wraps one utterance over several lines). Synthflow calls are unchanged. Replayed on three real shared agent calls of that day: old rule `do_not_call` on all three; new rule `human_transfer_request`, `partial_engagement`, `partial_engagement`. Not changed: the AI analysis still reads the full transcript; GHL actions (booking, transfer) are still not read (C7). Tests: `tests/unit/test_shared_agent_optout.py` (22).

**C7 status (2026-12-03):** approved by Kes and DEPLOYED the same afternoon (commit 2a8b019, merge aff82f1; dialer on Synthflow). Read from real calls (read-only): each action has actionType, actionName, executedAt, actionId, actionParameters, triggerReceivedAt and NO success field; the contact's appointment list (`GET /contacts/{id}/appointments`) gives calendarId, startTime, dateAdded (no offset, Central), appointmentStatus, deleted. Rules (`app/core/shared_voice_actions.py`): (1) a booking counts only when a live appointment was created during the call (from 60 s before it to 15 min after it ends); cancelled, deleted, no-show do not count; an unreadable list is retried for 30 minutes, then treated as unverified. (2) A transfer is only "attempted": DECIDED by Kes, 2026-12-03, the staff member rung gets a task after EVERY attempt. (3) Intent order: stop request or wrong number (lead's words) > confirmed booking > transfer > unconfirmed booking > the lead's words. (4) No AI redial after a booking, a transfer, an unconfirmed booking, or a request for a person or a booking that went nowhere. (5) One task per call: transfer = "CHECK TRANSFER" to the person rung; unconfirmed booking or asked-with-no-transfer = "CALL BACK NOW". (6) The spec/50 email follow-up runs for shared agent calls only when a person was asked for and no transfer was tried (its wording says nobody was connected). (7) No transfer-failure alert for these calls (GHL cannot say a transfer failed); the 36-hour no-result alert is C6. A confirmed booking adds the `action_ghl_create_booking` entry the reports count; the call record also gets the dialled number and the contact's name. Criteria 10 and 14 are met in this adjusted form. Tests: `tests/unit/test_shared_agent_outcomes.py` (69); eight deliberate bugs were caught. NOT verified: a live call end to end; how GHL records a booking that fails; whether an appointment is always listed by the time the call log appears.

**C7 transfer notice (2026-12-03):** approved by Kes, DEPLOYED with C7. When a "CHECK TRANSFER" task is really created (not shadow), Cora emails the staff member who was rung (`app/services/shared_transfer_notice.py`, job `shared_transfer_notice`); completing the task is the confirmation. If the task is still open after 60 working minutes of that person's own shift (admissions and payments Mon-Fri 9-5 Central; support from `support_staff_roster`), ONE reminder goes out. A completed or removed task gets none. Sends are tried 3 times and task reads 6 times, then one warning `shared_transfer_notice_failed`. Nothing is sent while paused, in shadow mode or with GHL writes off. Holidays are not considered. Found while building (read-only, production): none of 4,963 `task_events` holds a GHL task id, because the id is read from the wrong level of the reply (inferred); the shared path reads both levels and falls back to the exact title; other calls are unchanged. `GHLClient.build_task_payload` does not send a task description, so staff see the task title and the email, not the description. Tests: `tests/unit/test_shared_transfer_notice.py` (31); seven deliberate bugs were caught. NOT verified: a real email or reminder end to end; the shape of GHL's reply to a new task.

First action inside C6 (DONE 2026-12-02 without placing a call): where GHL stores the transcript and summary was read from the existing history of Kes's test contact. The Voice AI call log holds them; the conversation holds only a status and a length; GHL notes were not checked. See the C6 status above. Still to see on a real call in C8: what the call log shows for a transfer, a booking and a no-answer.

## 6. Rollout and real-call verification
1. Shadow: existing shadow mode; no write, only the record of what would have been sent.
2. Canary: allowlist of Kes's and Ali's test contacts. Real calls, answered by staff: one per transfer line (admissions, payments, each support line), one booking, one request for an off-shift person (callback booked), one failed transfer (callback booked), voicemail, wrong person, stop request, one Saturday if Saturday is to be used.
3. Small live trial: allowlist grows to a named group of real New Leads; read results daily.
4. All New Lead: allowlist emptied. Rollback at any step: set `new_lead_dialer` to `synthflow` (or `off`).

Before step 3, Ali must confirm whether his human-approval-hold and content-scan requirement (his message of 2026-11-25, written for his enterprise agents) applies when Cora, using fixed templates, is the caller.

Until step 4 completes, no one but the Cora request path may write the four call fields on a real lead.

## 7. Decisions and open items
1. **Held `off` jobs:** expiry after 24 hours? (Kes; recommended yes.)
2. **Adapter:** Cora's own adapter following the reference caller's contract (recommended), or call into Ali's TypeScript port when it exists (Ali).
3. **Ali:** does the approval-hold and content-scan requirement apply here?
4. **Unverified until real calls:** where GHL stores the transcript and summary; how a failed transfer shows in what Cora can read; whether the agent can see the current time (matters for held calls and the availability note); whether the five transfer actions and the booking action work and what numbers and calendar they use; the maximum length of the script and facts fields (assumed 4,000 characters); whether the workflow window really is 10 AM to 8 PM Central and when it was set; whether Voice AI honours Call DND (Cora checks it first regardless).
5. **Live support roster values** (`transfer_callback_only_teams`, `transfer_live_people`, `support_staff_roster`) were not read; code defaults are admissions and support callback-only, live people Balamurali and Balakrishna. Confirm in System Controls.
6. **Opening line and wrong-person hang-up** wording in the GHL agent are not final (Ali asked to approve the Hangup prompt).

## 8. Cost (estimate, not a quote)
Volume: 305 New Lead calls in 30 days at 2026-10-24 (spec/39 query); today's figure and the average length were not pulled. Illustration at 2 minutes a call: about 610 minutes a month.

| | GHL Voice AI | Synthflow |
|---|---|---|
| Per minute, all in | about $0.08 to $0.13 (Kes's earlier notes: up to $0.215) | about $0.08 to $0.16 |
| About 610 minutes a month | about $50 to $80 (up to $130) | about $50 to $100 |

Sources: web search on 2026-12-01 (GHL help centre pricing article and third-party guides; Synthflow docs and third-party guides). They disagree, and Cora's actual Synthflow rate is not in our records (spec/54). At New Lead volume, cost is not the deciding factor. Replace this table with real figures from the invoices and a call-minutes query before anyone relies on it.

## 9. Evals
Minimum set before C8: for each of criteria 2, 3, 4, 5, 9, 10, 11 at least one passing case and one negative case (a check blocks, the switch is off, a duplicate handoff, a late result, a failed transfer with and without a booked callback). Regression: the existing suites for outbound jobs, campaigns, attempt cap, transfer recovery and staff availability must still pass unchanged.

**CORRECTION 2026-12-04 (Kes): no "free" in the call wording.** Five content alerts on 12-04 were real: the agent said "free" because Cora's own wording (call steps and facts, New Lead and Cold Lead) said "the free Explorer plan" and "(free start)". "Free" is banned (TWC advertising rule, same as texts and emails). Wording v2 (`c5-v2`, `cold-v2`) removes the word everywhere except inside the web address training.colaberry.com/start-free, which stays. A test blocks "free" outside the address. The voice audit exempts the spoken address (spec/35 addendum 2026-12-04).

## 10. Cold Lead switch (added 2026-12-03, Kes)

Kes: calls are needed for the Cold Lead campaign, and each campaign must be switchable to GHL separately. Sections 1-9 were written for New Lead; this section extends the same mechanism to Cold Lead. Inbound stays on Synthflow.

- Settings: `cold_lead_dialer` (`synthflow` default, `shared_voice_agent`, `off`) and `cold_lead_shared_agent_allowlist`. Same rules as the New Lead pair; each campaign reads only its own. An empty Cold Lead list means nobody (`COLD_ALLOWLIST_EMPTY_MEANS_EVERYONE = False`).
- `off` holds Cold Lead jobs (never expires). The older `cold_lead_campaign_paused` switch also still holds them.
- All pre-call checks, shadow mode, the GHL window, the one-call-per-person-per-day cap, the after-call reader, bookings, transfers and the staff notice apply unchanged.
- Wording: `docs/shared-voice-agent-cold-lead-prompt.md` (version `cold-v1`), same facts as New Lead. Approved by Kes 2026-12-03 for release.
- Calls are recorded under the Cold Lead agent label.
- A cold lead who re-engages and is moved to the New Lead campaign then follows the New Lead switch.

Acceptance: with the Cold Lead switch on GHL and one number on its list, only that cold lead is handed to GHL, with the cold wording; New Lead is unaffected, and the reverse. Tests: `tests/unit/test_cold_lead_shared_agent.py`.

**Change 2026-12-03 evening (Kes: "No test list. Go to production with cold leads via GHL"):** `COLD_ALLOWLIST_EMPTY_MEANS_EVERYONE = True`. With the Cold Lead switch on GHL and an empty list, every Cold Lead goes to the shared agent; a non-empty list limits it to those leads. This replaces the "empty means nobody" line above for Cold Lead only. New Lead is unchanged. Rollback: set the Cold Lead switch to Synthflow (no deploy needed). Not verified before release: any Cold Lead call through GHL; voicemail handling at volume; phone-number match for the one-call-per-day cap.

**Voicemail rule for shared agent calls (2026-12-03, Kes):** the agent hangs up on voicemail. A call counts as voicemail when the person's side is a voicemail greeting or another machine message (network "please try your call", screener "will try to connect you", a greeting that only reads a number out, a phone's call screener saying the person is or is not available), or when only the agent spoke and the call lasted 25 seconds or less. Any other reply from a person, however short, stays a completed call. No transcript at all stays no-answer. Synthflow calls are not affected. Code: `app/core/shared_voice_result.py` `classify_call`.

## Correction 2026-12-04: a screened call is voicemail only when nobody comes on

Found live: a call screener put the real person on, who talked for two minutes and said they were not interested. The
2026-12-03 screener rule read the whole call as voicemail, so intent detection never ran and follow-ups were queued.

Rules (`app/core/shared_voice_result.py`):
- Call-screener wording present: voicemail only if EVERY sentence on the person's side is screener wording, voicemail
  wording or screener filler ("please stay on the line", "thanks, <name>", "I'm sorry", "goodbye"). Any other sentence
  means a person came on: completed, and normal call analysis (including "not interested") runs. When in doubt: completed.
- "Trying to reach is not available" is screener wording. An automated payment line is voicemail only when it is the last
  sentence heard.
- Acceptance: tests in `tests/unit/test_shared_voice_result.py` (screener only; screener then a person; screener then
  "stop calling"; a person quoting screener-like words).

Open: GHL controls the actual dial time of a handed-over call. On 2026-12-04 three calls handed over the evening before
were placed 7:25-8:03 AM Central. Cora stays on GHL (Kes, 2026-12-04); Kes aligned the agent and workflow time windows
to 10 AM-8 PM Central. Watch whether GHL keeps to them.
