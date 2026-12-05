# Spec 32 — Wrong Date Monitor (next class start / next open house)

| Area | Status (as of 2026-10-01) |
|---|---|
| `next_open_house_date` setting (Settings page, Streamlit, AI prompts) | **LIVE** |
| Detector `app/core/wrong_date_guard.py` + scanner/alert/incidents `app/services/wrong_date_monitor.py` | **LIVE** (migration 0024) |
| Dashboard tile + page `/wrong-dates`, 24h open/closed metrics, bulk dismiss | **LIVE** |
| Date auto-expiry + free-signup fallback (`app/services/date_expiry.py`, `app/core/schedule_context.py`) | **LIVE** |
| Correction by **email** (send one / send to all), safeguards, pacing, daily cap | **LIVE** (migration 0025). 219 incidents / 137 leads reopened, **0 sent yet** — awaiting Kes's click |
| Correction by **SMS** | **BUILT, switched OFF** (`sms_corrections_enabled`). SMS channel verified working end-to-end 2026-10-01 |
| Test send to the operator's own contact (email + SMS) | **LIVE** (needs `correction_test_contacts`, set in prod DB) |

## Problem statement
Leads were told the wrong next-class-start / next-open-house date (stale dashboard value, or an AI-invented date — the prompts had no open-house date before this spec). Kes needs: (1) an email the moment it happens, (2) a dashboard tile listing affected leads with 24h metrics, (3) a safe one-click correction, (4) past dates never told again — once a date passes the setting clears and leads are invited to start free at `https://training.colaberry.com/start-free`.

Source of truth is **dashboard Settings** (`app_config.next_class_start`, `next_open_house_date`) — nothing is hard-coded. As of 2026-10-01: class start November 12, 2026; open house October 29, 2026.

## Detection
- Every 60 s metrics cycle (`alerting.evaluate_alerts`) → `scan_wrong_dates`: scans `outbound_messages` (sms + email, status not shadow/failed) from the last 24 h with no incident yet. One `wrong_date_incidents` row per message (UNIQUE `outbound_message_id`, idempotent under retries / concurrent workers), one alert email (`wrong_date_message`) per incident, max 25 new incidents per cycle, one aggregate `alert_events` row while any incident is open.
- Each date in subject+body is classified by the **nearest keyword in its sentence**: class (class, cohort, program starts…), open house (open house, info session, RSVP, webinar, Eventbrite), appointment (call you, appointment, scheduled, follow up…), else other. Only class / open-house dates are compared; **appointment dates are never flagged**. Tie → class/open house wins.
- No year in the message → match on month+day; with a year, the year must match. Formats: `Oct 29`, `October 29th, 2026`, `29 October`, `10/29`, `10/29/2026`.
- Configured value: real date → compare; free text ("Q3 2026") → check disabled; **blank = nothing scheduled** → any dated class/open-house mention is wrong, but only for messages sent *after* the setting was cleared (earlier ones were correct when sent).

**AI check before an incident is raised (added 2026-10-14, Kes):** the rule engine decides which event a date belongs to from the nearest words, so a sentence naming both events ("an Open House on October 29, where you can join the next session starting November 12") was filed as a wrong Open House date and raised an alert (a real false alarm, 2026-10-14 17:16 CDT; nothing was wrong). Instead of adding wording rules, `app/services/date_judge.py` asks the LLM, after the rule engine flags a message, to read the whole message and say `correct` / `wrong` / `unclear` against the configured dates. `scan_wrong_dates` suppresses the alert ONLY when both votes say `correct`: the incident is still recorded, already `dismissed` with `resolved_by = 'auto: AI date check'` (visible under the dismissed filter, no email, no correction offered, not counted as new). `wrong`, `unclear`, a split, an error, more than `AI_CHECKS_PER_SCAN` (10) flagged messages in one 60 s scan, or `app_config.date_llm_enabled=false` all raise the incident exactly as before. Evaluated on the real model, 8 runs per case: the false-alarm email, both-events-in-order/reversed/SMS messages were `correct` 8/8; every wrong-date message (open house given the class date, class given the open-house date, stale July 16, both swapped, one date off by a week, a stale extra date, a date given when nothing is scheduled, and the 3 real logged incidents) was NEVER `correct` (0/8). It leans toward alerting: a correct date the engine wrongly flagged can still stay open. Not covered: the PRE-send SMS gate (`sms_gate`) still uses the rule engine alone, so it can still block or redraft a correct message that names both events.

## Date auto-expiry + free-signup fallback
- Each cycle `expire_past_dates` sets `next_class_start` / `next_open_house_date` to `""` the day AFTER the date (in `default_timezone`, America/Chicago). Conditional UPDATE (an operator's newer value is never overwritten), audited (`config_expired`), one email (`date_setting_expired`). **Year-less values ("Oct 29") are never auto-cleared — always type the year.**
- "Unset" = blank or upcoming/tbd/tba/none/n-a/null (not free text like "Q3 2026").
- Prompts get `{schedule_block}`: both set → dates + RSVP; any unset → a SCHEDULE OVERRIDE (never write a date for it, ignore guidelines asking for it, invite the lead to start free at `https://training.colaberry.com/start-free`; RSVP link withheld when the open house is unset). Override the address with `free_signup_url`.

## How corrections are delivered (verified against live GHL, 2026-10-01)
- Cora's follow-ups — **including the ones Cora records as "SMS"** — reach leads as outbound **emails** through GHL workflow **"AI Agent - Send Email"**: trigger *Support Issue Ticket #2 has changed*, 5 s wait, then the email. Evidence: GHL conversations for 6 leads show only TYPE_EMAIL from Cora; a recorded SMS text arrived as an email a minute later. **Mapping (corrected in GHL 2026-10-01):** Subject = `{{contact.support_issue_ticket_2}}`, Body = `{{contact.message}}`, From Name = `Colaberry Admissions Team` (or default). Before that fix the two were SWAPPED (subject = the whole message, body = only the short subject) — the engine itself always wrote them correctly (Ticket #2 = subject, Message = body; verifiable in `scheduled_jobs.payload_json` of `update_ghl_after_vm_message`).
- GHL workflow **"AI Agent - Send SMS"**: trigger *Contact Changed → Support issue Ticket #4 has changed*, 5 s wait, SMS body = `{{contact.support_issue_ticket_4}}`. Do NOT confuse with the NUMERICAL field "Support Ticket #4" (nothing uses it). It never matched for a month because the trigger watched the wrong field; fixed in GHL 2026-10-01 and re-verified (API write → SMS in 6 s).
- **Correction writes (one update):** email → Ticket #2 = short SUBJECT (originates from the engine: `app_config correction_email_subject`, default "Correction: our class and Open House dates") **and** Message = HTML BODY (`build_correction_email`); sms → Ticket #4 = text. New text differs from the lead's previous value (that is what makes "has changed" fire); identical text sent twice changes nothing, so GHL cannot double-send it. If the workflow's Subject/Body mapping is ever changed again the correction format breaks — re-run the tile's "Send test email to me" after any GHL change.
- **If someone edits a workflow trigger/field, corrections silently stop.** Use "Send test email/SMS to me" on the tile after any GHL workflow change.

## Correction flow and safeguards (per lead, nothing written until all pass)
0. SMS only: off unless `sms_corrections_enabled` (HTTP 403 / `ChannelDisabled`).
1. Shadow mode / GHL writes off → nothing sent, incident stays open.
2. **BLOCK** (incident dismissed as `auto-skip: <reason>`, never retried): Cora `lead_state` do_not_call / invalid / closed / sales outcome not_interested or wrong_number; SMS-only: inbound STOP/UNSUBSCRIBE/etc.; GHL contact: `dnd` (all channels), `dndSettings.<channel>` active/permanent (Email DND blocks email only; SMS DND blocks SMS only), opt-out tag (DND, unsubscribed, do not text/contact, opted out…), **no email address / no phone**.
3. **HOLD** (stays open): lead replied (a person follows up); outside the lead's campaign window (New Lead / Cold Lead hours+days from Settings; unknown campaign must satisfy both) in the lead's timezone; SMS additionally needs the TCPA floor 08:00–21:00 (email does not).
4. **Fail closed:** a GHL contact that cannot be read is not contacted (counted failed, stays open).
5. Atomic claim `open → corrected` before the write (no double-send on double-click), rolled back if the write fails; sibling incidents of the same lead close with it (one message per lead). Logged to `outbound_messages` + `audit_log`.
- **Pacing/caps (real sends only):** email 3 s between sends, 100 distinct leads per rolling 24 h; SMS 5 s, 300. 10 sends AND an 18 s wall-clock budget per HTTP request (`BULK_TIME_BUDGET_SECONDS`; the Next.js rewrite proxy drops requests open > ~30 s and the browser then shows "Internal Server Error" while the API keeps working) — the tile loops until `remaining` is 0, stopping only when a pass makes no progress (nothing sent, failed or skipped), on repeated failures, or at the daily cap; 3 consecutive failures stop a run.
- **Text:** built from CURRENT Settings. Email: dates + full RSVP link + free-signup address, no STOP line (GHL adds the unsubscribe footer). SMS: no long third-party links (carrier filtering), free-signup address, ends with the STOP line. Nothing scheduled → "we don't have a class or Open House scheduled right now…".

## Operator actions (tile `/wrong-dates`, all `POST /dashboard/actions/…`)
`send-date-correction {incident_id, channel=email}` · `send-date-correction-all {channel=email}` · `send-test-correction {channel}` · `dismiss-wrong-date` · `dismiss-wrong-dates-bulk` (open incidents sent before the date settings were last saved). `GET /dashboard/wrong-dates` returns incidents, `stats` (open, closed_24h, corrected_24h, dismissed_24h, new_24h), previews, `sms_enabled`, `test_available`, email cap/usage.
**Test send:** only to a contact whose exact email is in `correction_test_contacts`, exactly one GHL match, DND respected, labelled `TEST [time] - please ignore`, no incident or counter touched, audited. Works for SMS even while SMS corrections are off.

## Configuration (`app_config`, editable without a deploy)
| Key | Default | Meaning |
|---|---|---|
| `next_class_start`, `next_open_house_date`, `live_open_house_link` | — | Settings page |
| `free_signup_url` | `https://training.colaberry.com/start-free` | fallback invitation |
| `correction_email_subject` | `Correction: our class and Open House dates` | subject of the correction email (written to Ticket #2) |
| `sms_corrections_enabled` | `false` | allow SMS corrections |
| `correction_test_contacts` | empty (feature off) | comma-separated allowed test emails |
| `correction_email_delay_seconds` / `correction_email_daily_cap` | 3 / 100 | email pacing / cap |
| `correction_send_delay_seconds` / `correction_daily_cap` | 5 / 300 | SMS pacing / cap |

## Migrations
- **0024** `wrong_date_incidents` + seed `next_open_house_date`.
- **0025** `sms_triggered_at`, `email_triggered_at`, `correction_channel`; reopened every incident that had been marked "corrected" by the first (Message-field-only) version, because nothing was ever delivered.

## Tests / evals
`tests/unit/test_wrong_date_guard.py`, `test_schedule_context.py`, `test_sms_eligibility.py` (pure, always run) and the DB-backed `test_wrong_date_monitor.py`, `test_wrong_date_bulk.py`, `test_wrong_date_safeguards.py`, `test_wrong_date_channels.py`, `test_date_expiry.py` (opt-in: `WRONG_DATE_TEST_DATABASE_URL=… pytest …`, throwaway Postgres only). Covers: detection incl. appointment dates, blank/expired semantics, channel gating, per-channel ledgers/caps, DND/STOP/no-address blocks, replied/window holds, TCPA vs email windows, pacing only between real sends, fail-closed, claim/rollback, test-send allow-list, routes.

## Known limits / open items
- Only messages in `outbound_messages` are checked. GHL-native automations (e.g. the "Exciting news! Colaberry's Forward Deployed AI Engineer Accelerator…" SMS) are invisible to this monitor.
- First correction run (86 emails, 2026-10-01) went out under the swapped workflow: subject AND body both carried the full correction text (dates correct, subject long). Not re-sent. Regular Cora follow-ups were affected by the same swap until the GHL fix.
- `Mark as Lead` does not resolve to a GHL field id (label mismatch) — pre-existing, separate.
- Classification is keyword-heuristic; a false positive costs one Dismiss click.
- Year-less configured dates are never auto-cleared.

## Open House reminder and missing-date alert (2026-11-10)
- Dates come from `app/core/orientation.py::OPEN_HOUSES` (Nov 19, Dec 3, Dec 17, 2026). To add one, edit that list and deploy.
- One day after each Open House date, from 9 AM Central (sent late only if missed, up to 7 days), Cora emails `alert_email_to` only (Jackie removed at Kes's request, 2026-12-05; the same goes for the "no clear Open House date" alert): set up the next Eventbrite page, put the RSVP link and the next date in dashboard Settings, and remove the passed date from the hand-edited agents/prompts. If no later date exists, the email says so.
- Alert `open_house_date_missing` (warning, to the same people): once a day from 9 AM Central while the Settings "next Open House date" is blank, not a full date, or passed, or while no date is ahead in the list. It starts the day after the reminder (the reminder covers the blank setting on day one).
- Idempotent: one `app_config` row per send (`open_house_reminder:<date>`, `open_house_missing:<day>`). Send failures are never silent: these two emails use `raise_on_failure=True` on the shared mail helper; a failed send is retried each cycle (5 tries), one recipient at a time if the group send fails, and if every try fails or only some recipients got it, Kes gets a dashboard exception (`open_house_email_failed`) plus an email naming who missed it.
- Code: `app/core/open_house_reminder.py`, `app/services/open_house_reminder.py`, wired in `alerting.py`; tests `tests/unit/test_open_house_reminder.py`.

## 2026-11-16 false alarm: Open House date next to the word "classes"
- Cause: "...next Open House to learn more about the live classes on November 19, 2026" - the nearest-keyword rule took the
  Open House date for a class start; with no class scheduled it alerted. The AI check did not clear it.
- Fix: the rule engine now keeps a date as an Open House date when an Open House keyword comes first and only a bare
  "class/classes" (no start/begin/cohort/kick-off/launch word) sits between it and the date. The AI judge prompt gained
  no-class-scheduled examples, and every verdict plus the model's reasons is now logged (`date_judge: verdict=...`).
- Regression tests: tests/unit/test_wrong_date_guard.py (REAL_NOV16_EMAIL and the three must-still-flag cases).

## Addendum 2026-11-20: Open House rolls forward; the monitor judges by send day

**What happened.** The Open House date (November 19) was cleared automatically at 12:00:52 AM Central on Nov 20 and re-set to December 3 by hand at 7:57 AM. At 7:58 the monitor flagged 32 emails that had been sent on Nov 19 naming Nov 19. They were correct when sent: the monitor judged every unchecked message of the last 24 hours against the CURRENT setting and only protected messages sent before a date was CLEARED, not before it was CHANGED. 13 leads then got an unneeded "correction" email.

**Decisions (Kes, 2026-11-20).**
1. Open House dates are generated from Ali's standing rule (1st and 3rd Thursday, 6:30 PM Central) from December 2026 through 2027 (`app/core/orientation.py`: `rule_open_houses`, `OPEN_HOUSES`; `CANCELLED_OPEN_HOUSES` drops one). After 2027 the list ends and the setting clears as before. Orientation already rolls by rule (first Monday) and is not a dashboard setting.
2. `expire_past_dates` ROLLS `next_open_house_date` to the next scheduled date instead of clearing it, and CLEARS `live_open_house_link` (one Eventbrite page per event; the old page is dead). Audit action `config_rolled`. Class start is still cleared.
3. An email (`open_house_date_rolled`) goes to Kes (alert_email_to) and Ali on every roll (Jackie removed at Kes's request, 2026-12-05): set the new Eventbrite link in Settings; tell Kes if the event is cancelled or moved.
4. Date set but link empty: prompts say the RSVP link will be sent and forbid writing any link (`build_schedule_block`).
5. The monitor (`_open_house_expectation`): a message sent BEFORE the setting last changed is judged against the Open House that was next on its send day. Messages sent after the change are judged against the setting as before. Real mistakes (naming a past event, skipping ahead) are still flagged.
6. The "date cleared" staff email says "$0 (no card needed)", never the word free.

**Not done.** Not enforced: a message sent after 6:30 PM on the day of the event still counts that day's event as "next" (8 such emails on Nov 19). Eventbrite API lookup of the next event's link is a possible later step (needs an Eventbrite token, unverified for our account).

**Tests.** `tests/unit/test_open_house_roll.py` (pure logic), `test_orientation.py`, `test_open_house_reminder.py`, and DB-backed roll cases in `test_date_expiry.py` (skipped unless WRONG_DATE_TEST_DATABASE_URL is set).
