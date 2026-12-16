# Spec 59 - Admissions call & appointment report (weekly executive report)

Status: built on branch `feat/admissions-call-report` (2026-12-16). Not deployed.

## Problem
Taiwo (Admissions) builds the weekly management report by hand from GHL screenshots. GHL counts a voicemail pickup as
"answered", has no left-voicemail / mailbox-full outcome, and shows no staff notes. Kes approved (2026-12-16) a dashboard
tile with: call volume, true call outcomes, connect and answer rates, failed calls, appointments, detail tables, and PDF
and CSV downloads. Kes added: where GHL does not record an outcome, take it from the comment the staff member writes in
the GHL conversation after the call ("LVM.", "MBF.", "Connected call..."). Where something truly cannot be had, say so.

Out of scope (first build): lead source (Enterprise vs direct; Enterprise leads stopped arriving in GHL on ~Dec 6, being
asked of Ali), the AI class / Explorer phase 2, scheduled email of the report.

## Sources (all verified 2026-12-16)
- Calls: `staff_call_quality` (every GHL call, inbound and outbound, the AI voice agent's and staff's), filled by the
  staff call scan (spec/23) every 15 minutes. New columns (migration 0038): `ghl_call_status` (GHL's own status:
  completed / busy / no-answer / failed / canceled / voicemail), `ghl_sub_type` (`VOICE_AI` = the AI voice agent),
  `staff_note`, `staff_note_at`, `staff_note_user_id`.
- Staff comments: GHL conversation messages of type `TYPE_INTERNAL_COMMENT` written by a staff user (the same text is
  mirrored as a contact note). A comment is linked to the latest call by the same staff user in the same conversation
  that started at most 2 minutes after the comment and at most 30 minutes before it (sample of 64 on 2026-12-16: all
  matched, 95% within 6 minutes, max 21). Several comments on one call are joined. Cora's own comments (no user) are
  ignored.
- "Did a live person answer": `answered_by_human` (spec/49 transcript judge, outbound calls with a transcript).
- Appointments: read live from GHL (`/calendars/events` per calendar, `/calendars/appointments/{id}/notes`), cached 5
  minutes. Advisor update = the appointment's notes, else the assigned advisor's first comment on that contact within 48
  hours after the start.
- Appointment scope (Kes 2026-12-16): by default the Admissions calendars (name contains "Admissions", or Taiwo's
  calendar): "Admissions - Schedule a Call", "Aleem - Call with an Admissions Advisor", "Taiwo - Schedule a Meeting".
  Bookings can land on any calendar, so the filter also offers "All calendars" and each single calendar.
- Staff names: the staff directory (`callback_followup.DEFAULT_STAFF`); GHL's user list is not readable with our key.

## Call outcome (one per call, first rule that applies)
Inbound: `answered` when GHL status is completed and the call lasted at least 20 s, else `missed`. Answered by staff
when a staff user is on the call, else by the AI agent.

Outbound:
1. GHL status busy -> `busy`; no-answer or canceled -> `no_answer`; failed -> `failed` (GHL's record is a fact).
2. Staff comment outcome when it names one: failed, connected, MBF, voicemail not set up, LVM, busy, no answer.
3. Live-person judge: yes -> `connected`; no -> `voicemail` (AI calls: the AI does not record whether a message was left
   or the box was full, so these stay "voicemail, type not recorded").
4. AI agent calls: Cora's own record of the call (`call_events.status`, set from the transcript): completed ->
   `connected` (the person said something that is not a machine), voicemail -> `voicemail`, no-answer / busy / failed
   as named. Matched exactly for unanswered calls (Cora's call id holds GHL's message id) and otherwise by the same GHL
   contact starting within 2 minutes (real-data check 2026-12-16: the two records differ by under a second).
5. Completed under 20 s with nothing above -> `short_unclear`. Anything else -> `unknown`.
Each call also carries `outcome_source`: ghl / comment / judge / cora / none.

Comment wording (case-insensitive, HTML stripped): failed = "failed to connect", "call failed", "not in service",
"disconnected", "invalid number", "wrong number"; connected = "connected call", "connected with", "spoke to/with",
"talked to/with"; MBF = "MBF", "mailbox full", "mailbox is full", "box is full", "VM full"; voicemail not set up = "MB not
set up", "VM not set up", "voicemail not set up", "no voicemail", "mailbox not set up"; LVM = "LVM", "LV", "left voicemail",
"left a voicemail", "left a message", "left VM"; busy = "busy"; no answer = "no answer", "didn't answer", "did not
answer", "rings but".

Comment disposition: `enrolled` ("enrolled", "registered and paid", "paid"), `not_interested` ("not interested", "do not
call", "DNC", "not a lead"), `follow_up` ("follow up", "follow-up", "call back", "callback", "reschedule", "send info",
"more info", "interested"), `unsure` ("unsure", "not sure", "think about", "undecided", "maybe"); else none. Not
interested is added to Taiwo's three because staff write it often.

Failure reason (failed calls): from the comment when it says so (disconnected / not in service, invalid or wrong number,
blocked or spam, do-not-call), else "not recorded by GHL". GHL's call record carries no carrier or status code.

## Periods
Central time. Day; Week = Wednesday through Tuesday (Taiwo's Wednesday-to-Wednesday report); Month; Year; custom range.
Every KPI shows the previous equal period and the change.

## Real-data check (read-only, week Wed 2026-12-09 to Tue 2026-12-15, before deploy)
1,695 calls placed (1,383 AI, 312 staff), 98 received. Rose's comments were linked to 276 of 312 staff calls and gave
the outcome for 245 (164 LVM, 23 MBF, 13 voicemail not set up, 38 connected); GHL's own status gave the rest. Without
Cora's own AI call record, 895 AI calls (53%) were "under 20 s, unclear"; rule 4 was added for that. Failed calls: 100,
96 with no reason recorded anywhere (GHL gives none; comments rarely say). Appointments that week: 4 booked, 3 held;
none of the appointments read had GHL appointment notes.

## Report (GET /dashboard/admissions-report)
Filters: start, end (dates), direction, who (ai / staff / a staff key), outcome, caller (first / returning),
disposition. KPIs: calls placed, calls received (per day), first-time callers and their answered/missed split, AI vs
staff share, connect rate (connected / outbound), inbound answer rate (answered by staff / inbound), first-time caller
answer rate, voicemail reach ((LVM + MBF + not set up + voicemail) / outbound), outcome counts and %, calls per day by
direction and by AI/staff, failed calls (reason, later attempts, last attempt, latest outcome, recovered), comment
dispositions. Appointments: booked in period (dateAdded) and held in period (startTime); scheduled, showed, no-show,
confirmed, cancelled, rescheduled (status "invalid" in GHL is shown as such), future appointments with their dates, show
rate = showed / (showed + no-show), outbound calls per booked appointment. Detail tables: calls (with comment) and
appointments (with advisor update).

First-time caller = an inbound call from a contact with no earlier inbound call on record (records start when the scan
began, 2026-08). Downloads: GET /dashboard/admissions-report/calls.csv and /appointments.csv (same filters); PDF = the
report page printed by the browser ("Download PDF" button, print layout).

## Must / Must-not
- Must: one outcome per call with its source; never count a voicemail as connected; show "not recorded" rather than
  guess; CSV of exactly the rows behind the numbers.
- Must not: write to GHL; call any AI model (all parsing is fixed rules).
- Viewers (spec/58) may read the report (Taiwo). Lead names and comments are visible only to signed-in people.

## Tests
`tests/unit/test_admissions_report.py`: comment wording (each outcome and disposition, negatives, HTML), comment-to-call
linking (window, same user, nearest call, joined comments, Cora comments ignored), outcome rules (GHL beats comment,
comment beats judge, AI voicemail, inbound), week boundaries (Wednesday start, Central), KPIs and previous period,
failed-call follow-up, appointment KPIs (booked vs held, show rate), CSV columns, the route and the viewer allow-list.
