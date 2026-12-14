# Spec 49 — Explorer Call Queue Tagging (accelerator ranking -> GHL tags, drain on connected call)

| Area | Status |
|---|---|
| Spec | **Decisions locked 2026-11-04** (see below). Build starts next session on branch `feat/explorer-call-queue-tagging`. |
| Live feed from the accelerator | **BLOCKED on Ali.** `GET /api/admin/explorer-growth/outreach` needs a signed admin session JWT (4 h expiry); no static token can work. Ali will add a service-token read under `/api/v1/`. Build against a fixture until then. |
| GHL tag-remove | **Does not exist** in `GHLClient`. To be added (step 2). |
| Which GHL sub-accounts the queue's contacts live in, and where Rose's Smart List sits | **OPEN — asked of Ali.** `GHLClient` is bound to one location (`ghl_location_id`). |
| Test contacts | 5 fake contacts in Cora's own location, no phone, no email, tagged `ent-test-delete`. Kes deletes them by hand afterwards. |

---

## Decisions locked (Kes, 2026-11-03/04)

1. **Tags drive the queue** (as Ali specified: stage and score band tags, `ent-priority-call` for the Smart List). **Plus one GHL column (custom field), Score (number)**, created by Kes in Cora's location. GHL Smart Lists sort by field values (confirmed from the GHL contacts screen), and a tag can only carry a band, so the exact score goes in the column and Rose sorts by it. **Stage stays a tag only** (`ent-stage-*`); Rose filters on it in her Smart List. The job writes the Score column on every run, only when the value changed. The field exists in Cora's location (verified read-only 2026-11-04): name `Score`, key `contact.score`, type NUMERICAL, id `UYv8i2BnHkLOJyhc08mR`. (A separate, older `Lifecycle Stage` text field, key `contact.lifecycle_stage`, also exists; it is not used here.) This goes beyond Ali's prompt, so he is told before it ships; if he objects, drop the column and keep the tags (nothing else depends on it). *(Updated 2026-11-04.)*
2. **The job runs nightly.** One run per day.
3. **Stage and Score are null** on every existing contact until the job writes the tags. The score shown to Rose is the band (`ent-score-high/mid/low`), not the number.
4. **No answer keeps the contact on the list.** Only `call_connected = true` after the tag write removes `ent-priority-call`.
5. **Test setup:** 5 fake contacts (`fake_one`..`fake_five`) in Cora's own GHL location, no phone, no email, real `ent-` tags plus `ent-test-delete`. Kes deletes them by hand. Rose is told to ignore them.
6. **Connected-call test:** fake database record first (local database, production call records untouched). Then, only if Kes has checked GHL Automations for anything firing on a new contact or `ent-` tag, a real call from Kes's phone to `fake_five` from the GHL dialer. Confirm the call lands in `staff_call_quality` before relying on it.
7. **Writes to production GHL are approved** for those 5 test contacts only (add/remove tags, create the contacts). Dry run is still the default. No PR without Kes's explicit go-ahead.
8. **Rose's Smart List is a saved filter, not a separate list.** Contacts always stay in GHL; they appear on or drop off Rose's list only because the filter (tag `ent-priority-call`, and/or column values if fields are added later) matches or stops matching. The job therefore never deletes or moves contacts, it only adds and removes tags. Everything else about the list is to be decided later or clarified by Ali.
9. **Demo:** an interactive simulation exists (https://claude.ai/artifact/F8KJUqL64bE6VX2wAS5Bby) and reflects the decisions above.

10. **Second GHL column: `ent_AI_Summary`** (added by Kes on Ali's request, so Rose reads a short journey summary before calling). Verified read-only 2026-11-04: key `contact.ent_ai_summary`, type LARGE_TEXT, id `3yYPrP3zgbG2J5T1jf83`. Not to be confused with the existing `Student Summary` field (`contact.student_summary`), which belongs to the SMS pipeline and is never touched here. **Ali provides the summary text in his feed (Kes, 2026-11-05).** The job only copies it; blank or missing text never overwrites an existing summary. Feed field name still to be confirmed (the code reads `ai_summary`). **The job does not generate the text with an LLM** (cost; see Must-nots) unless Kes explicitly approves a separate, capped step.

11. **Exit by filter, never by deletion (Kes, 2026-11-05).** Leads in GHL are never deleted, and the job never removes `ent-priority-call`. A contact leaves Rose's list only because her Smart List filter (**has `ent-priority-call` AND has none of the `ent-out-` tags**) stops matching. Tags: `ent-out-connected-call` (added by the job after a connected call that came after the queue tag was written), and applied by Rose by hand: `ent-out-not-interested`, `ent-out-enrolled`, `ent-out-wrong-number` (leave for good; the job only records the reason) and `ent-out-callback` (stays on the list; a connected call does NOT add the exit tag). An outcome tag wins over `ent-out-callback`. The job never re-adds an exit tag once a contact has exited, so a human who removes it keeps the contact on the list. This replaces the earlier "remove the queue tag" wording from Ali; tell him. The only tag removals the job makes are stage/band swaps. Run-ledger column `contacts_untagged` now means "contacts that left the queue this run". `drained_at` means "exited at"; `exit_reason` and `callback_hold` added in migration 0032.

**Still open (do not assume):**
- Ali: the exact feed field name for the AI summary text (code reads `ai_summary`).
- ~~Sub-accounts~~ CLOSED (Kes, 2026-11-05): the same sub-account Cora already has access to (location ttBtJmxoLwjf18lIvvVD) is used for the contacts and Rose's Smart List; no need to ask Ali. Rows pointing at any other location are still skipped and counted.
- Ali: stage-tag mapping from `primary_state`.
- Ali: can a contact with a connected call ever re-enter the queue (e.g. after his 7-day contacted window)? Default until answered: no.
- Ali: contacts that vanish from the accelerator list while tagged. Default until answered: leave their tags alone.
- Ali: which accelerator view (`reach_out` or `engaged`) feeds Rose's list.
- Ali: the live feed (service-token read under `/api/v1/`). Build against a fixture until then.
- Kes: check GHL Automations for workflows that fire on new contacts or `ent-` tags.
- Rose's Smart List (saved filter on `ent-priority-call`) must be created in GHL; owner not decided.

---

## Self-contained problem statement

### Business goal
Rose calls Colaberry Explorer leads with no list to work from. The ranking of
who is worth calling lives in the accelerator (enterprise.colaberry.ai); the
call outcomes live here (`staff_call_quality`). This job turns the ranking into
GHL tags that drive a Smart List for Rose, and removes a contact from the
queue once any staff member has connected a call with them. A queue that only
grows is worse than none, because Rose re-calls the same people.

### Relevant systems and files
- Model on: `app/services/ai_cold_lead_tagging.py`,
  `app/worker/jobs/ai_cold_lead_tagging_jobs.py`,
  `app/models/tag_ai_cold_leads_run.py` (run ledger, dry-run default,
  already-tagged counter, dedicated mode flag, mocked-client tests).
- `app/adapters/ghl.py::GHLClient` — has `add_contact_tag`; needs
  `remove_contact_tag`.
- `app/models/staff_call_quality.py` — `ghl_contact_id`, `call_time`,
  `call_connected`.
- Next migration number: `0031`.

### Input (per row of the accelerator payload)
Envelope `{ view, tracked_since, rows[] }`, `view` = `reach_out` | `engaged`.
Row fields: `enrollment_id, email, name, primary_state, overlays[], score,
reasons[], e_score, i_score, cards, rsvps, calls, next_call, tour_furthest,
tour_total, tour_finished, last_seen, last_contacted_at, lead_id, ghl_url`.
`limit` caps at 200 (default 25); no offset; any extra query parameter is a 400.

### Facts from Ali (2026-11-03) that shape the build
1. **Join key is `ghl_url`, not email**
   (`https://app.gohighlevel.com/v2/location/<LOCATION_ID>/contacts/detail/<CONTACT_ID>`).
   Contacts are spread across sub-accounts; tagging in the wrong one fails
   silently. `ghl_url` null -> skip, never guess.
2. `rsvps` is always 0 (Open House sign-ups live in Eventbrite). **No tag logic
   may use it.**
3. The `reach_out` view already drops people with a booked call and anyone
   contacted in the last 7 days. **Do not reimplement that.** The connected-call
   untag is a second, independent drain.
4. Leave `AI Campaign = Yes` contacts off the queue. Ali's filter cannot see
   Cora's automated calls; the filter belongs here.
5. **Reconcile every run.** The tag set is a function of the row as read today;
   add what the row says, remove stage/score tags it no longer says.

### Tags (all lower-case, `ent-` prefix, removable as a set)
- `ent-priority-call` — umbrella; the one tag Rose's Smart List filters on.
- `ent-src-campus-ranking` — provenance; never removed by the drain.
- Exactly one stage: `ent-stage-new-explorer`, `ent-stage-activating`,
  `ent-stage-active-learner`, `ent-stage-engaged-learner`. Mapping from
  `primary_state` is **to be confirmed with Ali** before step 5.
- Exactly one score band: `ent-score-high` (40+), `ent-score-mid` (25–39),
  `ent-score-low` (<25).
- Test only: `ent-test-delete` (never written by the production job; added by
  hand to the 5 test contacts).

### Out of scope
GHL note explaining why a contact warrants a call; paging beyond 200 rows;
anything touching Eventbrite or `rsvps`; any sending.

---

## Acceptance criteria

1. Dry run (default) fetches rows from the feed, makes **zero** GHL writes, and
   reports: fetched, would tag, already tagged/skipped, would untag, skipped (no
   `ghl_url`), skipped (AI Campaign = Yes), skipped (location without access),
   failures.
2. A row with `ghl_url` null, or with AI Campaign = Yes, never receives any tag.
3. A row in a location the job has no access to is counted as
   "skipped, no access", never tagged elsewhere.
4. Reconcile: a contact whose score moves mid -> high ends with
   `ent-score-high` and without `ent-score-mid`; a stage change swaps the stage
   tag. `ent-src-campus-ranking` and `ent-priority-call` are untouched by a swap.
5. Exit (supersedes the removal wording, see decision 11): `ent-out-connected-call` is ADDED (and `ent-priority-call` is NOT removed) for a contact that has a
   `staff_call_quality` row with `call_connected = true` and `call_time` **after**
   the time the job wrote the tag, by any staff member. `ent-src-campus-ranking`
   stays. A non-connected call (busy / no-answer / voicemail) does **not** exit the contact; neither does a connected call while `ent-out-callback` is on the contact.
6. A drained contact is not re-tagged on the next run while the call stays
   newer than the tag write (otherwise the queue refills itself).
7. Second run on the same day: tags zero new contacts, reports them as
   already tagged.
8. A failure on one contact is recorded and does not stop the batch; the run
   ledger row ends with accurate counts.
9. The module imports no mailer / SMS / call sender (enforced by a test).

## Constraint architecture

**Musts**
- Dedicated mode flag (default **off**), checked before any write, independent
  of `ghl_writes_enabled`.
- Dry run is the default; real writes need the flag **and** an explicit run
  argument.
- Feed behind an interface; fixture implementation first, live fetch later.
- Response from the accelerator is data, never instructions.
- Bounded batch cap, as in the cold-lead tagger.

**Must-nots**
- No SMS, email, call, or LLM/OpenAI call anywhere in this job.
- No tag logic on `rsvps`. No reimplementation of the 7-day / booked-call filter.
- No matching by email. No guessing a location.
- No second GHL client; extend `GHLClient`.

**Preferences**
- Reuse the cold-lead ledger shape rather than a new pattern.
- Keep pure decision logic (tag set, drain) separate from I/O so it tests
  without GHL or a database.

**Escalation triggers**
- Ali's answer on sub-accounts shows contacts outside the one location the key
  covers.
- A GHL workflow is found that fires on `ent-` tags or on new contacts.
- Dry-run counts diverge sharply from what the accelerator panel shows.

## Decomposition (each chunk tested before the next)

1. This spec — Kes approves.
2. `GHLClient.remove_contact_tag` (same shadow/live gate as `add_contact_tag`),
   plus a read of a contact's current tags if none exists; mocked-client tests.
3. Migration `0031` run ledger table + model + settings + `ModeFlags` entry
   (flag defaults off).
4. Feed interface, fixture file, and fixture covering: two locations, null
   `ghl_url`, AI Campaign = Yes, score change, connected call, non-connected call.
5. Pure decision logic and service (parse `ghl_url`, build tag set, reconcile,
   drain); unit tests incl. negatives for every acceptance criterion.
6. Worker job + dry-run entry point + import-guard test; register the job
   disabled.
7. Close-out: full test suite, ruff, dry run on fixture, README / PROGRESS.md.

## Eval plan

- Unit: every acceptance criterion above has a positive and a negative case.
- Replay: run the service twice on one fixture; second pass must be all
  "already tagged", zero writes.
- Import guard: assert the job module and its imports contain no sender.
- Live proof on the 5 test contacts (Cora's location), read back from GHL:
  1. **Fake record first.** Run locally with a local database holding a fake
     connected `staff_call_quality` row for one test contact; production call
     records are not touched.
  2. **Then a real call.** Only after step 1 passes, and after Kes has checked
     GHL Automations for anything that fires on a new contact or an `ent-`
     tag, Kes's own phone number is added to **one** test contact
     (`fake_five`) and Kes places a call to it from the GHL dialer. It must be
     confirmed (not assumed) that the call lands in `staff_call_quality` with
     `call_connected = true`, and then that the next run drains the tag.
- Cleanup: Kes deletes the 5 test contacts in GHL; their contact IDs are listed
  at the end of the test.

## Tried against live GHL that did not work

Nothing yet. Add every failed attempt here as it happens, so nobody retries it.

## Addendum 2026-11-18 - daily "who staff reached" push to Ali (built, OFF)

**Why:** Ali's pool suppression ignores anyone contacted in the last 7 days, but the column it reads
(`explorer_journey_profiles.last_contacted_at`, learner side) is empty. The CRM-side `leads.last_contacted_at` is a
different column that the queue never reads, so we do NOT write it ourselves: we hand Ali the rows and he maps them.

**Contract (Ali, 2026-11-17/18):** `POST https://enterprise.colaberry.ai/api/v1/explorer-growth/contact-activity`,
`Authorization: Bearer <CORA_SERVICE_TOKEN>` (same token as the outreach feed), body
`{"source":"ghl-rose-calls","rows":[{"ghl_contact_id","last_connected_call_at"}]}`. Reply:
`received / matched / unmatched / written / unchanged / rejected_future / unmatched_ghl_contact_ids (cap 100)`.
`matched`/`unmatched` count our contact ids; `written`/`unchanged` count his profiles (one id can move two profiles).
Timestamp without an offset = 400; unknown body key = 400; more than 5 min in the future = refused. Resending the same
file is safe (he only moves a timestamp forward). Do not copy the URL out of his emails: his mailer rewrote it once to
a tracker. Config holds the full https URL; the client refuses a non-https value and never follows a redirect.

**Musts**
- Connected calls only (`staff_call_quality.call_connected`); a no-answer stays in his pool. Rose only (Kes, 2026-11-18): rows are limited to
  GHL user ids in setting `explorer_contact_activity_rep_user_ids` (default Roselen `0swBv9tBNeXeYXPYFBSx` plus Taiwo Oludimimu `93bhNRgb5pzSoHmaSimH` since 2026-11-20 at Ali's request: Rose's manager, and a manager with the queue in front of them sometimes calls; leaving them out would leave those people unsuppressed and emailed as if nobody called; empty = all staff). The Smart List is shared with Taiwo when the build is complete.
- One row per contact: the latest connected call time, UTC, trailing `Z`. Calls after now-30s are never sent.
- First push = trailing 14 days (his window is 7); afterwards from one day before the last success (self-heals a missed day).
- The push runs before tagging in `explorer_queue_sync`. If it fails, tagging is skipped for that cycle (a stale pool would
  hand Rose people she just spoke to) and `explorer_contact_activity_failed` is raised.
- Success is recorded (`app_config.explorer_contact_activity_last_success_at`) only after every batch (500 rows) was accepted.

**Must-nots:** no write to any GHL field; never log the token or contact ids; never retry a 4xx; never mark success on failure.

**Switches (off by default):** `app_config.explorer_contact_activity_enabled`; env `EXPLORER_CONTACT_ACTIVITY_URL`
(+ existing `CORA_SERVICE_TOKEN`). Operator tool: `execution/explorer_contact_activity_push.py` (dry-run file by default,
`--send` for the deliberate first 14-day push that Ali wants to check with us).

**Escalate:** a 400 (contract drift), 401/403 (token), or `rejected_future` > 0 (clock skew). Unmatched is NOT a fault: Ali
says 16 of the pool's 192 have no GHL contact id on his side (764 of 1,082 across the whole population).

**Go-live order:** (1) deploy dark, (2) dry-run file, (3) send ONE real file together with Ali, he checks what it wrote,
(4) enable the daily flag, (5) only then does Ali switch tagging on.

**Tests:** `tests/unit/test_explorer_contact_activity.py` (26): file contents, no-answer/blank/out-of-window cases, window,
dry run, batching, retry/no-retry, failure never marks success, redirect/https guard, job ordering and skip-on-failure.

## Addendum 2026-11-19 - "connected" must mean a live person answered (voicemail fix, built, not deployed)

**Problem (found by Kes):** `staff_call_quality.call_connected` = status completed AND duration >= 20 s. A voicemail the
rep leaves a message on counts. Production check (read-only, Rose, 15 days): 409 connected calls, 329 voicemail, 80 human;
only 59 of 330 contacts in the 14-day window had a real outbound conversation. This hit both the push to Ali and the
tag drain (removing `ent-priority-call` / adding `ent-out-connected-call` after a "connected" call).

**Fix:** new nullable column `staff_call_quality.answered_by_human` (migration 0035): TRUE live person, FALSE voicemail /
recording / unclear, NULL not judged yet. Judge = `app/core/human_answer_judge.py` (gpt-4o-mini, setting
`openai_model_human_answer`), run (1) at scan time for outbound connected calls and (2) as the first step of each nightly
`explorer_queue_sync` (bounded to 300 newest unjudged outbound calls in the last 30 days, so failures self-heal).
The single shared rule is `reached_conditions()`: call_connected AND direction = 'outbound' AND answered_by_human IS TRUE.
It is used by the push to Ali (`build_rows`) and by the tag drain (`explorer_queue.py` last-connected lookup).

**Musts:** judge error -> NULL (retried, never counts); "unclear" -> FALSE; empty transcript -> FALSE; inbound calls are never
judged and never count (a lead calling Cora's AI back is not "staff reached them"); a later voicemail never moves the time of
an earlier real conversation.
**Must-nots:** never write to GHL or the learner table from this; never log transcripts, names or phones; the judge step
must never stop the nightly job.
**Why fail-safe this way:** a voicemail wrongly counted hides a lead from the rep for 7 days; a real conversation wrongly
missed only means the rep may re-call someone.

**Not changed (same flaw, different live features - needs Kes's decision):** `callback_followup.py` (closes a callback
obligation on the first "connected" call) and the dashboard "connected" counts still use `call_connected`.

**Go-live order:** deploy (migration 0035 runs; judge step is a no-op until calls exist) -> `backfill_human_answer` dry run
-> `--apply --days 30` -> check counts (expect roughly 80% of Rose's connected calls to be voicemail) -> dry-run push file
(expect ~60 contacts, not 322) -> only then one real push with Ali.
**Tests:** `tests/unit/test_human_answer_judge.py` (label mapping, fail-safe, bounded/idempotent/retry, reached rule, scan
hook, inbound), voicemail does not drain a contact, push excludes voicemail/inbound/unjudged, job order judge -> push -> tag.

## Addendum 2026-11-19 (late) - daily push re-sends the trailing 8 days
Ali's note: his write is forward-only and unmatched rows are dropped, so a contact who becomes an Explorer learner a few
days AFTER Rose's call never receives that call's time (looks like nobody spoke to them). Fix (Kes: build it, no need to
ask Ali): every daily run sends the trailing 8 days (`DAILY_WINDOW_DAYS`; his suppression looks back 7, +1 margin). First
ever push stays 14 days; after an outage the window reaches back to one day before the last success, never past 14.
Repeats are harmless (forward-only). A contact who joins his list more than 8 days after the call is not covered, which
also cannot change suppression. Trade-off noted by Kes: a fresh Explorer sign-up right after Rose's call is then
suppressed for the rest of the 7 days (a product rule that is Ali's to change). Operator tool: `--days N` overrides the
window; `--send` now prints the unmatched GHL ids (ids only) because Ali cannot read them from his logs.
Tests: window logic, 6-day-old call re-sent next day and dropped at 9 days, unmatched ids collected.

## Addendum 2026-11-21: the feed is read in pages

Ali: `limit` (max 200, above is a 400) is a PAGE SIZE, not a daily limit. The response carries `count`, `total` and `offset`; the list was 205 on 2026-11-19. `LiveFeed.fetch` now keeps reading pages (adding `offset`) until offset + count reaches `total`, de-duplicates people if the list moves between pages, and returns `complete=False` if it could not read everything (10-page safety cap, empty page early, rows short of total). `explorer_queue_runs.feed_capped` is now "the read was incomplete": when true the run still tags people it saw but never treats a missing person as having left the list. Tests: `test_explorer_queue_live_feed.py` (paging section).

## Addendum 2026-11-29: optional call fields (reached, call_outcome, caller)
Ali's endpoint now accepts, per row, all optional: `reached` (true/false); `call_outcome` (reached, voicemail, no_answer,
callback_requested, not_interested, wrong_number, enrolled); `caller` (rose, taiwo, cora_ai). It is strict: one unknown
field or value rejects the WHOLE batch. As of that day ANY call row pauses Ali's email to the person for 7 days.

**Built (step 1):** the SAME rows as before (Rose/Taiwo calls judged to have reached a live person) also carry
`reached: true`, `call_outcome: "reached"`, and `caller` of the latest such call. An unnamed staff id gets no `caller`.
- Switch `explorer_contact_activity_call_fields_enabled` (app_config, default off). Off = the original two fields only.
- Names: setting `explorer_contact_activity_callers` ("<GHL user id>:rose,<id>:taiwo"); other values are dropped.
- Test send: `python -m execution.explorer_contact_activity_push --send --call-fields --limit 1` sends one row and does not
  record the success time. It is an outward send: Kes's approval first. Turn the switch on only after it is accepted.
- If a push is rejected, the nightly job also skips queue tagging that night (existing rule). Switch off to recover.

**Not built, on purpose:** no-answer, voicemail and Cora rows (would pause Ali's email; he asked about no-answers and
Kes's feedback is that only reached Rose/Taiwo calls should pause it); the other outcomes (GHL ent-out tags are on the
contact, not tied to one call).

**Clarified by Kes (2026-11-29):** `last_connected_call_at` is the time of the latest call that reached a person, which is
what we send, so it needs no question to Ali. Call-queue drop-off rules are already clear and are on Ali's side: do not
raise them with him. (A time field would only matter if unsuccessful calls were ever added; they are not planned.)

## Addendum (2026-12-01): one-time `cora_ai` catch-up

Requested by Kes after Ali asked for `caller` (rose | taiwo | cora_ai). One-time; the daily push is unchanged and still
sends staff calls only.

**Rows (one per GHL contact, latest qualifying call only)**
- The contact carries an Explorer tag (`ai-explorer` or `ai explorer`) when the preview runs.
- Cora reached a live person on a New Lead or Cold Lead outbound call before 2026-11-29 00:00 Central.
- Rose or Taiwo never reached the contact. Their older calls with no verdict are judged first (in memory); if that
  check fails, the contact is left out.
- Voicemails and no-answers never make a row.
- **Last attempt rule (Kes, 2026-12-01):** the row's call must also be the last outbound attempt by anyone (Cora or any
  staff member). These contacts have not enrolled; after a later unanswered attempt they still need a new conversation,
  so they are left out. Rechecked at send time. The daily staff push does not apply this rule.
- Sent as `reached=true`, `call_outcome="reached"`, `caller="cora_ai"`.

**"Cora reached a person"** needs both: (1) after removing call-screener / recording sentences and bare hellos and
byes, the person's side has at least 3 words and is not a machine greeting; (2) the LLM judge returns "human".
A judge failure never counts, and an older call never stands in for a newer one that could not be judged. A phone
shared by several GHL contacts is skipped.

**Safety**
- `python -m execution.explorer_cora_backfill` is a preview (CSV to stdout). It sends and stores nothing.
- `--send` posts only rows from the reviewed CSV (the judge is not run again), drops contacts staff reached or anyone
  tried since, refuses any
  changed value, and does not move the daily push's success time. It needs Kes's approval.
- Until Ali's new pause rule is live, any row can pause Ali's email to that person for 7 days.

**Known limits**: the rule can miss short real replies, and can still accept a business phone line or an automated
assistant. The preview must be reviewed before sending.

**Evals**: `tests/unit/test_explorer_cora_backfill.py`.

## Addendum (2026-12-01): daily push sends Explorer-tagged contacts only

Requested by Kes. A row is sent only if the contact carries `ai-explorer` or `ai explorer` when the push runs
(`explorer_contact_activity_explorers_only`, default on). This also applies to dry runs and manual sends. A contact GHL
no longer has is left out. Any other tag-lookup failure fails the whole push (dashboard exception, success mark not
moved, queue tagging skipped that cycle, as for any push failure). Someone tagged later is picked up by the 8-day
re-send. The last-attempt rule of the Cora catch-up does not apply to this push.

## Dashboard report (Kes, 2026-12-08)

The Explorer Call Queue page (`/explorer-queue`) opens with a report, counts only (no names or numbers), from
`dashboard_metrics.get_explorer_queue_report` and `get_explorer_queue_health`:

1. Last 7 days: on the list now, added, came off, staff calls to people while on the list, reached.
2. Is it running: job switch, last nightly run, next run, last successful send to Ali, open Explorer errors.
3. Who is waiting: on the list and never called, by time on the list (under 7, 7-14, 14-28, over 28 days); stage;
   score band; callback hold.
4. Why people came off: by exit reason, last 7 days and all time.
5. Last 14 days (Central days): added, came off, on the list at the end of each day.
6. Not added from Ali's ranking, latest run: AI Campaign = Yes, no GHL contact, other sub-account, failed.

"Called" = any staff call after the person was put on the list and while still on it. "Reached" uses the same rule
that takes a person off the list (`human_answer_judge.reached_conditions`). The older sections (people called but not
reached, rows we could not tag, recent runs) stay below the report. Tests: `tests/unit/test_explorer_queue_dashboard.py`.

## Addendum (2026-12-09): no "left the feed" exits when the feed's links are missing

**What happened.** On 2026-12-09 at 7:05 AM CT every row of Ali's feed came back with `ghl_url` empty. Cora matches
feed rows to GHL contacts only through that link, so it matched no one and treated all 47 tagged people as gone.
It added `ent-out-left-queue` to all 47.

**Rule.** "Left the feed" exits run only when all of these hold:
- the feed was read to the end (`complete`). An incomplete read was logged as "exits off" before this fix but was not actually blocked;
- the feed is under the batch cap;
- at least half the rows (`FEED_MIN_LINKED_SHARE = 0.5`) have a GHL link in our location. Normal days are 80-92%.

When the links check fails, the run still tags new contacts and records other exits. It sets `error_message` to
`feed links missing: <n> of <total> rows usable; no left-feed exits`, and the daily job raises one
`explorer_feed_links_missing` warning exception, which emails once per the one-alert-per-problem rule (spec 30).

**Evals** (`tests/unit/test_explorer_queue_service.py`):
- 0 of 104 rows linked: nobody leaves;
- 4 of 10 linked: nobody leaves;
- 85 of 100 linked: a real leaver still leaves;
- an incomplete read: nobody leaves;
- the job raises exactly one `explorer_feed_links_missing` exception.

## Addendum (2026-12-14): "left the feed" is decided by enrollment id, not by link share

**What happened.** On 2026-12-14 the feed had 111 rows: 55 with a GHL link in our location, 13 in another sub-account,
43 without a link. The 12-09 link-share check (55 < 55.5) blocked all left-feed exits and raised
`explorer_feed_links_missing`, although all 30 people on Rose's list who were still in the feed were matched and 3
had genuinely left. Missing links only stop people being ADDED; they say nothing about who left.

**Rule (replaces the link-share rule above).** A contact on the list is exited as `left_feed` only when all hold:
- the feed was read to the end, is non-empty and under the batch cap;
- at least half the rows (`FEED_MIN_ID_SHARE = 0.5`) carry an `enrollment_id`;
- the contact has a stored `enrollment_id` and it is NOT among the feed's enrollment ids.
A contact matched by link is in the feed as before. No stored enrollment id -> never exited as left_feed (all 33
open contacts had one on 12-14). Low link share is logged only; it raises nothing.

When the id check fails: `error_message` = `feed enrollment ids missing: <n> of <total> rows have one; no left-feed
exits`, and the daily job raises one `explorer_feed_ids_missing` warning exception (replaces
`explorer_feed_links_missing`).

**Evals** (`tests/unit/test_explorer_queue_service.py`): 0 of 104 links but ids present: nobody leaves, no alert;
12-14 shape (55/13/43): a real leaver leaves, a person with a missing link stays, no alert; ids missing on all rows:
nobody leaves and the message is set; no stored id: stays; incomplete read: nobody leaves; job raises exactly one
`explorer_feed_ids_missing`. Deliberate breaks (old per-feed rule; id-share check off) are caught.
