# PROGRESS.md

Running log of work across sessions on `feat/ghl-call-conversation-sync`, to allow any
session (human or agent) to pick up where the last one left off. Update this file at the
end of a substantial work session — append, don't rewrite history.

Read this alongside `CLAUDE.md` at session start.

---

## Standing rule: `feat/ghl-call-conversation-sync` is the production-tracking branch, not `main`

**This is a durable operating rule, not a session note — follow it every session until this
section says otherwise.**

`main` on GitHub is stale by design in this repo. The 2026-07-09/07-11 session (see below)
discovered production was running a mix of Docker images built from different divergent
branches, root-caused it, and fully merged `feat/production-deployment-hardening` (111 commits)
and `feat/support-staff-shift-routing` (3 commits) into `feat/ghl-call-conversation-sync`. At
that point all three known branches — `main` and both of the above — had **zero commits missing**
from `feat/ghl-call-conversation-sync`, and production was rebuilt from that branch's tip.
`feat/ghl-call-conversation-sync` is therefore a strict superset of `main`, not a fork that needs
reconciling with it.

**How to apply:**
- Cut new feature branches from `feat/ghl-call-conversation-sync`, never from `main`:
  `git checkout feat/ghl-call-conversation-sync && git pull && git checkout -b <new-branch>`.
- Do not merge feature work into `main`, and do not attempt to "sync" `main` up to date as a
  side effect of unrelated work — that is a deliberate, separate decision requiring Kes's
  explicit approval, not a default action.
- `main` being the GitHub-default / PR-target branch label is a repo-settings artifact, not a
  signal about where production code lives. Don't infer branch choice from that label alone.

**How to verify this is still true (run before trusting the above, especially if it's been a
while since the last session):**
```
git fetch origin
git log feat/ghl-call-conversation-sync..main --oneline
git log feat/ghl-call-conversation-sync..feat/production-deployment-hardening --oneline
git log feat/ghl-call-conversation-sync..feat/support-staff-shift-routing --oneline
```
All three must return **empty**. A non-empty result means one of those branches has commits
`feat/ghl-call-conversation-sync` doesn't have — the invariant has broken (someone committed
directly to `main` or another branch, bypassing this one) and needs investigating before
building anything new. If it breaks, update this section with what happened and the new state —
don't just silently re-fix it and move on.

Confirm production actually matches this branch's tip before relying on any of the above as
current fact: `docker compose images` on the Hetzner box should show all services built from the
same recent timestamp/commit. Git branch topology alone doesn't prove the running containers
match — Docker images can lag behind the branch.

---

## Session: 2026-07-17 — Cold Lead 404 alert triage, Cold-Lead-only pause control, branch-drift check

**Branch**: `feat/cold-lead-campaign-pause` (cut from `feat/ghl-call-conversation-sync`)

### What happened

Kes brought five `Synthflow launch HTTP error: 404` alerts (contacts +19592022210 ×2,
+15714782790, +16127301379, +18084292459; 2026-07-15 22:00 UTC through 2026-07-17 15:46 UTC).
Queried `scheduled_jobs` for the five `job_id`s — all five are **Cold Lead** campaign, all
`status='failed'`.

1. **Built a `cold_lead_campaign_paused` mode flag**, scoped narrower than the existing
   `outbound_campaigns_paused` (which holds New Lead + Cold Lead together). Mirrors the existing
   flag's pattern at every check site: `app/core/mode_flags.py`, `app/core/campaigns.py`
   (`enter_campaign`), `app/worker/jobs/{outbound,voicemail,crm,ai,channel}_jobs.py`,
   `app/worker/jobs/nurture_scheduler.py`, new dashboard endpoints
   (`/mode/pause-cold-lead-campaign`, `/mode/resume-cold-lead-campaign`), and a new "Cold Lead
   Campaign Pause" section in `SystemControlsClient.tsx`. New tests in `test_campaigns.py` and
   `test_outbound_jobs.py` cover Cold-Lead-skipped / New-Lead-unaffected in both the entry point
   and the job-execution guard. Full unit suite run (`--ignore=test_e2e_scenarios.py`): no new
   failures, confirmed via `git stash` diff against the pre-change baseline (all 46 pre-existing
   failures are environment gaps — missing `openai` package, no local Redis/tables — unrelated to
   this branch). **As of this entry: implemented and tested locally, not yet committed.**

2. **Mid-session branch-drift scare, resolved**: initially cut this branch from `main`, then
   discovered `main` was missing `outbound_campaigns_paused` and the whole pause mechanism
   entirely — 138 commits behind. Re-cut from `feat/ghl-call-conversation-sync` instead. Root
   cause and the durable fix (cut from the sync branch, always) is now written up as the standing
   rule above so this doesn't recur.

3. **Confirmed root cause of the timing, via `app_config`/`audit_log` on Hetzner:** the 2026-07-11
   session recorded production as `shadow_mode_enabled=true` and `outbound_campaigns_paused=true`
   at that time, and explicitly listed "the Synthflow Cold Lead webhook is stale/broken and needs
   checking before live calling resumes" as a known, unresolved blocker. Confirmed:
   `shadow_mode_enabled` flipped `true → false` at **2026-07-15 21:44:41 UTC**
   (`app_config.updated_by = 'dashboard'` — generic fallback operator ID, see note below). The
   first two Cold Lead 404s in today's alert set fired at **22:00:50 UTC the same day — 16 minutes
   later**. So: someone took the system live without the webhook fix happening first, and it broke
   almost immediately. It ran live and broken for Cold Lead for **2 days** before these alerts were
   brought to this session. `outbound_campaigns_paused` itself was never re-enabled after 07-11
   (confirmed unrelated to this flip); `shadow_mode_enabled` was the only lever that changed.
   **Audit trail gap**: `updated_by='dashboard'` is `SystemControlsClient.tsx`'s generic fallback
   when no operator has set an `operator_id` in their browser's `localStorage` — there is currently
   no way to tell *who* flipped this from the DB alone. Not fixed this session; flagging as a real
   gap if attribution ever matters (e.g. after an incident like this one).
   **As of this entry, `shadow_mode_enabled` remains `false` (live)** — New Lead and any SMS/email
   campaigns have been making real contact with real leads for 2 days with no reported issues.
   This has not been independently reviewed as an intended state versus an unannounced side effect
   of whatever prompted the 07-15 flip — worth a deliberate decision, not just inertia.

### Root cause vs. the fix built this session — do not conflate these

- **Actual root cause of the 404s — found, not yet fixed:** the Cold Lead "Make Call" workflow was
  turned **off** in Synthflow's dashboard. A disabled workflow returning 404 on its webhook is
  expected behavior — simpler than the 07-11 session's "stale/broken" framing suggested, not a
  misconfiguration, just a toggle left off (likely during the New Lead repoint work or earlier
  testing, never turned back on). Explains why only Cold Lead 404s and New Lead doesn't — New
  Lead's workflow is still active. **Fix is in Synthflow's UI, not this repo**: turn the workflow
  back on, then do one controlled test call before un-pausing real traffic — don't repeat the
  07-15 pattern of flipping live and assuming it's fine.
- **What this session built**: a Cold-Lead-only pause toggle. This is an operational safety net
  (hold Cold Lead without also holding New Lead) — it does **not** fix the webhook. Calls will
  404 again the moment Cold Lead is unpaused until the Synthflow-side fix happens.

### Design investigation — New Lead call priority in the shared pacer (not built, findings only)

Explored whether New Lead calls should be prioritized over Cold Lead in the shared call-pacer
(`_compute_window_run_at` in `outbound_jobs.py`, 4 calls/5-min window, shared by both campaigns).
Findings, in case this comes up again:

- **A brand-new lead's first call is not scheduled by this repo at all.** `enter_campaign(...,
  "new_lead", ...)` is never called anywhere in the codebase — confirmed by grep, matches the
  07-15 session's finding. The first call is triggered externally, almost certainly a GHL
  workflow hitting Synthflow directly; Cora only takes over once the completion webhook arrives.
  So "prioritize New Lead's first call" targets something that never touches our scheduler —
  there's nothing to prioritize there. Cold Lead entry, by contrast, does go through
  `enter_campaign(..., "cold_lead", ...)` and does hit our job queue.
- **Two different things both get called "callback" in this codebase** — don't conflate them:
  (1) automatic voicemail-tier retries (`voicemail_jobs.py`, routine system re-dial after
  no-answer, goes through the pacer every time), and (2) lead-requested explicit callbacks
  (`intent_actions.py`'s `_handle_callback_request`/`_handle_callback_with_time`/
  `_handle_call_later_no_time` — lead said "call me back" / "call me at 3pm" mid-conversation).
- **Explicit callback requests bypass the pacer's protection entirely, not just its delay.**
  `_schedule_outbound_call` sets `run_at` directly to the requested time, with no coordination
  against the pacer's slot math. Within the same lead this is safe (`handle_intent` cancels all
  other pending jobs for that contact first). **Across different leads it is not** — nothing
  reschedules other leads' paced calls around a fixed-time callback, and nothing stops a fixed
  callback from landing in the same ~75s window as calls the pacer already placed there. The
  pacer's count-based math implicitly assumes every job in the pool was placed by the same
  evenly-spaced grid logic; an arbitrary-timestamp callback breaks that assumption without being
  detected. The "+2h fallback" path (used whenever a time can't be extracted — likely the common
  case) makes this a real collision risk, not just theoretical, since many unrelated leads'
  callbacks could land near the same timestamp with zero coordination.
- **This is a pre-existing gap, independent of Cold Lead's pause/webhook issue.** Fixing it does
  **not** unblock Cold Lead — that's gated purely on the Synthflow workflow toggle above. If
  tackled, the right fix is not a tweak to the counting formula but a different algorithm:
  bucket every 75s off a fixed epoch (the pattern `_slot_aware_run_at` already uses), track actual
  occupancy (including exact-time callbacks) rather than just a count, and have reschedulable
  jobs (voicemail retries, deferred first-calls) walk forward to the next genuinely free bucket
  instead of assuming a clean grid. Bigger than it first looks — it replaces core placement logic
  for every reschedulable call in the system, both campaigns, so it needs real test coverage
  before landing. **Not started. No code changed for this.**
- Still open, unrelated to the above: whether New Lead's automatic voicemail-tier retries (as
  opposed to its first call, which isn't ours to prioritize) should out-rank Cold Lead's in the
  shared pacer. Not decided.

### Update — same session, pacer/callback collision fix built and shipped

Kes decided to fix the collision gap above before touching the New Lead priority question (which
remains undecided, unrelated, not blocking anything). Built exactly the design described above:
`_compute_window_run_at` in `outbound_jobs.py` replaced with a real bucket-occupancy search
(fixed shared `_EPOCH`, `_bucket_index()`/`_bucket_start()` helpers, walks forward to the next
genuinely free 75s bucket instead of approximating via a count). `voicemail_jobs.py`'s
`_slot_aware_run_at` now imports the shared `_EPOCH` instead of a local duplicate, so every
scheduling path — first calls, voicemail retries, and lead-requested callbacks — lands on the
same grid and can't silently collide.

Caught one real bug along the way, independent of the design: SQLite returns naive datetimes for
timezone-aware columns, which crashed the new bucket math on first contact with a stored
`run_at`. Fixed by normalizing naive datetimes to UTC in `_bucket_index()` — this would have hit
local/shadow-mode dev too, not just tests.

Rewrote the `_compute_window_run_at` and `_slot_aware_run_at` burst tests for the new occupancy
semantics (the old tests stacked jobs at one identical timestamp, which doesn't map to
bucket-based logic) and added a test for the actual collision scenario: an off-grid timestamp
(simulating an exact-time callback) reserves its bucket and a subsequent call routes around it.
Full suite: 41 failed / 945 passed — failures **dropped** from the pre-existing 46 baseline (this
fix incidentally repaired 5 tests that were already broken under the old algorithm's arithmetic,
unrelated pre-existing issue). Zero new failures anywhere, confirmed via targeted runs of
`test_intent_actions.py`, `test_real_world_callback_intents.py`, `test_channel_jobs.py`,
`test_crm_jobs.py`, `test_campaigns.py`. Committed and pushed directly to
`feat/ghl-call-conversation-sync` (`d4ef713`) — Kes approved via debrief, no separate branch/PR
for this one.

**Still true, restated so it isn't missed later:** this fix does not touch, and is not required
for, resuming Cold Lead — that remains gated purely on the Synthflow workflow toggle.

### Update — same session, after Kes tested on Hetzner

Kes deployed `feat/cold-lead-campaign-pause` to Hetzner (`git pull` + `docker compose up -d
--build`), toggled "Pause Cold Lead Campaign" in the dashboard, and confirmed it works — shown as
"Cold Lead Campaign Paused" with a working "Resume" button. Merged into
`feat/ghl-call-conversation-sync` (fast-forward, `d9d94aa..f09ce52`, no PR needed — see the new
Branching Model section in `CLAUDE.md`) and pushed. **Hetzner is still running the
`feat/cold-lead-campaign-pause` checkout, not the merged `feat/ghl-call-conversation-sync` tip —
functionally identical (fast-forward, same commit), but the next session should `git checkout
feat/ghl-call-conversation-sync` there to keep the branch label consistent with what's documented
as the production-tracking branch.**

Also added a permanent "Branching Model" section to `CLAUDE.md` (cutting/merging procedure,
verification commands) so this doesn't need re-explaining every session — the standing rule below
now has a companion procedure doc.

### Update — same session, shadow-mode flip explained + New Lead verified healthy

Kes confirmed the 07-15 21:44 UTC `shadow_mode_enabled` flip was **intentional** — done so New
Lead campaigns could start working live. At the time, no granular per-campaign control existed
(`cold_lead_campaign_paused` didn't exist until this session), and `outbound_campaigns_paused`
holds New Lead + Cold Lead together — so there was no way to bring New Lead live without also
exposing Cold Lead's already-known-broken webhook as an unavoidable side effect. The real gap
was that the 07-11 session's explicit note — "webhook needs checking before live calling
resumes" — wasn't checked first. Not a tooling failure at the time; today's `cold_lead_campaign_paused`
flag exists specifically so this choice doesn't have to be all-or-nothing again.

Verified New Lead is genuinely healthy, not just quiet: `call_events` for the last 2 days shows 6
completed, 4 hangup_on_voicemail, 1 no-answer, 1 failed (12 total) — a normal outbound-calling
outcome mix. Unlike Cold Lead's 404s (which fail *before* Synthflow ever creates a call, so no
`call_events` row exists for those attempts), New Lead calls are reaching Synthflow and being
answered/not-answered normally. The single "failed" row is a call-level outcome, not a launch
failure — not concerning at this volume.

**Decision:** leave `shadow_mode_enabled=false` (live) as-is — it was intentional and New Lead is
confirmed working. `cold_lead_campaign_paused=true` stays on until the webhook is fixed.

### Next steps, in order

1. **Kes to turn the Cold Lead "Make Call" workflow back on in Synthflow's dashboard** — found
   this session to be simply toggled off, explaining every 404. Do one controlled test call to
   confirm it actually completes before un-pausing `cold_lead_campaign_paused` for real traffic.
2. Pacer/callback collision fix is **done** (see update further below, commit `d4ef713`). Still
   open: whether New Lead's automatic voicemail-tier retries should out-rank Cold Lead's in the
   shared pacer — findings only, nothing built, no urgency tied to unblocking Cold Lead.
3. Optional cleanup: switch Hetzner's git checkout from `feat/cold-lead-campaign-pause` to
   `feat/ghl-call-conversation-sync` (same commit, just a label mismatch).
4. Consider whether `operator_id` should be required (not defaulting to `'dashboard'`) for
   mode-flag changes, given the audit-trail gap surfaced this session.
5. Everything carried over from the 2026-07-15 session below is still open and untouched by this
   session.

---

## Session: 2026-07-15 — Synthflow voice-agent routing swap, DNC gap analysis, new-lead trigger source identified

**Branch**: `feat/ghl-call-conversation-sync`

### What changed

1. **New Lead campaign's Synthflow assistant repointed to Cold Lead's, live in production.**
   The New Lead agent's own phone number was lost. Kes fixed it directly in Synthflow's
   dashboard (not in this repo) by changing the New Lead "Make Call" workflow
   (`p6ihFj7HmplXM2WiuVsaC`)'s Assistant field from its own agent to "Cora - Outbound
   Admissions Agent - ColdL" (model_id `95fd0659-7446-423c-bc51-764c3060c90f`). Confirmed live
   via a `call_events` cross-tab query: New Lead calls flipped from the old model_id
   (`2608601d-...`, last seen 16:06 UTC) to the Cold Lead model_id (first seen 22:00 UTC) on
   2026-07-15. Updated the stale mapping comment in `app/adapters/synthflow.py` to match.
   Important: `CallEvent.voice_agent` labeling (`ColdLead`/`NewLead`/`Inbound`) comes from the
   Synthflow workflow's own `Agent` text field, not the model_id — so New Lead calls still
   correctly label as `NewLead` in the dashboard despite sharing an assistant with Cold Lead.
   The old New Lead assistant now has no phone number and isn't wired to any workflow —
   **not yet decided** whether to retire it or re-provision a number.

### Findings — not yet acted on, need a decision

2. **`launch_outbound_call_job` never checks `lead_state.do_not_call` before dialing.**
   (`app/worker/jobs/outbound_jobs.py`) It checks `system_paused`, `outbound_campaigns_paused`,
   the static `blocked_dial_numbers` list, and the campaign active window — but not the DNC
   flag itself. In normal operation this is masked because `handle_intent` cancels pending jobs
   when `do_not_call` fires, but there's no belt-and-suspenders check at the actual dial point,
   so a stale/re-scheduled job could still call a DNC-flagged contact. Small, low-risk fix,
   proposed but not built.

3. **Cora never ingests GHL's own DNC-style tags.** `lead_state.do_not_call` is only ever set
   from Cora's own live intent detection — there's no sync pulling in pre-existing GHL tags
   like `do not contact` / `do not call again` / `spam likely`. Surfaced by a real inbound call
   (`call_id c9620c5f...`, contact `+19729921028`) where GHL already had this contact tagged
   do-not-contact from a stale 2025 interaction (an unrelated caller from "Pulte Mortgage"), but
   Cora's Inbound agent still delivered a full personalized re-engagement pitch. Needs a spec
   (which GHL tags count as DNC-equivalent, live check vs. periodic sync) before building.

4. **Inbound agent doesn't act on GHL tags it already fetches.** The Synthflow Inbound workflow
   calls a custom function (`get_the_user_preferences_from_gohighlevel`) that returns the GHL
   contact including tags, but the assistant's prompt doesn't branch on do-not-contact tags —
   this is a Synthflow-side prompt/workflow fix, outside this repo's control.

5. **Likely test/QA artifact found in production call data**: an inbound call's
   `phone_number_from` exactly matched a New Lead outbound call's target number placed 32
   seconds earlier (`0d5f0ce1` → `0b453e92`, both 2026-07-15 ~22:41 UTC) — consistent with an
   automated harness that answers Cora's outbound call and immediately rings back into Cora's
   Inbound line. Not confirmed with whoever runs QA; flagged for awareness only.

6. **Signed recording URLs in `call_events.recording_url` have ~100-year expiry**
   (`Expires=4937753238`, i.e. year 2126) — effectively permanent, unauthenticated access to the
   audio for anyone who obtains the URL. Noted as a hygiene concern, not yet addressed.

### Architecture fact confirmed this session (previously undocumented)

7. **The first call to a brand-new "New Lead" is not triggered by any code path in this repo.**
   Checked thoroughly: the only inbound API route is `POST /v1/webhooks/calls` (Synthflow
   *completed*-call intake, not a new-lead notification), there is no polling job that discovers
   new leads, and `enter_campaign(session, lead, "new_lead", ...)` is never actually called
   anywhere in the worker/job code (only `"cold_lead"` call sites exist, from
   `intent_actions.py` and `nurture_scheduler.py`). The first dial for a new lead is therefore
   almost certainly triggered externally — most likely a GHL workflow hitting Synthflow's
   "Make Call" webhook directly — and Cora only takes over once that first call's completion
   webhook arrives. Not confirmed against the actual GHL workflow config (inferred from absence
   of any other trigger path in this codebase) — worth verifying with whoever owns that
   automation. If it ever breaks, new leads would silently never enter Cora's pipeline.

### Next steps, in order

1. Decide whether to fix item 2 (outbound `do_not_call` dial-point guard) — small and low-risk,
   ready to build on approval.
2. Spec item 3 (GHL DNC-tag ingestion) before building — needs a decision on tag matching rules
   and sync mechanism.
3. Raise item 4 (Inbound agent prompt gap) with whoever owns the Synthflow Inbound workflow —
   not fixable from this repo.
4. Confirm item 7 (external New Lead trigger source) with whoever owns the GHL workflow that
   presumably fires the first call — currently undocumented outside this session's inference.
5. Decide fate of the old, numberless New Lead Synthflow assistant (retire vs. re-provision).
6. Carried over from the previous session, still open: permanent domain + TLS reverse proxy
   (blocked on Ali's DNS record), real production Colaberry GHL OAuth install, staff portal
   build, app-wide logging gap, pre-existing test failure triage.

---

## Session: 2026-07-09 to 2026-07-11 — GHL Conversations write-back, branch consolidation, staff portal planning

**Branch**: `feat/ghl-call-conversation-sync`
**Latest commit at end of session**: `e3a32e1` — "Merge remote-tracking branch 'origin/feat/support-staff-shift-routing' into feat/ghl-call-conversation-sync"

### What shipped

1. **GHL Marketplace Conversations OAuth write-back** (spec/19, spec/20) — fully working end
   to end against the sandbox, verified with a real API write and a human visual check in the
   GHL UI (Acceptance Criterion 12 passed). Two real bugs found and fixed along the way:
   - `get_location_token()` was missing the required `Version` header on
     `POST /oauth/locationToken` — every real install failed with a 401.
   - GHL Marketplace test installs can land on a different company/agency each session; the
     target-location config has to match whichever company actually authorizes.
   - Full reusable verification procedure documented in spec/20 §9.

2. **Branch consolidation** — discovered production was running a mix of Docker images built
   from different branches/times (different services literally running different code).
   Root-caused and fully merged the two other divergent feature branches into this one:
   - `feat/production-deployment-hardening` (111 commits — webhook recovery, DB Explorer,
     worker activity dashboards, voice performance v2, PgBouncer, stale-lead recovery, slot
     rebalancer, outbound-campaign-pause control, and more).
   - `feat/support-staff-shift-routing` (3 commits — shift-based customer support call-summary
     routing, `app/core/staff_roster.py`).
   - All three known remote branches (`main`, both of the above) now have zero commits missing
     from this branch.
   - Fixed a real gap found during this work: `outbound_campaigns_paused` was checked in six
     worker job files but not in `app/core/campaigns.py`'s `enter_campaign()` or its two direct
     callers in `intent_actions.py` — centralized the check in `enter_campaign()` itself so
     every current and future caller is protected uniformly.
   - Fixed a pre-existing test gap (`test_outbound_jobs.py`'s flag mock missing the new field).
   - Fixed a Synthflow call-status bug: `"user-canceled"` wasn't in `_FAILED_STATUSES`, causing
     it to be misrouted through full AI processing on empty-data calls.

3. **Caught and fixed a live production data leak**: `GHL_OAUTH_TARGET_LOCATION_ID` was left
   pointed at the sandbox location after AC12 testing, causing every real production call's
   `write_conversation_log` job to attempt a write using the sandbox's token against a contact
   that doesn't exist under that authorization — real GHL 401s for about an hour before caught.
   Fixed (commented out in the server's `.env`) and documented in spec/20 §9.4 as a required
   cleanup step after every sandbox verification run.

### Current live production state (Hetzner box, `/opt/cora-recap-engine`)

- All 8 app services rebuilt consistently from this branch's latest commit (confirm with
  `docker compose images` — all should share the same build timestamp).
- `shadow_mode_enabled` = **true** (Shadow) — no real outbound Synthflow calls go out.
- `outbound_campaigns_paused` = **true** — New Lead / Cold Lead campaign activity held.
- `GHL_WRITE_CONVERSATION_LOG` = true, but `GHL_OAUTH_TARGET_LOCATION_ID` is commented out, so
  it correctly falls back to the real production `GHL_LOCATION_ID` (`ttBtJmxoLwjf18lIvvVD`),
  which has no stored OAuth token — writes cleanly no-op (Acceptance Criterion 9), which is the
  safe/correct state until the real production install happens.
- OAuth is installed only for the sandbox location (`eWe9cRDf0UmSSIBxBMAO`) — **not** the real
  Colaberry account yet.
- ngrok is still the OAuth redirect URI (`4654-...ngrok-free.app`) — ephemeral, will need
  re-syncing again if it restarts.

### Explicitly NOT done yet (do not assume otherwise)

- Real OAuth install against the production Colaberry GHL location — blocked on (a) confirming
  billing/plan implications with GHL, (b) a permanent domain (see below).
- GHL Conversations recording attachment and transcript delivery — deferred, spec/20 §7 has the
  full investigation trail (GHL's own upload endpoint's output fails its own validation).
- Fixing the Synthflow Cold Lead webhook 404 (the original alert that kicked off this session's
  investigation) — no longer urgent since shadow mode covers it, but the webhook URL itself is
  still stale/broken in Synthflow's dashboard and needs checking before live calling resumes.
- App-wide `logger.info()` being silently swallowed — `settings.log_level` is only ever wired
  into `uvicorn.run()`'s own logger, never into Python's root logger via `logging.basicConfig()`.
  Non-blocking, but affects observability everywhere, not just this feature.
- Staff portal for admissions/support assistants (see below) — planning only, no code yet.

### Next steps, in order

1. **Waiting on Ali**: DNS A record `cora.colaberry.com → 204.168.245.238`
   (BC ticket [10084773637](https://app.basecamp.com/3945211/buckets/15139308/todos/10084773637)).
2. Once DNS is live: reverse proxy (Caddy recommended — automatic Let's Encrypt) in front of
   `frontend`/`dashboard-api`/`api`, bind those services to `127.0.0.1` only.
3. Update the GHL Marketplace app's Redirect URI to the permanent domain, retire ngrok.
4. Confirm billing/plan implications, then do the real production Colaberry GHL install
   (spec/20 §9 has the exact repeatable procedure).
5. Build the staff portal — decided approach: separate portal (not role-gating the existing
   dashboard, which has no role concept anywhere today), individual accounts (`staff_users`
   table, bcrypt password hashes), Redis-backed sessions with httpOnly secure cookies. Needs
   the domain/TLS from steps 1-2 first — do not build the login flow over plain HTTP.
6. Separate, non-blocking cleanup: the app-wide logging gap (item above), and two clusters of
   pre-existing test failures worth triage — 5 tests in `test_enrolled_intent.py` /
   `test_ghl_adapter.py` / `test_inbound_call_processing.py` (predate this session), and 5
   slot-rebalancer timing tests in `test_outbound_jobs.py` (confirmed pre-existing on
   `feat/production-deployment-hardening` itself via a clean-checkout reproduction, not
   introduced by the branch merge).

---

## Session: 2026-08-23 — GHL→Cora call routing, New Lead priority, per-campaign dynamic prompts

**Branch**: `feat/call-launch-priority-routing` (cut from `feat/ghl-call-conversation-sync`) —
**merged and pushed to `feat/ghl-call-conversation-sync` this session** (commit `dcadd2e`,
fast-forward, no conflicts). Full design/decision trail in `directives/spec/21_call_launch_priority_routing.md`.

### What happened

1. **Problem**: Cold Lead is about to go live sharing the same Synthflow voice agent as New
   Lead. GHL currently triggers Synthflow's "Make Call" workflow *directly* for first-touch
   calls, completely bypassing Cora — no `ScheduledJob`, no visibility, no way to prevent a
   GHL-triggered call from colliding with anything Cora itself is scheduling at the same moment.
   Separately, `enter_campaign()`'s first-touch call used `run_at=now` with no spacing at all,
   unlike voicemail retries which were already on a shared 75s bucket grid.

2. **Built** (all on the merged branch, 835 unit tests passing, zero regressions vs. base):
   - `POST /v1/webhooks/leads/{campaign_type}` (`app/api/routes/call_intake.py`) — GHL will call
     this instead of Synthflow directly. Shared-secret auth (`CORA_INBOUND_WEBHOOK_SECRET`, new
     setting), find-or-create `lead_state` by phone, delegates everything else to
     `enter_campaign()`.
   - `enter_campaign()` now schedules via the same slot-aware helper voicemail retries use,
     closing the no-spacing gap.
   - `_compute_window_run_at()` gained priority/bump logic: a New Lead job can displace a
     *pending* Cold Lead job from a contested slot (single bump, version-checked optimistic
     concurrency, never touches claimed/running jobs) — New Lead is <2% of volume but
     time-sensitive, Cold Lead is the overwhelming majority and isn't.
   - Per-campaign dynamic prompt injection: `launch_new_lead_call()` now sends a full
     campaign-specific system prompt (`docs/synthflow-warm-lead-prompt.md` /
     `docs/synthflow-cold-lead-prompt.md`) as the outbound payload's `prompt` field.

3. **Dynamic-prompt mechanism required real trial and error against Synthflow's actual
   platform** (not just docs) — worth recording since it's non-obvious and easy to get wrong
   silently:
   - The standalone workflow-step `Prompt` field ("Pass the prompt for the Assistant") does
     **not** work as a full override — tested with a real call, completely ignored.
   - The working mechanism: a `Custom Variables` entry (`prompt` → `body.prompt`) on the
     workflow's "Make Phone Call" step, **and** the assistant's own saved prompt set to literally
     `{prompt}` (nothing else), **and** the assistant's Greeting Message field cleared (it
     otherwise always speaks first with a stale, hardcoded line referencing the discontinued
     Data Analytics bootcamp, which also biased the rest of the conversation even after the
     `{prompt}` fix). All three together, confirmed via a real call opening immediately with the
     injected test sentence.
   - Both Make Call workflow objects — `NewLeads` (`p6ihFj7HmplXM2WiuVsaC`, **enabled**, the one
     placing real calls today) and `ColdLeads` (`33J546NiXxUUIRCbywNVH`, **disabled** — Cold
     Lead hasn't launched yet, which is the entire reason this work exists) — got the Custom
     Variables mapping. The assistant-level fix (`{prompt}` + blank greeting) is shared
     automatically since both workflows call the same underlying assistant
     (`model_id 95fd0659-...`, "Cora - Outbound Admissions Agent - ColdL").
   - `execution/test_scripts/test_prompt_override.py` — standalone verification spike, POSTs
     directly to Synthflow bypassing Cora's job queue entirely. Kept in the repo as the
     reference for retesting this mechanism if Synthflow's behavior ever changes.

4. **GHL's actual current trigger payload confirmed** (captured from the live "Cora Outbound -
   New Leads" action, not guessed): Custom Data = `phone` (via a GHL Number Formatter step),
   `first_name`, `email`. No `campaign_name` field — the new intake endpoint infers campaign
   identity from the URL path instead. GHL's webhook action does support custom headers
   (confirmed via its `Headers` section), which is what makes the shared-secret auth viable.

### Explicitly NOT done yet (do not assume otherwise)

- **Hetzner has not been redeployed.** The merge/push above only updated the remote branch —
  production is still running whatever was deployed before this session. Needs, on the server
  (`/opt/cora-recap-engine`): `git pull && docker compose up -d --build` (a real rebuild, not
  just a restart — actual code changed, not only an env value).
- `CORA_INBOUND_WEBHOOK_SECRET` needs adding to the server's `.env` (separately from local —
  confirm with Kes whether this happened yet) before the new endpoint will accept anything.
- **GHL's cutover itself is deliberately deferred** — repointing GHL's New Lead and Cold Lead
  actions from Synthflow's URL to Cora's new endpoint is a separate, explicitly gated step for
  Kes to do once he's satisfied with testing; the direct-to-Synthflow trigger stays live as a
  fallback until then. See spec/21's Out of Scope section.
- **Unknown whether `shadow_mode_enabled` / `outbound_campaigns_paused` are still `true` on
  production** — both were `true` as of the 2026-07 session logged just above this one. If
  they're still set that way, the new endpoint will accept requests and schedule jobs correctly,
  but `launch_outbound_call_job` will no-op in shadow mode rather than placing real calls (this
  differs from this session's own prompt-override test calls, which bypassed the job queue
  entirely via the standalone script and were never subject to these flags). Check current state
  before assuming a live GHL cutover would actually dial anyone.
- Bare-IP HTTPS (`https://204.168.245.238`, no domain yet) may present a self-signed/non-CA
  certificate that GHL's outbound HTTP client could reject — untested. The DNS/reverse-proxy
  plan from the session above (`cora.colaberry.com`, blocked on Ali/DNS as of that session) would
  resolve this properly; worth checking whether that's landed since, before relying on the bare
  IP for the real GHL cutover.

### Next steps, in order

1. Confirm `CORA_INBOUND_WEBHOOK_SECRET` is set on the Hetzner server's `.env`, then
   `git pull && docker compose up -d --build`.
2. Check current `shadow_mode_enabled` / `outbound_campaigns_paused` state on production —
   decide deliberately whether the GHL cutover should happen before or after turning these off.
3. `curl` the new endpoint directly (command in this session's chat log) to confirm it responds
   correctly before touching any GHL config.
4. Check whether the bare-IP TLS cert issue actually blocks GHL (or whether DNS/reverse-proxy
   has landed since the 2026-07 session, making this moot).
5. Only then: Kes repoints GHL's New Lead and Cold Lead actions to the new Cora endpoint.

---

## Session: 2026-08-24 — Hetzner deploy, TLS via Caddy, GHL intake endpoint verified live

**Branch**: `feat/ghl-call-conversation-sync` (direct commits — infra-only, no feature branch needed
for this kind of change per this repo's convention).

### What happened

1. **Deployed yesterday's merged code to production**: `git pull && docker compose up -d --build`
   at `/opt/cora-recap-engine`. Confirmed `cora_inbound_webhook_secret` loaded correctly
   post-rebuild (it previously threw `AttributeError` — the code implementing it hadn't reached
   the server yet; a plain `.env` edit alone can never fix a missing-field error like that, only
   a real code deploy can).

2. **Discovered no TLS existed at all.** `docker compose ps` showed `api` exposed only on plain
   HTTP (`0.0.0.0:8000`), nothing listening on 443 — `curl https://204.168.245.238` returned
   connection refused. The `GHL_OAUTH_REDIRECT_URI=https://204.168.245.238/oauth/callback` value
   already sitting in `.env` was stale/aspirational, never actually reachable.

3. **Added Caddy as a reverse proxy** (`docker-compose.yml` + new `Caddyfile`, committed) for
   automatic HTTPS via Let's Encrypt, fronting a free `sslip.io` hostname
   (`204-168-245-238.sslip.io` — encodes the server's IP, needs no domain registration/account).
   Deliberately additive only: `api`'s existing plain-HTTP `8000:8000` binding was left untouched
   so nothing already depending on it (whatever Synthflow's completion webhook currently targets)
   could break. Locking that port down to `127.0.0.1` is a separate, later decision.

4. **Extended secret-sync debugging** — local `.env` and Hetzner's `.env` drifted on
   `CORA_INBOUND_WEBHOOK_SECRET` across several rounds: a plain `--no-deps` restart didn't
   actually reload the new value (Compose didn't detect the `.env` *content* change as requiring
   a container recreate — only `--force-recreate` guarantees a fresh environment load), and two
   rounds of manual copy/paste into `nano` still didn't produce a matching value even after a
   real recreate. Root-caused definitively via **SHA-256 hash comparison** — proves whether two
   secrets are identical without either side ever being exposed or printed, which settled it
   after a "manually confirmed, looks the same" visual check had already been wrong twice (easy
   to miss a single differing character in a 43-char random string by eye). Fixed by generating
   one fresh canonical value and setting it via `sed -i` in place on both sides, avoiding the
   manual retyping in `nano` that was the likely actual source of drift.

5. **Confirmed full end-to-end success**: `POST https://204-168-245-238.sslip.io/v1/webhooks/leads/new_lead`
   returns `202 Accepted` over real HTTPS (valid Let's Encrypt cert, verified via Caddy's
   `Via: 1.1 Caddy` response header) with matched-and-hash-verified secret auth. The GHL intake
   endpoint built in the 2026-08-23 session is now deployed and confirmed working in production
   — not just unit-tested against an in-memory DB.

### Recommendation flagged to Ali: get the real domain (`cora.colaberry.com`) live

The current TLS setup depends on `sslip.io`, a free third-party service that turns the server's
raw IP into a hostname Let's Encrypt will issue a certificate for. It correctly unblocked testing
today with zero registration or waiting, but it is **not** something to leave as the permanent
setup once real GHL lead traffic depends on it continuously. Two concrete risks, explained to Kes
in CEO-facing terms this session:
1. **Not owned or controlled by Colaberry** — an external free service; if it goes down or
   changes its policy, the integration breaks with no warning and no recourse.
2. **Tied to this specific server's IP address** — if the server ever moves (migration, scaling,
   disaster recovery), the address changes and every integration pointing at it (this one, and
   anything built on it later) breaks and needs manual reconfiguration everywhere it's
   referenced. A domain Colaberry owns can instead be repointed to a new IP in one place.

The DNS A record `cora.colaberry.com → 204.168.245.238` has been pending on Ali since the 2026-07
session (BC ticket
[10084773637](https://app.basecamp.com/3945211/buckets/15139308/todos/10084773637)) — worth
re-flagging now that there's a live, working dependency on the interim solution, not just a
hypothetical future need.

### Explicitly NOT done yet

- **GHL has not been repointed.** Both New Lead and Cold Lead workflow actions in GHL still
  trigger Synthflow directly — the new Cora endpoint is deployed and verified but nothing is
  actually using it yet. Deliberate, separate decision for Kes.
- `shadow_mode_enabled` / `outbound_campaigns_paused` current state was never rechecked this
  session — still unknown whether they're on or off right now. Check before assuming a GHL
  cutover would place real calls immediately versus silently no-op in shadow mode.
- The permanent domain is still not live — `sslip.io` is a functioning bridge, not the answer.
- Test `lead_state`/`scheduled_job` rows for the placeholder number `+15550001234` (created
  during this session's verification calls) are still sitting in production — harmless, not
  required to remove, but worth knowing they exist if anyone notices them while browsing the DB.

### Next steps, in order

1. Get Ali's DNS record live, then repoint the `Caddyfile` at the real domain (Caddy re-issues
   the certificate automatically on the next request once the hostname changes).
2. Check `shadow_mode_enabled`/`outbound_campaigns_paused` state before any GHL cutover.
3. Kes repoints GHL's New Lead and Cold Lead actions to the new Cora endpoint (exact URLs/header
   already given to him this session).
4. Optional cleanup: remove the `+15550001234` test rows from `lead_state`/`scheduled_jobs`.

---

## Session: 2026-08-24 (cont'd) — fixed voicemail-tier crash for contacts who also called inbound

**Branch**: `fix/voicemail-tier-campaign-name-drift` (cut from `feat/ghl-call-conversation-sync`,
merged and pushed same session, commit `85a6e32`, fast-forward, no conflicts).

### What happened

1. **Diagnosed a critical dashboard alert**: `process_voicemail_tier` failing with
   `Unknown campaign type: 'Inbound'` for contact `+16822812224`, job 12 days old. Traced the
   full path through the code and confirmed against real production data via SSH (`call_events`
   and `lead_state` queried directly on Hetzner):
   - The failing call itself was a completely ordinary **outbound New Lead** call (from Cora's
     `+19729921028` caller ID, to `+16822812224`, `hangup_on_voicemail`, 2026-08-11) — not a
     self-call, not an inbound misroute.
   - The same real contact separately called **into** Cora's own inbound line on other occasions,
     which set their `lead_state.campaign_name` to `"Inbound"`.
   - `process_voicemail_tier` (`voicemail_jobs.py`) was reading `lead.campaign_name` off the row
     in preference to the job's own payload, so by the time the outbound retry job ran, it read
     the now-drifted `"Inbound"` value instead of `"New Lead"`, and `tier_policy.get_tier_policy`
     correctly rejects `"Inbound"` (it's not a tier-retry campaign) — crashing the job every time
     it fired.
2. **Root cause**: a single `lead_state.campaign_name` field can't hold two independent facts at
   once (last outbound campaign vs. "this contact also called our inbound line") — whichever
   channel touches the row last silently overwrites the other's context.
3. **Fix**: `voicemail_jobs.py` now resolves `campaign_name` by trusting the job payload's own
   explicit value first (what the call was actually placed under), falling back to the row only
   when the payload didn't carry one — unchanged behavior for that case (GHL-sync /
   auto-created-row convenience the original fallback existed for).
4. **Tests**: 2 new regression tests in `test_voicemail_jobs.py` — one reproduces the exact bug
   (drifted row + explicit payload campaign → must not crash, must use the payload's campaign),
   one locks in the preserved fallback behavior when the payload omits campaign_name entirely.
   `test_voicemail_jobs.py`: 20/20 passing. Full suite: 1008 passed, 9 failed — confirmed via
   `git stash` that all 9 failures reproduce identically on the base branch (unrelated
   pre-existing flakiness in `channel_jobs`/`ghl_adapter`/`messaging`/`shadow_mode`/
   `enrolled_intent`/`inbound_call_processing`, none touching `voicemail_jobs.py`) — zero
   regressions from this change.
5. **Deployed to Hetzner**: merged to `feat/ghl-call-conversation-sync`, pushed, then
   `git pull && docker compose up -d --build` on the server. All 12 containers came up healthy;
   `worker-retries`/`worker-default` logs confirmed clean startup with jobs processing normally.

### Next steps

- The original failed job for `+16822812224` is still sitting in the dashboard as an unresolved
  critical alert from 12 days ago — safe to manually **Resolve** now that the underlying bug is
  fixed; it will not self-clear.
- Worth a quick scan for any *other* contacts with the same `lead_state.campaign_name = "Inbound"`
  + a pending/stuck outbound voicemail-tier job, in case this bug produced more than one silent
  failure historically.

---

## Session: 2026-08-24 (cont'd 2) — Cold Lead went live: 6 production bugs found and fixed same-day

Branch: all commits directly to `feat/ghl-call-conversation-sync` (this repo's convention — no PR
required for merges into it, see top-of-file branching rule). Every fix below was verified against
real production data via SSH before and after deploy, not just local tests.

### What happened, in order

1. **Cold Lead calls were routing to a dead workflow** (`e1520c8`). `get_synthflow_launch_url()`
   branched on `"cold"` in the campaign name to pick `SYNTHFLOW_LAUNCH_WORKFLOW_URL_Cold` — but
   that workflow (`33J546NiXxUUIRCbywNVH`) has no phone number attached and cannot place real
   calls. Only `SYNTHFLOW_LAUNCH_WORKFLOW_URL_New` (`p6ihFj7HmplXM2WiuVsaC`, phone
   `+19729921028`) is live. Fixed to always return the shared New workflow URL; campaign identity
   is now carried entirely through the dynamic `prompt` payload field, not URL routing. Confirmed
   via a real test call to Kes's own phone using the actual Cold Lead prompt.
2. **Prompt gap found from that real test call** (`81d035e`): the agent asked an open-ended "what's
   on your mind?" after the greeting instead of proceeding into the pitch, making outbound calls
   feel like the lead had called in. Added an explicit transition instruction after the Section 1
   greeting in both `docs/synthflow-cold-lead-prompt.md` and `docs/synthflow-warm-lead-prompt.md`.
3. **Critical: `docs/` was never baked into the Docker image** (`5823b6c`). Discovered while
   verifying the prompt fix — `_load_campaign_prompt()` raised `FileNotFoundError` inside the
   running container. `Dockerfile` never had `COPY docs/`, and `.dockerignore`'s blanket `*.md`
   rule excluded it even if it had. Confirmed severity by querying `scheduled_jobs`: **zero**
   `launch_outbound_call` completions since 3 days before this deploy — every real production
   call had been silently failing the entire time Cold Lead was supposedly live. Fixed both files;
   verified by loading both prompts from inside the rebuilt container.
4. **Dashboard hiding real scheduled calls** (`16e5ebb`). Kes reported Cold Lead's scheduled calls
   missing from the "Scheduled Actions" view. Traced to `LEAST(scheduled_job.run_at,
   lead_state.next_action_at)` in the dashboard query picking a stale, days-old `next_action_at`
   left over from a prior nurture-wait state over the genuinely fresh scheduled call. Fixed at the
   source: `enter_campaign()` now clears `next_action_at` on every campaign entry. Confirmed 5/7
   real Cold Lead contacts were hidden before the fix.
5. **All outbound calls misattributed to "New Lead" regardless of actual campaign**. Root cause:
   Synthflow's completion webhook self-reports a static `campaign_name` baked into the now-shared
   workflow's config — it does not echo what Cora actually sent at launch, and can't, now that
   both campaigns share one workflow (see fix #1). Fixed (`7bf2055`) by resolving
   `call_events.campaign_name`/`voice_agent` from Cora's own most recent *completed*
   `launch_outbound_call` job for the contact instead of trusting Synthflow's self-report; inbound
   calls untouched; falls back to the payload's own value when no launch job is found. Backfilled
   that day's misattributed rows directly in production, excluding one contact
   (`+15714782790`) whose most recent launch job had a blank campaign value rather than guessing.
6. **Cora's outbound dialer was repeatedly calling its own Inbound line**. `+16822812224`
   (confirmed via Synthflow's Agents dashboard: "Cora - Inbound Admissions Agent") had been dialed
   as an outbound "lead" 48 times since April — because 33 separate `lead_state` rows created from
   real inbound callers have `normalized_phone` incorrectly set to Cora's own inbound number
   instead of the caller's own number (a GHL-side data mapping bug, not yet root-caused or fixed —
   flagged as separate follow-up work). Stopgapped by setting `BLOCKED_DIAL_NUMBERS=+16822812224`
   on Hetzner's `.env` (the guard already existed in `outbound_jobs.py`, just unconfigured in
   prod) — confirmed loaded, no pending job was at risk at deploy time. Env-only change, no code
   commit; containers force-recreated to pick it up.
7. **Uncapped low-confidence-audio retry loop, found from a different angle of the same
   self-call investigation**: reviewing today's Call Logs turned up `+18666932332` ("Mazda
   Financial Services", an automated IVR) being called every ~15 minutes non-stop since May.
   Traced the mechanism: every call to an IVR produces a too-short/noisy transcript →
   `low_confidence_audio` intent → `_handle_low_confidence_audio()` called `enter_campaign(...,
   "cold_lead", ...)` **unconditionally, on every occurrence** — and `enter_campaign()` always
   resets the voicemail tier to 0 and schedules an immediate call. No cap, no backoff, no terminal
   state — unlike the structurally identical `_handle_partial_engagement()`, which retries twice
   with a 2h gap then escalates once. Fixed by removing the auto-retry/auto-escalate entirely:
   `_handle_low_confidence_audio` now only transitions the lead to `status="cold"` and schedules
   nothing further — a number that produces low-confidence audio once will keep doing so forever
   (IVR/wrong number/disconnected line), so any retry cadence just delays the same infinite loop.
   Confirmed via grep that `handle_intent()`'s dispatch table has no campaign gating, so this
   applied identically to New Lead, Cold Lead, and Inbound-originated contacts alike. 2 tests
   updated in `test_live_call_intents.py`. Full suite: 1040 passed, 5 failed — same 5
   pre-existing flaky failures as before (`MagicMock` vs `int` in `app/worker/claim.py:270`,
   unrelated), confirmed zero regressions from this change.

### Explicitly NOT done yet

- **GHL-side root cause of the `+16822812224` phone mismapping (item 6) is unresolved.** The
  `BLOCKED_DIAL_NUMBERS` fix is a stopgap on Cora's side only; the 33 `lead_state` rows still have
  the wrong `normalized_phone` value, and whatever GHL workflow is writing Cora's own inbound
  number into new inbound-caller contacts' phone field is still doing so. Needs a GHL-side
  investigation, not a Cora-side one.
- **`+15714782790` was excluded from the campaign-attribution backfill** (item 5) — its most
  recent launch job had a blank `campaign_name`. Never manually resolved; still shows whatever
  attribution it had before the fix.
- **Same auto-retry design gap identified in `partial_engagement`, `interested_not_now`,
  `uncertain`, `failed_booking`, and unconfirmed `human_transfer_request` intents — but for
  Inbound-originated calls specifically, not fixed yet.** All five schedule a future outbound
  call (either directly, or via the `nurture` → `nurture_scheduler` → Cold Lead pipeline) with no
  campaign-awareness, meaning someone who merely calls Cora's Inbound line and has an ambiguous
  conversation — never asking for a callback, never booking — can still end up auto-enrolled into
  an outbound calling campaign days later. Flagged to Kes; scope of the fix (skip auto-retry
  specifically for `campaign_name == "Inbound"`, or something narrower) not yet agreed.

### Next steps

1. Investigate the GHL workflow responsible for writing `normalized_phone` on new inbound-caller
   contacts — find why it's writing Cora's own inbound number instead of the caller's.
2. Decide and implement the Inbound-campaign auto-retry scope boundary (item above).
3. Manually resolve `+15714782790`'s campaign attribution if/when the real value is known.

---

## Session: 2026-08-24 (cont'd 3) — closed out every uncapped retry loop found in the item-7 audit

Follow-up to the "Explicitly NOT done yet" list above. Walked through each flagged intent handler
one at a time with Kes, decided the right terminal behavior for each, and implemented all of them
same session. All commits directly to `feat/ghl-call-conversation-sync`.

### What happened, in order

1. **`partial_engagement` → no retry** (same reasoning as `low_confidence_audio`, same session as
   item 7 above): removed the capped-retry-then-escalate design entirely. Now calls the same
   `_mark_cold_no_retry()` terminal action `low_confidence_audio` uses. Removed the now-unused
   `PARTIAL_ENGAGEMENT_RETRY_CAP` constant and its counter helper.
2. **Traced `interested_not_now`/`uncertain` end-to-end** for a Cold Lead contact: confirmed they
   never actually change `campaign_name` for a lead already in Cold Lead (no switch rule exists
   for that transition), but they DO set `status="nurture"` + `next_action_at`
   (`NURTURE_DELAY_DAYS` env — **2 days in production, not the code default of 7** — found via
   direct `.env` check), and `nurture_scheduler.py` graduates that back into a fresh tier-0 Cold
   Lead call automatically. No cap ever existed on this path.
3. **Audited for other uncapped loops** given the above pattern. Found two more genuinely uncapped
   handlers (`failed_booking`, and `human_transfer_request` when unconfirmed) and confirmed the
   voicemail-tier engine itself (`tier_policy.py`) is fine — it has a real terminal tier "3".
   Production query (`scheduled_jobs` grouped by `contact_id` + `intent_reason`) turned up one
   contact, `+19592022210`, with **83 accumulated retries since April** across
   `callback_with_time` (52), `transfer_requested` (13), `booking_retry` (8), `callback_request`
   (6), `call_later_no_time` (4) — traced to `lead_state.normalized_phone` for that contact (and 3
   others in the same query) being `+16822812224`, the same self-call mismapping bug from item 6,
   just surfacing through different handlers this time. Zero currently-pending jobs under any of
   these reasons — nothing actively looping right now, `BLOCKED_DIAL_NUMBERS` already covers it.
4. **New variant of the mismapping bug found in the same audit**: one contact,
   `+16153199706` (`status="closed"`, not currently at risk), has `normalized_phone` set to
   `+19729921028` — Cora's own **Outbound** caller ID, not the Inbound one. Same bug, opposite
   direction; this number was not yet in `BLOCKED_DIAL_NUMBERS`.
5. **Decided and implemented terminal behavior for every flagged path**:
   - `failed_booking` / unconfirmed `human_transfer_request`: these carry real signal (an actual
     booking/transfer attempt happened), so retry isn't wrong in principle — capped at 2 each
     (`FAILED_BOOKING_RETRY_CAP`, `HUMAN_TRANSFER_RETRY_CAP`), then fall through to
     `_mark_cold_no_retry()` instead of looping forever.
   - `callback_request` / `callback_with_time` / `call_later_no_time`: deliberately left uncapped
     — explicit lead asks ("call me back"); a cap would break the legitimate case. Residual risk
     there is intent misclassification, not the retry policy.
   - `interested_not_now` / `uncertain`: the Cold-Lead-only check from item 7 was broadened to
     also cover `campaign_name == "Inbound"` — a lead who called *us* and gave one ambiguous
     answer must not get auto-enrolled into an outbound campaign days later just because they
     didn't explicitly ask for a callback or book. New Lead is untouched — still gets the
     legitimate one-time nurture-then-downgrade into Cold Lead. Helper renamed
     `_is_cold_lead` → `_blocks_nurture_retry` to reflect the broadened scope.
   - `BLOCKED_DIAL_NUMBERS` extended to `+16822812224,+19729921028` (both of Cora's own Synthflow
     numbers now blocked from ever being dialed as a "lead"). Also cleaned up a pre-existing
     duplicate `BLOCKED_DIAL_NUMBERS` line in the local `.env` while making this change.
6. **Tests**: added/updated across `test_intent_actions.py` and `test_live_call_intents.py` —
   cap-boundary tests (below-cap-still-retries / at-cap-marks-cold) for both `failed_booking` and
   `human_transfer_request`, and Inbound-scoped no-retry tests for both `interested_not_now` and
   `uncertain` (alongside the existing New-Lead-still-nurtures regression tests). Full suite:
   1049 passed, 5 failed — same 5 pre-existing flaky failures as every other run this session
   (`MagicMock` vs `int` in `app/worker/claim.py:270`, unrelated), zero regressions.
7. **Updated `directives/spec/06_architecture.md`** to document the full current state of every
   live-call intent handler's retry/terminal behavior in one place.

### Incidental finding — secrets surfaced in an AI conversation

Editing the local `.env` (to update `BLOCKED_DIAL_NUMBERS`) triggered an automatic "file changed
on disk" diff that put the entire file's contents — including live `GHL_API_KEY`,
`GHL_CONVERSATIONS_API_KEY`, `OPENAI_API_KEY`, `SYNTHFLOW_API_KEY`, and `POSTGRES_PASSWORD` — into
the Claude Code conversation context. Not triggered by any print/cat command, just a side effect
of the harness's edit-tracking. Flagged to Kes in the same session; no values were repeated back.
**Worth a credential rotation if this needs to be treated as a real exposure** — not yet decided
or actioned.

### Explicitly NOT done yet

- The credential rotation question above.
- The underlying GHL-side phone-mismapping root cause (item 6 from the prior session) is still
  unresolved — this session's fixes are all Cora-side stopgaps/policy fixes, not a fix to GHL
  itself.
- `+15714782790`'s campaign attribution still unresolved (unchanged from prior session).

### Next steps

1. Decide on the credential rotation question.
2. Investigate the GHL workflow responsible for writing Cora's own numbers into new contacts'
   `normalized_phone` field (both the Inbound and now-confirmed Outbound variants).
3. Deploy this session's changes to Hetzner (code + the `BLOCKED_DIAL_NUMBERS` env update).

## Session: 2026-08-24 (cont'd 4) — urgent-escalation guard (branch `feat/lead-escalation-suppression`)

### What prompted this

Kes pasted a real call log for one lead (Deborah): a human rep (RS) called and left a voicemail
at 2:40 PM; at 2:54 PM an inbound Synthflow call ("Cora - Inbound Admissions Agent") booked her a
callback with an Admissions Advisor after she asked to speak with a human; at 3:12 PM an unrelated
outbound campaign trigger cold-pitched her the AI Systems Architect Accelerator as if none of that
had happened. Separately, the transcript also showed the bot accepting "Two PM" as a booking time
though it had only offered 10:30/11:30/12:30, and the GHL record shows the appointment landed at
3:00 PM, not the 2:00 PM confirmed verbally — both are Synthflow-hosted-action bugs (slot
validation + a timezone step), not fixable in this repo; not addressed this session.

### Investigation

- Confirmed via code read: neither `app/core/campaigns.py::enter_campaign()` nor
  `app/worker/jobs/outbound_jobs.py::launch_outbound_call_job()` — nor
  `POST /v1/webhooks/leads/{campaign_type}` (`call_intake.py`), which calls `enter_campaign()`
  unconditionally — ever checked whether a lead had a recent escalation before dialing. This
  wasn't a regression; the check never existed (`directives/spec/dashboard/12_open_questions.md`
  OQ-07 explicitly deferred any GHL appointment integration in v1).
- Initially scoped this as "poll GHL for appointment/tag data" (Kes's original ask), but a live
  Synthflow trace Kes pasted mid-session (a `GET /contacts/search/duplicate` call from an agent
  literally named "Cora - Inbound Admissions Agent") showed the 2:54 PM escalation call is Cora's
  own inbound Synthflow call, not an external GHL-native bot. That means the escalation is already
  captured in `call_events.detected_intent` and already scores "urgent" in the existing Sales
  Queue (`dashboard_metrics.py::_INTENT_SCORES`) — no new GHL integration needed for the confirmed
  bug. Re-scoped with Kes's sign-off to ship only the pre-call gate this session; GHL-native
  (non-Cora-call) escalation polling deferred as a separate ticket — see
  `directives/spec/22_urgent_escalation_guard.md` Out-of-scope, which also flags that GHL's public
  docs list an inconsistent `Version: v3` header for the appointments endpoint (vs. `2021-07-28`
  used everywhere else in this integration) that would need live verification before shipping.

### What shipped

1. **`app/core/escalation_guard.py`** (new) — `check_urgent_unresolved(session, contact_id)`.
   Blocks when the most recent `call_events` row for a contact in the last 30 days has
   `detected_intent` in `{human_transfer_request, callback_request, callback_with_time, enrolled}`
   and `lead_state.sales_outcome` is not yet set (i.e. no rep has triaged it via the Sales Queue).
   Deliberately narrower than `_INTENT_SCORES`'s "urgent" tier — that tier also includes
   `re_engaged`, which means "call this lead more," not "a human already took over." No schema
   change — reads existing `call_events`/`lead_state` columns only.
2. **`enter_campaign()` gate** — checked right after the existing pause-flag checks; skips entry
   entirely and logs a `warning`-severity `outbound_suppressed_urgent_escalation` exception.
3. **`launch_outbound_call_job()` gate** — belt-and-suspenders, checked right after the existing
   blocked-dial-number guard; cancels the job + same exception type. Catches jobs already
   scheduled before the escalation, or entered via nurture scheduler / voicemail-tier retries
   (neither goes through `enter_campaign()`).
4. **Tests**: `tests/unit/test_escalation_guard.py` (10 new), plus 2 new tests each in
   `test_campaigns.py` and `test_outbound_jobs.py`. Full suite: 1004 passed (up from 1000),
   41 pre-existing failures unchanged (confirmed via `git stash` — all `ModuleNotFoundError:
   openai`-cascade, local-env-only, present on the base branch too; zero regressions).
5. **`directives/spec/22_urgent_escalation_guard.md`** (new) — full spec per this repo's Five
   Primitives (problem statement, acceptance criteria, constraints, out-of-scope, eval design).

### Explicitly NOT done yet

- GHL-native escalation ingestion (a human rep tagging a contact directly in GHL, or an
  appointment with no associated Cora call) — needs Kes to confirm/grant calendar+tag scopes on
  the GHL Private Integration token and a live test of the (currently unverified) appointments
  endpoint before it's safe to build against.
- The two Synthflow-hosted-action bugs from the original transcript (slot validation accepting an
  unoffered time; the 2 PM confirmed vs. 3 PM created timezone mismatch) — live in Synthflow's
  custom-action config, not this repo.
- The separately-tracked, still-open `lead_state.do_not_call` gap in `launch_outbound_call_job`
  (not touched by this change).
- ~~Not yet merged into `feat/ghl-call-conversation-sync` or deployed to Hetzner~~ — **done
  2026-08-25**: Kes confirmed the debrief, merged `feat/lead-escalation-suppression` →
  `feat/ghl-call-conversation-sync` (fast-forward, `9702521..764b4ee`), pushed, and redeployed
  Hetzner (`docker compose up -d --build`). `migrate` ran clean (no schema change in this
  release), `pgbouncer`/`postgres` healthy, all 11 services `Up` post-rebuild. Live in production.

### Next steps

1. Decide whether to open a follow-up ticket for GHL-native escalation polling (a human rep
   tagging a contact directly in GHL, or an appointment with no associated Cora call — see
   spec/22 Out-of-scope), and separately whether to escalate the two Synthflow-hosted-action bugs
   (slot validation, 2 PM/3 PM timezone mismatch) to whoever owns that Synthflow config.

## Session: 2026-08-25 — staff call quality analysis (branch `feat/call-quality-analysis`)

### What prompted this

Kes asked whether recordings between human sales reps/support staff and leads/students (placed
through GHL's own native dialer, not Cora/Synthflow) could be pulled, transcribed, and quality-
scored — something Cora had zero visibility into before this session. Built in explicit stages
per this repo's spec-first rule, with live verification against real GHL/production data before
writing permanent code at every step (see `directives/spec/23_staff_call_quality_analysis.md` for
the full spec).

### Key discoveries, in order

1. **GHL exposes recording + transcription endpoints natively** — `GET .../recording` and
   `GET .../transcription` — but the current `GHL_API_KEY` token has no Conversations scope at
   all (confirmed live: 401 "not authorized for this scope"). There's already a second,
   correctly-scoped key in `.env` (`GHL_CONVERSATIONS_API_KEY`, built for the 2026-07-16
   InternalComment write path) that the read side had simply never used — not a missing scope,
   a wrong-key bug in the first draft of the discovery test.
2. **GHL is not transcribing calls on this account** — confirmed live against a real 4-month-old
   completed call (`400 CONVERSATIONS_MSG_RECORDING_NOT_FOUND`), ruling out a processing-delay
   explanation. Pivoted the "use GHL's transcript" plan (Kes's original preference) to Whisper —
   confirmed working end-to-end live (real GHL recording, 731,884 bytes, → OpenAI transcription,
   ~6s round trip).
3. **Rep identity lives on the message (`userId`), not the conversation** — confirmed via a full
   raw-object dump. Per Kes: no static rep roster needed, use whatever GHL reports per call.
4. **Lead-vs-student routing field found, but ambiguous** — three near-duplicate GHL picklist
   fields (`Who you are`, `Select an option that best describes you` ×2) share identical options
   (`Potential Student`/`Current Student`/`Business or Partner`) — likely leftover form
   duplicates; the one sample contact checked had none of them populated. Per Kes: check all
   three, persist each one's raw value on every row, decide which is authoritative once real
   data accumulates — do not consolidate now.
5. **Compliance-disclosure content sourced, not invented** — pulled directly from
   `docs/synthflow-warm-lead-prompt.md` / `docs/synthflow-cold-lead-prompt.md` §5 (identical in
   both): dual pricing transparency, no guaranteed-job-placement language, consent before
   SMS/booking, closed DA bootcamp, honest scholarship answer.
6. **Support rubric judges each call against what was actually requested** — per Kes's explicit
   direction. The scoring prompt has the model identify the caller's specific request from the
   transcript itself first, then scores resolution against that — GHL's support-ticket fields
   (`Support Issue`, `What is your issue related to?`, and the student's own post-call CSAT
   survey answers, all discovered in the 85-field custom-field dump) are supporting context only,
   since they can't be reliably tied to *this specific* call (no per-field timestamp, up to 4
   stale numbered ticket slots).

### What shipped

1. **`app/adapters/ghl.py`** — `api_key_override` (use `GHL_CONVERSATIONS_API_KEY` instead of the
   contacts-only `GHL_API_KEY`), `search_conversations()`, `get_message_recording()`,
   `get_message_transcription()`. 15 new tests.
2. **`app/adapters/openai_client.py`** — `transcribe_audio()`, same retry/error shape as
   `chat_completion()`. 8 new tests.
3. **`migrations/versions/0021_staff_call_quality.py`** + **`app/models/staff_call_quality.py`**
   — new table, not yet applied to production (ships with this branch's deploy).
4. **`app/core/call_classification.py`** — `classify_from_known_signals()` (GHL fields →
   `enrollment_date` → Cora's own call history) and `classify_from_transcript_ai()` (last-resort
   fallback). 26 tests — caught a real bug: the first draft of the AI-classification prompt had
   unescaped `{ }` around a literal JSON example, which Python's `.format()` silently
   misinterpreted as a template field and would have crashed every AI classification call in
   production. Fixed before it ever ran for real.
5. **`app/core/ghl_support_context.py`** — pulls issue category/description/CSAT fields from a
   raw GHL contact. 8 tests.
6. **`app/core/call_quality_scoring.py`** — sales + support rubric prompts and `score_call()`,
   with a call-outcome gate (no score for non-connected or <20s calls). 15 tests.
7. **`app/worker/jobs/staff_call_quality_jobs.py`** — periodic scan job, same
   claim/run/reschedule shape as `webhook_recovery_jobs.py`; 15-minute interval, 24h lookback,
   20-per-cycle cap, per-item error isolation. 19 tests.
8. **Off-by-default safety gate**: `STAFF_CALL_QUALITY_SCAN_ENABLED` (new setting, defaults
   `false`) — added after realizing the job as designed would otherwise auto-start scanning every
   sales/support call location-wide the moment it's deployed, spending real OpenAI transcription/
   scoring credits with no explicit opt-in. Gated inside `_run_scan_cycle()`; job still
   self-reschedules on its normal cadence but no-ops (no GHL calls, no OpenAI calls, no rows)
   until Kes flips it on.
9. **`directives/spec/23_staff_call_quality_analysis.md`** (new) — full spec per this repo's Five
   Primitives.
10. **`.env.example`** — documented `GHL_CONVERSATIONS_API_KEY` (was previously undocumented
    despite being live in production since 2026-07-16), `OPENAI_MODEL_CALL_TRANSCRIPTION`,
    `STAFF_CALL_QUALITY_SCAN_ENABLED`.

Tests: 94 new this session, full suite 1125 passed / 11 failed — same 11 pre-existing,
unrelated local-environment failures confirmed via `git stash` comparison both before and after
each major addition; zero regressions.

### Explicitly NOT done yet

- **Dashboard page** — no UI to review scored calls yet; data is queryable directly from
  `staff_call_quality`.
- **Historical backfill** — the scan job only picks up calls in its rolling 24h lookback window
  going forward; `GET /conversations/search`'s `lastMessageType` filter reflects a conversation's
  *most recent* message only, so it isn't reliable for a one-shot backfill (see spec/23).
- **Live end-to-end test of the actual scan job** — every individual piece (GHL reads, Whisper
  transcription, classification, scoring) was live-validated against real production data before
  being written permanently, but the full job hasn't been run together outside of mocked unit
  tests. Recommended before flipping `STAFF_CALL_QUALITY_SCAN_ENABLED` on.
- Not yet committed, merged, or deployed — awaiting Kes's review per the Pre-Ship Debrief Rule.
  Given the real dollar cost once enabled, this one especially should get a live test run before
  `STAFF_CALL_QUALITY_SCAN_ENABLED=true` goes into production `.env`.
- Which of the three duplicate GHL routing fields is actually authoritative — needs real
  accumulated data to decide (that's the whole point of persisting all three).

### Next steps

1. Kes reviews the rubric prompts and routing logic before this goes live for real.
2. Merge `feat/call-quality-analysis` → `feat/ghl-call-conversation-sync`, redeploy Hetzner (with
   `STAFF_CALL_QUALITY_SCAN_ENABLED` left `false` initially).
3. Once deployed, manually trigger one scan cycle against a small, known set of real calls to
   sanity-check output before enabling the recurring schedule for real.
4. After enough data accumulates, decide which of the three duplicate GHL picklist fields is
   authoritative and consider consolidating (or confirm with Kes they're each genuinely used by
   different forms and should stay separate) — now a secondary check behind GHL tags.

## Session: 2026-08-25 (cont'd) — dashboard card, GHL-tags routing signal, do_not_call gate

### Dashboard card

Added a "Staff Call Quality" tile (dashboard home page, Analytics group) linking to a new
`/staff-call-quality` page: 5 stat tiles (scanned/connected/analyzed/flagged/avg-score-by-type) +
a recent-calls table (time, rep, type, score, summary, flag). Backend: `GET
/dashboard/staff-call-quality` → `get_staff_call_quality_summary()` in `dashboard_metrics.py`.
Shows an explicit empty-state banner (not just a blank table) explaining the scan is off by
default, since the card is visible immediately on deploy but has nothing to show until
`STAFF_CALL_QUALITY_SCAN_ENABLED` is turned on. Testing this against a real SQLite DB (not just
mocks) caught a real bug: `call_time` came back as a plain string via raw SQL on SQLite, not a
datetime object, crashing `.isoformat()` — fixed with the same defensive
`hasattr(x, "isoformat")` pattern already used elsewhere in this file. Likely SQLite-only (Postgres
returns real datetime objects for timestamp columns even via raw SQL), but worth having caught
either way. 4 new backend tests (real SQLite data) + frontend `npm run build` verified clean
(typecheck passes; `npm run lint` itself is broken pre-existing/unrelated — `next lint` errors on
its own invocation).

### GHL tags as the primary classification signal

Kes reviewed three real GHL contacts and pointed out their `tags` array (a different field from
the customFields picklists discussed earlier) — populated on all three samples, where the
picklist fields were empty on every contact checked. Kes's rule, added as the *first* check in the
priority chain (ahead of the picklist fields): any tag containing "student" or "enrolled" → student;
tags present but none matching → lead (Colaberry explicitly tags the enrolled-student exception,
not every lead) — but an empty tag list is treated differently and falls through rather than
defaulting to "sales" on zero information. `app/core/call_classification.py` updated
(`extract_classification_signals()` now pulls `contact["tags"]`; `classify_from_known_signals()`
checks it first); `staff_call_quality` gained a `ghl_tags` column (audit trail, same pattern as the
picklist-field snapshots) — folded directly into migration `0021` since it hadn't been applied to
production yet, rather than adding a churny follow-up migration. 8 new tests in
`test_call_classification.py`, 1 new job-level test confirming tags win over a contradicting
picklist value.

### `lead_state.do_not_call` gate

Separate, smaller ask folded in alongside the above: close the previously-known, separately-tracked
gap where `launch_outbound_call_job` never checked `lead_state.do_not_call` before dialing (open
since the 2026-07-15 session). Implemented with the exact same belt-and-suspenders pattern as the
urgent-escalation guard from earlier this session (spec/22): a check in `enter_campaign()` (direct
attribute read — `lead` is already loaded) and a matching check in `launch_outbound_call_job()`
(new `_is_do_not_call()` helper, DB lookup by `contact_id` since the job only has payload data) —
both cancel + log an `outbound_suppressed_do_not_call` exception rather than silently dropping the
lead. Adding this guard exposed an ordering issue in 4 existing tests: with the new check running
before the escalation guard, `_is_do_not_call()`'s real implementation was hitting a `MagicMock`
session and returning a truthy mock instead of `False`, incorrectly short-circuiting those tests —
fixed by explicitly patching `_is_do_not_call` to `False` in every test that expects to proceed
past it. 4 new tests (2 campaigns, 2 outbound_jobs) plus the 4 fixed.

Full suite after all of the above: 1145 passed, same 11 pre-existing unrelated failures.

### Merged + deployed — 2026-08-25

Kes confirmed the debrief, merged `feat/call-quality-analysis` → `feat/ghl-call-conversation-sync`
(fast-forward, `764b4ee..6da5480`), pushed, and redeployed Hetzner. `migrate` applied `0020 -> 0021`
(new `staff_call_quality` table) cleanly; all 11 services `Up`; frontend build includes
`/staff-call-quality`. Live-verified `GET /dashboard/staff-call-quality` against production —
returns the expected zeroed state (`total_scanned: 0`, etc.) since `STAFF_CALL_QUALITY_SCAN_ENABLED`
is still `false`. Everything from this session (spec/22's escalation guard, spec/23's call-quality
pipeline + dashboard card + GHL-tags routing + the do_not_call gate) is now live in production.

## Session: 2026-08-25 — "spam likely" GHL tag guard on outbound dialing

Closes the "spam likely" part of finding #3 from the 2026-07-17 session (a contact GHL had tagged
do-not-contact/"spam likely" from a stale prior interaction got a full re-engagement pitch anyway,
because nothing at dial time reads GHL's own tags). Scoped down to just this one tag rather than
the full DNC-tag-ingestion project that finding also raised — that still needs its own spec.

Branch `feat/spam-likely-tag-guard` (cut from `feat/ghl-call-conversation-sync`). Added
`_has_spam_likely_tag(contact_id, settings)` to `app/worker/jobs/outbound_jobs.py`: live
`GHLClient.get_contact()` lookup, case-insensitive match against the contact's GHL `tags` for
`"spam likely"`. Wired into `launch_outbound_call_job` at the same belt-and-suspenders checkpoint
as the existing `do_not_call` guard — on a match, cancels the job and raises
`outbound_suppressed_spam_likely_tag` (warning). Short-circuits (no GHL call) when `contact_id` is
actually a bare phone number rather than a real GHL ID, and fails open (logs + allows the call) on
any GHL read error, matching the non-fatal GHL-read pattern used elsewhere in this codebase —
deliberately not fail-closed, since a GHL outage blocking all outbound dialing would be a worse
failure mode than occasionally missing this one tag.

7 new tests in `test_outbound_jobs.py` (guard fires/passes, case-insensitivity, no-match, phone
short-circuit, GHL-error fail-open). Full suite: 1177 passed, same 7 pre-existing unrelated
failures (confirmed via `git stash` — identical failures with this change removed).

Merged `feat/spam-likely-tag-guard` → `feat/ghl-call-conversation-sync` (fast-forward,
`e06a514..a5c3d25`), pushed, redeployed Hetzner via `scripts/deploy.sh`. No new migration in this
change. Both health checks (`API`, `Dashboard`) returned `ok` post-deploy; all 12 services `Up`.
Not yet live-verified against a real GHL contact carrying the tag (the manual test-call route only
ever passes a phone number as `contact_id`, which this guard short-circuits on) — would need a
real sandbox contact tagged `spam likely` run through the actual campaign-enrollment flow to
confirm end-to-end; flagged to Kes as an open gap, not yet done.

## Session: 2026-08-26 — Portfolio walkthrough video of the ops dashboard (no code changes)

**Not a feature-development session** — no branch cut, `git status` on
`feat/ghl-call-conversation-sync` confirmed clean before and after. Recorded here only because
it changed local-machine/session state that a future session might otherwise be confused by.

Kes asked for a walkthrough video of the app, following an external "Walkthrough Video Production
Skill" package (`C:\Users\keset\Downloads\Walkthrough Video Production Skill - Desktop Test`, not
part of this repo). Ran in **Mode 1 (Automated Production)** — Claude Code operated the real local
app via Playwright, generated narration via Kokoro TTS, and assembled the final video via ffmpeg,
all already installed/cached on this machine from prior use (no new installs needed except
Kokoro's ~120MB model weights, downloaded to `~/.cache/kokoro/` with Kes's approval).

**What got built, and where (all outside this repo — `C:\Users\keset\cora-walkthrough-output\`):**
- `final/cora_walkthrough_final.mp4` — 1:35, 1440×900, 5-scene tour (Operator Console → Sales
  Queue → Voice Performance → Staff Call Quality → System Controls) with narration and a
  synthetic cursor overlay (Playwright doesn't capture the real OS pointer).
- `storyboard.md`, `narration-script.md`, `transcript.md`, `revision-log.md` — full production
  paper trail, evidence-tier-tagged per claim (spec-only vs. actually-observed).

**Local dev stack stood up for this, using this repo's own `docker-compose.yml` unmodified:**
Postgres/Redis/PgBouncer/API/dashboard-api/worker-default/frontend brought up locally
(`DATABASE_URL=postgresql://...@localhost:5433/cora`, a fresh volume — no real data was ever in
it). Seeded with clearly-fake data only: 10 `demo-*` contact_id rows in `call_events`/`lead_state`,
6 in `staff_call_quality`, 3 `alert_events` tagged `[DEMO]` in their message text — all fictional
names/transcripts, safe to leave or wipe. **As of this session's end, this local stack was left
running and this seed data was left in place** — Kes had not yet said whether to tear it down when
the session wrapped; a future session finding unfamiliar `demo-*` rows in the local dev DB or
Docker containers up that nobody remembers starting should check here first before assuming
they're a bug.

**One real bug found and fixed for the recording, in a way that didn't touch the repo:** the
frontend's Next.js rewrite proxies to `DASHBOARD_API_URL`, which `.env` correctly sets to
`http://localhost:8001` for non-Docker local dev — but that's wrong for the frontend *container*
talking to a sibling `dashboard-api` container, which needs the Docker-internal hostname. Fixed by
passing `DASHBOARD_API_URL=http://dashboard-api:8001` as a shell-level env var into
`docker compose build frontend` (overrides the `.env` value for that one build only) rather than
editing `.env` or `docker-compose.yml`. This is the same class of issue already documented in
memory/architecture notes elsewhere ("Docker internal hostname vs. localhost") — if it recurs,
the fix is that build-arg override, not a `.env` change.

**Still open, needs Kes:**
- Final watch-through/approval of the assembled cut — not yet given as of this entry.
- Video duration (1:35) came in short of the "3-5 min" target Kes gave at intake; flagged rather
  than silently padded. Kes's call: extend, or accept as a tighter highlight reel.
- Minor, accepted issue: the System Controls scene briefly (~0.5s, during a silent pre-narration
  beat) flashes a real local-dev-only config warning (`GHL_FIELD_MARK_AS_LEAD` not set in this
  `.env`) before it's hidden — logged in the revision log, not blocking.
- Whether to tear down the local Docker stack / demo data described above.

---

## Session: 2026-08-26 — normalized_phone agent-line corruption fix (spec/24)

**Branch**: `fix/normalized-phone-agent-line-corruption` (cut from
`feat/ghl-call-conversation-sync`), merged and deployed same session.

### What happened

Kes brought a `blocked_dial_number` critical alert (contact `+13104186986`,
job `372fe32c…`) plus 4 `outbound_suppressed_urgent_escalation` warnings for
triage. The 4 warnings were confirmed working-as-designed (spec/22) and
safe to ignore. The critical alert led to a real bug: `lead_state.normalized_phone`
was corrupted to Synthflow's own agent line (`+16822812224`) on 35 prod rows.

Root cause: `ai_jobs.py` and `lifecycle_jobs.py` both derived
`normalized_phone` for new inbound-caller stubs with
`phone_number_from → phone_number_to → ...`, assuming `phone_number_from`
is the lead's number. Checked against ~28k real `call_events`: `phone_number_to`
matches `contact_id` ~78-80% of the time (both directions); `phone_number_from`
matches under 2% — it's almost always Synthflow's own line. An initial fix
attempt made this direction-aware (mirroring `conversation_context.py`'s
pattern) but prod data disproved that too — the correct fix is
direction-independent: always prefer `phone_number_to`. Full writeup:
`directives/spec/24_normalized_phone_agent_line_fix.md`.

**Fixed**: fallback order in both files; `campaigns.py::enter_campaign()`
now also falls back to `contact_id` as the dial target when `normalized_phone`
is empty and `contact_id` is phone-shaped, so a missing/corrupted
`normalized_phone` no longer means a lead silently never gets called. 4 new
regression tests. Full suite: 1159 passed, same 7 pre-existing failures as
baseline (confirmed via `git stash` diff). Merged to
`feat/ghl-call-conversation-sync` (33a0557), pushed, Hetzner redeployed and
confirmed on the new commit with all containers healthy.

**Backfill**: Kes ran the 35-row `normalized_phone` backfill on prod directly
(not via this session). Verified after: 35 → 1 remaining row with
`normalized_phone = '+16822812224'`.

### Follow-up, same session: `+16822812224` ghost-contact investigation + spec/25

**Investigation of the `+16822812224` lead_state row**: not a real lead.
`call_events` targeting it go back to 2026-04-22 (64 rows, several
`completed`) — long before its `lead_state` row existed (created
2026-08-07). `app/adapters/synthflow.py::launch_new_lead_call()` never sends
a `contact_id` to Synthflow, only `phone`; Synthflow's completion webhook has
no real identity to echo back, so the normalizer falls back to the dialed
number itself. Each of the pre-08-07 calls was almost certainly a different
real lead whose `normalized_phone` (or job payload) had already been
corrupted to the agent line by the same bug class spec/24 fixed — Cora just
has no way to trace which leads now, since the corruption erased that link
before the call was placed. The `lead_state` row itself was created on
2026-08-07 when an inbound call event where both `phone_number_from` and
`phone_number_to` were `+16822812224` (Synthflow calling its own line, likely
a self-test ping) resolved `contact_id` to the agent line via `ai_jobs.py`'s
new-inbound-caller stub path. Once it existed, it re-entered New
Lead/Cold Lead campaigns normally (Aug 13/18/24 outbound rows) — Cora dialing
its own agent line "as a lead." Kes labeled it not-a-contact directly rather
than a DB deletion.

**spec/25 — `conversation_context.py::_fetch_ghl_messages()` fix**: this
function had the exact bug the spec/24 investigation predicted but didn't
touch — direction-aware phone selection (`inbound` → `phone_number_from`,
else → `phone_number_to`), same disproven assumption. Fixed to match spec/24:
always prefer `phone_number_to`, fall back to `phone_number_from` only when
absent. One test rewritten (`test_fetch_inbound_uses_phone_from` →
`test_fetch_inbound_prefers_phone_to_over_agent_line`, asserting the
corrected behavior), one new fallback test added. Full suite: 1160 passed,
same 7 pre-existing baseline failures. Merged to `feat/ghl-call-conversation-sync`
(a7f6c94), pushed, Hetzner redeployed and confirmed on the new commit with
all containers healthy.

### Still open, needs Kes

- None from this session — both follow-up items (ghost contact, GHL
  conversation-context phone lookup) are resolved as of this entry.

---

## Session: 2026-08-26 (cont'd) — Shveta→Roselen GHL contact reassignment investigation (spec/26)

**No code changes — investigation + live read/write mechanism verification only.**

Kes asked about a manual GHL workflow Shveta used to run (reviewing a
view/pipeline and reassigning qualifying leads to Roselen as part of
maintaining the Cold Lead definition), which stopped when she was let go.
Confirmed nothing in this codebase represents that workflow — no
`assignedTo` (contact-owner) tracking anywhere; the only existing
`assignedTo` usage is unrelated CRM task assignment.

**Cold Lead definition, per Kes**: anyone who signs up via a form and
doesn't enroll in a class. Unchanged, still live in GHL (Kes's answer taken
as authoritative, not independently re-verified against GHL config).

**Verified live against GHL with the current Private Integration token**
(full writeup: `directives/spec/26_ghl_contact_owner_reassignment.md`):
- Read: `POST /contacts/search` filtering by `assignedTo` works under the
  existing `contacts.readonly` scope. Counts as of 2026-08-26: Shveta
  (`mW2OSEYWWGDSB9JcKBcr`, ID supplied by Kes) = **2,189 contacts** (mixed
  tags — not Cold-Lead-only); Roselen (`0swBv9tBNeXeYXPYFBSx`) = **695**.
- Write: `PUT /contacts/{id}` with a top-level `assignedTo` field works
  under the existing `contacts.write` scope — confirmed via a deliberate
  no-op (wrote a contact's owner back to its own current value, re-fetched
  to confirm unchanged). No new GHL scope needed for either direction.
- Gap found: `GET /users/` (would let Cora resolve staff GHL IDs itself) is
  **not available** — 401, missing `users.readonly` scope. Staff IDs must be
  supplied manually until that scope is granted.

**Not built**: the actual bulk reassignment script. Blocked on Kes's
decision — reassign all 2,189, or filter to Cold-Lead-tagged/staged only —
and whether this should also get an ongoing safeguard (alert if a new lead
lands on a departed staff member) beyond a one-time backfill.

---

## Session: 2026-08-27 — staff-call-quality discovery fix (spec/23 redesign)

**Branch**: `fix/staff-call-quality-discovery-window` (cut from
`feat/ghl-call-conversation-sync`), merged and deployed same session.

Kes reported: sales reps write a summary note in GHL right after a call
ends, which breaks the staff-call-quality scan's discovery — it uses
`search_conversations(last_message_type="TYPE_CALL")`, which filters on a
conversation's *most recent* message, so the note masks the call and it's
never picked up again.

**While verifying that fix, found a second, independent bug**: GHL's
`start_after_date` is a pagination cursor ("sort value of the last
document"), not a "since this time" filter, and this location's default
sort is descending by recency. The old code passed `now - 24h` with no
explicit sort direction, which — confirmed live against prod GHL with a
three-way comparison (5-min vs. 24h vs. 90-day windows, plus an explicit
ascending-sort test) — walks *backward* into a stale ~24-66-hour-old window,
never the actual last 24 hours. Never affected production —
`STAFF_CALL_QUALITY_SCAN_ENABLED` defaults to `false` and has never been
enabled — but would have broken the scan silently the moment it was turned
on, independent of the note-masking issue.

**Fixed**: `_discover_conversations()` (new function,
`app/worker/jobs/staff_call_quality_jobs.py`) drops the `last_message_type`
filter, explicitly requests `sort_by="last_message_date", sort="asc"`, and
pages forward from the lookback cursor (deduping GHL's inclusive cursor
boundary) until a short page or a `_MAX_DISCOVERY_PAGES=20` safety cap.
`GHLClient.search_conversations()` gained `sort_by`/`sort` params. 9 new
unit tests. Full suite: 1168 passed, same 7 pre-existing baseline failures.
Full writeup: `directives/spec/23_staff_call_quality_analysis.md` →
"Discovery redesign" section. Merged to `feat/ghl-call-conversation-sync`
(c6be755), pushed, Hetzner redeployed and confirmed on the new commit with
all containers healthy.

Feature remains off by default (`STAFF_CALL_QUALITY_SCAN_ENABLED=false`) —
this is pre-launch hardening, not a live-production fix.

---

## Session: 2026-09-08 — outbound calling has been 100% down for 12 days (undocumented Aug 27 GHL cutover + webhook-secret mismatch)

**Branch**: `feat/outbound-stall-alerting` (cut from `feat/ghl-call-conversation-sync`).
**Investigation + observability code only — the actual outage fix is a GHL-console change, not done in this session.**

### What Kes reported

No outbound calls (New Lead, Cold Lead, or voicemail-tier follow-ups) for "the last week."
Inbound seemed unaffected. Asked whether GHL is triggering calls at all or there's a silent
failure.

### Root cause — confirmed against production

The GHL->Cora cutover from spec/21 — which spec/21's own status table and the 2026-07 / 2026-08
PROGRESS sections all record as **"NOT STARTED / explicitly deferred"** — **was actually
performed on 2026-08-27** (~18:22 `.env` edit, `api` container recreated 19:34 UTC), by whom is
unknown (GHL-console + `.env` change, no commit). Both GHL workflow actions ("Cora Outbound -
New Leads" and "Cora Outbound - Cold Leads") were repointed from Synthflow's Make Call webhook to
`https://204-168-245-238.sslip.io/v1/webhooks/leads/{new_lead,cold_lead}`, and the old
direct-to-Synthflow trigger was removed rather than kept as the parallel fallback spec/21
Out-of-scope required.

**The `X-Cora-Webhook-Secret` header on the GHL side has never matched the server's
`CORA_INBOUND_WEBHOOK_SECRET`.** Every request has been rejected 401:

- `api` logs, full retained history: first `intake_lead: rejected` at 2026-08-27T20:00:01Z,
  continuous through the investigation. Count: **~1998 cold_lead + 24 new_lead rejections, zero
  `intake_lead: accepted` ever.** (24 vs 1998 ~= 1.2%, consistent with spec/21's "New Lead <2% of
  volume" — both workflows were cut over, both fail auth.)
- Source IP on every rejected request is the `caddy` container — these are real external GHL
  requests through the reverse proxy, not internal noise. `Caddyfile` is a bare
  `reverse_proxy api:8000`, which passes custom headers through untouched — Caddy is not
  stripping the secret.
- Server secret is fine: `get_settings().cora_inbound_webhook_secret` and all **three**
  duplicate `.env` lines (15, 273, 274 — same value) hash identically; container has it loaded.
  No container/env drift. The mismatch is purely the value configured in GHL's workflow actions.

### Timeline of the collapse (production data)

| Date | outbound `call_events` | Note |
|---|---|---|
| Aug 11-24 | 7-36/day steady | Healthy (Aug 24 = 36, Cold Lead go-live) |
| Aug 27 | 5 | Cutover deployed 19:34; first 401 20:00 |
| Aug 28 / 29 | 3 / 1 | Pipeline draining |
| Aug 30 -> Sep 8 | **0** | Total outbound outage |

- Last `launch_outbound_call` job **created**: Aug 27 16:36. Last `process_voicemail_tier`:
  Aug 29 16:48. Last call-derived downstream job (`process_call_event`, `run_call_analysis`,
  `write_conversation_log`, `create_crm_task`, `send_student_summary`): **Sep 1 20:20**, then
  silence.
- **Why VM-tier / nurture calls also stopped** (Kes's specific puzzle): they are entirely
  downstream of the first-touch call. No GHL trigger -> no `launch_outbound_call` -> no completion
  webhook -> no `process_call_event` -> no voicemail-tier retry scheduled, and zero leads ever
  entered `status='nurture'` after the cutover (nurture leads are created only from call
  outcomes). `run_nurture_scheduler` fires every ~90s and correctly finds nothing to graduate.
- `auto_webhook_recovery` has run 4,273 times finding nothing to recover -> Synthflow genuinely
  is not placing calls. This is a **trigger** failure, not a webhook-delivery failure.
- Workers are healthy (all 13 compose services `Up`, zero restarts, zero OOM, `migrate` exited
  0). The Docker cleanup Kes did earlier is not implicated — build cache pruned (harmless),
  ~14 idle volumes (~3.7GB reclaimable, leftovers — **do not prune without checking**, one may
  be an old DB volume). Worker container is named `...-worker-default-2` (no `-1`) — cosmetic,
  was scaled to 2 once and one removed; the single one processes fine.
- **Inbound**: also tapered to zero after Sep 1 in `call_events`. Inbound does not use the
  intake endpoint (Synthflow -> `/v1/webhooks/calls`, which is confirmed up: `405` on GET, `202`
  on POST over valid HTTPS). Not chased further this session — flag: if Synthflow shows inbound
  calls last week that aren't in `call_events`, that's a separate webhook-URL problem on the
  Inbound workflow.

### Why nothing alerted (the gap behind the outage)

The 401 is rejected at the FastAPI auth layer in `intake_lead` — **before** any
`create_exception()`, job, or DB write. It produced no `exceptions` row, no `alert_events` row,
no `scheduled_jobs` row. Every one of the 6 alert types in `alerting.py` is structurally blind:
`queue_lag`/`worker_offline` (nothing congested/down), `error_rate_spike`/`exception_spike`
(no jobs ran, no exceptions), `ghl_auth_failure` (that's *Cora->GHL API* auth, opposite
direction), `webhook_drop_detected` (needs >=5 completed `launch_outbound_call` jobs in a bucket —
there were 0). **Nothing anywhere asked "did we place any outbound calls today?"** That is the
real bug behind the 12-day blackout.

### What was built this session (branch `feat/outbound-stall-alerting` — NOT merged, NOT deployed)

Two new alert types + the plumbing to feed them:

1. **`intake_auth_failure`** (critical). `call_intake.py` now writes a single deduplicated
   `intake_auth_failed` exception on any 401 (reason recorded: `server_secret_not_configured` vs
   `missing_or_invalid_header`) — best-effort, swallows its own errors, one open row max so a
   401-storm can't flood the table via this public endpoint.
   `alerting.py::_evaluate_intake_auth_failure` fires while any such open exception exists,
   resolves when cleared. Message names the exact fix (X-Cora-Webhook-Secret vs
   CORA_INBOUND_WEBHOOK_SECRET).
2. **`outbound_calls_stalled`** (critical). `alerting.py::_evaluate_outbound_stall`: fires when
   `launch_outbound_call` completions in the last `ALERT_OUTBOUND_STALL_HOURS` (new setting,
   default **4**) == 0, **and** `get_mode_flags` shows not `system_paused` / not
   `outbound_campaigns_paused`, **and** at least one of New/Cold Lead is inside its active
   window (`is_campaign_active`). Fails toward alerting if the window check errors. One page per
   incident (onset -> resolve), not one per 60s cycle — added `_upsert_active_alert` /
   `_resolve_active_alert` helpers for that (the generic `_evaluate_single_alert` re-pages every
   dedup window; deliberate divergence).
3. `.env.example` + `Settings.alert_outbound_stall_hours` documented. No migration (both
   `alert_events.alert_type` and `exceptions.type` are free strings). No frontend change (alert
   list renders `alert_type`/`message` generically — verified no hardcoded allowlist).

Tests: `tests/unit/test_dashboard_v2.py` (+3 intake-auth, +6 outbound-stall covering
fires/paused/outside-window/recent-completion/stale-completion/resolves) and
`tests/unit/test_call_intake.py` (+1 dedup). Full unit suite: **1186 passed, 7 failed** — the
7 are the known pre-existing baseline failures (`claim.py:270` MagicMock, `ghl_adapter` task
payload, `inbound_call_processing` crm task, `admin_routes` redis, `enrolled_intent`),
confirmed identical via `git stash`. Zero regressions. `ruff check` clean on all changed files.

### Next steps, in order

1. **Restore outbound calling — Kes, GHL console (this repo can't do it).** Either:
   - **(A, fastest)** repoint both GHL workflow actions' URL back to Synthflow's Make Call
     webhook (pre-Aug-27 config) — calls resume immediately, Cora endpoint stops mattering; or
   - **(B)** set `X-Cora-Webhook-Secret` on both GHL actions to the server's
     `CORA_INBOUND_WEBHOOK_SECRET` (retrieve from `/opt/cora-recap-engine/.env`), then send one
     test enrollment and watch it go 202 -> `launch_outbound_call` row -> real dial. This path
     has **zero** successful runs in its history, so also verify GHL's `phone` value is E.164
     (`_looks_like_e164` 400s otherwise) and the payload keys match.
   Campaigns are live and unpaused (`shadow_mode_enabled=false`, all pause flags off) — first
   success = a real call.
2. Dedupe the 3 `CORA_INBOUND_WEBHOOK_SECRET` lines in the server `.env` -> 1.
3. Kes reviews this branch's debrief, then merge -> `feat/ghl-call-conversation-sync`, deploy
   Hetzner (`git pull && docker compose up -d --build`; no migration). Confirm
   `outbound_calls_stalled` is *active* immediately post-deploy (it should be — still 0 calls),
   and that it resolves once step 1 lands.
4. Correct spec/21's status table — the cutover is no longer "NOT STARTED".
5. Decide whether the `intake_lead` endpoint should also carry the direct-to-Synthflow fallback
   inline (spec/21 wanted the fallback kept; it was removed) so a future auth/endpoint problem
   degrades instead of going dark.
6. Separately check the Inbound Synthflow workflow's completion-webhook URL if inbound volume
   in `call_events` doesn't recover.

### RESOLVED same session — both breakages fixed, verified end-to-end

Turned out to be **two** independent silent failures, not one:

1. **GHL trigger auth (Aug 27)** — Kes had the `X-Cora-Webhook-Secret` in GHL's **Custom Data**
   (request body) instead of **Headers**. Moved it to the Headers section on both the New Leads
   and Cold Leads webhook actions, republished. `POST /v1/webhooks/leads/new_lead` → **202**.
2. **Synthflow post-call webhook (Sep 1)** — separate breakage found only after fixing #1.
   Synthflow kept placing calls but stopped POSTing completion data to `/v1/webhooks/calls`
   (last one ever: 2026-09-01 20:20:38). Not a network/URL/Cora problem — verified `:8000/health`
   and the sslip.io HTTPS endpoint both reachable externally; the correct URL
   (`http://204.168.245.238:8000/v1/webhooks/calls`) was still in Synthflow's HTTP step. The
   step/workflow itself had stopped firing. Kes restored it in Synthflow.

**Verified end-to-end** with a real test call (contact `+15714782790`, Kes's own "test"-tagged
contact): GHL 202 → `launch_outbound_call` (completed) → Synthflow dialed → call connected →
Synthflow completion webhook from `49.13.34.137` → `POST /v1/webhooks/calls` **202** →
`process_call_event` (completed) → `call_events` row (`call_id 35b19db9…`, outbound, completed) →
all downstream jobs completed: `run_call_analysis`, `create_crm_task`, `write_conversation_log`,
`write_internal_comment_note`, `send_student_summary`, `update_lead_state`. Zero exceptions.

**The full outbound pipeline is live again as of 2026-09-09 ~01:46 UTC.**

### Still open

- **`feat/outbound-stall-alerting` branch is still uncommitted / not merged / not deployed.** It
  is exactly what would have caught both of these on day one. Debrief was delivered; awaiting
  Kes's "looks good" to merge → `feat/ghl-call-conversation-sync` + deploy.
- Dedupe the 3 `CORA_INBOUND_WEBHOOK_SECRET` lines in the server `.env` → 1.
- Confirm **real** GHL enrollments (not just Test Workflow) start flowing through — watch
  `scheduled_jobs`/`call_events` over the next day.
- Minor: the test contact has timezone `US/Central` (not a valid IANA name) — Cora logs a
  warning and falls back to `America/Chicago`. Harmless but worth cleaning in GHL.
- spec/21's status table still says the cutover is "NOT STARTED" — correct it.

### Merged + deployed — 2026-09-09

`feat/outbound-stall-alerting` merged to `feat/ghl-call-conversation-sync` (fast-forward,
`c44e6ef..da1921c`), pushed. Hetzner redeployed via `scripts/deploy.sh` — all 12 services up,
API + Dashboard health checks `ok`, postgres recreated cleanly (no migration this release).
Verified post-deploy: `alert_outbound_stall_hours=4` loaded, both new evaluator functions
import, webhook secret unchanged through the container recreate (all 3 `.env` lines identical),
zero active alerts, zero open `intake_auth_failed` exceptions. Alerting is now live in
production. Email sent to Ali summarizing the routing change + outage.

Remaining: dedupe the 3 `CORA_INBOUND_WEBHOOK_SECRET` `.env` lines; watch real GHL enrollment
volume over the next day; fix the test contact's `US/Central` timezone in GHL; correct spec/21's
status table.

### Follow-up — 2026-09-09: do_not_call suppression is now a log line, not an exception

After the cutover went live, GHL's Cold Lead campaign fired a batch of ~36 enrollments through
Cora (all 202, ~28 calls placed with a normal voicemail-heavy outcome mix, 20 more paced
forward — the pipeline is healthy). Two of those hit the `do_not_call` guard: contacts
`+15714269510` and `+14789603960`, both bulk-closed + flagged `do_not_call` on 2026-06-09
(exhausted cold leads, all-voicemail history, not opt-outs). GHL has no way to know Cora flagged
them, so it re-enrolls them — ~172 such flagged Cold Lead contacts exist, so this would have
produced a steady trickle of dashboard warnings.

Fix (`a3824ee`, branch `fix/do-not-call-suppression-noise`, merged + deployed): `enter_campaign()`
and `launch_outbound_call_job()` no longer `create_exception` on a `do_not_call` suppression —
they log it (`info` / `warning` respectively) and skip, as before. Behavior unchanged (still never
dialed). The urgent-escalation and spam-likely guards are deliberately left as exceptions. Test
renamed/updated in `test_outbound_jobs.py`; full suite 1186 passed / 7 pre-existing failures.

**Manual cleanup for Kes:** the 2 pre-existing open `outbound_suppressed_do_not_call` exceptions
(`b9271f82…`, `d2666ad8…`) won't self-clear — Ignore/Resolve them in the dashboard.

**Bigger fix, GHL-side (not done):** exclude already-worked / exhausted contacts from the Cold
Lead workflow trigger so GHL stops re-triggering dead leads at all.

### Follow-up — 2026-09-09: enrolled students being cold-called (spec/27, branch `feat/enrolled-student-guard`)

**Trigger:** Kes flagged that `+18179402651` (Megan, enrolled data-analytics student) was in the
Cold Lead campaign. She was *not* dialed — the spec/22 urgent-escalation guard happened to block
her — but that was luck, not policy.

**Audit (server-side, GHL lookups over the day's batch):** of 176 contacts GHL enrolled into an
outbound campaign on 2026-09-09, **7 classified as students.** Actually dialed:
`+12067427323` (enrolled student / `customer`, 2 calls → VM), `+13132885957` (ipbc student,
**connected — got the cold pitch**), `+19198026833` (ipbc student, 3 calls → VM), `+13477346630`
+ `+12522595783` (dropped-out students, ~2 calls each). Root cause is **GHL-side**: the Cold/New
Lead workflows trigger on the stale `AI Campaign = Yes` / `AI Campaign Name` custom fields, which
are never cleared when a lead converts to a student, so GHL keeps re-enrolling current students.

**Cancelled (pending forward jobs):** 5 `launch_outbound_call` jobs for 4 confirmed students —
`4b153e19…` (`+13477346630`, was due 09-09 22:32 UTC), `14ba5617…` + `a188f71b…`
(`+19198026833`), `8c16c027…` (`+12522595783`), `7f52b227…` (`+12067427323`). `+19409779004`
("registered - not enrolled") was correctly *excluded* by the negation carve-out.

**Cora-side backstop shipped (spec/27):**
- `app/core/student_guard.py` (new) — `check_is_student(phone, settings)`. Resolves the GHL
  contact by phone, reuses spec/23's `call_classification` classifier (`"support"` ⇒ student),
  adds a `"not enrolled"` negation carve-out. **Fails open** on any GHL error.
- `enter_campaign()` gate — after the urgent-escalation guard; skips entry, logs an `info` line
  with `reason=` + `matched_tags=`. Skipped entirely when `settings is None`.
- `launch_outbound_call_job()` gate — belt-and-suspenders; cancels the job, logs a `warning` line.
- **No dashboard exception / alert.** Per Kes: until the GHL-side fix lands GHL re-enrolls every
  student on each workflow re-eval, so a suppression is expected list churn — nothing to action.
  Log line only (same as the `do_not_call` guard, a3824ee). Server log is the audit trail.
- Tests: `test_student_guard.py` (10 new) + 4 in `test_campaigns.py` + 2 in `test_outbound_jobs.py`.
  Full unit suite: 1224 passed / 7 pre-existing failures (confirmed unchanged via `git stash`).
- `directives/spec/27_enrolled_student_guard.md` (new) — full spec per the Five Primitives.

**GHL-side fixes (Ali — draft email sent to review, thread "Outbound voice — routing change"):**
(1) clear `AI Campaign` / `AI Campaign Name` on enrollment; (2) add a student-tag / won-opp
exclusion to the Cold + New Lead workflow triggers; (3) decide deliberately whether dropped-out
students get a separate win-back campaign (the Cora guard blocks them for now).

**Known limitation:** the guard adds 2 live GHL GETs per campaign entry (search + get_contact).
Fine at ~30 calls/day; revisit under spec/18 if volume grows. Suppressions are visible only in
the server log (`grep "is a student"`), by design — no dashboard surface, so track the GHL-side
fix by log volume, not an exception count.

#### Merged + deployed — 2026-09-09

`feat/enrolled-student-guard` merged to `feat/ghl-call-conversation-sync` (fast-forward,
`7990472..87c18ca`), pushed. Hetzner redeployed via `scripts/deploy.sh` — API + Dashboard health
`ok`, all services up, no migration this release. Verified post-deploy: `student_guard` imports,
`campaigns` + `outbound_jobs` import clean.

**Queued-job cleanup (done by Kes, 22:12 UTC):** `acs.py --apply` re-scanned (5 student contacts,
6 pending jobs by then) and **cancelled 5**. The 6th (`+13477346630`, dropped-out student) had
fired ~20s earlier at 22:12:30 — still on the old pre-guard code (new containers started
22:14:54) — and placed one more voicemail call (`d936c646`). Not a regression: pre-guard, same
class as the day's other student calls. Post-restart the only student-phone job left pending is
`+19409779004` ("registered - not enrolled"), correctly **allowed** by the negation carve-out.

**Ali email:** drafted (reply on "Outbound voice — routing change" thread), not sent — covers the
two GHL-side asks (clear `AI Campaign`/`AI Campaign Name` on enrollment; add a student-tag /
won-opp exclusion to the Cold + New Lead workflow triggers) + the dropped-out-student decision.

---

## 2026-09-10 — Stuck-call recovery + outbound burst cap (spec/29)

**Trigger:** Kes brought two dashboard symptoms — a pile of `call_pending` warnings, and (from
the call-spacing question) evidence that outbound calls were firing far closer than the 75s grid
allows. Investigation on prod tied them together.

**Root cause (both):**
- **Stuck calls** — Synthflow sends a start-of-call webhook (`Status=in-progress`, duration 0,
  no transcript) and then sometimes never sends the completion callback. `process_call_event`
  can't route a non-terminal call → writes a `call_pending` warning and stops. The existing
  auto-recovery job ignored these because a `call_events` row *does* exist (`ce.call_id IS NULL`
  filter). `_create_call_event` also returned the stale row untouched on a dedupe hit, so even a
  forced replay wouldn't fix it. 19 stuck outbound calls on 2026-09-10 (the 13:41–15:58 UTC
  burst).
- **Burst over-dialing** — `_compute_window_run_at` (spec/21 75s grid) had **no concurrency
  protection**. Concurrent schedulers (a wave of GHL re-enrollment webhooks, each its own txn)
  each read the same free-bucket snapshot and wrote to it. Prod on 2026-09-10: two 5-min windows
  with **14 launch jobs each** vs a cap of 4; 66% of the day's 73 outbound calls started <75s
  after the previous, 10% within 5s. Same windows the 11 stuck calls landed in — flooding
  Synthflow is the likely reason it dropped their callbacks.

**Shipped (`feat/webhook-recovery-hardening` → `feat/ghl-call-conversation-sync`, `35c11fb`):**
- `_create_call_event` now **refreshes** a stale `in-progress`/`queue` row in place on a terminal
  replay (status, transcript, duration, end_call_reason, recording, timeline, telephony_*).
  Already-terminal rows still no-op.
- `_resolve_call_pending` closes the `call_pending` exception on any terminal outcome — natural
  late webhook *or* recovery.
- `_recover_stuck_calls` sweep appended to the 5-min `auto_webhook_recovery` cycle: outbound rows
  stuck ≥20 min → ask Synthflow for the real outcome, replay. `recover_missed_webhook` gains
  `route: bool`; raises `StaleLeadConflict` when Synthflow still reports non-terminal.
  `_finalize_unrecoverable_stuck_call` → `failed`/`recovery_no_record` past 24 h.
- `_compute_window_run_at` takes `pg_advisory_xact_lock` (Postgres only) to serialize bucket
  allocation. `_BUCKET_ALLOC_LOCK_KEY = 29090001`.
- `nurture_scheduler` commits per lead so the lock isn't held across a 50-lead batch's GHL calls.
- Tests: +12 unit. Full suite 1235 passed / 7 pre-existing failures.
- `directives/spec/29_stuck_call_recovery_and_burst_cap.md` (new).

**Deploy + verification (Hetzner, 2026-09-10 ~16:14 UTC):**
- `deploy.sh` clean — all services up, health `ok`, no migration.
- Recovery cycles at 16:18 / 16:26 / 16:31 swept the backlog: **18 `call_pending` exceptions
  resolved**, all 11 original stuck calls now carry their real terminal status + transcript
  (7 voicemail, 3 answered → `run_call_analysis` ran, 1 completed). 3 still open — all <20 min
  old / Synthflow still non-terminal, will clear on later cycles. Self-sustaining thereafter.
- **Burst cap holding:** launch jobs per 5-min window since deploy = mostly ≤4 (one window at 6),
  vs 14 at baseline. Consecutive-call gaps <70s dropped from 66% to ~6%.

**Deviation from the debrief:** I expected the recovered 11 to take the *cosmetic* path
(row + exception patched, no re-routing) on the assumption the leads had moved on. In fact most
had **no newer call_event** after the stuck one, so `moved_on` was False and they took **full
recovery** — routed forward (tier advance / analysis), ~2 h late. No pile-ups (5 pending launch
jobs across 11 contacts, properly laddered), no double-advances observed. Arguably the better
outcome (campaigns resume correctly) but not what the debrief said — the `moved_on` heuristic
(needs a newer *terminal* call_event) is stricter than "the campaign moved on".

**Not done:** true cross-transaction concurrency test for the advisory lock (no Postgres in the
unit suite — verified live instead). spec/28 (answering-service handling) still parked on
`feat/answering-service-handling`.

---

## 2026-09-11 — Urgent-escalation and spam-likely guards are now log-only, not exceptions

**Trigger:** Kes flagged an `outbound_suppressed_urgent_escalation` dashboard alert and said the
guard firing correctly (job cancelled, lead held) wasn't in question — just that it shouldn't
surface as a dashboard alert. Asked for an audit of every other `create_exception()` call site
for the same class of noise.

**Audit:** all 15 files calling `create_exception()` reviewed. Two clean buckets — every `*_failed`
type from an actual `except Exception` handler is a genuine, actionable failure and was left
alone. The guard/suppression-on-expected-skip category had 4 members: `do_not_call` and
`outbound_suppressed_student` were already fixed 2026-09-09 (see above). `outbound_suppressed_urgent_escalation`
and `outbound_suppressed_spam_likely_tag` were the two the 2026-09-09 session had *deliberately*
left as exceptions. Kes reversed that decision for both today.

**Shipped (`fix/escalation-guard-log-only` → `feat/ghl-call-conversation-sync`, `54f16eb`):**
- `enter_campaign()` and `launch_outbound_call_job()`'s urgent-escalation gates
  (`app/core/campaigns.py`, `app/worker/jobs/outbound_jobs.py`) — no longer `create_exception`;
  log `warning` and skip/cancel, as before. Behavior unchanged (still never dialed).
- `launch_outbound_call_job()`'s spam-likely-tag gate — same treatment.
- `directives/spec/22_urgent_escalation_guard.md` updated: the "must not silently drop" constraint
  now documents the log-only revision and why, since the original spec explicitly required an
  auditable exceptions row.
- Tests renamed/updated in `test_outbound_jobs.py` (`test_unresolved_escalation_cancels_job_without_raising_exception`,
  `test_spam_likely_tag_cancels_job_without_raising_exception`), matching the `do_not_call` test
  pattern. `test_campaigns.py` needed no changes. Full suite: 1240 passed / 7 pre-existing failures
  (confirmed unchanged via `git stash` before this change).

**Deployed:** Hetzner redeployed via `docker compose up -d --build` — all 13 services up, no
migration this release (`migrate` exited clean), API + Dashboard health both `ok`,
`app.worker.jobs.outbound_jobs` / `app.core.campaigns` import clean, zero errors in service logs
in the 3 min after restart.

**Cleanup check:** unlike the 2026-09-09 `do_not_call` fix (which left 2 pre-existing open
exceptions needing manual Resolve/Ignore), zero open `outbound_suppressed_urgent_escalation` /
`outbound_suppressed_spam_likely_tag` / `outbound_suppressed_do_not_call` / `outbound_suppressed_student`
rows existed at deploy time — no manual dashboard cleanup needed this time.

All 4 outbound-suppression guard types (`do_not_call`, `enrolled-student`, `urgent-escalation`,
`spam-likely`) are now consistently log-only. Server log is the audit trail for all four; none
surface a dashboard alert.

---

## 2026-09-11 (continued) — New-exception + sales-queue-urgent email alerts (spec/30), SMTP credential incident, prompt URL swap

### Email alerts (spec/30) — shipped in 4 small deploys, same session
Kes asked to be emailed on every new exception (not just the existing `exception_spike`
threshold-of-10 alert) and to have Rose/Taiwo emailed when a lead hits urgent sales-queue
priority, routed by topic (admissions → Rose, payment/IPBC → Taiwo) or by name if the caller
asked for someone specifically. Full design in `directives/spec/30_sales_queue_and_exception_email_alerts.md`.

Built on top of the existing live `app/services/alerting.py` SMTP cycle (60s, via
`metrics_jobs.py`) rather than new infra. Also fixed a latent bug found along the way:
`ALERT_EMAIL_TO` was documented as comma-separated but never actually split before
`smtplib.sendmail`, so a second address would silently never receive anything.

Shipped in order, each merged to `feat/ghl-call-conversation-sync` + deployed:
1. `feat/exception-and-sales-queue-email-alerts` (`79fcfcf`) — both new alert types, friendly
   Rose/Taiwo template with a `{frontend_url}/lead/{contact_id}` dashboard link,
   `ALERT_SALES_QUEUE_ENABLED` gate.
2. `fix/sales-queue-email-drop-dashboard-link` (`5970051`) — see incident below.
3. `feat/sales-queue-email-cc-kes` (`08d20e2`) — CC'd Kes on the Rose/Taiwo email.
4. `fix/sales-queue-email-no-cc` (`a0d4ed0`) — Kes reverted the CC minutes later. Mechanism
   (`cc_addrs` param on `_smtp_send`/`_send_sales_queue_urgent_email`) kept, just unused.

`tests/unit/test_alerting.py` (new file, 27 cases) — this module had zero prior coverage.
Full suite stayed at 1267 passed / 7 pre-existing-unrelated failures through all 4 deploys.

### Incident — first live send had a dead link
Prod's `FRONTEND_URL` env var was stale (`http://localhost:3000`, never corrected because
nothing read it before this feature). Before it was caught, the metrics cycle fired once
(16:26:02 UTC) for a genuinely-qualifying lead (`+15082722326`) and sent Rose/Taiwo a real
email with a dead link. Kes's call: drop the dashboard link entirely — Rose/Taiwo check GHL
directly by phone number, not the Cora dashboard. Template now ends with a GHL-lookup
instruction instead. **The stale alert_events row for that lead is still active** (dedup means
it won't resend on its own) — a one-row `UPDATE ... SET status='resolved'` would let it
re-fire correctly on the next cycle, but that write was blocked by the auto-mode safety
classifier and Kes hasn't yet said go/no-go. Still open.

### Incident — SMTP auth was broken, unrelated to any of the above
While verifying the `ALERT_EMAIL_FROM` change (see below), a live test send failed
`535 5.7.8 BadCredentials` — confirmed unrelated to the From-address change by reproducing the
same failure with the original From address. The Gmail App Password itself was being
rejected. **Fixed same session:** Kes generated a fresh app password for `kes@colaberry.com`
and set `SMTP_USERNAME`/`SMTP_PASSWORD` on the server directly (I never saw the password).
Verified with a real test send (`alerting: email sent for smtp_auth_verify` in logs, no error) —
auth confirmed working.

### Config corrections, same session
- `ALERT_EMAIL_FROM`: `asnakebekele2024@gmail.com` → `kes@colaberry.com` (Kes's request).
- `ALERT_EMAIL_TO`: `kesetebeirhan@gmail.com` → `kesetebirhan@gmail.com` — **this was a
  pre-existing typo**, not matching Kes's real address. Unclear how long alert emails (queue
  lag, exception spike, etc.) had been silently misdelivered before this session; worth a
  mental note that "alerting is live" claims from earlier sessions should be treated with
  suspicion until this fix.

### Prompt URL swap — training.colaberry.com → www.myfreeaiclass.com
`docs/update-training-url-to-myfreeaiclass` (`e6d0635`) — 15 occurrences across
`docs/colaberry-knowledge-base.md`, `docs/synthflow-cold-lead-prompt.md`,
`docs/synthflow-warm-lead-prompt.md`. Initially mischaracterized this as docs-only (no `app/`
code references the URL string) — Kes corrected that: `app/adapters/synthflow.py::_load_campaign_prompt`
(`@lru_cache`) reads `synthflow-cold-lead-prompt.md` / `synthflow-warm-lead-prompt.md` directly
off disk at call time and injects the result as the live Synthflow `prompt` payload — those two
files **are** the runtime prompt, not just reference docs. (`colaberry-knowledge-base.md`
genuinely is unreferenced by any code, for whatever that's worth as a distinction.)

Deployed (`docker compose up -d --build`, all workers rebuilt to clear the `lru_cache`) and
verified by calling `_load_campaign_prompt()` directly on the server for both campaigns: 0 old
references, 7 new in New Lead / 5 new in Cold Lead (matches source file counts exactly). Next
call placed on either campaign will use the corrected URL.

### Still open (at the time of writing — see follow-up section below for resolution)
- The stale `+15082722326` `alert_events` row (see incident above) — needs Kes's go-ahead for
  the one-row UPDATE.
- Whether any *other* `ALERT_EMAIL_TO`-style address elsewhere in `.env` has a similar typo was
  not audited — only this one was caught, because it happened to come up.

---

## 2026-09-11 (continued again) — sales_queue_urgent redesigned fire-once; routing bug fixed (caller's-words-only, default-to-Rose)

### Fire-once redesign (`fix/sales-queue-email-fire-once-no-resolution-tracking`, `f40f574`)
Kes: "the system should just send one time email and not check if it has been addressed or not
since there is a different mechanism to do that" (the Sales Queue itself). Removed the
active/resolved lifecycle entirely — `alert_events` now acts as a permanent fire-once tombstone
per contact_id (`status='resolved'` at creation, mirrors `exception_notified:{id}`'s pattern).

One nuance surfaced and fixed in the same pass: "don't keep checking after sending" and "don't
alert me about things already resolved" are two different moments, not a contradiction. Query
now filters `ls.sales_outcome IS NULL` at detection time (skip a lead a rep already resolved
before this cycle even runs) but never re-checks it afterward to gate a resend. Reconciles both
of Kes's asks without dropping either.

**Manual cleanup, same session:** stale `+15082722326` row required a `DELETE` (not `UPDATE`)
under the new any-row-blocks-forever dedup — old `UPDATE ... status='resolved'` plan wouldn't
have worked under the new design. Deleted, verified the corrected email resent automatically on
the next cycle (`email_sent_at` populated, routed to both Rose and Taiwo — routing bug below not
yet fixed at this point).

### Dashboard Alert-tile leak, found by Kes
A *different* lead (`+15716259625`, human_transfer_request) showed up on the dashboard's Alert
tile as an "Urgent sales-queue lead" notice — Kes: "I should not get these... alerts on the
Alert tile." Root cause: that row was created at 17:07 UTC, a few minutes *before* the fire-once
fix deployed (~17:53), so it still carried `status='active'` from the old design, which both the
`/dashboard/alerts?status=active` endpoint and `dashboard_metrics.active_alerts` count. New rows
(post-fix) are written `status='resolved'` from the start and don't have this problem. One-row
`UPDATE ... status='resolved'` on that specific leftover; confirmed `active_alerts` count back
to 0. No code change needed — a transition artifact, not a bug in the new design.

### Routing bug — real live send went to both Rose AND Taiwo (`fix/sales-queue-routing-caller-words-only`, `6633990`)
Kes caught this from an actual inbox screenshot: `+15082722326`'s corrected-template email
(from the fire-once resend above) still went to **both** Rose and Taiwo, reason logged as "the
call touched both admissions and payment/IPBC topics." Root cause, found by pulling the real
transcript: the caller never said anything about payment. The only "payment" mention was **Cora's
own scripted line** — *"no payment, no pressure,"* describing the free Explorer preview —
boilerplate present on nearly every call, both campaigns (see the prompt-URL-swap section above;
same two files). "Admissions" was likewise only in Cora's own line ("a follow-up with
Admissions"), not the caller's words. The keyword matcher had been scanning the whole transcript,
bot lines included.

**Fix:** new `_extract_caller_turns()` isolates `"human:"`-prefixed lines before any keyword/name
matching (falls back to the raw transcript if no such lines exist — fail open, not silent).
Also changed the no-signal fallback from "send to both" to **Rose only** — Kes confirmed routing
should be strictly either/or; Sales Queue leads are inherently admissions-track calls by
construction, Taiwo's domain is the narrower exception. Verified against the real
`+15082722326` transcript directly on the server post-deploy: now routes to Rose only, reason
"the topic wasn't clear from what the caller said, defaulting to admissions." The already-sent
both-recipient email can't be retracted; only affects sends after this deploy.

### Current state
`tests/unit/test_alerting.py`: 31 cases. Full suite: 1271 passed / 7 pre-existing unrelated
failures (confirmed unchanged via `git stash`, as in every prior redeploy this session).
`sales_queue_urgent` is live, fire-once, routes on caller's words only, defaults to Rose when
unclear. `new_exception` unaffected by any of this round's changes.

### Still open
- Whether any *other* `ALERT_EMAIL_TO`-style address elsewhere in `.env` has a similar typo was
  not audited.
- The transcript-classification approach (`_extract_caller_turns` + keyword lists) is a
  heuristic, not a real NLU classifier — worth revisiting if a future transcript still
  misroutes despite excluding Cora's own lines.

---

## 2026-09-11 (continued, yet again) — removed resolution emails from every alert type; Ali email drafted; Email Draft Rule added to global config

### Resolution emails removed (`fix/remove-alert-resolution-emails`, `f2335a9`)
Kes forwarded a real inbox example: a `webhook_drop_detected` email with `Status: resolved`,
"Alert webhook_drop_detected resolved." Not one of this session's two new alert types — this was
every pre-existing alert in `alerting.py` (`queue_lag_exceeded`, `error_rate_spike`,
`exception_spike`, `worker_offline`, `ghl_auth_failure`, `intake_auth_failure`,
`outbound_calls_stalled`, `webhook_drop_detected`) sending a second `[RESOLVED]` email when its
condition cleared, on top of the original active-alert email. Kes: doesn't want the follow-up —
the active alert already did its job.

Removed `is_resolution` from `_send_alert_email` entirely (dead parameter — always `False` after
this change) and the now-unused `settings`/`severity` params from `_resolve_active_alert`. `4`
call sites across `_evaluate_single_alert`, `_evaluate_ghl_auth_failure`,
`_resolve_active_alert`, and `_evaluate_webhook_drop` no longer send anything on resolution —
`alert_events.status` still flips to `'resolved'` in the DB, just silently. Found and fixed a
test in `test_dashboard_v2.py::TestAlertingService` I didn't know existed when spec/30 claimed
"no prior test coverage" — that claim was wrong; minor, not worth a special note beyond this one.

Deployed, verified healthy, no errors. Full suite: 1271 passed / 7 pre-existing unrelated
failures (unchanged).

### Ali email — drafted, not sent
Per Kes: covers the `training.colaberry.com` → `www.myfreeaiclass.com` swap across Cora's
knowledge base, both Synthflow outbound prompts (Cold Lead, Warm/New Lead), the Synthflow
inbound prompt, and the GHL knowledge base — the latter two updated by Kes directly outside this
repo/session, confirmed by him before the email was drafted. Also mentions the new alert system
briefly. Created as an actual Gmail draft (not just chat text) via `mcp__claude_ai_Gmail__create_draft`,
addressed to `Ali@colaberry.com` — sitting in Kes's Drafts folder, not sent.

### New global-config rule
Kes: "Update claude.md so that when I ask for an email draft, it means I need the draft already
created in my email." Added an **Email Draft Rule** to `C:\Users\keset\.claude\CLAUDE.md`
(personal global config, not this repo) — future "draft an email" requests create the actual
Gmail draft, not just chat text, asking for the recipient's address first if unknown.

---

## 2026-09-11 (continued, once more) — data-driven delay before emailing self-healing alerts; resolution email brought back, gated on having actually notified

### Real trigger
Kes forwarded a `webhook_drop_detected` "Status: resolved" email — even after resolution emails
were removed (see above), he'd apparently still gotten one shortly before that removal deployed.
His actual ask, once unpacked over a couple of messages: don't email at all for something that
clears itself quickly; only email if a problem *persists*. Then, once persistence-gating existed,
a follow-up concern — if something persists long enough to notify him, and *then* clears, he
wants to know it cleared (the fully-removed resolution email from earlier in the day went too
far). Confirmed via AskUserQuestion before building the second part.

### Part 1 — delay before emailing (`feat/delay-self-healing-alert-emails`, `acd8bcb`)
Queried real `alert_events` history (median `resolved_at - created_at` per type) before picking
any numbers — see the query and full table in this session's earlier notes / the spec doc.
Results: `webhook_drop_detected` 4.5 min (n=31), `error_rate_spike` 7.5 min (n=15),
`queue_lag_exceeded` 9.6 min (n=46, right-skewed), `exception_spike` ~9.5h (n=26).

New `_ALERT_EMAIL_DELAY_SECONDS`: 15 min for the first three, 5 min debounce for
`exception_spike`. New `_send_pending_delayed_alert_emails` sweep (runs every cycle,
independent of which evaluator created the row): an active row for a delay-eligible type is
created with `email_sent_at` left `NULL`; only gets emailed once it's been active past its
type's delay without resolving. Deliberately left immediate: `outbound_calls_stalled` (the
flatlined-pipeline backstop from the 12-day silent outage — delaying it defeats the point),
`worker_offline` (unambiguous and severe, zero historical samples to calibrate against anyway),
`ghl_auth_failure`/`intake_auth_failure` (auth doesn't self-heal).

### Part 2 — resolution email restored, gated on email_sent_at (`feat/resolution-email-only-if-notified`, `55bfe04`)
Restored `is_resolution` on `_send_alert_email` (had been fully removed a few commits earlier
the same day). Every resolve branch now checks the existing row's `email_sent_at` before
sending — `NOT NULL` (this alert did notify) → resolution email; `NULL` (self-healed before
ever crossing its delay) → resolve silently, same as before. `alert_events.status` always
transitions to `'resolved'` regardless; only the email send is conditional.

Found and fixed a latent correctness issue while touching `_evaluate_webhook_drop`: its
`existing` row lookup is a 2-hour lookback with **no status filter** (by design — see its own
comment about suppressing re-fire on the same historical bucket). Without an extra
`existing[2] == 'active'` guard, a row already resolved in a prior cycle would have re-sent a
resolution email on every subsequent cycle within that 2-hour window. Caught before deploy, not
in production.

### Verification
7 new tests in `test_dashboard_v2.py` (5 for the delay sweep, 2 for conditional resolution
email) + existing suites all still pass. Full suite: 1278 passed / 7 pre-existing unrelated
failures (unchanged). Deployed, healthy, no errors.

## Session: 2026-09-11 — training.colaberry.com vs myfreeaiclass.com by lead type (`fix/training-url-lead-type-routing`, `825267e`)

A prior session (same day) did a blanket find/replace of `training.colaberry.com` →
`www.myfreeaiclass.com` across `docs/colaberry-knowledge-base.md`,
`docs/synthflow-cold-lead-prompt.md`, and `docs/synthflow-warm-lead-prompt.md`. That was too
broad — Kes clarified the actual policy: **`training.colaberry.com` is the default site for most
cases; `www.myfreeaiclass.com` (free, no-commitment preview) is only correct for Cold Lead calls
or for a caller who is undecided/unsure/still exploring.**

Fixed by lead type:
- **Cold Lead prompt** (`synthflow-cold-lead-prompt.md`): no functional change — every mention
  was already `www.myfreeaiclass.com`, which is correct since Cold Lead calls are re-engaging a
  lapsed prospect and should always lead with the free, no-pressure preview. Added an explicit
  rule line under Additional Rules documenting this is intentional, not an oversight, so a future
  session doesn't "fix" it back to training.colaberry.com by mistake.
- **New Lead (warm) prompt** (`synthflow-warm-lead-prompt.md`): now defaults to
  `training.colaberry.com` (Website field, primary-goals bullet, end-of-call summary, additional
  rules) and only uses `www.myfreeaiclass.com` in the branches that were already conditioned on
  "lead isn't ready to commit" / "wants to explore first" — those branches were left as-is since
  they were already correctly scoped, just missing the training.colaberry.com counterpart for the
  "ready" branch.
- **Knowledge base** (`colaberry-knowledge-base.md`): not campaign-specific and not read by any
  runtime code (only `synthflow-cold-lead-prompt.md`/`synthflow-warm-lead-prompt.md` are loaded
  via `_load_campaign_prompt`) — kept as a human/GHL reference doc. Updated the "About Colaberry"
  and "How to Enroll" sections to state training.colaberry.com as the default with the cold-lead/
  undecided exception called out explicitly, since a manual GHL knowledge-base sync would
  otherwise carry the same wrong default forward.

**Deployed:** merged `fix/training-url-lead-type-routing` → `feat/ghl-call-conversation-sync`
(`825267e`), pushed, `git pull && docker compose up -d --build` on Hetzner (rebuild needed —
`_load_campaign_prompt` is `@lru_cache`d per-process, so only a fresh process picks up the file
change). Verified directly against the live loaded prompts post-deploy:
`_load_campaign_prompt('New Lead')` → 5 `training.colaberry.com` / 8 `myfreeaiclass.com`;
`_load_campaign_prompt('Cold Lead')` → 1 `training.colaberry.com` (the new documenting-rule
sentence only) / 6 `myfreeaiclass.com`. All 13 containers healthy, `/health` OK, no errors in
logs since restart.

### Follow-up same session — cold leads who convert mid-call (`3c31a33`)

Kes asked: on a Cold Lead call, if the caller decides they're ready to enroll, which site do
they get? The first pass above had made Cold Lead unconditionally `www.myfreeaiclass.com`
(including a rule explicitly forbidding training.colaberry.com on that campaign) — too rigid.
Confirmed via AskUserQuestion: a cold lead who converts mid-call should be handled the same as a
ready warm lead (training.colaberry.com + Admissions handoff), not forced through the free
preview funnel just because of campaign type.

Updated `synthflow-cold-lead-prompt.md`: Website field now notes the default/exception the same
way as the warm-lead prompt; Section 4 gained an explicit "If they say they're ready to enroll
now" branch (previously had only the free-start pitch, no ready-to-convert branch at all — a
real content gap, not just a URL issue); end-of-call summary and Additional Rules updated to
match. Also softened `colaberry-knowledge-base.md`'s About-Colaberry line, which had the same
"cold lead → always myfreeaiclass.com" absolutism.

Deployed (`git pull && docker compose up -d --build` on Hetzner). Verified post-deploy:
`_load_campaign_prompt('Cold Lead')` → 5 `training.colaberry.com` / 7 `myfreeaiclass.com`,
contains the new "ready to enroll now" branch text. All containers healthy, no new errors (one
`AbandonedJobError` in worker-quality logs is the routine artifact of restarting a worker
mid-job during deploy, unrelated to this change).

## Session: 2026-09-14/15 — InternalComment 401 triage, disguised-timeout retry fix, new_exception first-run alert bug

**Branch**: `feat/ghl-call-conversation-sync` (worked directly, no feature branch cut — small,
isolated fixes; not yet committed as of this entry)

### 1. Triaged a `internal_comment_note_failed` alert (job_id=4ffedaf0-8a98-405b-996e-f91d60e26d5a)

Root cause was **not** a bad `GHL_CONVERSATIONS_API_KEY` (confirmed non-empty in
`worker-callbacks`, no pattern of repeated 401s in 72h of logs). GHL's backend occasionally
reports its own internal command timeout as `HTTP 401 {"statusCode":401,"message":"Command timed
out"}` instead of a 5xx. `app/adapters/ghl_internal_comment.py`'s retry loop only treated
`{429,500,502,503,504}`/timeouts as retryable, so this one-off transient GHL error went straight
to `scheduled_jobs.status='failed'` with zero retries.

**Fix**: added `_is_disguised_timeout_401()` — retries a 401 only when the body exactly matches
that shape; any other 401 body (a real bad-token rejection) still fails immediately, no retry.
Two new tests in `test_ghl_internal_comment_adapter.py`. Manually requeued the stuck job
(reset `scheduled_jobs` row to `pending`, `run_at=now()`) — it completed successfully on retry,
confirming the transient diagnosis. The `exceptions` row (`4437ceb1-...`) this created is still
`status='open'` — nothing auto-resolves an exception when its underlying job later succeeds on a
requeue; left as-is (Kes would resolve/ignore it in the dashboard), not in scope of this fix.

### 2. Found and fixed why no email arrived for that exception

`_evaluate_new_exceptions` (spec/30, `app/services/alerting.py`) is supposed to email once per
newly-opened exception, any type/severity. It used a single `is_first_run` boolean (ledger of
`exception_notified:*` rows completely empty = first run = seed every currently-open exception
silently, no email, to avoid a backlog flood on first deploy). This was, in fact, the *first
time this evaluator had ever run against an open exception* since it shipped 2026-09-11
(`79fcfcf`) — confirmed via `alert_events`: exactly one `exception_notified:*` row exists in the
whole system, created at the moment this incident's exception was processed. So the InternalComment
failure — a brand-new, live exception — got misclassified as "pre-existing backlog" and silently
swallowed, purely due to bad luck of being the first exception the feature ever saw.

**Fix (per Kes: exceptions represent permanent failures — nothing in this codebase auto-retries
a failed scheduled_job or auto-resolves an exception, confirmed by reading
`app/worker/exceptions.py` — so there's no self-healing case to wait out here, unlike the
aggregate health-metric alerts which debounce via `_ALERT_EMAIL_DELAY_SECONDS` because those
genuinely can self-clear):** replaced the `is_first_run` flag with a per-exception age check —
`_NEW_EXCEPTION_BACKLOG_CUTOFF_SECONDS = 300`. An exception already older than 5 minutes the
first time it's seen is backlog (silent); anything newer emails immediately, regardless of
whether the ledger was empty a moment ago. This also closes a second latent flood risk the old
flag never covered: after any metrics-worker downtime, a pile of accumulated old exceptions
would previously all email at once on catch-up (ledger already non-empty by then) — age-based
backlog detection suppresses that too. Four tests in `test_alerting.py` cover: old exception on
first-ever sight (silent), fresh exception on first-ever sight (emails — the actual regression),
downtime-catchup backlog batch (silent), no open rows (no-op).

### Status as of this entry

Both fixes implemented and tested locally (`pytest tests/unit/test_ghl_internal_comment_adapter.py`
8/8 pass, `pytest tests/unit/test_alerting.py` 32/32 pass, full suite 1259 passed / 7 pre-existing
unrelated failures confirmed via `git stash` baseline diff). Committed `309bb47`, pushed, deployed
to Hetzner (`git pull && docker compose up -d --build`) — all 13 containers healthy, `/health` 200,
no errors in `worker-callbacks` logs post-restart.

### Follow-up same session — verified April New Lead VM tiers exhausted; found and fixed Cold Lead → "New Lead" mislabeling (`a54d163`)

Kes asked to verify the April 2026 New Lead cohort's voicemail tiers were fully exhausted (no
leads still stuck cycling through retries 5 months later). Confirmed: 35 April New Lead leads,
zero `process_voicemail_tier`/`launch_outbound_call` jobs in `pending`/`claimed`/`running` for
any of them — everything terminal. One already-known, already-resolved item surfaced (the
2026-07-16 Cold Lead webhook failure from the 2026-07-17 session, unrelated to April). No new
issues in the April cohort itself.

Follow-up ("any more new leads in general pending calls") surfaced a real, currently-live bug:
89 (later 104 by the time of the fix) pending `launch_outbound_call`/`send_sms`/`send_email` jobs
carried `payload_json.campaign_name = "New Lead"` while the lead's actual `lead_state.campaign_name`
was `"Cold Lead"` — 100% of the sample, including a lead created as Cold Lead *that same day*.
Two real consequences: (1) `outbound_jobs.py`'s slot-bumping logic treats `"new lead"` as
priority — these mislabeled Cold Lead jobs were getting undue scheduling priority; (2) the
Cold-Lead-only pause control checks the job's own payload `campaign_name` — pausing Cold Lead
specifically would **not** have stopped these particular calls (confirmed not currently biting;
`cold_lead_campaign_paused` was `false` at the time).

**Root cause**, found by tracing one contact's full call/job history: `_resolve_outbound_campaign()`
(the existing 2026-08-24 fix for Synthflow's unreliable self-reported `Agent`/`campaign_name` on
outbound calls — New Lead and Cold Lead share one physical Synthflow workflow, so Synthflow's
webhook always says "New Lead" regardless of which campaign actually placed the call) correctly
repairs `call_events.campaign_name`, but `app/worker/jobs/call_processing.py`'s three
`_route_to_voicemail`/`_route_to_call_through` call sites (process_call_event, lines ~494/499/548)
kept passing the raw, uncorrected `payload.get("campaign_name")` instead. That wrong value seeds
`process_voicemail_tier`'s payload, which `voicemail_jobs.py` prefers over `lead_state.campaign_name`
when scheduling the next retry — so the mislabel propagates through every subsequent voicemail-tier
retry and its SMS/email follow-ups.

**Fix:** all three call sites now use `call_event.campaign_name or payload.get("campaign_name")`
(falls back to the raw value only when `_resolve_outbound_campaign` found no matching launch
record — e.g. inbound calls, unaffected). Two new regression tests in `test_call_processing.py`.
Full suite: 1261 passed, same 7 pre-existing unrelated failures.

**Production backfill:** 104 already-scheduled `pending`/`claimed` jobs (92 → 104 by the time
Kes approved, as more got mis-scheduled by the still-live bug in between) had their
`payload_json.campaign_name` corrected from `"New Lead"` to `"Cold Lead"` via a direct
`jsonb_set` UPDATE, scoped to jobs where `lead_state.campaign_name = 'Cold Lead'` — verified
zero mismatches remain after.

Committed `a54d163`, pushed, deployed to Hetzner — all containers healthy, `/health` 200.

---

## Session: 2026-09-17 — `ghl_vm_message_update_failed` triage: disguised-401 gap in core GHL client, doomed-write guard, lossy retry-payload fix (`fix/ghl-disguised-401-contact-resolution`, `033f665`)

Kes brought alert `fc684f56-e7d3-4d01-8eb0-ae80daaafe9c`: `ghl_vm_message_update_failed` for
`lead:+14054632590`, `GHL HTTP error: 400 /contacts/+14054632590 | Contact with id
+14054632590 not found`.

**Root cause, found via SSH into Hetzner (`ssh root@204.168.245.238`,
`/opt/cora-recap-engine`) — DB rows + worker logs:**
`update_ghl_after_vm_message` (`crm_jobs.py`) resolves a phone-number `contact_id` to a real
GHL UUID via `search_contact_by_phone` before writing. Worker log showed the search hit GHL's
disguised-timeout 401 (`{"statusCode":401,"message":"Command timed out"}`) — the exact bug
already fixed once, 3 days earlier, in `GhlInternalCommentClient` (`309bb47`, 2026-09-14) — but
that fix only patched that one adapter class. `app/adapters/ghl.py`'s core `GHLClient` (used by
`search_contact_by_phone`, `update_contact_fields`, `get_contact`, etc.) still only retried
`{429,500,502,503,504}`, so the 401 was treated as permanent, the search "failure" was logged as
non-fatal and swallowed, `contact_id` was left as the raw phone number, and the code fell
through unconditionally to `PUT /contacts/+14054632590` → 400. Kes confirmed the GHL contact has
existed since 2024 — this was purely the transient-401-misclassified-as-permanent bug, not a
real not-found.

**Also found while tracing how the existing alert would get fixed**: `retry_now`/
`retry_with_delay` (`app/services/dashboard.py`) re-enqueue a job using the *exception's*
`context_json` as the new payload, but `update_ghl_after_vm_message`'s exception context only
ever stored `{contact_id, job_id, error, attempt_count}` — not `channel`/`message_body`/
`message_subject`/`campaign_name`. Those fields aren't re-derivable from anywhere else (the VM
follow-up text only exists in the original job's payload). Clicking "Retry Now" on this
exception type would have silently written **blank** Message / Support Ticket #2 fields to the
lead's real GHL contact instead of resending the actual follow-up content — a live data-loss bug
sitting behind a routine-looking dashboard button.

**Fix (branch `fix/ghl-disguised-401-contact-resolution`, commit `033f665`):**
1. `app/adapters/ghl.py`: ported `_is_disguised_timeout_401` retry handling into the core
   `GHLClient._request` (previously only in `ghl_internal_comment.py`).
2. `app/worker/jobs/crm_jobs.py`: `update_ghl_after_vm_message` now fails explicitly
   (`"Could not resolve GHL contact for phone ..."`) when phone resolution doesn't produce a
   real contact ID, instead of attempting the doomed write.
3. `app/worker/jobs/crm_jobs.py`: the exception context now carries the full retry payload
   (`channel`, `message_body`, `message_subject`, `campaign_name`) so future Retry Now/Delay
   clicks on this exception type reproduce the real write instead of blanking fields.
4. `directives/spec/dashboard/11_runbook.md`: added a dedicated `ghl_vm_message_update_failed`
   entry (previous one-liner wrongly said "GHL field ID mismatch").
5. New regression tests: `test_ghl_adapter.py` (disguised-401 retried, genuine 401 still fails
   fast), `test_crm_jobs.py` (unresolved-phone fails without writing; exception context carries
   full payload). Full suite: 1265 passed, same 7 pre-existing unrelated failures (confirmed via
   `git stash` diff against pre-change baseline).

**Deploy:** merged to `feat/ghl-call-conversation-sync`, pushed (`033f665`), Hetzner pulled +
`docker compose up -d --build` — all containers healthy, confirmed `_is_disguised_timeout_401`
present in the deployed `worker-callbacks` image, no startup errors.

**Existing alert closed out manually** (code fix only prevents *new* occurrences — nothing
auto-retries on deploy, and this exception's own `context_json` predates fix #3 above so the
dashboard's Retry Now button would still have blanked its fields): wrote a one-off script run
inside the `api` container that read the *original* failed job's (`b0254520-bda6-48b7-ace2-4c753b5c8bd6`)
still-intact `payload_json` and called `schedule_job()` directly with it — same mechanism the
dashboard retry buttons use, just fed the correct payload. New job
`ebc4b80b-ad60-4a10-996f-500454089bb3` ran within seconds, resolved the contact, wrote the
fields, completed clean. Then called `resolve_exception()` directly on `fc684f56...` to close it
out (exceptions don't auto-resolve when a later job for the same entity succeeds — only explicit
dashboard actions call `resolve_exception`). Temp scripts removed from the box after.

## Session: 2026-09-18/19 — AI cold lead tagging feature built, deployed, and a same-day production incident fixed (spec/31, `329bdc5`, `3e03b6d`)

**What was built:** a daily batch job that tags GHL contacts matching a
verified filter (`type=lead`, `dnd=false`, `phone wildcard "+1*"`, not
carrying one of 10 exclusion tags, `lastActivity` >30 days ago) as
`ai cold leads`, plus a dashboard tile (`/ai-cold-lead-tagging`) showing
backlog (live GHL count) and recent activity. Full spec and the live
filter-verification record (run read-only against production before any
adapter code was written): `directives/spec/31_ai_cold_lead_tagging.md`.
1,594 contacts currently match, as of 2026-09-18.

**Safety design:** dedicated `ai_cold_lead_tagging_enabled` ModeFlag
(default **False**, independent of the shared `ghl_write_mode` — which
was already `live` in production for other features going into this).
Checked in `run_tagging_cycle` before any `add_contact_tag` call. New
`tag_ai_cold_leads_runs` table logs one row per cycle (dry_run flag,
scanned/tagged/skipped/failed counts).

**Deploy incident (2026-09-18, ~30–40 min window):** `scripts/deploy.sh`
does not include the `migrate` service in its image-build list (existing
latent bug, not introduced this session) — so migration `0023` didn't
apply even though the new `api`/`dashboard-api`/`worker-*` code (which
queries the new `tag_ai_cold_leads_runs` table inside `get_card_metrics`)
was already live. Result: **`GET /dashboard/card-metrics` 500'd for every
nav-card indicator on the main dashboard**, not just the new tile, until
fixed. Separately, the daily job itself ran against the missing table,
and because the worker job's exception handler didn't call
`session.rollback()` before `fail_job`/`_reschedule`, the aborted
transaction cascaded and the job was left stuck in `running` status with
no next run ever scheduled (a `scheduled_jobs` row from this incident,
`e4fb3d92-...`, is still sitting inert in `running` — harmless, a fresh
job already runs independently, and it'll self-clear via
`recover_expired_claims()` around 2026-09-19 23:37 UTC if nobody bothers).

**Fix:** rebuilt+ran the `migrate` image manually to bring the DB to
`0023`; added `session.rollback()` to the job's exception handler
(commit `3e03b6d`) plus decoupled the claim lease (1h) from the daily
reschedule interval (24h) so a genuinely stuck claim self-heals in an
hour, not a day. Redeployed; confirmed clean: a "skipped" (flag-off) run
completed in 11ms, `card-metrics`/`tag-ai-cold-leads/runs` endpoints and
the new dashboard page all verified healthy from outside.

**Not yet done — next step:** a canary live run. Plan (already discussed
with Kes): temporarily set `ai_cold_lead_tagging_batch_cap=5`, flip
`ai_cold_lead_tagging_enabled=true` for exactly one cycle, verify those 5
specific contacts in GHL before/after, then raise the cap back up.
Nothing has been live-written to GHL yet — needs Kes's explicit go-ahead
before flipping that flag, given the incident above.

**Known follow-up, not fixed this session:** `scripts/deploy.sh`'s build
step (`docker compose build $NO_CACHE api dashboard-api frontend
worker-default worker-ai worker-callbacks worker-retries worker-quality`)
should include `migrate` too, or a future migration will silently
reproduce this exact incident.

## Session: 2026-09-19 — outbound_calls_stalled false-positive fix: post-wake grace period (`fix/outbound-stall-sleep-grace-period`, `d9932eb`)

### Trigger
Alert `dabea8f5-6022-467d-b0d2-296479c0cdff` (critical) fired at 17:35:21 UTC
("1 lead(s) overdue a call with zero completions in the last 4h") and
self-resolved at 17:36:51 UTC — 90 seconds later, on a healthy pipeline.
Kes: the 4h trigger window doesn't account for campaign sleep (overnight /
weekend) — reported false positive, asked for a proposal.

### Root cause
`_evaluate_outbound_stall` (`app/services/alerting.py`) checks "zero
`launch_outbound_call` completions in `ALERT_OUTBOUND_STALL_HOURS` (4h)"
against a plain wall-clock lookback, gated only by whether the campaign
window is active *right now* (`is_campaign_active`, a point-in-time check).
The instant a window reopens after being asleep, "zero completions in the
last 4h" is trivially true — no call could have completed while every
campaign was asleep — so a normal backlog that piles up overnight/weekend
looks identical to a real stall for the first few minutes after wake-up.

### Fix
Two pieces, `app/core/campaign_schedule.py` + `app/services/alerting.py`:
- New `current_window_start()` — returns when *today's* active window
  opened (or `None` if not currently active), unlike the existing
  `next_active_window_start()` which answers "when does the *next* window
  open."
- `_evaluate_outbound_stall` now computes the most-recently-woken active
  campaign's wake time and stays silent (resolves any active alert instead
  of firing) if that's less than `WINDOW_BUFFER_HOURS` (1h — the same
  constant already used for rescheduled-call placement, renamed from
  private `_WINDOW_BUFFER_HOURS` to public since it's now shared) ago.
- **Explicitly did not** clamp the 4h completions lookback itself to the
  wake time — a first pass tried that and it was backwards: shrinking the
  lookback window right after wake makes "zero completions" *more* likely
  to be true, not less. Only the grace gate was needed. Kes confirmed the
  fixed ~60–90 min buffer approach over tying the grace to the full 4h
  threshold (AskUserQuestion).

Tests: 6 new in `tests/unit/test_campaign_schedule.py` for
`current_window_start`; `tests/unit/test_dashboard_v2.py`'s existing
`TestOutboundStallAlert` tests patched to also mock `current_window_start`
(returning `None`, preserving prior behavior exactly — avoids wall-clock
flakiness) + 3 new tests for the grace period itself. Full suite:
1319 passed / 7 pre-existing unrelated failures (confirmed via `git
stash`), `ruff check` clean on all 4 changed files (confirmed pre-existing
findings elsewhere in `test_dashboard_v2.py` via the same stash check).

### Deployed
Merged `fix/outbound-stall-sleep-grace-period` → `feat/ghl-call-conversation-sync`
(fast-forward, no divergence, no PR needed per this repo's branching
model), pushed, redeployed Hetzner via `scripts/deploy.sh` — all 13
services up, both health checks `ok`, migration step ran clean (no new
migration in this change), confirmed the new code imports cleanly inside
the live `api` container.

### Not yet done
No `/directives` spec doc exists for this alert to update (its design
rationale lives in `alerting.py`'s docstrings, which were updated
in-place). If one should exist, needs a follow-up.

## Session: 2026-09-19 (continued) — same alert kept false-firing; sleep-aware threshold replaces the grace period (`fix/outbound-stall-sleep-aware-threshold`, `e4af0eb`)

### Trigger
Kes: "getting the alert almost every 1-5 minutes" — the grace-period fix
above didn't hold. Pulled live `alert_events` history: **15 fires in
~6.5 hours** the same Saturday, clustering to every 5-9 min by late
afternoon, each firing and self-resolving in 90-270s.

### Root cause (confirmed against live production data)
Two distinct bugs, both in `_evaluate_outbound_stall`'s backlog query
(`run_at <= now`, no minimum overdue duration):

1. **Sleep carryover, still broken.** The 1h grace period from the
   earlier fix only gated on how long the *campaign* had been awake, not
   on how long any given *lead* had actually been overdue. A lead due at
   9:58pm (before a 10pm window close) sits at 10h overdue by an 8am
   wake-up; the 1h grace clears by 9am, and that lead — still nowhere
   near having a fair chance — could immediately look like a real stall.

2. **New failure mode, unrelated to sleep timing.** Today is Saturday.
   Cold Lead's window is Mon-Fri only; New Lead runs every day. Traced a
   live example: a Cold Lead job for `+18643372797` came due at
   `19:26:15`, got cancelled and rescheduled to Monday `16:00 UTC` by
   `19:26:23` — an 8-second handoff. The alert's backlog query has no
   minimum overdue duration, so that 8-second window was enough for a
   60s metrics-cycle tick to occasionally catch it as "1 lead overdue,"
   combined with genuinely low weekend New-Lead completion volume (confirmed
   zero completions in a 2h+ stretch at the time), to fire the alert.
   45 Cold Lead jobs were queuing through this exact cancel+reschedule
   pattern that afternoon — one every ~75s (call-pacing stagger) — which
   is what produced the 5-9 minute cadence.

Kes caught a further gap before implementation: even a naive "require 4h
overdue" backlog filter would still misfire on the *first* bug, since raw
wall-clock overdue time doesn't stop accumulating during sleep — a lead
overdue 10h at wake would immediately clear a 4h bar the moment the (much
shorter) wake-grace elapsed.

### Fix
Replaced the standalone 1h grace period with one unified rule in
`_evaluate_outbound_stall`: a lead only counts as backlog if
`run_at <= now - ALERT_OUTBOUND_STALL_HOURS` **and** the campaign's
current wake session (`current_window_start`, added in the prior fix) is
itself at least that old. Both the completions lookback and the backlog
query now share the same `cutoff = now - hours` value. This one rule
covers all three cases:
- Sleep carryover: wake session too young → resolves regardless of how
  overdue the lead looks on paper.
- Same-day pileup: wake session old enough, lead genuinely overdue past
  the cutoff → fires (unchanged real-stall behavior).
- Reschedule-handoff noise: lead overdue by seconds, never gets near the
  cutoff → never counts as backlog, regardless of campaign wake time.

`tests/unit/test_dashboard_v2.py::TestOutboundStallAlert`: rewrote the 3
grace-period tests (threshold changed from a fixed 1h to the full
`ALERT_OUTBOUND_STALL_HOURS`) and added 2 new tests reproducing the
Saturday reschedule-blip scenario directly (overdue-by-2-minutes must not
count; overdue-by-4h01m must). 12/12 pass. Full suite: 1321 passed / 7
pre-existing unrelated failures (unchanged baseline). `ruff check` clean
on both changed files (same 6 pre-existing findings elsewhere in
`test_dashboard_v2.py`, confirmed via `git stash`).

### Deployed
Merged `fix/outbound-stall-sleep-aware-threshold` → `feat/ghl-call-conversation-sync`
(fast-forward), pushed, redeployed Hetzner via `scripts/deploy.sh` — all
13 services up, both health checks `ok`, no new migration. Confirmed the
new code imports cleanly in the live `api` container. One alert row was
active at deploy time (`cfcd2e48`, created 20:35:26 UTC) — verifying it
resolves under the new logic on the next metrics cycle rather than
lingering.

## Session: 2026-09-30 — Wrong Date Monitor + Next Open House Date setting (spec/32, `feat/open-house-date-alert`)

**Status: built and tested locally; NOT committed, NOT merged, NOT deployed** (awaiting Kes's local sign-off).

### What was built
- New setting `next_open_house_date` (Settings page, Streamlit, AI prompt context; migration 0024 seeds `October 29, 2026`, never overwrites a saved value). Prompts now carry both dates and tell the model not to invent any.
- Detector `app/core/wrong_date_guard.py`: class-start / open-house dates in a sent message vs. the dashboard values; appointment / "we'll call you" dates are classified by nearest keyword and ignored.
- `app/services/wrong_date_monitor.py`: scanner (runs each metrics cycle), per-message incident (UNIQUE → idempotent), one email per incident, correction SMS via the GHL Message field, dismiss.
- Dashboard: "Wrong Date Monitor" tile (badge = open count) → `/wrong-dates` page with Send correction SMS / Dismiss.
- Migration 0024 adds `wrong_date_incidents`.

### Tests
46 new (30 pure, 16 DB-backed opt-in via `WRONG_DATE_TEST_DATABASE_URL`). Full unit suite: 1353 passed, 5 failed — the same 5 fail on the untouched branch HEAD (test_enrolled_intent, test_ghl_adapter x2, test_inbound_call_processing x2), unrelated. Migrations 0001→0024 verified on a throwaway local Postgres.

### Not done / to verify after deploy
- `alembic upgrade head` on Hetzner (0024) + `up -d --build`.
- Confirm in live mode (test contact) that writing the GHL Message field actually triggers the SMS workflow.
- Messages sent by GHL-native workflows/templates (not in `outbound_messages`) are not checked.

### Deployed (2026-09-30)
Merged `feat/open-house-date-alert` → `feat/ghl-call-conversation-sync` (`435506e`), pushed, redeployed Hetzner via `scripts/deploy.sh`. All services up, API + Dashboard health `ok`, migration 0024 applied (`next_open_house_date` = October 29, 2026; `next_class_start` = November 12, 2026). `/dashboard/wrong-dates` returns 200. Still to verify in live mode: the GHL Message-field correction actually triggers the SMS workflow (test contact).

## Session: 2026-09-30 (later) — Wrong Date Monitor bulk actions (`feat/wrong-date-monitor-bulk-close`)

**Status: built and tested locally; NOT committed/merged/deployed.**
Investigation finding first: the flagged messages to +16148932691 (and ~115 others) were generated before Kes saved the new dates (19:27/19:50 UTC) and before the open house date existed in the prompts (deployed 21:04 UTC); two post-19:50 emails said Open House = the class date because the prompt had no open house date. No wrong-date message generated since the deploy.
Added: auto-close a lead's other open incidents when a correction is sent; "Dismiss all older incidents" (before last date-settings change); "Send correction SMS to all" (one SMS per lead, batched, failure-capped). 54 wrong-date tests pass.

### Deployed (2026-09-30, later)
Merged bulk-actions branch (`a143779`), redeployed Hetzner, no migration. Health ok.

## Session: 2026-09-30 (later still) — date auto-expiry, free-signup fallback, 24h tile metrics (`feat/date-expiry-and-metrics`)

**Status: built and tested locally; NOT committed/merged/deployed.**
- Dates now clear themselves the day after they pass (year required); prompts then say there is no class/open house and invite leads to www.myfreeaiclass.com; RSVP link withheld; correction SMS has a no-dates variant; monitor flags any dated class/open-house mention sent after a clear.
- Tile + page show Open now / Closed (24h) / corrected / dismissed / new.
- 98 wrong-date tests pass (DB-backed ones need WRONG_DATE_TEST_DATABASE_URL). No migration.

## Session: 2026-09-30 (night) — correction SMS actually delivered via Ticket #4 + SMS safeguards (`feat/date-expiry-and-metrics`)
**Status: built and tested locally; NOT committed/merged/deployed.**
- Root cause of "no SMS": GHL workflow "AI Agent - Send SMS" starts on `Support issue Ticket #4` changing and texts that field; corrections only wrote `Message:`. 154 production corrections wrote Message only (no SMS). Fix writes the text to Message AND Ticket #4; migration 0025 adds `sms_triggered_at`; "Send the missing SMS" re-triggers the 154.
- Safeguards (spec/32): DND/STOP/opt-out block, replied -> hold, campaign + TCPA window, fail-closed contact read, 5s pacing between real sends, daily cap 300. 170 wrong-date tests pass.
- Open: confirm API writes fire the workflow (test on one contact first); how Cora's regular follow-ups are delivered is still unverified (email workflow "AI Agent - Send Email" triggers on Support Issue Ticket #2 + 5s wait).

## Session: 2026-10-01 — email is the correction channel; SMS built but off (`feat/date-expiry-and-metrics`)
**Status: built and tested locally; NOT committed/merged/deployed.**
- Live test on Kes's own contact: Ticket #2 write -> email arrived; Ticket #4 write -> no SMS (SMS workflow not firing/sending; pending GHL execution-log check).
- GHL conversations: Cora's "SMS" follow-ups are delivered as emails (Ticket #2 workflow). So corrections go by EMAIL; SMS corrections gated off (`sms_corrections_enabled`), SMS test-to-self kept to confirm the channel when restored.
- Added: channel-aware send/bulk/test, per-channel ledgers + caps (email 100/day, 3 s), email-specific DND/no-address/window rules, tile email buttons + test buttons. Migration 0025 reopens the 219 never-delivered "corrected" incidents.
- Before first use after deploy: INSERT app_config `correction_test_contacts` (Kes's email) via SQL - deliberately NOT in the repo.

### Deployed (2026-10-01)
Merged `feat/date-expiry-and-metrics` (`f2f9670`) -> `feat/ghl-call-conversation-sync`, redeployed Hetzner (migration 0025 applied; all services up, API + Dashboard health ok). 219 incidents / 137 leads reopened, 0 corrections sent. `correction_test_contacts` set via SQL (not in repo). SMS corrections remain off. SMS workflow verified end-to-end by a live API test to the operator contact (trigger had been watching the wrong field).

## Current state and next steps — early 2026-10-01 (SUPERSEDED: see 'END-OF-DAY STATE 2026-10-01' at the bottom of this file)
**Live in production** (branch `feat/ghl-call-conversation-sync`, deployed `f2f9670`, migrations through 0025): wrong-date detection + alert emails; tile `/wrong-dates` with 24h open/closed metrics; email corrections (one / all) with DND, unsubscribed, no-address, reply, campaign-window, fail-closed safeguards, 3 s pacing, 100/day cap; test-send to Kes's own contact; date auto-expiry with the www.myfreeaiclass.com fallback; `next_open_house_date` in Settings and prompts.
**Explicitly NOT done:** no correction has been sent to any lead (219 incidents / 137 leads open, awaiting Kes's click on "Send correction email to all" after a test email). SMS corrections are built but OFF (`sms_corrections_enabled`).
**Known facts:** Cora's follow-ups (even "SMS" ones) reach leads as EMAIL via GHL workflow "AI Agent - Send Email" (Ticket #2 -> body); the SMS workflow reads Ticket #4 and works end-to-end since its trigger field was fixed on 2026-10-01. If a GHL workflow trigger/field is edited, corrections silently stop — re-run the tile's test buttons.
**Next steps (ordered):** (1) Kes: "Send test email to me", confirm inbox; (2) "Send correction email to all" — first run stops at 100, rest after 24 h; (3) check that real follow-up emails don't arrive as subject-only bodies; (4) decide whether/when to enable SMS corrections; (5) GHL-native SMS automations (not seen by the monitor) still need their own date review; (6) `Mark as Lead` field label does not resolve (separate fix).
Full detail: `directives/spec/32_wrong_date_monitor.md`.

## 2026-10-01 (night) — first live "send to all": proxy timeout, not a data error (`fix/bulk-send-request-timeout`)
Kes clicked "Send correction email to all": 11 leads emailed (no duplicates), 8 auto-skipped (GHL tag "do not contact"). The page then showed "ApiError: Internal Server Error": the Next.js rewrite proxy (`Failed to proxy ... socket hang up ECONNRESET`) drops requests > ~30 s and a 10-send batch took ~35 s; the API completed normally, but the browser loop aborted so 118 leads remain. Fix (local, not yet deployed): 18 s per-request time budget on the bulk send (`BULK_TIME_BUDGET_SECONDS`), UI loop continues on any progress, interrupted requests refresh state instead of leaving a stale error. Tests: 74 DB-backed pass.
Timezone noise (approved by Kes, fixed locally): `get_contact_timezone` logged "unrecognised timezone 'US/Central'" for ~7,350 leads because the containers' slim tzdata lacks the legacy `US/*` aliases; it fell back to America/Chicago, which is the SAME zone, so no scheduling was ever wrong (Eastern/Pacific leads already carry valid names such as America/New_York). Added `canonical_timezone()` alias map (US/Central->America/Chicago, US/Eastern->America/New_York, ...) — behaviour-neutral, removes the log spam; test_campaign_schedule updated, new tests/unit/test_timezone_alias.py.

### Deployed (2026-10-01, night)
Merged `fix/bulk-send-request-timeout` (`9a3e5e3`) -> `feat/ghl-call-conversation-sync`, redeployed Hetzner (no migration; health ok). Verified live: bulk time budget 18 s active, US/Central -> America/Chicago. Open incidents unchanged (188 incidents / 118 leads); nothing sent by the deploy. Next: Kes re-clicks "Send correction email to all" (100/day cap; 11 already sent today).

### Correction run completed (2026-10-01, ~02:17 UTC)
All 219 wrong-date incidents / 137 leads processed via "Send correction email to all" (in short rounds after the proxy-timeout fix): 86 leads emailed (136 incidents, none twice, no failures, cap 100 not reached); 51 leads auto-skipped (83 incidents): 29 tagged 'do not contact', 16 no email address, 5 DND all channels, 1 Email DND. Open = 0. SMS corrections remain off. Ali summary email drafted in Gmail (not sent).
**Remaining/ongoing:** new wrong-date messages (if any) will reappear on the tile; re-verify the Ticket #2 email-body issue and the GHL-native SMS automation dates (see current-state section above).

## 2026-10-01 — "stale date still arriving" sample traced: pre-fix message + GHL email workflow has Subject/Body SWAPPED
A reported sample (sent Sep 30 10:01 AM ET = 14:01 UTC) was generated by Cora at 14:01 UTC with the OLD Settings, 5+ hours before the date change (19:27 UTC) and 7 before the deploy (21:04 UTC). Since the deploy Cora recorded 74 messages, 0 with a wrong date; latest wrong-date message 20:34 UTC. GHL shows both of that lead's Sep 30 messages (the "SMS" text and the real email) as TYPE_EMAIL, source=workflow, 17-24 s after Cora's writes -> GHL workflow "AI Agent - Send Email" (trigger Support Issue Ticket #2 changed).
**Bug found:** that workflow's email SUBJECT is `Message` (the whole story) and its BODY is Support Issue Ticket #2 (only Cora's short subject) - swapped. Correct mapping: Subject = Ticket #2, Body = Message (Cora writes subject->Ticket #2, body->Message). All 86 correction emails were verified to carry the correction text in BOTH fields (Message was overwritten by the first run), so their subjects have correct dates (just long).
**If the workflow is swapped in GHL:** the correction code must then write Message = body and Ticket #2 = a short subject (today it writes only Ticket #2) - do this together with the GHL change.
**Heads-up:** now that the SMS workflow trigger works, any text something else writes into `Support issue Ticket #4` (e.g. the Synthflow post-call recap SMS) will be SENT as an SMS; legacy values in that field carry old dates (1/31, 3/28, 5/30/2026) - review the Synthflow prompt/output for dates.

## 2026-10-01 (late) — correction email subject/body fix (`fix/correction-email-subject-body`)
GHL workflow "AI Agent - Send Email" had Subject = Message and Body = Ticket #2 (swapped); Kes re-mapped it (Subject = Ticket #2, Body = Message). The 86 correction emails already sent had the full correction text in both subject and body (dates right, subject long) - NOT re-sent. Engine fix: correction email now writes a short subject (from the engine: `correction_email_subject`) to Ticket #2 and an HTML body to Message in one update; test email builds a labelled subject/body. Found while testing: the scanner would have flagged our own HTML correction (list items read as one sentence) - `clean_text` now treats block tags as sentence breaks. 198 wrong-date tests pass.

## 2026-10-01 (night) — cadence, daily call cap, real-SMS routing (spec/33, `fix/cadence-sms-routing-call-cap`) — NOT deployed
Kes: voicemail cadence must match Settings (Cold 120/2880/2880, New 120/1440/2880), "SMS" must be SMS, max 2 calls per lead per day unless a callback was requested. Root cause of 3-4 messages/day: the slot rebalancer re-ranked ALL pending calls from "now" whenever one slot was over capacity (48 h retries ran at a median 4.6 h); plus SMS text emailed via Ticket #2. Fixed locally: rebalancer only spreads excess later (never earlier), daily cap 2 (callbacks exempt), sms -> Ticket #4 real SMS (DND/opt-out/no-phone skip, TCPA 08-21), classification no longer written to Ticket #4, `sms_delivery_mode=email` rollback switch. 28 new tests. **URGENT:** until deployed, the old code can write a classification word into Ticket #4 (now an SMS trigger) when calls resume in the morning. See directives/spec/33_call_cadence_and_sms_routing.md.

### 2026-10-01 (night, later) — link rule for SMS
Kes: block links in SMS (links go by email), then relaxed: `myfreeaiclass.com` is allowed in SMS. Implemented `app/core/sms_links.py` + routing: any other link -> the follow-up is delivered as an EMAIL (Ticket #2 subject + Message HTML), never as a text; allow-list `sms_allowed_link_domains` (default myfreeaiclass.com, empty = no links). Queue check: 167 pending calls only (no pending sms/email/update jobs); 3% of last-7-day SMS carried a link. Tests: 47 cadence + 76 DB-backed pass. Still NOT deployed.

### Deployed (2026-10-01, ~04:35 UTC): cadence fix + daily call cap + real SMS + NO links in SMS
Merged `fix/cadence-sms-routing-call-cap` (`60e2315`) -> `feat/ghl-call-conversation-sync`, redeployed Hetzner (no migration, health ok). Kes's final link decision: NO link of any kind in an SMS (not even myfreeaiclass.com); `sms_allowed_link_domains` defaults to empty; link-bearing texts go by email. Verified live: allow-list empty, rebalancer ran twice post-deploy with no failures, no tracebacks.
**Kes also asked to cancel all scheduled Cold Lead calls so new cold/warm leads can be monitored:** 167 pending Cold Lead `launch_outbound_call` jobs (all Cold Lead; none had been handed to a worker) set to `cancelled` in one transaction, audited as `cancel_all_pending_cold_lead_calls` (job ids stored in `audit_log.context_json->'job_ids'`). 0 pending launch calls afterwards. New leads entering via GHL create fresh calls as normal; GHL re-enrolling old leads (stale AI Campaign flags) would also create calls.
Restore (only if wanted): `UPDATE scheduled_jobs SET status='pending', version=version+1, updated_at=now() WHERE status='cancelled' AND id IN (SELECT jsonb_array_elements_text(context_json->'job_ids') FROM audit_log WHERE action='cancel_all_pending_cold_lead_calls' ORDER BY created_at DESC LIMIT 1);` (restored jobs whose run_at has passed fire immediately, still subject to the window and 2/day cap guards).
Watch next day: the two verification queries at the bottom of directives/spec/33_call_cadence_and_sms_routing.md.

## 2026-10-01 (night) — pre-send SMS gate + 999/day budget (spec/34) — DEPLOYED
Kes: make SMS abide by Twilio sole-proprietor limits, monitor every SMS before sending, cap 999/day, move overflow to the next day. Research: 1,000 segments/day to T-Mobile (Pacific day), 1 MPS, ~15/min AT&T (Twilio pages returned 403 to our fetch; numbers from search summaries — confirm in the Twilio console).
Built: `app/core/sms_gate.py` (pure rules), `app/services/sms_ledger.py` (reserve/mark_sent/mark_failed/snapshot, advisory lock), migration `0026_sms_send_ledger`, gate wired into `update_ghl_after_vm_message` (defers by releasing the job) and `wrong_date_monitor` (corrections + test sends; bulk stops on exhausted budget), `GET /dashboard/sms-monitor` + SMS Monitor tile. Tests: 23 new pure/sqlite + 4 DB-backed (Postgres) ; full DB-backed wrong-date suites 80 pass. Unit suite: no new failures (2 admin-route Redis tests also fail on a clean tree).
Deploy needs: `alembic upgrade head` (0026). Not counted: GHL-native/manual/Synthflow texts.

**Deployed** (commit `e7eac1a`, merged into `feat/ghl-call-conversation-sync`, Hetzner redeployed via scripts/deploy.sh): Alembic at 0026, `sms_send_ledger` exists (empty at deploy), `GET /dashboard/sms-monitor` returns cap 999 / min gap 5 s / 12 per min / 4 segments, no tracebacks in the first 3 minutes. First real SMS will create the first ledger row.
**Next (Ali, 2026-10-01 emails):** report DELIVERED not attempted; add per-channel (email / SMS / call) last-activity timestamps measured on delivery, with a scheduled silence check (not an error handler) that alerts Kes and copies Ali after 2.5 days quiet. Ali: leave SMS on, SMS corrections stay off.

## 2026-10-01 — delivery health: sent vs delivered, per-channel silence alert, reply logging (spec/35) — built, tested locally, NOT deployed
Ali: report delivered not attempted; last activity per channel (email/SMS/call); scheduled silence alert after 2.5 days (to Kes, cc Ali). Built: migration `0027_channel_events` (channel_events, channel_sync_state, inbound_messages.external_id), `app/core/channel_health.py` (pure rules), `app/services/delivery_sync.py` (GHL conversations -> deliveries + replies, throttled/resumable), `app/services/channel_health.py` (snapshot/detail/hourly silence check), hand-off recording in `update_ghl_after_vm_message` + corrections, `GET /dashboard/delivery-health[/{channel}]`, Delivery Health tile. Live probe findings: SMS status delivered/undelivered(+Twilio error) is in the message list; email status is only behind meta.email.messageIds[0]; calls use call_events (call matching validated on prod: ~93% delivered, ~1% unmatched). Replies were never logged before (inbound_messages was empty) - now they are (last_replied_at deliberately untouched). Tests: 20 pure + 7 Postgres-backed new; all DB-backed wrong-date suites pass (117). Deploy needs `alembic upgrade head` (0027).

## 2026-10-01 — delivery health deployed (`518035c`, migration 0027) + opt-out -> real GHL DND (spec/36)
Delivery health live: alembic 0027, first sync read 38 deliveries + 2 call replies; SMS/email "sent" counts start at 0 (hand-offs recorded only from the deploy). Finding: `inbound_messages` had never been written; Cora's call regex never set GHL DND (16 of newest 40 Cora do-not-call leads had no DND in GHL; free-form SMS/email opt-outs also none).
Built (Kes: "DND by the lead's wording; yes to all decisions"): `app/core/optout.py` (wording->scope), `app/services/optout.py` (apply / LLM judge / review / undo / reconcile / `cora_block_reason`), `GHLClient.set_dnd` (payload round-tripped on Kes's own contact: SMS-only and all-channel set + cleared), hooks in `delivery_sync` (replies), `ai_jobs` (do_not_call calls) and `update_ghl_after_vm_message` (Cora-side block), migration `0028_optout_actions`, tile `/optouts` ("Opt-outs & DND"), reconcile each metrics cycle. Tests: 39 new (wording matrix + Postgres-backed); all DB-backed suites 156 pass; unit suite only the 7 known failures.

## 2026-10-01 — one offer + SMS is a notification (spec/37) — built, tested locally, NOT deployed
Kes: only the AI Systems Architect Accelerator is offered; SMS = missed-call notification / upcoming-call reminder (1 segment, 2 max), email = the program description. Found: prompt hard-coded "Data Analytics or AI" (46 % of 3,528 SMS and 63 % of emails said Data Analytics in 14 days); story library entirely the retired program; one LLM call per channel generated both; curly apostrophes made 28 % of SMS 3 segments. Built: `app/core/offer.py`, new `vm_sms_notice` prompt family + email-only `vm_followup_generator`, `generate_vm_sms/_email` with retry+fallback, `normalize_sms`, gate rules (retired terms in all SMS, marketing words in follow-up SMS, max 2 segments), `channel=` routing in `channel_jobs`. Live sample with the real model: 4 tiers 127-156 chars, 1 segment, gate-approved. Tests: 31 new; unit suite only the 7 known failures; DB-backed suites 156 pass. Open: upcoming-call reminder SMS (not built), Synthflow/GHL-native texts unreviewed, KB "rolling enrollment" vs Settings Nov 12.

### 2026-10-01 — deployed: offer/SMS-notice (`37ed7ba`) and opt-out DND fixes
Live check after deploy: production settings give 1-segment gate-approved SMS ("...about the AI Systems Architect Accelerator. Please reply with a good time to talk.") and an email with the Open House + self-paced options and no retired terms. Decisions: no upcoming-call reminder SMS (none existed, none to be built); Synthflow and GHL-native SMS prompts not reviewed; enrollment is ongoing for the self-paced option, the Open House is for people who want live classes.
Opt-out live findings: 4 DND writes failed - (a) GHL refuses to overwrite PERMANENT SMS DND; (b) the reply sync used the conversations token for the write. Fixed: only missing channels are written; contacts token; automatic retry (max 5). 185 call opt-outs await review, 16 already DND, 203/203 checked.

### 2026-10-01 — Delivery Health false "not confirmed" fixed
Kes's screenshot showed SMS 12 sent / 0 delivered / 8 not confirmed. GHL itself showed all 12 texts `delivered` within ~7 s of each hand-off (source `workflow`) - the miss was ours: the sync was still in its one-time history load and only walked history, so today's messages were not read. Fixed: every run now first walks the newest conversations (forward, since watermark - 30 min) and then continues the history load with the remaining budget. Drill-down now shows each lead's full phone, email and GHL contact id (looked up from GHL, parallel and time-boxed) so rows can be verified in GHL.

## END-OF-DAY STATE 2026-10-01 — read this first
**Production** = branch `feat/ghl-call-conversation-sync` at `11f1e72` (+ this docs commit), Hetzner redeployed after every change, Alembic at **0028**. All services up; no tracebacks at last check.

**Live and verified**
| Area | What runs | Spec / key code |
|---|---|---|
| Wrong-date alert + corrections | detector, tile `/wrong-dates`, email corrections (SMS corrections OFF), auto-expiry of passed dates | spec/32 |
| Call cadence | retries keep their delays; 2 calls/lead/day cap (callbacks exempt); real SMS; no links in SMS; 167 Cold Lead calls cancelled (restore SQL in the 04:35 UTC entry) | spec/33 |
| SMS gate + budget | every Cora text checked first: 999 segments/US-Pacific day (deferred to next legal hour), 5 s gap, 12/min, <=2 segments, content rules; ledger `sms_send_ledger`; tile `/sms-monitor`; alerts at 80%/100% | spec/34, `sms_gate.py`, `sms_ledger.py` |
| Delivery health | per channel (email/SMS/calls): handed over vs delivered vs not-confirmed vs failed, last delivered, 7-day trend, Replies row; sync every 2 min (newest first, parallel, 5 calls/s cap, resumable); hourly silence check -> email Kes cc Ali at 60 h without delivery (or >=20 sent & <50% delivered); labeled TEST alert sent and logged as delivered to SMTP | spec/35, `delivery_sync.py`, `channel_health.py` |
| Opt-outs -> real GHL DND | DND by the lead's wording from answered calls and SMS/email replies; LLM judges free-form (>=0.85) else review; Cora's own follow-ups withheld for opted-out leads; reconcile of Cora do-not-call leads vs GHL; tile `/optouts` (apply / dismiss / undo / apply-all) | spec/36, `optout.py` |
| One offer + SMS purpose | only the AI Systems Architect Accelerator; SMS = short missed-call notice (1 segment); email = program description (self-paced anytime vs live classes via Open House); retired-course terms blocked in code; student stories OFF | spec/37, `offer.py`, `vm_sms_notice.py` |

**Migrations this day:** 0024 incidents, 0025 triggered-at, 0026 `sms_send_ledger`, 0027 `channel_events` + `channel_sync_state` + `inbound_messages.external_id`, 0028 `optout_actions`.
**app_config knobs (no deploy needed):** `sms_daily_segment_cap` (<=999), `sms_min_gap_seconds`, `sms_per_minute_cap`, `sms_max_segments_per_message` (2), `sms_allowed_link_domains` (empty), `offer_name`, `offer_facts`, `offer_forbidden_terms`, `channel_silence_hours` (60), `channel_silence_cc` (ali@colaberry.com), `channel_silence_muted`, `delivery_sync_interval_seconds` (120), `optout_llm_enabled`, `optout_reconcile_enabled`, `sms_corrections_enabled` (false).

**Findings worth remembering**
* The SMS workflow had matched nothing for a month while "attempted" looked healthy -> measure DELIVERED per channel (spec/35). GHL message statuses: SMS `delivered/undelivered` (+Twilio error), email status only behind `meta.email.messageIds[0]`, calls from `call_events` (log arrives 10-15 min later).
* Cora's call regex never set GHL DND (16 of the newest 40 Cora do-not-call leads had none; free-form email/SMS opt-outs also none); `inbound_messages` had never been written. GHL refuses to overwrite a PERMANENT DND (write only missing channels); the conversations token cannot edit contacts (use the contacts token).
* 46% of 3,528 SMS and 63% of 229 emails (14 days) named the retired Data Analytics course; the whole story library is the retired program.
* First delivery-health version false-alarmed (SMS 12 sent / 0 delivered) because history loading starved fresh messages; GHL showed all 12 delivered. Fixed (forward pass first, parallel, rate-capped). GHL answers 429 above its burst limit - keep sync calls <= 5/s.

**Waiting on Kes**
1. `/optouts`: ~185 call opt-outs proposed for DND in GHL (scope from the lead's own words) - review a few quotes, then "Apply DND to all"; 1 item needs a second Apply (earlier permanent-SMS-DND failure).
2. Confirm Twilio sole-proprietor limits in the Twilio console (taken from search summaries; Twilio's pages returned 403).
3. Ali: draft reply to his 8:46 AM email is in Kes's Gmail Drafts (NOT sent). Ali should confirm he received the labeled TEST alert.
4. Settings still carry next class start Nov 12 while the self-paced option is open-enrollment; the email follows the Settings schedule block.

**Scheduled (session-only, die if the Claude session closes):** hourly audit crons for 2026-10-02 (`7 * 2 10 *`) and a 23:52 report email to Kes. If the session is closed, re-run the spec/33 and spec/34 verification SQL by hand.

**Explicitly not done / decisions**
* No upcoming-call reminder SMS (none existed; Kes: do not build). Synthflow's end-of-call text and GHL-native automations are NOT covered by the SMS gate/ledger/offer rules (Kes: out of scope) but share the Twilio quota.
* Voicemails are not transcribed for opt-outs; email "delivered" = provider accepted, call "delivered" = connected; email/SMS "sent" counts start at the 2026-10-01 deploy.
* Pre-existing unit-test failures (7): test_admin_routes x2 (Redis), test_enrolled_intent, test_ghl_adapter x2, test_inbound_call_processing x2 - fail on a clean tree; four more fail only at night (campaign windows).

**Next steps (ordered):** (1) Kes approves the opt-out list; (2) read tomorrow's hourly-audit report; (3) check `/delivery-health` shows no red channel for 24 h and the silence check keeps running (`audit_log` action `channel_silence_check`); (4) decide on Accelerator success stories for email; (5) consider extending SMS Monitor rows with phone/email like the Delivery Health drill-down.


### 2026-10-01 (evening) — scan of existing free-text opt-outs; classifier tightened
Kes cleared the reconciliation DNDs and sent the Ali email. Scanned production call transcripts (read-only, lead's own lines, answered calls only) for opt-out wording not yet covered: 19 leads with clear DND wording (9 call-only, 10 all channels; in GHL: 8 no DND, 6 partly, 2 already, 3 unreadable), 30 with unclear wording (stop / remove / spam), 4 wrong-number. Separate finding: of 52 calls where Cora's own regex concluded `do_not_call`, 40 leads are flagged, 7 have no `lead_state` row (flag could never be stored), 5 are flagged FALSE and all 5 were called again after the opt-out (all May 2026). Nothing from this scan has been applied or queued - waiting for Kes. Bug found by the scan and FIXED + deployed: the wording rules matched verb and object up to 4 words apart ("I never received the email" read as an email opt-out; "don't forget to email me"); now the verb must sit next to its object ("stop calling", "don't send me any more emails", "don't call or text me"), plus 15 regression tests. Voicemail greetings are excluded from scans (status hangup_on_voicemail).

### 2026-10-01 (evening) — INCIDENT: 5 wrong automatic DNDs (Cora's own email read as a lead's opt-out) — fixed
Kes spotted a queued "history_email" item whose "reply" was Cora's own email with the GHL footer ("...If you no longer wish to receive these emails you may unsubscribe [link]"). Verified: ALL 15 email "replies" recorded so far were Cora's own emails logged by GHL as inbound; 5 of them had auto-applied DND on ALL channels to leads who had said nothing (applied by the reply sync earlier the same day; the "3 unsubscribes applied" line in the Ali summary was therefore WRONG). Remediation (done): all 5 undone via the tile's undo path (GHL DND removed except one lead's pre-existing SMS DND; no Cora lead flags had changed - those leads had no lead_state row; no scheduled jobs had been cancelled), 10 echo records removed from inbound_messages/channel_events, 10 history_email rows dismissed. Root causes fixed + deployed with regression tests: (1) classifier ignored Cora's own wording / platform footer (`split_own`, `is_own_echo`), (2) only the first 350 chars of an email count, (3) third-party "how to stop" boilerplate (Stripe "Reply STOP to cancel", verification-code texts, appointment-reminder footers) is not an opt-out, (4) echoes are not recorded as lead replies (the Replies row had counted them). Lessons: never auto-apply on text a human has not seen the shape of; the scan of real data found in minutes what unit tests missed. The historical 90-day replies scan was restarted with the corrected rules (review-only).

### 2026-10-01 (evening) — 90-day history scan finished; audit of the 187 applied reconciliation DNDs
Replies scan (review-only, corrected rules): 4,064 conversations over 90 days; 389 inbound SMS + 74 inbound emails stored in `inbound_messages` (Cora's STOP check now sees history). Findings: 16 exact STOP-type replies (all already DND in GHL), 1 genuine "Stop calling" SMS (GHL has no Call DND -> on the review list), 1 false positive ("not in my spam" in a complaint that an email never arrived -> "Not an opt-out"), 0 new email opt-outs. Review list now: 50 `history_call` (20 clear, 30 unclear) + 2 `history_sms`. Audit of the 187 reconciliation DNDs Kes applied: 36 backed by the lead's own words on a call; 125 already carried a GHL "do not contact" tag; 2 had partial DND; 2 were weak call evidence but ALSO carry the GHL tag; 22 have no evidence anywhere (Cora had them closed/do-not-call via an unknown earlier route) - list given to Kes (phone/email/GHL id) for a manual check in GHL; undo is available on the tile. Lesson: the reconcile proposal defaulted to "all channels" when no transcript existed - show the evidence basis on the tile before bulk-applying.

### 2026-10-01 (evening) — review list quality: LLM triage, weaker word hits, full phone/email on the tile (migration 0029)
Kes: two "unclear" items were plainly not opt-outs ("leave me a message", "not in my spam") and the tile showed truncated contact ids that cannot be pasted into GHL. Word matching only NOMINATES a line; fixes: (1) hint words tightened ("leave me alone/be", spam only as a complaint about us); (2) every "unclear" item is read by the LLM before a human sees it - a clear non-request (>= 0.8) is dismissed with the reason on the row (decided_by llm), otherwise its verdict is attached; (3) `optout_actions.contact_phone/contact_email` (0029) filled once from GHL, shown with the full GHL id as selectable text on every review/applied row (labels added for history_* sources). Result on production: 52 -> 24 items waiting, all `history_call` (several are robocall transcripts mislabeled "human:", plus a billing request - "stop my subscription for IPBC" - that is not a DND). Cycle now also triages 5 unclear items per minute.

### 2026-10-01 (evening) — "Could not resolve GHL contact for phone" on Apply: fixed
Three review rows (bare numbers 33569149532 / 31960551778 / 36544831645: +33, +31, +36 callers with a single call in April 2026, no GHL contact, no lead_state, no pending jobs) failed on Apply because there was no GHL contact to put DND on. Apply now treats "GHL has never heard of this number" as a recorded no-op: nothing is written to GHL, Cora's own record is stopped if one exists (also tries the +E.164 form of a bare number), the row becomes `applied` with the reason shown, and Undo needs no GHL contact (`previous_state.no_ghl_contact`). Genuine errors (401/429/timeouts) still stay on the tile as "apply failed". The three rows were re-applied. Tests: no-contact apply + undo, lead-record-without-contact stops Cora calling.

### 2026-10-01 (evening) — "queue lag 1001 s / 1 stuck job" investigated: duplicate quality-scan chains
Not a stuck job: the only overdue jobs were `staff_call_quality_scan` (isolated queue/worker, 4-12 min per run, avg 258 s over 206 runs). Cause: each scan reschedules itself and every worker start enqueued ANOTHER scan if none was `pending` (a running one was ignored), so each of today's ~12 deploys could add a permanent extra chain (3 existed); with one worker, extra chains sit past-due and the lag metric (oldest overdue pending job, all types) tripped the 300 s alert (9 times in 24 h, each self-healing in 2-5 min). Fixed + deployed: (1) startup check and `_reschedule` both refuse to create a second chain; (2) the surplus pending scan was cancelled (audit_log `collapse_duplicate_scan_chain`); (3) `queue_lag_seconds`, `stuck_pending_count` and the Queue Health stuck list exclude the isolated batch queue; (4) new alert `staff_quality_scan_stale` (warning): scan enabled and no scan completed in 60 min (setting `alert_quality_scan_stale_minutes`) and none running with a live lease. Tests: tests/unit/test_batch_queue_health.py (5).

### 2026-10-02 - missed-call text delay was 2 min, not 30 (fixed, deployed)
Hourly audit found missed-call texts going out ~2 min after voicemail processing (17-19 min after the call), not +30 min (spec/33).
Cause: server `.env` has `SMS_FOLLOWUP_DELAY_MINUTES=2` (overrides the code default 30) and `voicemail_jobs.py` read the Settings
object directly, so the Settings-page value (`app_config.sms_followup_delay_minutes=30`) was ignored. Fix (`634357c`): both reads
(`send_sms`, `send_email` scheduling) now use `get_int` (app_config -> env -> 30). Regression test
`test_sms_delay_comes_from_the_settings_page_not_a_stale_env_value`. Deployed ~15:20 UTC; verified in a worker: env 2, effective 30.
Texts already scheduled before the deploy keep their original 2-min run time. The `.env` line was NOT edited (now harmless; remove when convenient).
Other code that reads a Settings field directly for a key that is also on the Settings page may have the same flaw - not audited.
Suite: 7 unit tests fail with or without this change (admin routes, ghl adapter, enrolled intent, inbound call processing) - pre-existing.
Also drafted `directives/spec/38_offer_single_source_roadmap.md` (uncommitted, proposed; decisions D1-D5 pending Kes).

### 2026-10-02 - SMS delay reverted to 2 minutes (Kes decision; deployed)
Kes confirmed the intended missed-call text delay is **2 minutes** (original design, spec/00 and spec/16). The 30-minute figure in
spec/33, campaign-steps-reference and expected_outcomes was wrong and has been corrected. Production Settings value
`sms_followup_delay_minutes` set to 2 (via `set_config_value`, updated_by `kes-request`); code default, dashboard default and docs now 2
(`4599a62`). The SMS prompt no longer says "about 30 minutes ago" (now "a few minutes ago"). The earlier fix (`634357c`: the Settings
value, not a stale env value, drives the delay) stays, so the Settings page is now the one place to change it. Migration 0009 still seeds
"30" for a fresh install; the live row is 2. Hourly audit rule "text 25-40 min after the call" is obsolete: expect ~15-20 min after the call start
(2 min after voicemail processing, which lags the call by 10-15 min).

### 2026-10-02 - audit follow-ups: SMS outcome recording, unsent texts, extra texts (deployed `f7eddd0`)
- **outbound_messages.status now means something.** It used to stay `pending` after every real send, so a silent non-send looked like a send.
  `update_ghl_after_vm_message` now marks the lead's newest pending row `sent` (handed to GHL) or `skipped` (opt-out / DND / no-send plan) and logs
  a warning for skips. Today's rows were backfilled from the send ledger (11 sent, 2 skipped). Tests in `tests/unit/test_crm_jobs.py`.
- **Two texts generated but not sent (10:14, 10:20 CT).** Both numbers DO exist in GHL (Kes's guess that they were missing was checked). +15853097197
  (Janice B Griffin) has SMS DND active in GHL (not set by Cora), so withholding the text was correct. +13463705071 (Marthe Sandra Ngono Ottou) has no DND
  and no explanation yet - to be watched; a third pending row (10:50) was in flight at deploy time.
- **Extra delivered texts in GHL with no Cora handoff.** Ngugi Ngugi (+19728017769, joyngugi@yahoo.com): she replied at 10:00 and 10:26 and an outbound
  text was delivered 9-18 s after each reply, plus two more at 10:15 and 10:42 - an automatic responder in GHL (not Cora's gate, not counted in the daily cap),
  content not visible to us. Wilbert Young (+16013837412): one delivered text at 09:15 with no Cora handoff. To be identified in GHL (workflow / Conversation AI).
- **The 102 cancelled Cold Lead calls (Sep 30 23:36 CT)** were cancelled on purpose because they carried the wrong message (Kes).

### 2026-10-02 - Delivery Health: leads with no email in GHL (deployed `a061e02`)
Kes: some "unconfirmed" email leads have no email address in GHL. Checked: of 10 unconfirmed email hand-offs since Sep 30, 7 had no email on the
GHL contact (3 had one; one is a typo domain "uahoo.com"). New `mark_no_address` (runs after the sync, once per contact) tags those hand-offs;
they are excluded from Sent / Not confirmed / Failed and shown as "+N no email on file (not counted)" (drill-down: "no email on file"). On
production: 8 checked, 7 no address; email last 24h = 58 sent, 55 delivered, 3 unconfirmed, 7 no email on file, green. spec/35 updated; DB tests pass.
NOT done: Cora still generates and hands off an email for a lead with no email address (the follow-up job does not look the address up). Sequencing
note: the earlier outbound_messages status fix (`f7eddd0`) had already been deployed when Kes asked for this to be considered "before commit and deploy".

### 2026-10-02 - alert headers + lead-by-lead exposure report (Ali's follow-up), deployed `41e4024`
- Delivery-health alerts now carry hidden headers (`X-Cora-Alert: health`, `-Channel`, `-State`, X-Priority/Importance on active) and fixed subjects
  (`[CRITICAL] Cora: Email|SMS has gone quiet`, `Calls have`, `[RESOLVED] ... is/are delivering again`) so Ali can pin an inbox rule to the header. No "TEST" in any real alert.
  Other system alerts (`Cora Alert: <type>`) do not carry the header yet. Sample renders: scratchpad `sample_alerts.txt`.
- Exposure report (read-only, scratchpad `exposure.py`): 223 applied DNDs, 191 measurable (32 undated), 68 contacted after the recorded stop. Cora called again: 15 leads
  (May 28-Jun 3; pending retries not cancelled; gate added Aug 25). Cora-style follow-up email 3-25 min after the flag: 46 leads (all Jun 9, workflow). Text/email >24 h later: 5 leads,
  15 messages (11 from the GHL app, 4 workflow). Staff calls from GHL after: 4 leads, 14 calls. Caveat: ~150 of the 187 reconciled leads share bulk-update timestamps
  (Apr 30: 23, Jun 1: 57, Jun 9: 70), so the "opt-out date" is when Cora recorded do-not-call. The Oct 1 statement that Cora showed no sends after the flag was WRONG (Cora's own table
  does not record them); corrected in the draft reply to Ali. Draft reply with samples + report created in Gmail (not sent).

### 2026-10-02 - portable GHL integration kit (for the next app, GHL Voice AI instead of Synthflow)
Assessed the existing docs: `docs/ghl-integration-pattern-reference.md` (Jul 31) and `directives/spec/16_ghl_integration.md` (Aug 26) are accurate for auth/lookup/create/retries but
predate DND (`set_dnd`), delivery and email-status reads, the field-write-triggers-workflow send pattern, the 5 calls/s limit, message `source`, the SMS gate and the opt-out/tag rules;
there was no GHL skill. `.env.example` was also missing 14 GHL settings (Ticket 2/3/4, Message, history, OAuth app, independent write gates). Added:
`.claude/skills/ghl-integration/{SKILL.md,KIT.md}` (copy the folder to the other repo's `.claude/skills/`), the missing vars in `.env.example`, and pointer notes at the top of the two older docs.
GHL Voice AI section of the kit is explicitly UNVERIFIED (call start, result delivery, outcome mapping, DND) - needs live-account/docs research and its own spec before coding.
- 2026-10-02 (later): the GHL skill/kit was made project-neutral at Kes's request - no cadences, timings, caps, wording, offer, campaign names, field names or file paths from this project; only API behaviour, env variables, safety standards and the unverified Voice AI research list. Project-specific rules stay in this repo's specs (33-38) and runtime config.

### 2026-10-02 - "blocked dial number" critical alert: bad normalized_phone (fixed, deployed `a9982d8`)
Alert for contact +12563486405 (natasha bryant, 11:40 CT): campaign entry scheduled a call to +19729921028 (Cora's own Synthflow line) because the lead's `normalized_phone`
held the agent line (legacy inbound-call bug, spec/24); `BLOCKED_DIAL_NUMBERS` guard cancelled the job - no call placed. 5 phone-keyed leads had the same corruption (+12145641367,
+12563486405, +13345408915, +14432783125, +16153199706): `normalized_phone` reset to `contact_id` (audit_log `normalized_phone_repair`), alert resolved. Code: `enter_campaign` now dials
a phone-shaped `contact_id` first and only uses `normalized_phone` when contact_id is not a phone (regression test added). Left alone: +12183102142 (normalized +15134963210, closed lead) and the
2 rows where the agent line is itself the contact_id (blocked by design). Also noted: this lead is tagged do-not-contact in GHL yet was enrolled - the GHL-tag call gate is still unbuilt.

### 2026-10-02 (night) - Ali's follow-up: headers on all alerts, alert drill, responder + DND checks (deployed `a6394d7`)
- `X-Cora-Alert: system` (+Type/Severity/State, priority) on generic system alerts; health alerts keep `health`. `python -m app.services.alert_drill --kind health|system [--channel email|sms|call] [--dry-run]` sends one real-shaped alert plus `X-Cora-Alert-Drill: true`, writes nothing. Not run for real yet (waits for Ali's rule). System alerts go to `alert_email_to` only (Ali not cc'd unless asked).
- GHL automatic responder identified: an AI admissions assistant in GHL (source `app`), not Cora. Since Sep 28: 36 sms replies, 26 answered within 3 min, 6 opt-out-worded replies, 0 answered. 6 of 39 app-sent texts in those threads name Data Analytics (retired) - GHL-side prompt/KB needs fixing (outside this repo).
- DND honoured by GHL: read-only evidence only (222 leads, 0 outbound after DND), NOT proof; a controlled test on a test contact (staff send, workflow send, bulk send, STOP reply) is pending a test number/email.
- Duplicate email to Ali was two Gmail drafts both sent (my draft edit left the old one), not a system duplicate; no alert event emailed twice. The blocked-dial alert email was confirmed in the Sent folder (11:40 CT).
- Unit suite at this hour shows 11 failures: the usual 7 plus 4 time-of-day tests (`test_channel_jobs` x2, `test_messaging` sms outbound, `test_shadow_mode` synthflow) that only pass inside calling hours; verified they fail identically on the previous commit at 22:25 CT. Worth making those tests time-independent.
- Draft reply to Ali created in Gmail (not sent). Still open: call gate on GHL tags/DND (unbuilt), who sent the 14:26 GHL-app blast.

### 2026-10-03 - GHL Conversation AI agent "Cora": root cause and replacement prompt
Root cause of the responder naming the retired course: the GHL agent's own prompt (Dec 2, 2025, Data Analytics program, 50% scholarship / $1,000 tuition, Climb Credit, 71% employment rate, TWC, SQL/Python) was never updated; it lives only in GHL and was on no list. The Oct 1 knowledge-base update did not change the prompt, and the prompt wins in opening replies. Same structural cause as the follow-up texts (offer hand-written in several places, nothing checks agreement). Replacement prompt saved at `docs/ghl-conversation-ai-cora-prompt.md` (`0cbec42`); NOT yet applied in GHL (needs someone with GHL access); register row 11b added to spec/38. Pending: date-separated check of whether the agent stated scholarship/$1,000/Climb/71% to any lead since the new program launched; daily retired-term check of GHL outgoing text once applied.
- 2026-10-03: Kes reports the replacement prompt is now applied in GHL (Conversation AI > Cora). Follow-ups: daily retired-term / opt-out check of the agent's outgoing text for a week (not yet built; manual query possible), date-separated check of earlier scholarship/$1,000/Climb/71% statements, decide Auto-Pilot channel scope, detach the Feb 2026 knowledge base.
- 2026-10-03: date-separated check of the GHL assistant's claims (app-sent texts in the threads of 118 leads who replied by text, ~1,200 texts): old-program claims (scholarship, $1,000 tuition, Climb/IPBC, 71% employment rate, TWC) appear regularly Oct 2025 - Aug 2026 (true then for the Data Analytics program, not judged). Since Sep 4 (new-program knowledge base): no scholarship offer, $1,000, Climb/IPBC or TWC claim; ONE unsupported claim - Oct 1 4:49 PM CT to Kehyonnah Clark (+14047075594): "our program has a 71% employment rate"; and one correct "No scholarships are available right now" (Oct 2). Not covered: email, Instagram, Facebook, WhatsApp, live chat replies; staff texts are mixed into source `app`. Decision for Ali: whether to correct Kehyonnah Clark. Ali draft updated.

### 2026-10-03 18:26 CT - outbound calls PAUSED (Kes, on Ali's instruction) until the GHL opt-out call gate is built
`app_config.outbound_campaigns_paused = true` (set via `set_config_value`, updated_by notes the reason). Effect (`outbound_jobs.py:378`): New Lead and Cold Lead call jobs are released back to pending every 60 s instead of dialing; Inbound continues; texts/emails already scheduled for earlier missed calls still go. Verified from a second session (flag and mode flags both true); no call job completed in the 30 minutes before the pause. Context: 59 pending calls in the next 24 h, 10 to leads with GHL opt-out tags, first at 19:15 CT. TO RESUME: build + deploy the call gate (GHL Call DND, `dnd`, tags do-not-contact / do-not-call-again / not-interested; configurable), check it against those leads, then set the flag back to false (dashboard Settings or `set_config_value`). Caution: held jobs become due immediately on resume (check `rebalance_call_slots` spacing and the calling-hours window first). Also open from Ali's Oct 3 reply: "free" wording vs TWC rules (68 of 124 emails since the fix, voice prompts, KB, offer facts, the live GHL prompt); employment-rate ban to be coded; corrected prompt to be sent to Ali; DND test on Kes's own contact.

### 2026-10-03 evening - opt-out call gate built, deployed (`1f74361`), outbound calls RESUMED
Per Ali (calls must read the GHL flag; pause until built). `app/core/call_gate.py` + `app/services/call_gate.py` + hook in `launch_outbound_call_job` (spec/39): before every call, read the lead's live GHL record; block on `dnd`, Call DND, or tags in `app_config.call_block_tags` (default: do not contact, do not call again, do not call, not interested, dnd, unsubscribed). Block = cancel this and the lead's other pending jobs, close the lead, set Cora `do_not_call` for "asked us to stop" tags/DND, audit_log `call_blocked_ghl_optout`. GHL unreadable = fail closed (retry 5 min, give up after 6 with a warning exception). Kill switch `call_gate_enabled=false`.
Verification: 7 unit failures = the usual pre-existing set; new tests pass (rules, outage, block effects, job hook). Dry-run against all 127 pending call jobs: 28 would be blocked (all tag `do not call again`), 99 allowed, 0 lookup failures. Then ran the live block path on those 28 while calls were still paused: 28 jobs cancelled, 28 `call_blocked_ghl_optout` audit rows, 28 leads set `do_not_call`; 99 call jobs remained. Un-paused at 00:46 UTC (19:46 CT Oct 3), `outbound_campaigns_paused=false`. First real call after resume being watched. Still open: GHL workflow tag->DND, reconcile tagged contacts without DND, staff-facing "tag vs DND" note + dashboard banner, the 'free' wording question, employment-rate rule in code, corrected-prompt email to Ali, DND test on Kes's contact.
- 2026-10-03 19:50 CT: after the resume the 9 call jobs that came due (19:46-19:50) were NOT dialed: the campaign active-window check (Cold Lead runs Mon-Fri by default) cancelled and rescheduled each to Mon Oct 5 09:01-09:38 CT, so the first real calls with the gate are Monday morning; 0 gate lookup failures, 0 active alerts. Employment/placement/job-guarantee terms added to the forbidden-terms default (`517af2d`, deployed). Draft prompt email to Ali created in Gmail (not sent; includes the "free" question).

### 2026-10-03 20:43 CT - first live test of the call gate and per-channel DND (Kes's own contact)
Contact `nggGZQByw53cbL8ws9Xg` (Kes Del, +15714782790, kesetebirhan@gmail.com), Call DND ON in GHL, Email/SMS DND off. At 01:43:31 UTC a Cold Lead call job (`source dnd_test_call_gate`) was queued and the email trigger fields (Support Ticket #2 + Message) were written at the same moment. Result: the call was cancelled by the gate at 01:43:38 (`call_blocked_ghl_optout`, reason "GHL Call do-not-disturb is active"); the GHL workflow sent the email at 01:43:32 and GHL's email status is `delivered`. Proves: the gate reads Call DND live; Call DND does not block email (per-channel). NOT proven yet: GHL blocking an email when Email DND is on, a staff send, a bulk send, or the Conversation AI replying to a STOP - next run needs Email (and SMS) DND set on the same contact.

### 2026-10-03 night - GHL Voice AI call placed despite Call DND (observation from Kes's test contact)
Kes set Call DND on his own contact at 01:40 UTC. The "Cora Outbound - New Leads" workflow ran at 8:56 PM CDT (all steps Executed, webhook to Cora accepted 202; Cora skipped entry because the contact is tagged enrolled student; no Cora call job). At 01:59:36 UTC a GHL **Voice AI** outbound call (`subType VOICE_AI`, from +19729921024, 101 s, completed) was placed to the contact - from a custom GHL outbound voice agent (not Synthflow, not Cora's call job, so the Cora call gate was not in its path; earlier VOICE_AI calls to the same contact on Oct 2 at 18:05 and 23:10 UTC). Conclusions: (1) GHL Call DND blocks the manual dialer (tooltip) but did not stop a workflow-launched Voice AI call; (2) DND does not stop a workflow's non-messaging actions (webhook ran); (3) real protection has to be an If/Else gate inside each GHL workflow before any Voice AI/call action (exit on Call DND or opt-out tag) plus Cora's own gate for Cora-launched calls. Open: find which GHL workflow/action launched the 8:59 PM CDT Voice AI call and add the gate; retest. Kit KIT.md section 8 item 5 updated (project-neutral).

### 2026-10-03 21:33 CT - DND test 2 (Call DND and Email DND both ON, all tags removed from the test contact)
At 02:33:35 UTC: Cold Lead call job queued + email trigger fields written for Kes's contact. Call: cancelled by the gate at 02:33:41 (`call_blocked_ghl_optout`, "GHL Call do-not-disturb is active"). Email: NO outbound email appeared in the GHL conversation within ~50 s (the earlier control email, DND off, appeared within 1 s); only the "DnD enabled by user" activity - consistent with GHL's workflow email action skipping a contact with Email DND on. To confirm: Kes's inbox shows nothing and the email workflow's execution log for the contact shows the send skipped/blocked. The gate again set Cora do_not_call/closed on the test lead; reset (audit `test_artifact_reset`) so the New Lead workflow test can reach the gate. Staff note on tag vs DND deferred by Kes until bulk-message DND behaviour is explored.

### 2026-10-03 21:41 CT - end-to-end New Lead workflow test, Call DND on (Kes's contact, tags removed): PASS
GHL "Cora Outbound - New Leads" workflow ran 9:41:49-9:41:56 PM CDT (all steps Executed). Cora: webhook POST /v1/webhooks/leads/new_lead 202 at 02:41:55 UTC -> `launch_outbound_call` job created (`campaign_entry:new_lead`, run 02:42:30) -> picked up 02:42:41 -> the call gate cancelled it at 02:42:42 (`call_blocked_ghl_optout`, "GHL Call do-not-disturb is active"). No call event, no exception, no call or message on the contact in GHL afterwards. Side effect (by design): the test lead is now closed / do_not_call in Cora; clear it before any real-call test with DND off.

### OPEN TO-DO as of 2026-10-03 night (supersedes earlier open lists)
**Kes:** (1) send the prompt/DND reply to Ali (drafts in Gmail; DND text updated, tag->DND workflow line removed on purpose: Cora handles its own sends, bulk workflows are what need fixing); (2) get Ali's answer on the "free" wording / TWC scope; (3) fix GHL bulk-sending workflows (If/Else at the start: exit on the right DND or opt-out tag) and decide staff guidance; (4) set the "DND Tag Workflow" (adds "Non Marketing Contact") to Draft until its "Disabled" filter and the tag's purpose are confirmed; (5) find which GHL workflow/action launched the Voice AI call at 8:59 PM CDT Oct 3 (unexplained; Voice AI STOP handling left as is); (6) remaining DND tests needing hands: staff email with Email DND on, bulk email, STOP reply (needs SMS DND + phone); (7) GHL assistant: Auto-Pilot channel scope, detach Feb 2026 knowledge base; (8) Ali items to chase: Kehyonnah Clark correction, the five contacted later, who sent the 14:26 blast, cc Ali on system alerts?, his inbox rule live -> drill; (9) spec/38 decisions D1-D5; (10) test contact: to test a real call turn Call DND off and tell Claude to clear the Cora flag first.
**Claude:** (1) email-channel gate: read GHL tags / Email DND before Cora's follow-up emails [awaiting Kes go]; (2) daily check of the GHL assistant's outgoing text for a week (retired terms, employment claims, unanswered opt-outs) [promised to Ali]; (3) campaign-entry skip logging to audit_log; (4) after Ali answers: replace "free" everywhere + add to forbidden terms; (5) send the alert drill when Ali's rule is live; (6) run the remaining DND tests with Kes (watch logs); (7) Monday: review first gated calls (blocked count, lookup failures); (8) course-change checklist/runbook from the spec/38 register [unblocked]; spec/38 phases 2-6 after decisions; (9) shorten second-attempt text to 1 segment (14% are 2); (10) make 4 time-of-day unit tests time-independent; (11) investigate slow call logs (about 1 in 5 texts late); (12) staff note + Opt-outs banner [on hold until Kes finishes the bulk-message exploration].

### 2026-10-04 (early) - Claude's assignments done and deployed (`7b89f5d`); REMAINING TASKS as of this entry (supersedes the Oct 3 to-do list)
**Done and live:** (1) email follow-ups now obey GHL opt-outs like texts (DND all/Email, opt-out tags, no email address, unreadable record = fail closed; skip removes Ticket #2 + Message); (2) content audit of everything GHL sends: `channel_events kind=content_flag` for retired-course / employment-claim wording and for opt-out replies answered with a sales message, one `ghl_content_flag` alert email while any exist in 24 h (proven on the production DB inside a rolled-back transaction; no real traffic yet); (3) every campaign-entry skip writes `audit_log campaign_entry_skipped` with its reason; (4) missed-call text is one segment always (3 attempts, ~150-char fallback; the old fallback was itself 162-167 chars); (5) `directives/runbooks/course-change.md` (checklist built from the spec/38 register); (6) 4 time-of-day unit tests pinned open (suite now shows only the 7 old failures: test_admin_routes x2, test_enrolled_intent, test_ghl_adapter x2, test_inbound_call_processing x2); (7) earlier today: call gate, employment-claim ban, headers + drill command, employment terms, DND tests 1-3 (call gate blocks from queued job and from the full New Lead workflow; Email DND on = no email).
**Root cause of late missed-call texts (investigation, no code changed):** Synthflow's first webhook for ~1 in 5 calls arrives ~11 min after the call with Status "in-progress", duration 0 (not terminal). Cora cannot run the voicemail tier on it. `auto_webhook_recovery` (runs every 5 min) skips call rows younger than `_MIN_AGE_MINUTES = 20` (`webhook_recovery_jobs.py:38`, measured from when the row was created, i.e. when the late webhook arrived), then fetches the final state ("hangup_on_voicemail") and the voicemail tier + text run 20-25 min later, i.e. 32-36 min after the call started. Call starts are fine (median 0.4 min after launch) and webhook arrival is a steady 12-18 min. PROPOSED FIX (needs Kes's go; touches call-event processing): in recovery, use min age 5 min since row creation AND 10 min since the call's own start, so a non-terminal row for a call that began >10 min ago is resolved within ~5 min instead of ~20.
**Kes:** send the Ali reply (prompt draft + updated DND text); get Ali's answer on "free"/TWC; fix GHL bulk-sending workflows (If/Else gate on DND/tags) and decide staff guidance; set "DND Tag Workflow" to Draft until its filter and the "Non Marketing Contact" tag's purpose are confirmed; find what launched the 8:59 PM CDT Voice AI call (Voice AI STOP handling left as is); remaining DND tests needing hands (staff email, bulk email, STOP reply with SMS DND); GHL assistant channel scope + detach the Feb 2026 knowledge base; chase Ali (Kehyonnah Clark correction, the five contacted later, who sent the 14:26 blast, cc Ali on system alerts?, inbox rule live -> drill); spec/38 decisions D1-D5; to test a real call turn Call DND off and ask Claude to clear the test lead's Cora do_not_call flag first.
**Claude:** replace "free" everywhere + forbid the word once Ali answers; send the alert drill when Ali's rule is live; Monday: review first gated calls (blocked count, lookup failures) and the first content flags; apply the stale-recovery fix above if approved; spec/38 phases 2-6 after decisions; staff note + Opt-outs banner (on hold until bulk-message exploration is done); run remaining DND tests with Kes (watch logs).

### 2026-10-04 - INCIDENT: stale Open House email from a GHL workflow; ACTION PLAN (Ali approved, replaces the "free"/TWC open question)
**What happened:** at 10:54 AM CDT a GHL workflow emailed an old "Virtual Career Switch Open House" message (Colaberry School of Data Science & Analytics, "Data Analytics", "Explore Financing Options") to one cold lead. Caught by the new `ghl_content_flag` check on its first day with real traffic (the only flag so far). Not sent by Cora. Same root cause as the Conversation AI prompt: the offer is hand-written in places nobody lists. Ali: three instances of one root cause is a pattern; the list of places is the fix, keep adding to it.
**Ali's decisions (2026-10-04):** (a) suspend both workflows now; (b) report how many leads they already emailed and over what period (decides cleanup vs. telling people); (c) the ONLY goal of these workflows is to get the prospect to create an account (not enrolment, a call or financing); short, one action; (d) "free" is banned as a standalone claim including "free account" (TWC); use the site wording: "$0 to start", "No card needed", "Membership from $149/mo"; (e) standing bans carry over: no employment rate, scholarship, financing claim, retired course name, accreditation claim; (f) bring rewritten text to Ali before anything is re-enabled.
**Workflows to fix (carry banned content):** 1. School Catalog Request Flow (sent the flagged email), 2. Cold Initial Outreach Email Workflow (old information), 3. Open House Registration Confirmation & Reminders (added by Kes from a screenshot; contains banned info). The contact's past-workflows list also shows New Leads Workflow, Left Voicemail Tag Automation, AI Agent - Send SMS, Cora Outbound - Cold Leads; read those in the sweep.
**KES (in GHL):**
1. Set School Catalog Request Flow and Cold Initial Outreach Email Workflow to Draft NOW; also set Open House Registration Confirmation & Reminders to Draft unless it is needed for people already registered (decide; if kept, send Claude its text first). Confirm to Claude when done.
2. Before drafting, note each workflow's execution count and date range if GHL shows it (Execution Logs); also check whether any workflow is still sending the old Open House email (Ayana Coleman's log around 10:54 AM CDT).
3. Paste or export the text of every email and SMS step in the three workflows (or give Claude the template names) so Claude can list what is wrong. Claude cannot read workflow steps through the API.
4. Review and send Claude's rewrite proposals to Ali; re-enable each workflow only after Ali's written approval.
5. Send the draft to Ali that asks the earlier questions only if still needed; the "free" question is answered. Still open from before: GHL assistant channel scope, detach the Feb 2026 knowledge base, the 8:59 PM Voice AI call, remaining DND tests, bulk-send If/Else gate, set "DND Tag Workflow" to Draft.
**CLAUDE:**
1. Count the leads emailed by these workflows and the period: from GHL conversations (outbound, source "workflow", matching the old Open House text) and the `channel_events` table; report the number and date range to Kes for Ali (no contact data in the email).
2. Review every step Kes provides; list each wrong item (retired course, financing, "free", employment, scholarship, accreditation) with a proposed replacement.
3. Draft the new messages: one action (create an account), short, with "$0 to start / No card needed / Membership from $149/mo"; bring to Kes, then Ali, before re-enable. SMS single segment.
4. Sweep the other GHL workflows, templates and snippets for the same wording using `directives/runbooks/course-change.md` section 2; add every new place found to the register in `directives/spec/38_offer_single_source_roadmap.md` and the runbook.
5. Unblocked now that Ali answered: replace "free" in Cora's own text (app/core/offer.py facts, templates, prompts, the Conversation AI prompt copy in docs/) with the site wording and add "free" as a forbidden term in `offer_forbidden_terms`; the new content check then catches it in what GHL sends. Note "Explorer is free" appears in docs/ghl-conversation-ai-cora-prompt.md and must change in GHL too (Kes pastes).
6. Fix the false match: "excel" in the forbidden terms matched the phrase "skills needed to excel"; match it only in the context of the Excel program (or drop it). Add a test.
7. Reply to Ali with the lead count once it is known.

### 2026-10-05 - alert drill confirmed; alert fixes deployed
- SMS health drill sent 12:11 PM EDT and confirmed received (to Kes, cc Ali, in the inbox, `X-Cora-Alert` rule live on Ali's side). Ali asked to be told the channel: SMS. Ali is now copied on every generic system alert via `ALERT_EMAIL_CC` (set on the server `.env`; not copied on to_override sends such as sales-queue). Done items removed from the to-do: "send the drill", "cc Ali on system alerts".
- `1338828`: content-flag alert fires once per flagged message (message id stored in the alert), names the lead (name, phone, email), dashboard Resolve button + `resolve-alert` endpoint. Cause of the repeat alerts: Acknowledge set status `acknowledged`, the check only looked for `active` and raised a new one.
- Calls silence alert fixed: silence is counted on Cold Lead active days only (Mon-Fri), so the weekend no longer raises "Calls have gone quiet" (false alarm Mon Oct 5 8:01 AM CDT; calls were running by 8 AM).
- Still open from the Oct 4 incident plan: suspend School Catalog Request Flow, Cold Initial Outreach Email Workflow (and decide on Open House Registration Confirmation & Reminders); send workflow text; lead count; rewrites to Ali; replace "free"; fix the "excel" false match.

### 2026-10-05 - spec/38 decisions D1-D4 answered by Kes (D5 still open)
D1 prices only when the lead asks; D2 main aim $0 start via myfreeaiclass.com, offer self-paced vs Open House (live) when asked, same on voice/email/assistant; D3 yes, "ready to enroll" gets the training.colaberry.com link in follow-ups; D4 Nov 12 class start is real (keep setting). Recorded in `directives/spec/38_offer_single_source_roadmap.md` section 4. Open: whether the myfreeaiclass.com domain name needs special treatment under Ali's TWC ruling on "free"; D5 (which GHL snippets / knowledge bases are in use). Implementation (voice/email/assistant wording, text link for D3) waits on Ali's approval of the rewritten text and spec 38 phase 2.

### 2026-10-12 - content audit: interview marker, LLM decline judge, company-name exclusion (deployed)
Three false-positive classes of `ghl_content_flag` fixed; all deployed to Hetzner (`/opt/cora-recap-engine` at `90c35cd`, `docker compose up -d --build`, containers healthy, logs clean; migrate ran with no schema change).
- **Interview notification** (alert for Kes Del, a workflow SMS naming a Data Analyst job): a message whose visible text (HTML stripped) STARTS with `[Interview Notification]` (`app_config` `interview_marker`; empty disables) is not flagged for course-name hits. The GHL interview workflow must send that marker as the first characters / first line of the body. Email subject is not scanned; calls are never scanned.
- **Correct refusal** (Olu Omidiji, Conversation AI said it no longer enrolls in the Data Analytics bootcamp): when every hit is a course name, `app/services/content_judge.py` asks `openai_model_content_audit` (gpt-4o-mini) whether the reply only declines it. Only `declines` removes the flag; `offers`, `unclear`, error, bad JSON, `content_llm_enabled=false` or exhausted budget (shared with the opt-out judge, 8 per sync run) leave it flagged. Verdict cached in memory per message id; non-declines verdict stored in `detail.llm_verdict`. No temperature pin (the OpenAI adapter has no temperature parameter).
- **Company name in a signature** (Claudia Zapata, staff email signed "Colaberry School of Data Analytics"): `app_config` `brand_phrases` (default "Colaberry School of Data Analytics,School of Data Analytics") is removed before the scan; a course named beside it is still flagged.
- Employment / placement claims are never exempted and never sent to the LLM. The audit reads each message's own body only (no thread history).
- Tests: `tests/unit/test_content_audit_exemptions.py` (31). Full unit suite: 8 failures that predate this work (test_admin_routes x2, test_cadence_fixes, test_enrolled_intent, test_ghl_adapter x2, test_inbound_call_processing x2).
- Spec: `directives/spec/35_delivery_health.md` (Exemptions, Company name). Commits `d2c114c`, `90c35cd` on `feat/ghl-call-conversation-sync`.
- **Open:** (1) not yet verified live end to end (first real refusal / interview text is the first judge call); (2) Ali has not signed off on loosening his 2026-10-03 rule; (3) resolve the existing Claudia Zapata alert by hand; (4) the "excel" false match ("skills needed to excel") from the Oct 5 list is still not fixed; (5) `main` has one commit not on the production branch (534124e, merge of PR #2): not investigated; (6) the interview call must come from the GHL Voice AI agent on (972) 992-1024, not Cora's Synthflow line +19729921028 - check the candidate is not in a Cora campaign.

### 2026-10-13 - outbound calls RESUMED after the Oct 6-8 Synthflow/Twilio outage; no code changes
**Timeline (from `call_events`, `scheduled_jobs`, `audit_log`):** Oct 5 healthy (222 voicemails detected, 19 pickups). Oct 6 degrading (42 failed, 37 no-answer). Oct 7-8: 375 calls to 372 leads, none lasted 20 s (all failed / no-answer, ~5 s). Oct 8 14:46 CDT Kes set `outbound_campaigns_paused=true` ("Synthflow outbound calls failing since Oct 6; support ticket sent"). Twilio was out of funds (warned Oct 6 to the techadmin mailbox; Ali confirmed funded Oct 13). Texts via GHL were never affected (262 delivered Oct 5, 36-54/day after; only normal 30003/30005/30006/21211 errors, no 30007 carrier filtering).
**Resume (Kes request, 14:23 CDT / 19:23 UTC):** `outbound_campaigns_paused=false` via `set_config_value` (audit `config_updated`, updated_by "kes-request: resume outbound calls, Twilio funded + test call OK"). `updated_by` is varchar(100): a longer note rolled back the first attempt. Pre-checks: 0 pending call jobs, 0 `nurture` leads due, calls spaced on the 75 s grid, opt-out gate live, inside the Cold Lead window (Mon-Fri 08-22). Kes's own Synthflow test call connected earlier.
**Decision (Kes): new entries only.** 750 leads that hit campaign entry while paused (Oct 8-13, audit `campaign_entry_skipped` reason `outbound_campaigns_paused`) are NOT replayed; the 372 leads burned by dead-line calls are NOT retried. Nothing re-enters them automatically.
**Verified after resume (14:31-14:53 CDT):** 18 call jobs for 15 leads, 12 completed, 2 cancelled by the opt-out gate (tag "do not call again"), 4 pending second attempts (~2 h later, within the 2/day cap). First results: 4 `hangup_on_voicemail` (35-59 s), 2 `in-progress` (webhook lag ~11 min). 0 exceptions, 0 gate lookup failures. Staff-contact check (GHL conversations, each lead's own entry time as cutoff): no staff-sent calls/texts/emails; two leads got one automated `workflow` SMS each (inferred automated, source `workflow`). Kes's own contact has a callback job at 16:24 CDT.
**Daily cap:** `max_calls_per_lead_per_day` is not in `app_config`, so the code default 2 applies (`call_policy.DEFAULT_MAX_CALLS_PER_DAY`, `outbound_jobs.daily_cap_deferral`); lead-requested callbacks exempt. No lead exceeded 2 launched calls in a local day in the last 14 days. GAP: the cap counts only Cora-launched jobs; two New Lead calls (Oct 9 10:16, Oct 12 13:41 CDT) had no Cora launch job (origin unknown) and GHL Voice AI calls are not counted. To make it 1: set `max_calls_per_lead_per_day=1` (config only).
**Inbound:** there is no inbound pause flag (the pause held New Lead + Cold Lead only). Zero inbound rows in `call_events` since 2026-09-01: inbound is not reaching Cora's webhook or moved (possibly GHL Voice AI). Not investigated.
**Ali's 2026-10-13 review (content flag change approved with conditions):** (1) the `[Interview Notification]` prefix must not become the permanent mechanism - gate on the source workflow; NOT built, needs Kes's go. (2) replay the other flags against the new rule: done read-only on all 7 stored flags (the 6 flag count in Ali's note vs 7 rows here: row 1 is the Oct 4 stale Open House email). Result: stale Open House email stays flagged (judge `unclear` 8/8); the true decline (Olu Omidiji) clears 8/8; the signature clears by brand strip. FINDING: the two mock interview EMAILS (not marker-prefixed) were cleared by the LLM judge as `declines` in 4 of 8 runs - the unsubscribe footer's "no longer wish to receive these emails" reads as a decline - while the same text as SMS came back `unclear`. Cleared for the wrong reason; the judge is not deterministic on ambiguous text. No real violation was cleared in the replay, but the rule is looser than intended. PROPOSED (not built): strip unsubscribe/footer boilerplate before the judge, require 2 of 2 `declines` verdicts, and move the interview exemption to a source gate. (3) Twilio recovery: calls connect again (voicemail detections 35-59 s); human-pickup rate and carrier spam-labelling cannot be judged from 6 calls - recheck after ~50 calls. Cora holds no Twilio credentials, so Twilio itself cannot be queried from here. (4) separate issue (Ali): Twilio's Oct 6 Action Required + 2 error alarms went to the techadmin mailbox nobody reads; candidate fix is a Twilio Usage Trigger / Monitor Alerts webhook into the dashboard alert system.
**Open:** recheck first ~50 calls (connect/pickup rate); decide the content-judge tightening and the source-gated interview exemption; decide cap 1 vs 2; find what launched the two non-Cora New Lead calls; investigate inbound silence; resolve existing alerts by hand (Claudia Zapata); the "excel" false match ("skills needed to excel") still unfixed.

### 2026-10-13 (later) - content judge hardened on `fix/content-audit-source-gate-and-judge` (built, tested, deployed to Hetzner 2026-10-13 - see the deploy note below)
Ali's condition 2 (replay the other flags; tighten if too loose). Files: `app/core/content_audit.py` (`strip_footer`), `app/services/content_judge.py` (2 votes, all must say declines; `has_decline_phrase` guard), `app/services/delivery_sync.py` (judge reads footer-stripped text), `tests/unit/test_content_audit_exemptions.py` (31 -> 55), `directives/spec/35_delivery_health.md`. Live replay of the 7 stored flags with the new code, read-only (modules loaded from /tmp in the container, removed afterwards): stale Open House email flagged 8/8, 4 mock interview tests flagged 8/8 (the real ones carry the marker), true refusal cleared 8/8, signature cleared by the brand strip. Before the change two mock emails were cleared 4/8 and 8/8 by the model alone. Full unit suite: 8 failures, the same pre-existing 8; ruff clean. NOT BUILT: Ali's condition 1 (source gate instead of the text marker) - GHL message metadata carries no workflow id; needs Kes to pick a GHL-side identity (dedicated sender number/email or a contact tag written by the interview workflow). Confidence-tiered alerts (high = email, doubtful = dashboard only, daily digest) were discussed and deliberately left out.

### 2026-10-13 16:30 CDT - judge hardening DEPLOYED (`7795338`), Hetzner rebuilt
Merged only commit `7795338` (fast-forward) into `feat/ghl-call-conversation-sync`, pushed, then on Hetzner `git pull && docker compose up -d --build` (migrate ran, no schema change). Verified after the restart: server at `7795338`; new code in the image (`JUDGE_VOTES=2`, `has_decline_phrase`, `strip_footer`); no errors in api/worker-default logs; `outbound_campaigns_paused`, `cold_lead_campaign_paused`, `system_paused`, `shadow_mode_enabled` all false; 5 call jobs completed in the 20 minutes after, 0 exceptions. The `[Interview Notification]` exemption is STILL ACTIVE in production. The removal commit `5b7afa2` stays on `fix/content-audit-source-gate-and-judge`, not merged, until Ali answers (draft question sent to him as a Gmail reply; Ali condition 1). When merging it expect a trivial PROGRESS.md conflict (both sides append at the end). Process note: the auto-mode classifier blocked the first push to the shared branch ("out-of-place publication"); Kes authorised it, and four exact allow rules were added to the gitignored `.claude/settings.local.json` (merge of `7795338`, push of this branch, the two ssh deploy/status commands). Next: recheck call connect/pickup rate on a full day of calls (Ali asked whether Twilio recovery is real or masks a carrier block); wait for Ali on the exemption.

### 2026-10-13 (evening) - Ali's Oct 4 "stale Open House email" reply re-read; status of each ask (nothing new built)
Kes re-pasted Ali's 2026-10-04 message (suspend School Catalog Request Flow + Cold Initial Outreach Email Workflow; read every step; lead count and period; one goal = create an account; no standalone "free" incl. "free account" (TWC); use "$0 to start / No card needed / Membership from $149/mo"; standing bans: employment rate, scholarship, financing claim, retired course name, accreditation claim; bring rewritten text to Ali before re-enabling; keep the register of every place the offer lives). It is already recorded above in the 2026-10-04 incident entry. Status as of today:
- **Suspend the two workflows (Kes, in GHL):** UNKNOWN from Cora's side (Cora cannot read workflow state). Evidence only: no stale-wording content flag from a workflow since Oct 4 (the only flagged workflow messages after it were the Oct 12 mock interview tests). Ask Kes to confirm both are Draft; also decide Open House Registration Confirmation & Reminders.
- **Lead count and period for those two workflows (Claude):** NOT DONE. Needs a GHL conversation scan for the catalog subject ("Here is your requested catalog from Colaberry School!") and the Cold Initial Outreach email; `channel_events` only holds ~72 h of deliveries and no subject, so it cannot answer this. Roughly 6,800 contacts; at the 5 req/s GHL limiter a read-only scan is ~25-30 min. Report number + date range only, no contact data.
- **Workflow step text (Kes) and wrong-wording list with replacements (Claude):** NOT DONE; Claude cannot read workflow steps through the API. Needs Kes to paste/export the steps.
- **Rewrites for Ali's approval (Claude):** NOT DONE (blocked on the step text). Nothing is to be re-enabled before Ali approves in writing.
- **Replace "free" in Cora's own text (Claude, Oct 4 item 5):** NOT DONE and LIVE. `app_config` has no `offer_facts` / `offer_forbidden_terms` / `offer_name` override, so the code defaults run in production: `app/core/offer.py` DEFAULT_OFFER_FACTS ("anyone can start free at {free_url}", "the free Open House"); `app/prompts/families/vm_followup_generator.py` (lines ~46, 67, 94, 103: "start free", "the free start link", "Free start:"); `app/services/wrong_date_monitor.py` (~360 text, ~412 email: "start learning for free"). The voicemail follow-up generator writes real emails/texts from these. "free" is not in `DEFAULT_FORBIDDEN_TERMS`, so the content audit would not flag it either. Also check `docs/ghl-conversation-ai-cora-prompt.md` ("Explorer is free") and the GHL-side prompt (Kes pastes).
- **Fix the "excel" false match ("skills needed to excel"):** NOT DONE (`excel` is a bare term in DEFAULT_FORBIDDEN_TERMS; match only the Excel program or drop it).
- **Keep the register of places the offer lives (spec/38, runbook):** add the three Cora files above if not already listed, plus both workflows and any others found in the sweep.
Needs Kes's go before building: (1) the "free" replacement in Cora's code (touches live customer-facing text; propose "$0 to start", "No card needed", "Membership from $149/mo", add "free" to forbidden terms with a test that the standalone word is flagged but e.g. "freedom" is not); (2) the GHL lead-count scan; (3) the "excel" fix. Needs Kes in GHL: confirm both workflows are Draft and paste the step text.

### 2026-10-13 (night) - interview-notification exemption REMOVED (Ali condition 1 closed by deletion) on `fix/content-audit-source-gate-and-judge` - DEPLOYED 2026-10-14 (see the note below)
Inbox manager session (code-checked, not memory): SMS and email notices are built by `execution/notification_messages.py` from employer, date, time, format and first name only; the position is always the fixed phrase "for the position you applied for"; `safe_employer()` swaps an employer name containing a flagged term for "the employer". Only the VOICE call names the position (`interview_facts()` -> "Position: ...") and Cora never scans calls. An approver-edited email draft is sent as written, but InboxGenius's send-time `audit_problem` blocks any listed title (an unlisted title such as "Nursing Assistant" would pass both audits and is not flagged by Cora anyway). So Cora's `[Interview Notification]` exemption never fires on real traffic; the only flags it ever saw were the 4 mock tests of Oct 12. Change: removed `DEFAULT_INTERVIEW_MARKER`, `is_interview_notice` and the branch in `delivery_sync._flag_content`; `interview_marker` config key was never set in production; tests rewritten (a marker-prefixed or marketing text naming a listed term is flagged; a notice with no listed term is not; employment claim never reaches the judge); spec/35 updated. The signed-proof design (inbox manager repo, `cora-interview-notice-source-gate-proposal.md`) is parked: revisit only if a notice must ever name a title. Needs Ali's okay before deploy (it changes the rule he approved). Full unit suite: 1763 passed, 8 failed (the same pre-existing 8); ruff clean. Committed on the branch as its own commit; deliberately NOT merged or deployed until Ali answers (his 2026-10-13 condition 1 asked for a source gate; this deletes the exemption instead).

### 2026-10-14 08:55 CDT - interview exemption removal DEPLOYED (`cee087b`); Ali's three answers recorded
Ali (2026-10-14) answered the Gmail question: (2) DELETING THE INTERVIEW EXEMPTION: YES - "no token to spoof rather than a token we have to authenticate"; keep the signed-proof design parked; if a real notice trips a flag it is one alert like any other. (3) THE JUDGE HARDENING: DEPLOY IT - happy with both runs having to agree, the plain code check, and footer stripping before the judge; "8 of 8 stability is enough" (it had been live since 2026-10-13 16:30 CDT, `7795338`). Merged `5b7afa2` into `feat/ghl-call-conversation-sync` (PROGRESS.md conflict resolved keeping both sides), pushed `cee087b`, Hetzner `git pull && docker compose up -d --build`. Verified: server at `cee087b`; image has no `is_interview_notice`, `JUDGE_VOTES=2`, `strip_footer` present; no errors in api/worker logs; `outbound_campaigns_paused` / `cold_lead_campaign_paused` / `system_paused` / `shadow_mode_enabled` all false; 0 exceptions; 7 call jobs completed in the hour after. Full unit suite: 1763 passed, the same 8 pre-existing failures; ruff clean. Ali's conditions 1 and 2 on the content-flag change are closed. Still open (Ali Oct 4 list): the "free" wording in Cora's own text, the "excel" false match, the GHL lead-count scan, workflow step text and rewrites (see the 2026-10-13 evening entry); full-day call connect/pickup recheck for Ali's Twilio-vs-carrier question.

- **2026-10-14 08:58 CDT - Twilio-vs-carrier recheck (Ali's question), outbound `call_events`:** Oct 5 baseline (healthy day): 252 calls, 7.1% not connected (failed / no-answer / busy), 7.9% human conversations, 214 voicemails, 6 failed. Oct 13 from the 14:23 CDT restart to midnight: 125 calls, 12.8% not connected, 12.8% human conversations (16), 93 voicemails, 5 failed. Oct 14 so far (7 calls): 2 human, 2 voicemails, 3 not connected - too few to read. Reading: connectivity is restored and human pickup is at least the baseline, which argues against carrier spam-labelling (a flagged number shows low pickup / high failure); `failed` is 4.0% vs 2.4% on Oct 5 but 5 vs 6 calls is noise. Caveats: one partial day, 125 vs 252 calls (the 750 skipped leads are not replayed), no Twilio credentials in Cora so Twilio itself is unchecked. Recheck again after ~3 full days of calls.

### 2026-10-14 - "free" wording + "excel" false match fixed in code (branch `fix/replace-free-wording-and-excel-match`, merged as `1cd4b8b`) - DEPLOYED 2026-10-14, enforcement of "free" STAGED OFF
Ali's Oct 4 asks #5 and #6. Kes: fix 1 and 2, he updates all live GHL workflow scripts / Conversation AI prompts / knowledge bases; ignore the lead-count scan and the workflow rewrites (items 3 and 4 dropped). Changes: `app/core/offer.py` (DEFAULT_OFFER_FACTS now "$0 to start, no card needed, membership from $149/mo only if asked" + a "never say free" sentence; `free` added to DEFAULT_FORBIDDEN_TERMS; `forbidden_hits` gets per-term exceptions: "feel free"/"free time" not flagged, and the verb "excel" ("to excel", "you will excel", "who excel"...) not flagged while "learn Excel"/"Microsoft Excel"/"Excel course" still are); `app/core/content_audit.py` (`is_hard_term`: "free" never goes to the decline judge); `app/prompts/families/vm_followup_generator.py` (4 "free" phrases replaced, new hard rule: never "free", $149/mo only if asked, no scholarship/financing/employment-rate/accreditation); `app/core/schedule_context.py` (the schedule override told the model to "start learning for FREE"); `app/services/wrong_date_monitor.py` (correction text + email); `sms_gate.py` / `ai_message_generator.py` (rejection reason now "uses banned wording ..."). Tests: new `tests/unit/test_offer_terms.py` (matcher both ways, hard term, Cora's own text) + 2 in `test_content_audit_exemptions.py` + 3 reason-text assertions and the prompt scrubber in `test_sms_notice.py`. Full suite 1797 passed, the same 8 pre-existing failures; ruff clean. Spec/35 updated.
**Deploy risk found (read-only estimate on the 202 leads with deliveries in the last 7 days):** of 602 outbound GHL texts/emails, 251 would be flagged for "free" (GHL `app` source: 127 emails + 115 texts, i.e. the Conversation AI / staff; `workflow` source: 9 emails), on 136 leads, ~60-90 per day on Oct 9, 12, 13. Each flag emails an alert, so deploying the new default now floods Kes and Ali until GHL is cleaned. Staged option: set `app_config.offer_forbidden_terms` to the default list without `free` at deploy, delete the row when GHL is updated (the override replaces the list; it is never merged).
**Remaining places that still say "free" (not code, Kes updates):** docs copies and the live systems they feed - `docs/ghl-conversation-ai-cora-prompt.md` (5 lines: "start free on the Explorer plan", "Explorer is free", "To explore for free", "free Explorer plan"), `docs/colaberry-knowledge-base.md` (8 lines incl. plan name "Explorer (Free)"), `docs/sales-call-script.md` (5), `docs/support-call-script.md` (1, "Free preview"), `docs/synthflow-cold-lead-prompt.md` (16), `docs/synthflow-warm-lead-prompt.md` (12), `docs/synthflow-inbound-prompt.md` (9) - the three Synthflow voice prompts are pasted into Synthflow (not scanned by Cora; calls are never scanned); GHL: Conversation AI "Cora" prompt + Feb 2026 knowledge base (to detach), School Catalog Request Flow, Cold Initial Outreach Email Workflow, Open House Registration Confirmation & Reminders, New Leads Workflow, AI Agent - Send SMS, other templates/snippets; the GHL voice AI agent (972) 992-1024; the training site plan name "Explorer (Free)" and the domain myfreeaiclass.com (spec/38 D5, Ali's call whether the domain itself needs treatment). Internal docs only (no change needed): spec 37/38, runbook course-change.md.

### 2026-10-14 09:55 CDT - "free" / "excel" change DEPLOYED (`1cd4b8b`); the "free" ban is STAGED OFF on purpose
Kes: deploy, and he updates the rest of the GHL workflows / Conversation AI / knowledge bases / Synthflow prompts manually. Sequence: first set `app_config.offer_forbidden_terms` = the previous default list (21 terms, exactly the old default, no `free`; updated_by "kes-request: staged - old default list, no free, until GHL is clean"), then merged + pushed `1cd4b8b` and rebuilt Hetzner. Why: ~250 of 602 GHL texts/emails in the last 7 days contain "free" (Conversation AI / staff `app` source mostly), so enforcing it now would email an alert per message. Live now: Cora's own wording is fixed ($0 to start / no card needed; $149/mo only if the lead asks), the "excel" verb false match is gone, "free" can never be cleared by the decline judge. Verified on the server: image on `1cd4b8b`; effective terms = 21 and `free` not enforced; with the override deleted the default enforces `free` ("Start free today" -> hit, "feel free to call" -> no hit); "skills needed to excel" no hit, "learn Excel" hit; no log errors; after a full audit cycle 0 new content flags, 0 alerts, 0 exceptions, delivery sync healthy (0 errors), call jobs completing.
**TO TURN THE "FREE" BAN ON (do this when GHL is clean):** delete the override row so the code default applies: `DELETE FROM app_config WHERE key='offer_forbidden_terms';` (Claude can do it on request). Expect content-flag alerts for any GHL text/email that still says "free" from that moment; check first with a read-only count of the last 24 h. Do NOT leave the override long term: it replaces the default list, so future additions to `DEFAULT_FORBIDDEN_TERMS` would not apply while it exists.
Remaining places are listed in the entry above (GHL workflows, Conversation AI prompt + KB, three Synthflow prompts, call scripts, voice AI agent, plan name "Explorer (Free)", domain myfreeaiclass.com = spec/38 D5).

### 2026-10-14 (afternoon) - staff-recipient email exemption (AI Call Recap false positive) built on `fix/content-audit-skip-internal-recipients`
Incident: alert "6 new outbound messages ... found: power bi" = one GHL system email "AI Call Recap: <caller>" (source `app`, the AI Receptionist) sent to 6 staff/test contacts at 16:28 UTC; "Power BI" is the caller's own words. No external lead involved. Kes asked to deploy the fix so it cannot recur (the draft to Ali asking for approval was sent as a Gmail draft; Ali had not answered when Kes said to ship it). Change: `content_audit.parse_internal_domains` / `is_internal_email`; `delivery_sync._contact_email` + an early return in `_flag_content` for emails to staff domains (details in spec/35). Findings that shaped it: GHL email messages have NO recipient address (`to`/`from` None, `meta.email` has only direction/messageIds/subject), so the check reads the conversation contact's email. Tests: 23 new in `test_content_audit_exemptions.py` (73 in the file); full suite 1820 passed, the same 8 pre-existing failures; ruff clean. Also noticed: `docs/colaberry-knowledge-base.md` is modified in the working tree (Kes's manual KB edit) - left uncommitted on purpose.

### 2026-10-14 (afternoon) - staff-recipient email exemption DEPLOYED (`bbc4f76`)
Merged `fix/content-audit-skip-internal-recipients` (fast-forward), pushed, Hetzner `git pull && docker compose up -d --build`. Verified on the server with the production code against real data: the 6 contacts that received the "AI Call Recap" at 16:28 UTC all resolve to internal addresses (5 colaberry.com + 1 trillionsquare.com) -> skipped; 40 other recent email recipients all resolve to outside addresses -> still audited (0 wrongly exempted); containers up; no log errors. The existing active `ghl_content_flag` alert about those 6 messages is not removed by the deploy (the 6 flags stay in the 24 h window): click Resolve on the dashboard. Ali's approval of this exemption is still pending (Gmail draft sent for his okay); to undo it set `app_config.audit_internal_email_domains` to an empty string (disables the exemption; takes effect immediately). Also still open: the voice-agent call (alumnus asking about a Power BI resume) should be listened to for any accreditation / outcome claim.

### 2026-10-14 15:30 CDT - Ali: calls failing with Invalid Caller ID (+16822283242) - it is NOT the Cora agents (read-only investigation, nothing changed)
Ali (Oct 14 7:56 AM, 8:03 AM): Twilio records show Oct 14 112 calls / 13 completed / 99 failed (avg 2 s), twilio errors 11200 / 32204 Invalid Caller ID, every failing call from +16822283242 (owned=false, verified=false; the account owns 75 numbers); same fault documented 2026-09-10 (Telephony 403, caller ID ending 3242), hidden by the suspension; also `TWILIO_NUMBER` = +18885764480 not owned/verified; `synthflow_api` health stays green because the API returns 200 - needs a call-OUTCOME check. Ali says the Synthflow account is his, Kes has the credentials and may change the caller ID himself; pointing the agent at one of the 75 owned numbers is his preferred fix; do not spend time on spam labelling or A2P.
**Cora's own data disagrees for Cora's calls:** `call_events.raw_payload_json.phone_number_from` is +1...1028 for every Cora-launched call on Oct 5, 13 and 14 (Cold Lead and New Lead). Oct 14 (to 15:28 CDT): 185 calls, 163 connected (88%), 7 failed, avg 32 s - the same as the healthy Oct 5 baseline (252 calls, 234 connected, avg 33 s). Only 3 calls over Oct 13-14 have a blank from-number, all failed at 0 s. So the 99 failing 3242 calls are not Cora campaign calls.
**Synthflow assistants (read-only `GET /v2/assistants`, last 4 digits only):** the agent attached to ***3242 is **"ROI Architect"** (id ...4145db), not a Cora agent. Cora outbound agents: "Cora - Outbound Admissions Agent" (...60c90f) and "Colaberry Student Outreach" (...c7941d) are on ***1028; a second "Cora - Outbound Admissions Agent" (...5eaff5) and "Cora2 - Outbound Admissions Agent" (...bf5971) have NO number. Other numbers in the account: ***2224 (Cora Inbound), ***7060 (Edu Cory Inbound), ***0787 (Little Ali), ***3210 (Nexus_Outbound_Voice), ***2568 (Edu Cory Outbound). 15 assistants in total.
**Recommendation (Kes):** do NOT pause Cora's campaigns (they are healthy); confirm with Ali that the 3242 caller ID belongs to ROI Architect, then in the Synthflow dashboard point ROI Architect at one of the 75 owned numbers (Ali's preference) - Ali authorised Kes; ask Ali to run the owned/verified check on the other agent numbers (7060, 0787, 3210, 2568, 2224, 1028). `TWILIO_NUMBER` is not referenced anywhere in this repo (it is set in another service). Build (needs Kes's go): a call-outcome health check that reads Synthflow call results for ALL assistants (not just webhooks Cora receives): alert when, in the last N calls, the failed share is high with near-zero duration or "Invalid Caller ID / Telephony 403" appears. Caveat: Cora cannot see calls from agents that do not post to its webhook.
Also done today: committed Kes's manual KB edit (`docs/colaberry-knowledge-base.md`, 'free' replaced) as `d2e3ad4`.

### 2026-10-14 (evening) - judge rewritten: "does it OFFER a retired course?" decided by the LLM in context, no wording lists (`fix/judge-offer-vs-mention`)
Trigger: two alerts for Olu Omidiji (staff texts sent from the GHL app at 20:27 / 20:28 UTC explaining the move from Data Analytics to the AI program). The 13 Oct phrase guard (`has_decline_phrase`) downgraded text 1 to "unclear" although the model said it was a clear decline 6/6 ("transitioned from" was not in the phrase list). Kes (2026-10-14): stop fixing wording scenarios one by one; the keyword filter should be supplemented by an LLM that interprets the context and decides whether the message is offering an old course. Change: `content_judge` now asks one question - does the message OFFER a retired course? - verdicts `offers` / `not_offering` / `unclear` (old word `declines` still accepted); the guard and all phrase lists are gone; the matched terms are shown to the model; up to 3,000 characters are read (the stale Open House email keeps its offer past 800); unchanged fail-closed rules: two votes must both say `not_offering`, anything else (offers, unclear, split, error, budget) keeps the flag, employment / placement / "free" never reach the judge. NEW audit trail: every message the judge clears is stored as `channel_events` kind `content_ok` so it can be spot-checked (`SELECT event_at, contact_id, detail FROM channel_events WHERE kind='content_ok' ORDER BY event_at DESC;`). Evaluation with the real model, 8 runs each, 26 cases, 0 failures: the real stale Open House email (Oct 4) and 7 synthetic offers (bootcamp seats, decline-then-offer, "still available", curriculum list "covers Python, SQL and Power BI", cohort reply, Open House promo with financing, price/scholarship) were never cleared (0/8 each); 18 non-offers cleared 8/8 (Olu Oct 12 refusal, today's both texts, the 4 mock interview messages, the 6 AI Call Recap emails, plus a decline, a job title and a quoted caller). Unit suite 1815 passed, same 8 pre-existing failures; ruff clean. Trade-off to tell Ali: on 10-13 he praised "a plain code check means the model alone can never clear a message"; this reverses that part on Kes's instruction, keeping two agreeing votes, fail-closed behaviour, the hard terms excluded and the content_ok audit trail instead.
- **DEPLOYED 2026-10-14 ~18:20 CDT (`ec99830`)**, Hetzner rebuilt. Verified in the image: phrase guard gone, `JUDGE_VOTES=2`; the judge returns `not_offering` for the "transitioned from offering a standalone Data Analytics program" text and `offers` for "Our Data Analytics bootcamp starts Monday and a few seats are left"; containers up, no log errors. The two existing Olu Omidiji flags (and their alerts) are historical rows and stay until resolved by hand on the dashboard. Still open: tell Ali the judge no longer has the code-level check he praised on 10-13; correct the GHL Open House snippet ("$0 down", "career opportunities", "student success stories") - none of those are in the term list.

### 2026-10-14/15 (night) - ROI Architect caller ID fixed on Synthflow's side; Synthflow plan limits; open items
**Follow-up to the 15:30 CDT entry (Ali's Invalid Caller ID finding):**
- Kes shared the failing call record: Synthflow agent "ROI Architect" (outbound, V3), caller ID +16822283242, contact "Campaign Test Lead" (+1 682 597 5784, same 682 area code), 5 s, "Telephony - 403 - Caller ID is unauthorized. A Valid Caller ID is either a DID you have purchased from Twilio or a verified Caller ID" (identical to Ali's Twilio error). The contact name suggests a test campaign retrying one test lead, which would inflate the failure count (not yet confirmed; Kes/Ali to check the campaign's lead list). Not a Cora agent: all Cora outbound calls dial from +1...1028.
- Synthflow plan limits (screenshot from Kes): "Import Phone Number" (Twilio, SIP) is an Enterprise-only feature and there is no "buy a number" option on this workspace plan. So Ali's option "point the agent at one of the 75 owned numbers" cannot be done by importing; it only works for numbers already attached to the workspace. `GET /v2/numbers` returns an empty list (no Synthflow-managed numbers); numbers are attached to assistants some other way. No Enterprise upgrade needed.
- **ROI Architect was switched from ***3242 to ***2754 at about 8:45-9:00 PM CDT on Oct 14** (who changed it: not known to Claude; Kes to confirm). Read-only Synthflow call list for that agent (48 h): 295 calls from ***3242 (last one 01:45Z Oct 15) and, in the 6 h before the switch, 47 from 3242: 30 failed with the Caller ID error, 17 no-answer, none connected. First 5 calls from ***2754: 2 voicemail (22 s, 24 s), 2 no-answer, 1 `failed` "Telephony - 403 - Forbidden" (a different error; watch it). "Nexus_Outbound_Voice" no longer shows ***3210 attached (not investigated; confirm intentional). Current attached numbers per assistant: 2754 ROI Architect, 2224 Cora Inbound, 7060 Edu Cory Inbound, 0787 Little Ali, 2568 Edu Cory Outbound, 1028 Cora Outbound + Colaberry Student Outreach; two Cora/Cora2 outbound agents have no number.
- Cora's own calls are healthy: Oct 14 to 15:28 CDT 185 calls, 163 connected (88%), 7 failed, avg 32 s, all from +1...1028; same as the Oct 5 baseline. Do NOT pause the campaigns.
- Gmail draft to Ali (reply in the thread "Re: ... three things"): the cause, the change to ***2754, the Enterprise limit, and three asks (owned/verified check on ***2754 and the other agent numbers; confirm the ROI campaign is a test; do you want the call-outcome health check).
**Other work since the previous entries (status):**
- Content judge rewritten ("does it OFFER a retired course?", no wording lists, two agreeing votes, `content_ok` audit rows) - DEPLOYED `ec99830` (entry above).
- Wrong-date monitor AI check (`app/services/date_judge.py`, wired into `scan_wrong_dates`; unanimous `correct` records the incident already dismissed, anything else alerts as before; `date_llm_enabled` switch; spec/32 updated) - BUILT, TESTED, COMMITTED on `fix/wrong-date-llm-check` (`2d9335e`), NOT merged, NOT deployed; waiting for Kes's go. Its own PROGRESS entry lives on that branch, so merging it will give a trivial PROGRESS.md conflict (both sides append at the end; keep both).
- Alerts that were false positives, resolved or to resolve by hand on the dashboard: AI Call Recap (fixed by the staff-recipient exemption, deployed `bbc4f76`), the two Olu Omidiji content flags (judge fixed), the wrong-date alert for the Open House / class date sentence (fix pending the branch above).
**OPEN:** (1) Ali's reply on ***2754 / other numbers / the ROI test campaign; (2) build the call-outcome health check across ALL Synthflow assistants (read Synthflow's call list; alert on a high failed-within-seconds share or "Caller ID is unauthorized"; Cora only receives webhooks for its own agents) - needs Ali's/Kes's go; (3) watch ROI Architect's "403 Forbidden" failure; (4) deploy the wrong-date AI check; (5) GHL Open House snippet still says "$0 down", "career opportunities", "student success stories"; (6) the "free" ban is still STAGED OFF (`app_config.offer_forbidden_terms` override, delete it when GHL is clean; recount the last 24 h first); (7) listen to the AI Receptionist call about the Power BI resume for any accreditation/outcome claim; (8) tell Ali the content judge no longer has the code-level phrase check he praised on Oct 13; (9) older: inbound calls (none recorded since Sep 1), GHL lead-count scan and workflow rewrites (dropped by Kes), plan name "Explorer (Free)" and the myfreeaiclass.com domain (Ali, spec/38 D5).

### 2026-10-14 (night) - wrong-date monitor: AI check before an alert (`fix/wrong-date-llm-check`)
Trigger: the active "wrong date" alert was an email Cora sent at 5:16 PM CDT to another lead (contact ...2602): "we have an Open House on October 29, 2026, where you can learn more and join the next session starting on November 12, 2026" - both dates correct; `wrong_date_guard._nearest_kind` filed Nov 12 as the Open House date because "Open House" is in the same sentence. Olu Omidiji's messages (Open House Oct 29, class Nov 12) have 0 incidents and correct dates. Kes's principle (same as the content judge): let the LLM interpret the whole message instead of more wording rules. Change: new `app/services/date_judge.py` (2 votes, unanimous `correct` required), wired into `wrong_date_monitor.scan_wrong_dates`: a unanimous `correct` records the incident already `dismissed` (resolved_by "auto: AI date check", no email, not counted); everything else raises it as before; cap 10 reviews per scan; `app_config.date_llm_enabled=false` switches it off. Verified: 17 new unit tests (mocked model and session); the new INSERT executed against the production schema inside a rolled-back transaction (nothing left behind); real-model evaluation 8 runs per case - false-alarm email and 3 other correct cases 8/8 `correct`, all 10 wrong-date cases (including the 3 real logged incidents) 0/8 `correct`. Known limits: the model is strict (a correct-but-flagged date can still stay open); the pre-send SMS gate still uses the rule engine alone. spec/32 updated. The existing opt-in DB tests (`WRONG_DATE_TEST_DATABASE_URL`) now set `date_llm_enabled=false` so they never call the model; they were NOT run (no local Postgres).

### 2026-10-14 22:15 CDT - wrong-date AI check DEPLOYED (`3f35988`); "$0 down" snippet fixed by Kes
Kes: "deploy; $0 down fixed already". Merged `fix/wrong-date-llm-check` (PROGRESS.md conflict resolved keeping both sides), full suite 1832 passed + the same 8 pre-existing failures, ruff clean, pushed `3f35988`, Hetzner `git pull && docker compose up -d --build`. Verified in the production image against the real configured dates (class November 12, 2026; open house October 29, 2026): `date_judge.review` returns `correct` for "we have an Open House on October 29, 2026 ... join the next session starting on November 12, 2026" (the false-alarm sentence) and `wrong` for "Join our Open House on November 12, 2026"; per-scan cap 10; containers up; after several 60 s scan cycles: no log errors, 0 exceptions, 0 new incidents, 0 open incidents (incident table: 136 corrected, 84 dismissed). The first live suppressions will show up as incidents with status `dismissed` and resolved_by "auto: AI date check" (`SELECT created_at, contact_id, wrong_dates FROM wrong_date_incidents WHERE resolved_by LIKE 'auto:%' ORDER BY created_at DESC;`). To switch the AI check off: `app_config.date_llm_enabled = false`.
**Open items now:** (1) the GHL Open House snippet: "$0 down" fixed by Kes; "career opportunities" / "student success stories" not confirmed fixed; (2) Ali: ***2754 and other agent numbers owned/verified, whether the ROI test campaign is a test, go-ahead for the call-outcome health check; (3) the "free" ban is still STAGED OFF (`app_config.offer_forbidden_terms` override; delete it when GHL is clean, recount the last 24 h first); (4) pre-send SMS gate still uses the date rule engine alone; (5) listen to the AI Receptionist call about the Power BI resume; (6) tell Ali the content judge no longer has the code-level phrase check; (7) older items as listed in the 2026-10-14/15 entry.


## 2026-10-15 (evening) - ROI root cause, DND false alert, internal scan, Twilio trunk

- **ROI overnight calls: root cause found by Ali.** Enterprise's own campaign QA harness (`campaignTestHarness.ts`, driven by `CampaignSelfHealingAgent`, cron :15/:45) dialed the `test_phone` platform setting (his mobile) from ROI Architect. It failed silently on the caller-ID 403 until the number switch (3242 -> 2754) made the calls connect. Ali cleared `test_phone`; the harness was still calling +1 682 597 5784 ("Campaign Test Lead") at 9:45 PM CT, so asked Ali to confirm it is stopped before the trunk is fixed. Cora is not involved.
- **ROI 403 still open.** Rebuilt Twilio trunk `synthflow-trunk-12697782754` (Kes), attached `Synthflow ACL dev` (shared with 3 working trunks). Test calls to Kes still fail in Synthflow with "Telephony - 403 - Forbidden" after 5 s (e.g. 39d6d422..., e5c660b2...). Synthflow region is Global. The credential list on the new trunk is empty; Synthflow-side SIP settings are Enterprise-gated. Waiting on Ali (old SIP username/password or reset) and Synthflow support (number still bound to the old agent 8b14b4e7 in the deleted workspace?). Unproven which of the two is the cause.
- **DND false alert fixed (`c6709a6`).** A lead texted "call me back" then "remove my contact info"; the sync processed both in one pass, set DND, then checked the earlier text against the new DND and alerted. `dnd_request.on_reply` now takes the message time and skips when Cora applied DND after it. Staff-set DND after the text is still not detectable.
- **Staff-recipient emails: scan and mark, no alert (`eb049de`, Ali's alternative).** `delivery_sync._flag_content` records course-name and "free" hits to staff addresses as `channel_events` kind `content_internal`; employment/placement claims are still flagged. Spec 35 updated. Deployed.
- **"free" ban still STAGED OFF** (`app_config.offer_forbidden_terms` override). Ali approved switching it on now. Last-24h recount: 11 of ~460 outbound would flag (9 leads), 10 from staff / Conversation AI in the app. Delete the override to switch on.
- **Ali's website items (not Kes/Cora):** button to "Start for $0" / "Join for $0, no card needed"; replace myfreeaiclass.com in outbound links with a clean URL and redirect the old domain.


## 2026-10-16 - GHL SMS lockout, opt-out guard, corrections to the 10-15 entry

**Corrections to the 2026-10-15 (evening) entry:**
- The "free" ban is now LIVE (override `offer_forbidden_terms` deleted 2026-10-15 evening; verified in the container: "start for free" is flagged, "feel free to" is not).
- The QA-harness explanation for the overnight ROI calls was retracted by Ali on 10-16: the harness's voice step has never succeeded (inert). The 124 ROI calls Oct 14 6 PM - Oct 15 8:45 AM CT were recorded in Synthflow as REST-API calls from +1 269 778 2754 (100) and +1 682 228 3242 (25) to +1 682 597 5784, which is Ali's own mobile. What placed them is still unknown (Ali is checking an inbound-email webhook that phones him with no rate limit). Ali asked us to stop rebuilding the Twilio trunk (his diagnosis was wrong); the trunk Kes rebuilt and the `Synthflow ACL dev` attachment can stay. The ROI 403 ("Telephony - 403 - Forbidden", 5 s, never reaches Twilio) is still open: Kes asked Synthflow support to detach the number from the old agent in the deleted subaccount; Ali's alternative theory is a caller-ID / which-Twilio-account question.

**GHL SMS lockout (10-15 17:46 CT to 10-16 17:45 CT):** GoHighLevel blocked every outbound text ("Your account has reached today's opt-out/error limit"). HighLevel's lockout is a 3% opt-out rate or 10% delivery-error rate, 24 h. The 24 h before the block: 13 opt-outs on ~270 texts (4.8%; 9 real STOP-type = 3.3%), 6 delivery errors (2.2%). Trend (opt-outs / delivered): 10-12 1.9%, 10-13 0%, 10-14 2.1%, 10-15 4.8%. Of 17 opt-out replies since 10-14 noon, 13 followed Cora's post-call text via the "AI Agent - Send SMS" workflow, 3 followed GHL-app texts, 1 was spam. GHL marks a failed workflow SMS "Success" and does not retry: 118+ leads lost their text. Kes paused the SMS workflow in GHL. The `channel_silence_sms` alert fired only at 12:29 PM on 10-16 (~18 h late). Restriction History in GHL not yet read.
- Cora's own SMS volume is small and bounded: 708 texts to 341 leads in 7 days (Cold Lead 661, New Lead 51), 1-3 per lead.

**Deployed 2026-10-16 (production `44604dc`):**
- `app/services/sms_guard.py` + `sms_ledger.reserve` + alert cycle: rolling 24 h opt-out rate >= 2.0% (min 50 delivered texts) pauses Cora's follow-up texts (ledger BLOCK, code `optout_guard`; leads still get email/voice); resume below 1.5% or when under 50 texts remain; alert on each pause/resume; switch `sms_guard_enabled`, lines `sms_guard_pause_pct` / `sms_guard_resume_pct` / `sms_guard_min_sample`, state `app_config.sms_guard_state`. It does NOT stop GHL-workflow or staff texts. It paused itself on deploy (4 opt-outs / 81 delivered = 4.9%). Spec 35 updated.
- `optout._handle_reply`: a keyword DND match inside a text longer than 60 characters is first checked by the LLM; skipped only when it is sure (>= 0.85) the lead is not the one asking (automated notice, spam, another service's unsubscribe message); any doubt or model failure still applies the DND. The LLM prompt now says automated/system notices are "other".
- DND false alert fixed earlier the same day (`dnd_request.opted_out_after`).

**Open:**
- Two leads were wrongly given GHL DND (all channels) by the old opt-out check: Kyle (contact `czEFl7aAktfVSJUXOT2x`, two automated texts) and a no-name contact (`sALI8spt2MdsQU08RrMl`, a spam text). Not undone yet - waiting for Kes's go-ahead (Cora's `optout.undo` restores the earlier state).
- Awaiting Ali's approval of the cadence change: Cora's follow-up text after the first missed call only, then at most 1 per lead per day and 2 in total unless the lead replies. (Kes removed the "drop scheduled SMS after a week above 2%" fallback from the email to Ali on 2026-10-16; it is not part of the proposal.)
- Leads whose texts failed during the block need a follow-up by email/voice (list not built yet).
- Ali's items: website button ("Start for $0" / "Join for $0, no card needed") and the myfreeaiclass.com link replacement + redirect; the 1:40 PM staff email he asked Kes to chase (unidentified).


## 2026-10-16 (night) - alert recovery rule, guard small-sample fix, DND leads closed
- **Deployed (`55737df`):** (1) delivery-health recovery rule: when the last 3 h hold >= 5 resolved sends delivered at >= 90%, the 24 h rate rules drop to AMBER "recovering" and the alert resolves (the SMS alert had stayed RED ~a day after GHL's lockout ended; spec 35). (2) SMS opt-out guard: resume on a small sample only when at most `sms_guard_resume_max_optouts` (1) opt-outs remain; before this the guard resumed at 2 opt-outs on 44 texts (4.5%) because the GHL lockout had shrunk the delivered count under the 50-text minimum. The guard is `ok` now and re-pauses at >= 50 delivered texts and >= 2%.
- **State:** Kes restarted the GHL "AI Agent - Send SMS" workflow; texts delivering again (26 delivered / 0 failed in 3 h). The opt-out rate was still ~4.5% on a small sample.
- **Closed:** the two leads listed in the previous entry as wrongly DND'd (Kyle `czEFl7aAktfVSJUXOT2x`, no-name `sALI8spt2MdsQU08RrMl`): Kes checked them and they are blocked for another justified reason. Leave them blocked; no undo.
- **Still open:** Ali's approval of the cadence change (1 text per lead per day, 2 per week unless the lead replies; ~39% fewer Cora texts on last week's volume); resend/follow-up list for leads whose texts failed during the lockout; Restriction History not read; Ali's website items.


## 2026-10-16 (late) - SMS guard made silent
- **Deployed (`f9e27c6`):** `sms_guard` pauses / resumes Cora's follow-up texts WITHOUT any dashboard alert or email (Kes: "I don't want to see alert about preventing follow-ups"). The pause itself is unchanged (>= 2% rolling 24 h opt-out rate on >= 50 delivered texts; resume below 1.5%, or a small sample with at most 1 opt-out). A pause / resume is an `app_config.sms_guard_state` change (audit_log, updated_by "auto: sms opt-out guard") plus a log line. The one active "Scheduled texts PAUSED" alert (d6d30ac0...) was resolved by hand. Spec 35 updated.
- **State at the time:** the guard re-paused at 01:17 UTC 10-17 (3 opt-outs on 50 delivered = 6.0%); Cora's follow-up texts are held until the rate falls below 1.5%. GHL workflows / staff texts are not affected.

## 2026-10-20 — $0 sign-up link moved to training.colaberry.com/start-free (branch fix/start-free-url, NOT yet merged/deployed)
- Kes: `https://training.colaberry.com/start-free` is the approved $0 link and must not trip the banned-word "free" check; it replaces myfreeaiclass.com everywhere.
- `app/core/offer.py`: `forbidden_hits()` strips that exact link (any scheme/www/case, optional trailing `/` or `?query`) before scanning, so the email audit, SMS gate and message generator all honour it. `/start-free-trial`, other hosts, and the word "free" outside the link still hit. Tests in `tests/unit/test_offer_terms.py`.
- `DEFAULT_FREE_SIGNUP_URL` is now the full URL. Old domain replaced in app, dashboard-ui, docs, directives, tests (history in this file left as written).
- DEPLOY CHECK: `free_signup_url` can be overridden in app_config (Settings) - if production has the old value saved it keeps winning; update it after deploy. Also GHL email templates / Synthflow prompts / workflows outside this repo may still carry the old domain.
- 2026-10-20: merged into feat/ghl-call-conversation-sync (4ab3b4f) and Hetzner redeployed (`git pull && docker compose up -d --build`). Verified in the running worker: default URL is the new one, `offer.forbidden_hits` ignores the approved link and still flags "start free". app_config has no `free_signup_url` override, so the default applies. Remaining outside this repo: GHL email templates/workflows and Synthflow prompts may still use myfreeaiclass.com.

## 2026-10-20 (later) — no "https://" in anything the voice agent speaks (branch fix/voice-no-https, NOT yet merged/deployed)
- Kes: the voice agent reads "https://" aloud, which is distracting. In `docs/synthflow-{warm-lead,cold-lead,inbound}-prompt.md` and `docs/colaberry-knowledge-base.md` the sign-up link is now written `training.colaberry.com/start-free` (no scheme). The outbound campaigns (New Lead = warm, Cold Lead = cold) load these files from the Docker image per call, so a Hetzner rebuild is what makes it live. Inbound prompt is also pasted into Synthflow's dashboard (Kes already updated that).
- Text/email content keeps the full https:// link (GHL email templates, vm follow-up generator).
- 2026-10-20: fix/voice-no-https merged into feat/ghl-call-conversation-sync (b348051) and Hetzner redeployed. Verified in the running worker: New Lead and Cold Lead prompts contain no http(s):// and still contain training.colaberry.com/start-free. Not yet verified on a live call - if the agent still says "https", check for a saved prompt copy in Synthflow overriding the per-call one.

## 2026-10-20 (later) — GHL Conversation AI prompt: no word "free" (branch fix/ghl-prompt-no-free; docs copy only, live prompt is in GHL)
- Alert: SMS FxT6NWuVbGhPvF3TpiA9 (source `app`, GHL Conversation AI) said "the free Explorer plan". The prompt itself used "free" 5 times. `docs/ghl-conversation-ai-cora-prompt.md` now has a "Wording rule - never say free" section and those lines say "$0 to start". Kes pastes it into GHL (AI Agents -> Conversation AI -> Cora). Not changed: Synthflow prompts and docs/sales-call-script.md still say "free Explorer" (voice, not covered by the text/email alert).

## 2026-10-20 (later) — AI Receptionist call of 2026-10-15 reviewed; voice audit + origin labels PLANNED (spec/35), nothing built
- Cora did not process that call (it is not in `call_events`; GHL's own Voice AI handled it). The GHL Note holds only a summary; the real transcript is in Voice AI call logs (`/voice-ai/dashboard/call-logs`, Private token OK).
- Transcript review: the agent offered the retired SQL developer course, quoted a "$49 AI Career Readiness Starter incl. SQL Server", said "free" and the old myfreeaiclass domain, used the KNOWLEDGE_BASE action, and an agent transfer occurred. Root cause = stale knowledge base attached to that Voice AI agent + prompt without a retired-course rule. ACTION (Kes, in GHL): replace/remove that agent's knowledge base content and add the PROGRAM RULES block to its prompt. Abere needs an Admissions callback to correct this.
- Planned work (spec/35, "PLANNED" section): scan bot lines of Voice AI call logs, and label each alert's origin (GHL AI Receptionist vs GHL Conversation AI vs Cora engine vs staff/workflow). Awaiting approval.

## 2026-10-20 (later) — Voice-call audit + origin-labelled alerts BUILT (branch feat/voice-call-audit, NOT merged/deployed)
- Kes approved: audit what GHL's AI Receptionist says, and report its alerts as coming from it. New: `app/core/voice_audit.py`, `app/services/voice_audit.py`, `GHLClient.list_voice_call_logs`, `channel_health._flag_line`, hook in `alerting.py`, tests `tests/unit/test_voice_audit.py` (29 new; full unit suite = same 8 pre-existing failures as before, ruff clean on new files). Spec: `directives/spec/35_delivery_health.md` "Voice-call audit".
- Source is the Voice AI call log (`/voice-ai/dashboard/call-logs`, Private token), bot lines only; the GHL Note holds only a summary. Approved link may be spoken ("training dot colaberry dot com slash start dash free").
- Alerts: every content-flag line now ends with `[origin: ...]`; AI Receptionist flags say "GHL AI Receptionist (voice call)". If the audit cannot read the call logs it raises its own `ghl_voice_audit_error` alert ("not a problem in the AI Receptionist itself"), never a silent pass.
- Read-only dry run on production: 216 logs, 13 would flag (incl. the 2026-10-15 Abere call: sql + free). Only the last 48 h alert when switched on.
- To go live: merge into feat/ghl-call-conversation-sync, push, Hetzner `git pull && docker compose up -d --build`. Kill switch: app_config `voice_audit_enabled=false`.
- 2026-10-20 (deploy fix): first live run failed - `channel_events.kind` is varchar(12) and the marker 'voice_scanned' is 13 chars. The failure path worked as designed (ONE `ghl_voice_audit_error` alert, emailed, nothing marked clean). Renamed the marker to 'voice_seen'; added a width test (fake-session tests cannot see column widths). Lesson: new channel_events kinds must be <= 12 chars (channel <= 10, source <= 30).

## 2026-10-22 - staff-typed texts/emails no longer alert for "free" / course names (branch fix/audit-skip-staff-senders, NOT merged/deployed)
- Trigger: alert for Rose's text to Anhtuan (17:29 UTC 10-21, `source` app, `userId` 0swBv9tBNeXeYXPYFBSx = Roselen Flores in `admissions_assistants`) saying "our free AI resources". Ali (reply to Kes): do not flag staff-sent texts/emails; keep the check on Cora, Conversation AI, workflows, voice agent. Kes: only "free" and old-curriculum terms for now.
- Change: `content_audit.parse_staff_ids` / `is_staff_sender`; `delivery_sync._flag_content` records staff hits as kind `staff_seen`, employment claims still flagged. Ids come from `admissions_assistants` + `ipbc_assistants` (dashboard settings). 9 new tests; unit suite 1898 passed, the same 8 pre-existing failures; ruff clean. Spec 35 updated.
- TO DO BY KES: add Taiwo to the IPBC assistants list in dashboard Settings (empty today; a 2025 GHL mention shows his user id as 93bhNRgb5pzSoHmaSimH - confirm). Any other staff who send from the app must be in one of the two lists.
- Correction of an earlier claim: user id yIhCT... is Balakrishna K (support roster), and it appears on Conversation AI and workflow texts - a user id alone does not prove a human typed a message; hence `source` = `app` is required too.
- FOUND, NOT FIXED: `content_internal` (16 chars) exceeds `channel_events.kind` varchar(12); production has 0 such rows, so the 10-15 "scan and mark staff emails" record has never been saved (the error is swallowed; no alert fires, but the audit record is missing). Fix = rename to <= 12 chars (e.g. `content_int`).
- 2026-10-22: `fix/audit-skip-staff-senders` merged into feat/ghl-call-conversation-sync (9740dae), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`). Verified in the running worker: new helpers present; Rose (source app) exempt, Rose via workflow NOT exempt, Balakrishna's id NOT exempt; 0 errors in api/worker-default logs in the 5 min after; all services Up. Taiwo still has to be added to the IPBC assistants list in dashboard Settings.

## 2026-10-23 - Delivery Health banner shows the SMS opt-out guard (branch feat/dashboard-sms-guard-status, NOT committed/merged/deployed)
- Trigger: dashboard showed Cora SMS "sent 0" with no reason. Cause found in production: `app_config.sms_guard_state` = paused since 2026-10-22 23:25 UTC (auto guard), 3 opt-outs on 42 delivered texts in 24 h = 7.1% (pause line 2%); resumes below 1.5%, or under 50 texts with at most 1 opt-out. Not a manual switch; `system_paused` and `outbound_campaigns_paused` were false.
- Change: `sms_guard.status()` (read-only, never raises), `channel_health.snapshot` returns `sms_guard`, banner in `dashboard-ui/components/DeliveryHealthClient.tsx`, type in `lib/api.ts`. 4 new tests in `test_sms_guard.py`; spec 35 updated. Built in a git worktree (`../cora-sms-guard-ui`) so the uncommitted `feat/explorer-landing-page` edits in the main folder were not touched. The worktree has no `.env`, so 3 `test_conversation_log_jobs` tests fail there on a clean checkout (they pass in the main folder); not related.
- 2026-10-23: `feat/dashboard-sms-guard-status` merged into feat/ghl-call-conversation-sync (43e59eb), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`). Verified live: `/dashboard/delivery-health` returns `sms_guard` (paused, 3 opt-outs on 42 texts = 7.1%, paused since 2026-10-22 23:25 UTC, oldest counted opt-out leaves the window 2026-10-24 12:28 UTC); all services Up; 0 errors in api / worker-default logs. The explorer-landing-page link edits were discarded at Kes's request (old `training.colaberry.com/start-free` stays live).

## 2026-10-23 (later) - Failed live transfer: hard prompt rule + staff callback task (branch fix/failed-transfer-recovery, NOT committed/merged/deployed)
- Incident: Cold Lead call 735331a5 (12:46 PM CT 10-23): caller asked for a human 5 times; `admissions_transfer_roselen` returned `transfer-failed-connection-error` / `transfer_blocked_by_carrier`; the agent used the Synthflow transfer action's own "couldn't transfer ... try again later?" line, ignored Section 7 (callback), said goodbye. Engine then parked the lead as `human_transfer` and created no staff task. Prompt injection itself works (production worker sends the 12.8K-char prompt incl. Section 7); the bad lines come from the Synthflow transfer action config, not the prompt.
- Engine bug fixed: `intent_detection` only knew transfer statuses failed/error/timeout; Synthflow sends `transfer-failed-connection-error` + `failed_reason`, so every failed transfer counted as a confirmed handoff. New `transfer_recovery.py` + a forced "CALL BACK NOW" task in `create_crm_task` (spec/39). Prompts: new "## 0. HARD RULE" in cold, warm (injected on deploy) and inbound (Kes pastes) docs.
- Tests: 25 new in `test_transfer_recovery.py`; one existing test updated for the new flag keys; ruff clean.
- Production facts: failed transfers in 30 days = Roselen carrier-blocked on 10-22 and 10-23, support staff outside availability once. The Suresh lead (+14692542085) has lead_state `human_transfer` and no GHL task: needs a manual callback. Roselen's transfer number being carrier-blocked is a Synthflow / telephony issue (Kes / Ali).
- 2026-10-23 (Kes's instructions): (1) the AI redial is TERMINATED for failed transfers - no redial is scheduled and pending redials of that lead are cancelled (`_cancel_pending_redials`); (2) NEW alert `call_transfer_failed` (`services/transfer_alert.py`) emails once per failed call; (3) inbound prompt block tailored (Admissions / Support / Payments) - Kes pastes it above "## 1. ROLE & CONTEXT". Tests: 36 new across `test_transfer_recovery.py` + `test_transfer_alert_and_redial.py`; full suite same 8 pre-existing failures; ruff clean on new files.
- Findings (spec/39): Roselen's current transfer action last connected 2026-08-13 20:18 UTC, then 19 failures to 09-17 and carrier-blocked on 10-15 and 10-23. Taiwo last connected 2026-09-28 16:42 UTC (no failures since 08-29). `customer_support_farhat` has never connected (13 outside-availability failures, last 10-22); Bala 1 success (08-19). Last booked meeting 2026-10-24 00:41 UTC (176 bookings all time, 17 in the last 30 days).
- 2026-10-23: `fix/failed-transfer-recovery` merged into feat/ghl-call-conversation-sync (b93fffe), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`). Verified in the running worker: cold and warm injected prompts start with "## 0. HARD RULE" and Section 7 points to it; the real Suresh call (735331a5) now classifies as transfer_failed / transfer_blocked_by_carrier with needs_callback = true (admissions); the first `call_transfer_failed` alert was raised for that call (1 active - click Resolve; it will not re-alert); all services Up; 0 errors in logs. The forced staff task only applies to calls processed from now on (that call's post-call job already ran). Inbound prompt: Kes pastes the Section 0 block (docs/synthflow-inbound-prompt.md lines 17-31).
- Baseline stats for Kes's report to Ali after the Monday 2026-10-26 transfer test to Taiwo: `docs/call-transfer-stats-2026-10-23.md` (last successful transfers per destination, bookings, and the query to re-run).

## 2026-10-24 - availability-aware transfers + inbound prompt script (branch feat/transfer-availability-and-inbound-script, NOT committed/merged/deployed)
- Kes: the agent must not attempt a transfer outside office hours; book a callback instead. Built `staff_availability.py` + a per-call LIVE STATUS block at the top of the Cold / New Lead injected prompt, prompt Section 0 step 1 (all three docs), alert tweak (outside-availability + callback booked = no alert). Tests: 29 new; suite = same 8 pre-existing failures; ruff clean.
- Inbound script: `execution/update_synthflow_inbound_prompt.py` (--list, dry run, --apply with backup + verification, --restore). Verified read-only against real Synthflow (list + dry run of the inbound agent). Not applied: Kes runs `--apply`. Inbound agent id f98454c1-2cd4-476c-b6f2-c5c425689e61; it already contains an older "HARD RULE" block (as 1.2); the doc version replaces it (28 lines added, 26 removed).
- CORRECTION (checked in `call_events.model_id`): ALL outbound calls, New Lead (305) and Cold Lead (7,348) in 30 days, run on the one assistant whose saved prompt is `{prompt}`, so the injected prompt (hard rule + LIVE STATUS) applies to both. The earlier "New Lead may ignore injection" note was wrong and is removed from spec/39.
- CATCH: the repo's inbound doc still said "free" in 7 places while Kes's live inbound agent says "at no cost"; a blind `--apply` would have put "free" back. Doc re-synced from the live prompt: it now differs from live only in the hard-rule block (now "## 1.2 HARD RULE", with the office-hours check) and one line, "Free Explorer plan" -> "Explorer plan" in Section 3 Pricing. Kes updates the live agent by hand (those two edits) or with the script.
- 2026-10-24: `feat/transfer-availability-and-inbound-script` merged into feat/ghl-call-conversation-sync (8176235), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`). Verified in the running worker with production settings: `_availability_note` builds a LIVE STATUS block (Friday 9:53 PM Central: Admissions and Payments NOT available, next Monday 9:00 AM; Support Farhat, Balamurali available; no "free"); injected Cold and New Lead prompts carry Section 0 step 1 "check availability first"; `execution/update_synthflow_inbound_prompt.py --list` works inside the image (read-only, 14 assistants); all services Up; 0 errors in api / worker / dashboard logs. Live from the next outbound call.
- STILL TO DO BY KES: update the inbound agent in Synthflow by hand (2 edits: replace the "## 1.2 HARD RULE" block with the doc's version; "Free Explorer plan" -> "Explorer plan" in Section 3) or run `execution/update_synthflow_inbound_prompt.py --assistant-id f98454c1-2cd4-476c-b6f2-c5c425689e61` (dry run first, then `--apply`); then the Monday 2026-10-26 transfer test to Taiwo (baseline: docs/call-transfer-stats-2026-10-23.md). Also: the Suresh `call_transfer_failed` alert is still active (Resolve it); Roselen's transfer number is carrier-blocked (Synthflow / telephony).

## 2026-10-26 - Sign-up Intake page: hourly snapshot of Refactored sign-ups in GHL (branch feat/signup-intake-dashboard, NOT committed/merged/deployed)
- Kes asked to track the trend of new sign-ups, those with a phone number, and those with an email, with Open House as a separate line. Analysis first (read-only): 282 GHL contacts since 10-21 (baseline 8.6/day); 235 are Refactored sign-ups (232 Explorer + 3 Open House), 143 on 10-24 including a 113-contact burst at 5 AM CT (looks like Ali's backfill), 52 on 10-25. Identifiers that work today: source `api v1`, tags `src-free_signup` / `brand-training_colaberry`; 8 early 10-23 contacts are untagged. Live sign-ups carry the campaign tag only 4 of 98 times (backfilled batch 110 of 113): tell Ali. Cora has not touched the Explorer contacts; the 3 Open House RSVPs (the only ones with phones) are in Cora's New Lead flow (check their consent).
- Built (spec/40): migration 0030 `signup_daily` + `signup_snapshot`; `services/signup_intake.py`; hourly job `signup_intake_sync` (registered in `worker/main.py`); `GET /dashboard/signup-intake`; page `dashboard-ui/app/signup-intake` under Analytics. 22 new tests; read-only dry run against real GHL matched the analysis. Deploy needs `alembic upgrade head` (the compose rebuild runs migrate) and the first job run backfills from 2026-10-21.
- 2026-10-26: `feat/signup-intake-dashboard` merged into feat/ghl-call-conversation-sync (f6743e0), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`). Migration 0030 applied (alembic_version = 0030; `signup_daily` and `signup_snapshot` exist). First `signup_intake_sync` run completed at 16:41 UTC and the next is scheduled hourly: 232 Explorer (232 email, 0 phone, 116 with a campaign tag) + 3 Open House (3 email, 3 phone), per day 10-23: 15, 10-24: 142 + 1, 10-25: 52 + 2, 10-26: 23 so far. `/dashboard/signup-intake` returns it and `/signup-intake` serves HTTP 200; all services Up; 0 errors in api / worker / dashboard logs. Only 1 cumulative snapshot point exists so far, so the running-totals chart fills in hour by hour (it records when phones and emails arrive from now on).

## 2026-10-26 (later) - "103 New Lead" explained; carrier-recording redial loop fixed (branch fix/carrier-message-redial-loop, NOT committed/merged/deployed)
- Kes: the Voice Performance tooltip says New Lead 103 for the week of 10-19. Investigation (read-only): 103 = CALLS (103 distinct call ids) to 40 contacts; only 31 were new that week (4 created 8-30 days ago, 5 over a year old; none called us first). 21 of the 103 calls (3 numbers) were a bug: a carrier recording ("We could not complete your call. Please try again." / "not in service ... try again later") matched `call_later_no_time`, which scheduled a callback every ~2 h, exempt from the daily cap (`CALLBACK_INTENT_REASONS`) and with no retry count: one number 15 calls in 3 days, another 9; 59 such redial jobs completed across 8 contacts in 14 days, still running on 10-23.
- Fix (spec/41, approved by Kes): new intent `carrier_message` (no callback, cancels waiting redials, 2nd call in 30 days marks the number invalid); `call_later_no_time` capped at 3 per 14 days then cold; `call_later_no_time` removed from the daily-cap exemption; tooltip relabelled "Calls by type (not leads)" with a new "New contacts (first call)" row (verified on production: week 10-19 New Lead = 31). Cleanup script `execution/fix_carrier_message_calls.py` (dry run first). 21 new tests; suite = same 8 pre-existing failures.
- Read-only scope estimate of the cleanup (broader SQL match): ~126 calls / 21 contacts in 60 days, 93 mislabelled, 12 contacts with 2+ carrier calls (heaviest 39 calls) - the 12 would be marked invalid; review the dry run before `--apply`.
- Data note: 220 call_events rows have impossible dates (as early as 1776); the new metric ignores them but they should be repaired.
- 2026-10-26 (deployed): `fix/carrier-message-redial-loop` merged into feat/ghl-call-conversation-sync (221d13f) and a follow-up `fix/cleanup-strike-window` (c31cd86: the cleanup judges "invalid" on the live 30-day rule, relabels the full 60 days); Hetzner redeployed twice (`git pull && docker compose up -d --build`). Verified live in the worker: a carrier recording -> `carrier_message`; `call_later_no_time` no longer exempt from the daily cap; cap 3 per 14 days; 2 strikes. Cleanup run by Claude at Kes's instruction (dry run, counts checked against the estimate, then `--apply`): 121 carrier-recording calls to 14 contacts, **98 relabelled** call_later_no_time -> carrier_message, **1 pending redial cancelled**, **6 numbers marked invalid** (2+ carrier calls in 30 days; heaviest contact 40 calls). Afterwards in the database: 0 carrier-recording calls still labelled call_later_no_time, 6 lead_state rows closed/invalid, 0 pending call_later redials, no carrier-recording call in the last 12 h, all services Up, 0 tracebacks. 28 call_later_no_time calls to 9 contacts remain (real callback requests).
- To undo the 6 invalid markings if one turns out to be a real lead: set `lead_state.invalid=false, status='active'` for that contact (CORRECTION 2026-10-26: this note first said the GHL "AI Campaign" field was also set to No by the wrong-number path. It was NOT: `_write_ghl_campaign_off` calls `update_contact_fields` without the live mode flags, so it falls back to `settings.ghl_writes_enabled` (False in production = shadow, no write), and these contacts are keyed by phone number, which GHL cannot update by id. Only lead_state was changed. Read-only check: of the 6 invalidated numbers GHL still says AI Campaign = Yes for one (...1825). The helper is also used by the do_not_call / not_interested / wrong_number handlers, so those have the same gap. Fix needs Kes's approval: pass the live mode flags and resolve a phone-keyed id to the GHL id via search_contact_by_phone.)

## 2026-10-26 (late) - Booking intent, person-only callback detection, campaign on callbacks (branch fix/booking-intent-and-callback-detection)
- Why: 25 lead-requested callback jobs in 30 days were all cancelled ~2 h after creation by the urgent-escalation guard and none ran. 17 were successful bookings recorded as `callback_with_time` (an AI redial was queued for people who had just booked), 2 were voicemail greetings read as `callback_request`, 2 matched only the bot's own words; the intent handlers also created 133 jobs without a campaign name (launcher default `New_Lead`), so Cold Lead callbacks were launched as New Lead calls.
- Fix (spec/42): new intent `booked` (same urgency/score as before, no redial); callback intents read only the person's lines; voicemail greetings give no intent; callback jobs carry `lead_state.campaign_name`, launcher falls back to the lead's campaign. `execution/relabel_booked_calls.py` relabels past bookings (label-only). 23 new tests; suite = same 8 pre-existing failures.
- 2026-10-26 (deployed): `fix/booking-intent-and-callback-detection` merged into feat/ghl-call-conversation-sync (a862a4d), Hetzner redeployed (`git pull && docker compose up -d --build`). Verified live in the worker: a successful booking -> `booked`; a voicemail greeting -> no intent; words only the bot said -> no callback; a real "call me back tomorrow at 3" -> callback_with_time; `booked` handler registered and urgent in the escalation guard. All services Up, 0 tracebacks. `execution/relabel_booked_calls.py` run by Claude (dry run: 141 callback_with_time calls, 127 real bookings, 14 real callback requests; then `--apply`): 127 past bookings relabelled `booked`; afterwards 127 booked / 14 callback_with_time remain, 0 bookings still labelled as callbacks. Label-only: same score (88) and urgency, no jobs touched.
- STILL OPEN (needs Kes): (1) `_write_ghl_campaign_off` shadow-write + phone-keyed id bug (only Cora's lead_state is changed when a lead is marked invalid / DNC; GHL "AI Campaign" is not written) - one invalidated number (...1825) still says AI Campaign = Yes in GHL; (2) whether to set `report_excluded` on the ~121 carrier-recording calls so reports drop them; (3) the 2 real callback requests of the last 30 days were never AI-called (by design they go to the human sales queue): confirm someone followed up.

## 2026-10-26 (night) - "AI Campaign = No" write fixed (branch fix/ai-campaign-off-write, committed locally, NOT merged/pushed/deployed)
- Found while checking the carrier-recording cleanup: the do-not-call / not-interested / wrong-number handlers (and, via `_handle_wrong_number`, the spec/41 carrier handler) never wrote `AI Campaign = No` to GHL: `_write_ghl_campaign_off` (since 2026-04-04) called the writer without the live-mode flags (silent shadow) and cannot update phone-keyed contacts. 49 of the 60 most recent do-not-call / invalid leads still said Yes in GHL. My earlier claim that the cleanup had set the GHL field was an untested assumption; corrected above.
- Fix (spec/43): `set_ai_campaign_no` (live flags, phone verified against the GHL contact, returns True only for a real write), handlers pass the session, `execution/backfill_ai_campaign_off.py` (dry run, then `--apply` with a read-back of every contact). 19 new tests using a fake GHL that behaves like the real one; suite = same 8 pre-existing failures.
- Deploy was blocked by the auto-mode permission check ("Production Deploy"); waiting for Kes to allow it or deploy.
- END-TO-END TEST (2026-10-26, run by Claude at Kes's request, no deploy: the fixed function was loaded from the branch into a one-off script on the worker, real dashboard flags): production flags are live (`ghl_writes_enabled=True`, shadow off). On ONE contact, +16174851825 (not-in-service New Lead number, GHL contact `3Y7OLXcJDVMUYLVg33NN`): phone resolved to the expected GHL contact; AI Campaign BEFORE = Yes; `set_ai_campaign_no` returned True; AI Campaign AFTER, read back from GHL = No. Only that one contact was written; services unchanged. Still TO DO: deploy (blocked by the permission check) and the dry-run backfill (~50 leads).
- 2026-10-26 (deployed): `fix/ai-campaign-off-write` merged into feat/ghl-call-conversation-sync (cc0db7e / 79060a9), pushed, Hetzner redeployed (`git pull && docker compose up -d --build`; the first attempt was blocked by the permission check, the second ran after Kes explicitly asked for the deploy). Verified live: `set_ai_campaign_no` and `resolve_ghl_contact_id` exist in the running worker; all services Up. From now on a do-not-call / not-interested / wrong-number / 2-carrier-strike really writes AI Campaign=No to GHL (live flags, phone verified), or logs a WARNING and returns False.
- BACKFILL DRY RUN (`execution/backfill_ai_campaign_off.py`, read-only, nothing written): Cora has 1,022 leads marked do-not-call (1,003) or invalid (21). In GHL 47 already say No; **975 do NOT** (974 do_not_call, 1 invalid): current value Yes 937, unset 35, odd values True/False 3. 0 had no matching GHL contact. This is far more than the "roughly 50" first estimated from a 60-lead sample. NOT applied: waiting for Kes. Recommendation: apply in stages (first ~10, check the GHL workflow history for anything that fires on an AI Campaign change, then the rest; ~20 min for all, each write is read back).
- 2026-10-26 (backfill DONE): `execution/backfill_ai_campaign_off.py` applied in stages by Claude at Kes's go-ahead. Stage 1 (`--limit 10`, 20:51 UTC): 10 written, 10 verified by read-back; rechecked after 5.5 min - no new GHL messages, tag changes or Cora jobs/calls/events for those contacts, so stage 2 went ahead. Stage 2 (all remaining) was killed partway when the SSH connection dropped; re-run detached inside the container (the script skips contacts already at No, so re-running is safe): final result 1,039 leads marked do-not-call / invalid in Cora, **1,031 already No**, 8 written now, **8 verified by read-back, 0 failed, 0 unmatched**. Every lead Cora marked do-not-call / invalid now has AI Campaign = No in GHL. Live path: 18 leads were marked after the fixed code went live (19:49 UTC) and all 18 say No (the backfill needed to write only 8 of the 17 added since the dry run, so the live handler is writing; not isolated proof). Lesson: run long jobs on the server detached (`docker compose exec -d ... > log`), not over a long SSH session.
- Not changed: GHL's own Do-Not-Disturb (separate mechanism), and I have not inspected which GHL workflows key on AI Campaign.

## 2026-10-26 (close-out) - status audit; server brought level with the repo
- Hetzner redeployed (`git pull && docker compose up -d --build`) so the image matches the repo at cc75084: the deployed `execution/backfill_ai_campaign_off.py` now has `--limit N` (verified with `--help`); all services Up, 0 tracebacks. This closes the "two copies of the backfill script" gap.
- Kes's instruction (2026-10-26): consider the other open items from the status audit closed. They were NOT resolved or verified - recorded here so nobody assumes they were: (1) Taiwo is not saved in the dashboard's IPBC assistants list (`ipbc_assistants` is not in app_config), so the staff-sender exemption still only covers Rose; (2) the inbound Synthflow agent's prompt update (two manual edits, or `execution/update_synthflow_inbound_prompt.py --apply`) was not confirmed; (3) the `report_excluded` option for the ~121 carrier-recording calls was not decided; (4) the two draft emails to Ali were not confirmed sent; (5) 3 `call_transfer_failed` alerts (4 failed live transfers on 10-26 at 15:02 / 16:12 / 16:51 CT, after the hard rule went live) were not reviewed; (6) not investigated: 220 call_events rows with impossible dates, GHL workflows that key on AI Campaign, GHL do-not-disturb for the 1,039 opted-out leads, the 5 contacts labelled New Lead but Cold Lead in lead_state, and whether Cold Lead callbacks launched as New_Lead really got the New Lead script; (7) 8 unit tests fail on a clean checkout (unrelated, pre-existing).

## 2026-10-26 (late night) - staff exemption for all staff + dead-number calls out of reports (branch fix/staff-exempt-and-callback-only); callback-only (#5) HELD on branch hold/callback-only-teams
- Kes's decisions: (1) exempt ALL staff from "free" / old-course flags; (3) dead-number calls must not be reported; (5) Synthflow cannot transfer to international numbers, so Admissions and Support become callback-only and the agent must never offer "keep talking to me". Kes then said "leave #5 for now": #5 is built and tested but NOT deployed (branch `hold/callback-only-teams`; deploying it also needs the inbound Synthflow prompt block re-pasted). Sections 1 and 3 ship. Built (spec/44): `content_audit.staff_user_ids` (admissions + ipbc + whole support roster + `audit_staff_user_ids`, minus the AI user id `yIhCT...`); `carrier_message` calls get `report_excluded=true` automatically and the cleanup script excludes the existing ones; LIVE STATUS block + the three prompts make Admissions/Support callback-only (`transfer_callback_only_teams`, default `admissions,support`) and ban the "keep talking to me" phrasing. 2074 tests pass, same 8 pre-existing failures.
- Why the 4 failed transfers on 10-26 did not book: Synthflow's transfer action plays its own line ("Sorry, I couldn't transfer you. Would you like to continue the conversation with me or try again later?") whenever it is called; the caller answers "later" and the agent says goodbye (booked on 1 of 4). Not calling the transfer for those teams removes the line.
- INVESTIGATED, NOT FIXED (proposals to Kes): (a) impossible call dates: `_parse_datetime` reads a 13-digit epoch-ms STRING with `datetime.fromisoformat` first, which turns "1793061552134" into year 1793; 238 rows, 21 in the last 24 h, those calls vanish from the weekly reports (raw payload has the real time: repairable); (b) four more GHL writers never pass the live flags and so run in shadow: end-of-campaign finalization (`voicemail_jobs`; 38 of 40 recent finalized leads still say AI Campaign = Yes, 2,647 finalized in total), `_handle_enrolled` (0 enrolled leads so far), the dashboard `force_finalize` (also sends a label instead of a field id) and `send_student_summary`; (c) the GHL field "Student Summary" does not exist, so none of 301 consented student summaries was ever delivered (25 of 25 sampled empty); (d) GHL Do-Not-Disturb is not set on about a third of recent opt-outs (28 of 80 have no active channel); (e) GHL task descriptions are dropped by design (the v2 API returns 422 if sent), so "CALL BACK NOW" tasks carry details in the title only.
- 2026-10-26 (deployed): `fix/staff-exempt-and-callback-only` (items 1 and 3 only) merged into feat/ghl-call-conversation-sync (3cdf664), pushed, Hetzner redeployed. Verified live: Taiwo, Farhat and Balamurali (roster) exempt from the free / old-course audit, the AI user id `yIhCT...` not exempt; a carrier recording -> `carrier_message` (which now sets `report_excluded` automatically); all services Up, 0 tracebacks. Item 5 (callback-only for Admissions and Support) NOT deployed: held on branch `hold/callback-only-teams` (pushed), per Kes.
- NOT DONE: the report-exclusion cleanup `execution/fix_carrier_message_calls.py --apply` was blocked by the permission check (modifies shared data) and needs Kes's explicit go-ahead. Dry run on production: 121 carrier-recording calls to 14 contacts to keep out of the reports (none already excluded); 6 contacts already marked invalid.
- FINDING (the 10-26 20:05 CT "successful" transfer to Balamurali): call edf97f56 (Cold Lead, outbound, 45 s, ended as voicemail) was NOT a conversation. The line was a recording ("Your call is very important to us. Please stay on the line and you'll be transferred to the next available agent ... No one is available ... leave a message after the tone"); the agent called `customer_support_balamurali` anyway and Synthflow reported transfer-success. It is the only attempt ever on that action. It is not evidence that international / support transfers work, and it probably rang Balamurali at 8 PM for a voicemail. The agent should never transfer on a recording / IVR.


---
## 2026-10-26 - SESSION CLOSE-OUT: work done (10-22 .. 10-26) and what remains
Read this first in the next session. Production-tracking branch = `feat/ghl-call-conversation-sync` (cut new work from it; merge direct after Kes's go-ahead; Hetzner: `git pull && docker compose up -d --build`). Production is at 3cdf664 (+ docs commits). All of the below is DEPLOYED unless marked otherwise.

### A. Done and live
| Area | What | Spec / commit |
|---|---|---|
| Content audit | Staff-typed texts/emails (source `app`) no longer alerted for "free" or old-course names; since 10-26 ALL staff: admissions + IPBC lists + whole support roster + defaults Roselen / Taiwo, minus the AI user id `yIhCT...` (the Conversation AI posts under the same id as Balakrishna; GHL has no other AI marker). Employment claims from staff still flagged. | spec/35 add., spec/44; 9740dae, 3cdf664 |
| SMS opt-out guard | Delivery Health shows a banner with why Cora's follow-up texts are paused (rate, resume rule). State now `ok` (resumed). | 43e59eb |
| Failed live transfers | Failed transfers recognised (Synthflow `transfer-failed-*` + `failed_reason`), no AI redial after one, "CALL BACK NOW" staff task, `call_transfer_failed` alert emails, voice prompts Section 0 (try once, then book a callback; banned phrases). | spec/39; b93fffe |
| Availability-aware transfers | Every outbound call prompt starts with a LIVE STATUS block (who is on shift now, Central time). Inbound agent has a static office-hours rule. `execution/update_synthflow_inbound_prompt.py` (--list, dry run, --apply with backup + verification, --restore). | spec/39 add.; 8176235 |
| Sign-up Intake page | Hourly snapshot of Refactored sign-ups in GHL (Explorer vs Open House, with email / phone / both / campaign tag), tables `signup_daily`, `signup_snapshot` (migration 0030), page `/signup-intake`. | spec/40; f6743e0 |
| Carrier-recording redial loop | A carrier recording is intent `carrier_message` (no callback; 2 strikes in 30 days marks the number invalid); call-later callbacks capped at 3 per 14 days and no longer exempt from the daily cap; Voice Performance tooltip says "Calls by type (not leads)" + a "New contacts (first call)" row. Cleanup run: 98 calls relabelled, 6 numbers invalid, 1 redial cancelled. | spec/41; 221d13f, c31cd86 |
| Booking / callback detection | A successful booking is intent `booked` (no AI redial; same urgency as before); callback patterns read only the person's lines; voicemail greetings give no intent; callback jobs carry the lead's campaign name. 127 past bookings relabelled. | spec/42; a862a4d |
| "AI Campaign = No" write | The opt-out handlers' GHL write was silently shadow (no live flags) since 2026-04-04 and could not update phone-keyed contacts; fixed (`set_ai_campaign_no`, phone verified against the GHL contact, honest return value). Backfill: 1,039 do-not-call / invalid leads, all now No, each read back (staged 10, then the rest). `--limit` added. | spec/43; cc0db7e, f8f7805 |
| Reports | New carrier-recording calls set `report_excluded` automatically (cleanup for the existing 121 NOT applied, see B1). | spec/44; 3cdf664 |
| Reverted | The refactored.ai sign-up link replacement was discarded at Kes's request (old `training.colaberry.com/start-free` stays). | - |
| Records | `docs/call-transfer-stats-2026-10-23.md` = baseline for Kes's report to Ali; emails to Ali (sign-up sync; international transfers + lead tracking) drafted, Kes says sent. | - |

### B. Remaining - needs a decision or explicit go-ahead from Kes
1. **Apply the report exclusion for existing dead-number calls**: `docker compose exec worker-default python execution/fix_carrier_message_calls.py --apply` (dry run: 121 calls, 14 contacts; reversible flag). The permission check blocks it unless Kes says "apply" in the same message.
2. **Item 5 - callback-only for Admissions and Support**: built and tested, HELD on branch `hold/callback-only-teams` (not deployed). Reason: Synthflow's transfer action plays its own line ("Sorry, I couldn't transfer you. Would you like to continue the conversation with me or try again later?"), callers answer "later" and the agent says goodbye; 4 failed transfers on 10-26, 1 booked. Deploying also needs the inbound prompt Section 1.2 re-pasted in Synthflow (text is in the branch's `docs/synthflow-inbound-prompt.md`). Waiting for Ali's decision. Before telling Ali "all international transfers fail": confirm the real destination numbers (Roselen = carrier-blocked, Farhat = destination_unavailable, Taiwo works).
3. **Never transfer on a recording / IVR / voicemail menu** (proposed prompt rule). The 10-26 20:05 "successful" transfer to Balamurali (call edf97f56) was a voicemail recording; it is the only attempt ever on that action and is NOT evidence that transfers work. Real working transfer: Taiwo (10-26 14:40 CT, Inbound).
4. **Impossible call dates (still happening, ~21/day)**: `call_processing._parse_datetime` reads a 13-digit epoch-ms STRING with `fromisoformat` first and returns year ~1793; 238 rows, those calls vanish from the weekly reports; raw payload `start_time` has the real time. Proposed: numeric strings first + a repair script (dry run first).
5. **Other GHL writers that never pass the live flags (all silently shadow)**: end-of-campaign finalization in `voicemail_jobs` (2,647 leads finalized; 38 of 40 recent still say AI Campaign = Yes), `intent_actions._handle_enrolled` (0 enrolled leads so far), `dashboard.force_finalize` (also sends a label, not a field id), `crm_jobs.send_student_summary`. Proposed: same fix as spec/43 + a backfill of the finalized leads (stage it, read back).
6. **Student Summary**: the GHL field "Student Summary" does not exist, so none of 301 consented student summaries was delivered (25 of 25 sampled empty), although the agent offers a text summary. Decide: create the field + fix the writer, or stop offering.
7. **GHL Do-Not-Disturb** is not set on about a third of recent opt-outs (28 of 80 have no active channel). Review the Opt-outs page; consider a backfill. GHL workflows are readable by name (61, e.g. "AI Agent - Turn off AI Campaign") but not their triggers.

### C. Remaining - smaller / for follow-up
- **Resolve the 3 active `call_transfer_failed` alerts** (4 failed transfers on 10-26) on the dashboard; the Suresh alert too.
- **Numbers to verify / remove by hand in GHL** (dead-number list): +16174851825 (done: AI Campaign now No, e2e test); verify +14693249654 (40 calls, one real conversation), +17024837370 and +13236286128 (AI Campaign still Yes, not marked invalid); keep +12252577674 (5 real conversations).
- **Open House RSVPs (3, the only sign-ups with phones)** are in Cora's New Lead flow and are called / texted: check what consent that form collects.
- **Refactored (Ali)**: live sign-ups carry the campaign tag only 4 of 98 times (backfilled batch 110 of 113); 8 early 10-23 contacts untagged; the sign-up form still has no phone field or call/text consent; consent column on the Sign-up Intake page to add once it exists.
- **2 real callback requests** of the last 30 days were never AI-called (by design they go to the human sales queue): confirm someone followed up. Booked leads sit in the urgent list until a rep logs an outcome (watch if noisy).
- **Delivery Health** still counts carrier-recording calls (it does not use `report_excluded`).
- **Only the callback intents** read the person's lines; the other intents still scan the whole transcript (optional follow-up). Give the Conversation AI its own GHL user so Balakrishna's own texts can be exempt too.
- **GHL task descriptions are dropped by design** (v2 API returns 422): "CALL BACK NOW" tasks carry details in the title only; optionally add the details as a note (`append_note`).
- **Unverified inference**: Cold Lead callbacks launched without a campaign went out as `New_Lead`, which matches no known campaign, so they probably got the New Lead script (from code, not confirmed on transcripts; fixed going forward in spec/42).
- **8 unit tests fail on a clean checkout (unrelated to the work)**: 2 `test_admin_routes` (the `redis` package is not installed on Kes's PC; fine in Docker), 1 `test_cadence_fixes` (hard-coded October 8 date vs the real clock), 2 `test_ghl_adapter` (stale: they expect `status` / `description` in the task payload, which the code correctly omits), 2 `test_inbound_call_processing` (a mock lacks a number `claim.py` compares), 1 `test_enrolled_intent` (stale field-label expectation; also points at the enrolled handler's shadow write). Update the tests when touching those areas.
- **Dashboard setting**: Taiwo is not saved in the IPBC assistants list (matters for task assignment only now that the exemption has defaults).

### D. How to work in this repo (lessons learned)
- Run long jobs on the server detached (`docker compose exec -T -d worker-default sh -c '... > /tmp/x.log 2>&1'`); an SSH drop killed a long backfill once. Scripts in `execution/` run inside `worker-default` (credentials there); `docker compose cp` a one-off script in, never print secrets or phone numbers unless asked.
- ALWAYS read a GHL write back before reporting it done (the opt-out write looked fine in tests that replaced it with a stand-in). Test fakes must behave like the real client (shadow unless live flags are passed).
- The auto-mode permission check blocks production deploys and data-modifying scripts unless Kes asks for them explicitly in that message ("deploy", "apply"). Do not work around it: finish what is local, then ask.
- Pre-Ship rule: debrief and wait for Kes's go-ahead before commit / merge / deploy; stage risky rollouts (10 first, check GHL for reactions, then the rest).
- Claims I made and later corrected: the carrier cleanup did not set GHL (it never did); New Lead calls DO use the injected prompt (all calls run on one `{prompt}` assistant); the AI Campaign backfill was 975 leads, not ~50.

## 2026-10-27 - Kes approved the seven open items; built on branch fix/ghl-live-writes-dates-transfer-rule (spec/45)
- Approved by Kes ("go-ahead on these"): apply the report exclusion (121 dead-number calls); item 5 callback-only (merged in from hold/callback-only-teams); a rule never to transfer on a recording; the impossible-dates bug; the other shadow-mode GHL writers incl. the 2,647 finalized leads; the Student Summary field; GHL do-not-disturb gaps.
- Built: `app/core/ghl_write.py` + fixes to finalization / enrolled / dashboard force-finalize / student summary (spec/45 table); `_parse_datetime` epoch-string fix + `execution/repair_call_dates.py`; recording rule (Section 0 item 7) in cold, warm and inbound prompts; `backfill_ai_campaign_off.py --finalized`; `execution/drain_dnd_reconcile.py`. Student Summary field created in GHL by Kes (matches the code); a GHL workflow to text it is still needed.
- DND finding: GHL DND is applied for 806 of 1,048 do-not-call leads, 3 await review, 238 never checked (135 older than 60 days) because the reconcile job handles ~4 leads an hour; the drain only reads GHL and queues review rows, it never turns DND on.
- Tests: 2101 pass; 7 unrelated failures remain (2 redis missing locally, 1 date-hardcoded, 2 stale ghl_adapter task payload tests, 2 stale inbound-call mock tests); the stale enrolled test was fixed.

## 2026-10-26 - Balamurali live-transfer exception added to spec 45 bundle
Support is callback-only except Balamurali Kasula (his number transfers live): setting `transfer_live_people` (default `balamurali`), LIVE STATUS line + cold/warm/inbound prompts updated, 4 new tests. Inbound Synthflow prompt must be re-pasted by Kes. Suite: 2109 pass, same 7 unrelated failures.

## 2026-10-27 - Spec 45 bundle merged and deployed; data scripts applied
Merged `fix/ghl-live-writes-dates-transfer-rule` into `feat/ghl-call-conversation-sync` (c395e87), Hetzner rebuilt, services Up, no tracebacks. Applied (dry run first each): carrier/dead-number exclusion (121 calls, 14 contacts, 6 marked invalid); call-date repair (238 rows); finalized-lead backfill AI Campaign = No (10 staged + 2,577 more, all verified by read-back, 0 failed; 72 already No, 2 with no GHL contact); DND drain found 0 leads to check (not investigated why, expected ~238). Still Kes: re-paste inbound prompt in Synthflow, GHL Student Summary SMS workflow, resolve 3 call_transfer_failed alerts.

## 2026-10-27 - Schedule-aware live transfer for all teams (outbound) + no alert when a callback is booked
Branch `feat/schedule-aware-transfer-all-teams` (spec 44 / 39 follow-up). Cold + warm prompts: check the shift schedule (Admissions Roselen, Payments Taiwo, Support Balakrishna / Farhat / Balamurali, all Central), try a live transfer once only when on shift, off-shift or failed/refused -> book a callback. `DEFAULT_CALLBACK_ONLY` is now empty (setting `transfer_callback_only_teams` can still make a team callback-only without a deploy; `transfer_live_people` keeps Balamurali as the exception when it is). `call_transfer_failed` never alerts when a callback was booked, for any reason. Inbound prompt pasted by Kes into Synthflow separately (repo copy `docs/synthflow-inbound-prompt.md` NOT yet synced). Synthflow: Balakrishna Tuesday typo fixed; Balamurali Kasula's action runs in US/Alaska time (3PM-11PM Mon-Fri, 6AM-10PM Sat) so his overnight shift fits one day. Pending: Kes's staff test calls; if a person still fails, make them callback-only. Suite: 2108 pass, same 7 unrelated failures.

## 2026-10-27 - GHL "Spike In Paid Premium Actions" traced (spec/46)
GHL premium workflow actions were 5,943 in October ($59.43, >2x September). The cost driver seen was the Google Sheets steps (lookup + update row) in GHL workflow `AI Agent - Turn off AI Campaign` (trigger: Contact changed, AI Campaign added = No). It ran the update step 2,280 times on 10-26 (2 on 10-25), half failed, half skipped, caused by Cora's bulk `AI Campaign = No` writes that night. Cora never calls it and does not depend on it. Documented in `directives/spec/46_ghl_workflow_ai_agent_turn_off_ai_campaign.md`. Lesson: before any bulk GHL field write, tell Kes the contact count and check which published workflows trigger on that field. Kes decides whether to delete the two Google Sheets steps in GHL. Other workflows' premium usage not reviewed.

## 2026-10-27 - Roselen and Farhat made callback-only (local, NOT deployed)
Kes's test calls: in-call transfers to Roselen and Farhat both failed and the inbound agent then asked "would you like me to continue discussing with me?" (the Synthflow action's own fixed message, which a prompt cannot override). Decision: Kes is removing their in-call transfer actions in Synthflow; Admissions and Farhat are callback-only. Built locally: `DEFAULT_CALLBACK_ONLY = "admissions,support"`, `DEFAULT_LIVE_PEOPLE = "balamurali,balakrishna"` (settings `transfer_callback_only_teams` / `transfer_live_people` still override, no deploy needed to change them); cold and warm prompts rewritten so only Taiwo (Payments), Balakrishna and Balamurali (Support) take live transfers, Roselen/Admissions and Farhat go straight to the callback. Inbound Section 1.2 item 2 + new item 4a text given to Kes to paste (repo copy docs/synthflow-inbound-prompt.md still not synced). Awaiting Kes's go-ahead before commit / deploy.
- 2026-10-27: committed (b48a065, 8da23ec) to feat/ghl-call-conversation-sync, pushed, Hetzner rebuilt from the new tip; all services Up. Kes already removed Roselen's and Farhat's in-call actions and re-pasted the inbound prompt in Synthflow.

## 2026-10-28 - Student Summary text rerouted through the existing SMS pipeline (spec/48) - local, NOT committed or deployed
Kes pointed out the call-summary text should use the SMS path that already exists, not a new field + GHL workflow (spec/45's plan is superseded; the `Student Summary` field is now unused). `send_student_summary` now schedules one `update_ghl_after_vm_message` job (`summary_only`) that writes Support Issue Ticket #4 only after the DND / opt-out / TCPA-hours / budget checks; non-allow-listed links go by email; a re-run never double-texts; Mark as Lead / AI Campaign are never touched. Tests: test_crm_jobs 19 pass; suite 2110 pass, same 7 unrelated failures. Awaiting Kes's go-ahead to commit / deploy, then one real test call (say yes to the text summary). Consent YES is rare (1 call in 5 days): why is not investigated yet.
- 2026-10-28: committed (d624f51), pushed, Hetzner rebuilt; all services Up, no tracebacks; new summary code present in worker-default. Next: one real test call (say yes to the text summary).

## 2026-10-28 - SESSION CLOSE-OUT: what is live in production now, what is not, what is next
Production = `feat/ghl-call-conversation-sync` tip (d624f51 + docs), Hetzner rebuilt, all services Up. This section supersedes the "local, NOT deployed" headings of the two entries just above (Roselen/Farhat and Student Summary): both ARE deployed.

**Live now (2026-10-27 .. 10-28)**
- Spec 45 bundle + data scripts: 121 dead-number calls excluded, 238 call dates repaired, 2,577 finalized leads set AI Campaign = No (read back, 0 failed), live GHL writes for finalization / enrolled / force-finalize.
- Transfer policy (specs 39/44): schedule-aware live transfer, one attempt, any failure or off-shift -> callback. **Live transfer only for Taiwo (Payments), Balakrishna and Balamurali (Support); Admissions/Roselen and Farhat are callback-only** (their in-call transfer actions were removed in Synthflow by Kes after failed test calls). Defaults `transfer_callback_only_teams = admissions,support`, `transfer_live_people = balamurali,balakrishna`; both are app_config settings (no deploy to change). Cold, warm and inbound prompts updated (inbound pasted in Synthflow by Kes; repo copy docs/synthflow-inbound-prompt.md NOT yet synced).
- `call_transfer_failed` never alerts when a callback was booked on the call (any failure reason); without a callback it still alerts and creates a "CALL BACK NOW" task.
- Student Summary text (spec 48): after consent YES, the summary goes through the existing SMS pipeline (Support Issue Ticket #4 -> GHL "AI Agent - Send SMS") with DND / opt-out / TCPA / budget checks, link-to-email rule, summary-only write (never Mark as Lead / AI Campaign), one hand-off per call. The GHL field `Student Summary` is now unused; no GHL workflow was needed (spec 47 draft deleted).
- GHL premium-actions spike explained (spec 46): workflow "AI Agent - Turn off AI Campaign" (trigger Contact changed, AI Campaign added = No) runs two Google Sheets steps ($0.01 each); Cora's bulk AI Campaign = No writes ran it 2,280 times on 10-26 (all failed/skipped, about $23 at most). Kes disabled the two Google Sheets steps. Email draft to Ali with the explanation and a day summary exist in Gmail (unsent unless Kes sent them).
- Synthflow settings changed by Kes: Balakrishna Tuesday typo fixed, Balamurali Kasula's action runs in US/Alaska time (3PM-11PM Mon-Fri, 6AM-10PM Sat) so his 6PM-2AM Central shift fits one day, "schedule a call back" message on Balakrishna's action.

**Not done / open**
- Kes's staff test calls: Balakrishna (before 1:30 PM ET), Balamurali (after 7 PM ET), and a by-name request for Roselen/Farhat (agent must skip the transfer and book the callback). I read `call_events.raw_payload_json.executed_actions`; a person who still fails in shift becomes callback-only via `transfer_live_people`. No inbound test call had reached the call records when last checked.
- Set the same "schedule a call back" message on Taiwo's and Kasula's Synthflow actions (the tool speaks its own message first; a prompt cannot override it).
- One real test of the summary text (call, say yes to the text summary, expect an SMS within minutes inside texting hours). Consent YES is rare (1 call in 5 days): why (agent not asking vs answer not recorded) is not investigated.
- Sync repo `docs/synthflow-inbound-prompt.md` with the Synthflow version; update spec 44 with the final callback-only list.
- Review the other premium GHL actions (about 3,600 of October's 5,943, mostly the Cora Outbound workflows' webhooks): not reviewed.
- Earlier carry-overs: 3 active `call_transfer_failed` alerts to resolve; DND drain found 0 leads (expected ~238, not investigated); Open House consent, Refactored tagging, dead-number verify list, Delivery Health counting carrier calls, 7 unrelated failing tests (2 redis, 1 date-hardcoded, 2 ghl_adapter task payload, 2 inbound-call mocks).

**Lessons recorded this session**
- Before any bulk GHL field write, tell Kes the contact count and check which published workflows trigger on that field (spec 46); GHL premium usage is only visible in the agency Billing > Usage / Transactions view, not through the API.
- Look for an existing pipeline before proposing a new GHL field + workflow (the summary text already had one).
- Synthflow's transfer action speaks its own fixed message on failure; the prompt can only tell the agent how to react after it (inbound item 2 + 4.a).

## 2026-10-29 — Student summary banned-word guard
Alert: a student-summary email to one lead said "...start exploring it for free". Cause: the summary prompt had no wording rules and no banned-term check (the VM follow-up writer already had both). Fix: `generate_student_summary` now rejects drafts with banned terms (`offer.forbidden_hits`), asks for one rewrite, and blanks the summary (nothing sent) if still banned; the prompt also forbids "free", job/placement claims and other course names. 3 new tests in test_ai_service.py. Deployed to Hetzner. Verify: test call, say yes to summary, mention "free" training; expect no new content alert.

## 2026-10-30 — Open House passed: "date to be determined" wording
`next_open_house_date` was already empty in production (auto-expired). Email generator's SCHEDULE OVERRIDE now says the next Open House date is to be determined + $0 start link when no Open House is set; offer facts carry the same rule. Repo copies of the cold/warm/inbound Synthflow prompts, GHL conversation-AI prompt and knowledge base gained an Open House line (no dates, no RSVP, no "free"). Kes pastes the voice/chat prompts into Synthflow/GHL by hand. SMS notices unchanged (spec 37: no dates/links). Revert when a new Open House is scheduled.

## 2026-11-03/04 — Explorer call queue into GHL: planning done, decisions locked (branch feat/explorer-call-queue-tagging, NOTHING built or committed yet)
Ali asked for a job that tags the accelerator's ranked Explorer list in GHL (`ent-priority-call` + source + one stage + one score band) and removes `ent-priority-call` after any staff member's connected call. His Nov 3 email corrects the original prompt: there is no service token (the accelerator endpoint needs a 4-hour admin session JWT; Ali will add a token-guarded read under `/api/v1/` later), the join key is `ghl_url` not email, limit caps at 200, `rsvps` is always 0, the feed already drops booked-call and contacted-in-7-days people, AI Campaign = Yes stays off Rose's list (our filter), and tags reconcile every run. Cut branch from feat/ghl-call-conversation-sync; spec 49 written with the decisions (tags only, nightly, no answer keeps the contact, 5 fake test contacts in Cora's location, fake call record first then a real call from Kes's phone after an Automations check). Interactive simulation published for the demo. Production check: Postgres 1.25 GB, no scheduled backup on the server, disk 85% full, ports 3000/8000/8001 public (reported to Cora's inventory request; no changes made). Next: build chunks 2-7 of spec 49 starting with `GHLClient.remove_contact_tag`; open questions to Ali are listed in the spec.

## 2026-11-04 (later) — Explorer call queue: built and proven live on 5 fake contacts; NOT yet merged or deployed (branch feat/explorer-call-queue-tagging, uncommitted)
Built per spec 49: `GHLClient.remove_contact_tag` / `create_contact` (no phone, no email) / numeric field writes; migration 0031 (`explorer_queue_runs`, `explorer_queue_contacts`); job flag `explorer_queue_tagging_enabled` (default off); fixture feed behind an interface; pure decision logic; service with dry/apply modes; worker job `explorer_queue_sync` (nightly, registered, no-op while flag off or no feed configured); dashboard page `/explorer-queue` + endpoint `/dashboard/explorer-queue` (queue size, never called, called-not-reached list, drained count, runs). Two GHL columns in Cora's location: `Score` (contact.score, numeric) and `ent_AI_Summary` (contact.ent_ai_summary, large text, added by Kes on Ali's request). Who writes the AI Summary text is still open with Ali; the job copies feed text only and never calls an LLM.
Live proof (production GHL, Cora's location, 5 contacts fake_one..fake_five, tag ent-test-delete): dry run wrote nothing; apply tagged 5 with Score + summary (read back from GHL and seen in the GHL UI); second apply tagged 0 (5 already). Test script: `execution/test_scripts/explorer_queue_live_test.py` (state in gitignored tmp/). Not yet exercised live: connected-call drain (covered by unit tests only).
Tests: 2162 pass, 7 fail (same 7 unrelated failures as before this work).
**Not done:** merge into feat/ghl-call-conversation-sync, Hetzner deploy + migration 0031, feed for the scheduled job (Ali's token endpoint), stage mapping, sub-account question, drain demo, deleting the 5 test contacts (Kes, filter tag ent-test-delete).

## 2026-11-04 (evening) — Explorer call queue MERGED and DEPLOYED to Hetzner
Merged feat/explorer-call-queue-tagging into feat/ghl-call-conversation-sync (commits 1cb2aaa + fix 9f06df7: unmapped stage / missing score must not strip existing tags). Before deploy: database dump /root/backups/pre-0031-20261104-1909.sql.gz (220 MB, gzip-tested). Migration 0031 ran cleanly; all services up. Server .env gained EXPLORER_QUEUE_FEED_PATH (test feed of the 5 fake contacts, execution/fixtures/explorer_queue_test_feed.json) and EXPLORER_QUEUE_STAGE_MAP (TEST mapping, not Ali's). Job switch `explorer_queue_tagging_enabled` = true in app_config. Server runs verified: dry run (would tag 5, wrote nothing), apply (5 tagged), second apply (0 new, 5 already); GHL read-back unchanged and correct; dashboard endpoint returns queue 5 / never called 5. Dashboard page /explorer-queue is live (not yet looked at in a browser).
**Revert / when Ali's feed arrives:** remove the two EXPLORER_QUEUE_* lines from the server .env (or point the feed path at the live feed class), set the real stage mapping, then `docker compose up -d`. To stop the job: set app_config explorer_queue_tagging_enabled = false. Tags on the 5 contacts are removed by deleting them in GHL (tag ent-test-delete).

## 2026-11-05 — Explorer call queue: exit-by-filter version DEPLOYED (commit 2fd5c49, migration 0032)
Rule change (Kes: leads are never deleted; the only way off Rose's list is her Smart List filter): the job no longer removes `ent-priority-call`. After a connected call it ADDS `ent-out-connected-call`; Rose applies `ent-out-not-interested` / `ent-out-enrolled` / `ent-out-wrong-number` (job records the reason) or `ent-out-callback` (stays on the list, connected call does not exit). Smart List filter: has `ent-priority-call` AND none of the four hiding `ent-out-` tags (list them individually; not `ent-out-callback`). Migration 0032 adds `exit_reason` and `callback_hold`. Dump before deploy: /root/backups/pre-0032-20261105-1542.sql.gz. Nightly job was found NOT scheduled on 11-05 (mangled startup function name); fixed in 598dae6 and confirmed running.
Live demo on the 5 fake contacts (local ledger for the fake calls): not-interested recorded, no-answer unchanged, callback + connected call stayed, connected call alone got the exit tag (priority tag kept), score 25->45 swapped the band tag, replay wrote nothing. Server run after deploy: 5 fetched, 0 tagged, 3 already, 1 left (not_interested). Note: fake_four carries the exit tag in GHL but the server has no call record for it (fake call was in the local ledger), so the dashboard shows it as still queued.
Open: tell Ali the wording change (adds an exit tag instead of removing the queue tag) and ask whether his feed can flag enrolled people; stage mapping; sub-accounts; who writes AI Summary; live feed; real dialer call test; Kes to update the Smart List filter and delete the 5 fake contacts at the end.

## 2026-11-05 (night) — Hetzner disk hygiene: 84% -> 17% used
Found 44 GB unused Docker build cache (pruned), 4 GB of 7 orphaned April website volumes (node_modules only, not database copies; removed), unrotated pgbouncer container log 1.8 GB. Deleted the old call CSV exports and 17 stray files from /opt/cora-recap-engine (4 SQL files archived in /root/backups/stray-sql-files-20261105.tgz). System journal (4 GB) deliberately kept. Fix for regrowth (commit e8d572d): every container's logs capped at 3 x 10 MB in docker-compose.yml; `scripts/server_disk_hygiene.sh` (build cache older than 7 days + dangling images) runs from root's crontab Sundays 03:00; documented in docs/deployment.md 3.5. Containers recreated to apply the limits (all 13 up, API and dashboard 200, database data intact, nightly explorer job still scheduled). The old pgbouncer log was gzipped to /root/backups/pgbouncer-container-log-20261105.gz first.
Open: `.env.save` (old copy of the secrets file, July) still on the server awaiting Kes's decision; no off-server backup of the database dumps (they live on the same disk).

## 2026-11-05 (late) — Container logs now go to the systemd journal (1 month retention target)
Reason: the capped json-file logs held only days for busy containers and were deleted on every redeploy. Commit e5fb39e: all compose services use the `journald` log driver (tag = container name). Host: `/etc/systemd/journald.conf.d/cora.conf` with `SystemMaxUse=8G` and `RateLimitIntervalSec=0` (journald restarted; no time-based retention, so older system logs are kept until the cap). Verified on Hetzner: all 13 containers on journald, API + dashboard 200, `journalctl CONTAINER_NAME=<name> --since "1 month ago"` returns entries, `docker logs` still works, a forced recreate of worker-ai kept its earlier entries. History starts 2026-11-05 18:00 UTC (older container logs were already gone), so a full month exists from about 2026-12-05. Measured write rate about 6 MB/day quiet; re-check the journal size in early December (`journalctl --disk-usage`).
Supersedes the json-file cap described in the 2026-11-05 (night) disk-hygiene entry; the weekly build-cache cron stays.

## 2026-11-05 — Explorer queue adjusted to Ali's answers (local, not yet committed/deployed)
- Column `ent_AI_Summary` renamed `ent_Why_Now` in GHL by Kes (same field id). Filled from the feed's `reasons` (joined with "; ") — no LLM.
- Stage map now Ali's buckets (default in settings): NOT_STARTED→`ent-stage-not-started`; NEW_EXPLORER/ACTIVATING→`ent-stage-started`; ACTIVE_LEARNER/ENGAGED_LEARNER/CONNECTED_TO_COMMUNITY→`ent-stage-doing-work`. Lookup is case-insensitive. CONVERTED never reaches us. Old 4 stage tags stay "managed" so they get swapped out.
- New rule: a tagged contact absent from a *complete* feed (non-empty and below the 200 cap) gets `ent-out-left-queue` (exit_reason `left_feed`); it overrides callback, a connected-call/outcome tag keeps its own reason. Rose's Smart List filter must now hide FIVE tags: not-interested, enrolled, wrong-number, connected-call, left-queue.
- Verified: explorer tests pass (+9 new); full suite 2187 pass, same 7 pre-existing unrelated failures. Ali's 20-row sample through the logic offline: 16 would be tagged (9 doing-work, 4 started, 3 not-started, all with why-now text), 3 skipped no link, 1 skipped other sub-account.
- Not done: deploy, live feed (Ali's blocker).

**Deployed 2026-11-05** (commit c130710, pushed to feat/ghl-call-conversation-sync, Hetzner rebuilt, no migration). The server `.env` carried an old test `EXPLORER_QUEUE_STAGE_MAP` that overrode the new default; that line was removed so the code default (Ali's buckets) applies. Nightly job still runs on the fake test feed.

## 2026-11-06 — Live feed reader + skipped-lead report (built locally, NOT committed/deployed)
- Ali's live feed is up (GET /api/v1/explorer-growth/outreach, view + limit only, Bearer `CORA_SERVICE_TOKEN` already on the server; fingerprint verified = matches Ali's). Pool > 200 and the cap is binding; paging is Ali's to build. Live payload has no name/email (18 fields incl. lead_id, ghl_url). Real unjoinable rate ~3.5% (193/200), two at the very top.
- Built: `LiveFeed` (explicit limit, only view+limit sent, retries on 5xx/network, 401/403/400 fail loudly, count must equal rows, token never logged); `build_feed` precedence — fixture path first (nightly stays on the test feed until go-live), else URL+token. New settings `explorer_queue_feed_url`, `cora_service_token`.
- Skipped-lead report: table `explorer_queue_skips` (migration 0033, additive) split `no_ghl_contact` / `wrong_subaccount`, written in dry runs too; run flag `feed_capped` (rows == limit); dashboard section "Leads we could not tag (report to Ali)".
- Verified: explorer tests 82 pass; full suite 2201 pass, same 7 pre-existing failures; tsc clean. Not run against the real feed yet.
- Decision: leave server `.env` mode 0644 (Kes: only Kes and Ali have access).
- Next: commit/deploy (migration 0033), then one-off DRY RUN against the live feed (reads GHL, writes nothing), send counts to Ali. Nightly job stays on the fixture until go-live.

**Deployed 2026-11-06** (commit 548f922, migration 0033 applied, all services up). **Live-feed DRY RUN** (one-off, reads only, nothing written to GHL; nightly job still on the fixture): feed returned 200 rows (= cap, so more exist). Would tag 135 new; 47 skipped because AI Campaign = Yes; 11 no GHL contact (null link; ranks 1, 4, 44, 46, 168, 170, 177, 180, 185, 190, 197); 7 wrong sub-account (all one other location); 0 failed. Stages: NOT_STARTED 105, ACTIVE_LEARNER 46, NEW_EXPLORER 41, ENGAGED_LEARNER 3, CONNECTED_TO_COMMUNITY 3, ACTIVATING 2. All 200 rows have why-now text; scores 7–54. Note: Ali said 193/200 carry a link; we see 189 (11 null). "already tagged 4" = the 4 fake contacts not in this feed. Counts to send Ali for same-night comparison.

## 2026-11-09 - Meaning check extended to employment claims and "free" (built, NOT yet deployed)
- Trigger: ghl_content_flag alert on a Conversation AI text that said "Colaberry does not guarantee job placement" (a disclaimer, flagged only because the phrase is on the word list; the lead's own "free" was never scanned).
- Change (Kes): the meaning check that already cleared retired-course hits now also reads employment and "free" hits (per-category rules). Cleared = no alert/email, record kept (content_ok with votes + reason). Kept flags show both results on the alert line. "Prepares you for AI roles" is not a claim.
- Files: app/core/content_audit.py, app/services/content_judge.py, delivery_sync.py, voice_audit.py, channel_health.py; tests/unit/test_meaning_check.py (new) plus 6 older tests updated (they encoded "employment/free never reach the judge"); spec/35.
- Checked: 216 related tests pass; full suite 2218 pass, 7 pre-existing unrelated failures. Real-model run on 12 representative messages: 0 mismatches (3 disclaimers cleared, 4 real claims kept, retired-course and "free" cases correct).
- Known gap: claims the word list never matches ("land a job", "hired") are invisible to both checks.
- Not done: commit, deploy (needs Kes's go); a page to browse content_ok records (query channel_events for now).

## 2026-11-10 - Staff call-back follow-up and unanswered lead emails (spec/50) - built, NOT deployed
- Built per Kes's decisions: failed-transfer calls and unanswered lead emails (30 business minutes) now get either a booked call-back reminder on the staff calendar (clear time + free slot) or one email to the staff member with lead details and a summary. Lead confirmation = GHL's own booking notification (has the Meet link). Both flags OFF by default (dry run ledger).
- GHL key: calendars.readonly / calendars/events.readonly / calendars/events.write now live (verified: calendars list OK, a real test booking was made and read back). `/users/` still 401 (not needed).
- Real-model check found the model cannot compute dates; design changed so the model copies day word + clock time and code resolves the date.
- Checked: 66 new tests pass; full suite 2284 pass, 7 pre-existing unrelated failures. Real-model run on 7 representative calls (including the actual 2026-11-09 call): correct.
- Not done: commit, deploy (migration 0034), dry-run review, enabling flags. Test appointment "TEST - Cora callback booking (Kes + Rose)" (Tue 2026-11-10 15:30 Central, id CsVdyLdeBGultXMhDbx4) must be cancelled by Kes.
- 2026-11-10 (later): added the shadow-week dashboard (`/callback-followups`: tiles + lead list with name, email, phone, staff needed, summary) and per-row Approve / Not genuine (approval re-checks the calendar slot). Ledger columns added to migration 0034 (still undeployed). 83 tests in `tests/unit/test_callback_followup.py`; full suite 2301 pass + the same 7 unrelated failures; `tsc` clean. Unanswered-email check throttled to every 30 minutes (`unanswered_email_check_minutes`). Unnamed support requests go to the support person on shift, else the next to start.

## 2026-11-10 (later) - Self-paced enrollment, orientation and Open House dates in every prompt (deployed)
- Source: Ali, Nov 10: no class start date; self-paced monthly batches; you start when you enroll. Orientation (enrolled students) = first Monday of the month after joining, 6:30-8:00 PM Central, plus a one-off Thu Nov 12. Open House (people exploring, NOT a class, NOT orientation) = Nov 19, Dec 3, Dec 17, 2026 (Kes, confirmed).
- Code: `app/core/orientation.py` computes the dates (ONE_OFF, OPEN_HOUSES, first Monday); placeholders {{NEXT_ORIENTATION}}, {{NEXT_OPEN_HOUSE}}, {{OPEN_HOUSE_LIST}}, {{ORIENTATION_LIST}} are rendered at send time (Central) for the cold/warm outbound prompts; the inbound push script renders them too. Dates roll forward by themselves; Open House falls back to "to be determined" after Dec 17. To add a date: edit ONE_OFF / OPEN_HOUSES.
- Wrong-date monitor: orientation dates are never flagged; the correction email has a self-paced version (used while no class start date is set). 61 of 71 flagged leads were corrected on Nov 10 with the OLD wording ("no class scheduled yet"); Kes decided not to send a second email.
- Live-class rule: "live classes" is NOT the Open House; outbound/inbound prompts say classes are self-paced and give no live class date. OPEN QUESTION for Ali: do enrolled students still have live Mon/Thu sessions? KB, GHL prompt and prompts still describe them until he answers.
- Hand-maintained (Kes pastes): Synthflow inbound prompt, AI receptionist prompt, GHL knowledge base, GHL Conversation AI prompt, GHL snippets. Their date lists are static as of Nov 10 - remove dates as they pass (Nov 12, Nov 19, Dec 3...).
- Open risks: Eventbrite RSVP link may be for Nov 19 only; Settings page holds one Open House date (wrong-date alert may flag Dec 3/17 after Nov 20).

## 2026-11-12 - Content audit: widened employment words + daily digest of cleared messages (Ali approved Nov 11) (DEPLOYED, commit 6fcf34b)
- Why: the word check only matched fixed phrases ("job placement"), so "we don't guarantee placement, but everyone gets hired" never reached the AI meaning check. Ali approved the widening and withdrew his exact-phrase allowlist idea.
- Code: audit word list now adds `placement, hire, hired, hiring, jobs, guarantee a job` (`content_audit.AUDIT_EXTRA_EMPLOYMENT_TERMS`, text/email audit only; bare "job" deliberately NOT included - a 7-day replay of 855 sent messages flagged 256 with it, 254 the sentence "balancing a full-time job"). They are judged under the employment rule. Switch off or change: app_config `audit_extra_employment_terms`. Cora's pre-send gate and the voice-call audit are NOT widened.
- Daily digest (`app/services/audit_digest.py`): from 8 AM Central, one email to `alert_email_to` + ali@colaberry.com listing everything the AI cleared the previous Central day (text, words, both reads, reason); a quiet day sends "nothing cleared". Ledger row `audit_digest:<date>`, retries 5x then tells Kes. Off: `audit_digest_enabled=false`; recipients: `audit_digest_to`. Cleared rows keep 700 chars of text (was 160); cleared voice calls show "text not stored".
- Ali's condition: watch the first two weeks (to ~Nov 26). Projected volume ~2 flags/week; the replay covered Cora's own sends for one quiet week, not staff or GHL sends. Tell Ali if real volume differs. First digest expected Nov 13 ~8 AM Central (covers Nov 12).
- Also shipped earlier, not yet logged here: Open House day-after reminder + missing-date alert + send-failure notices (spec/32); tagging scan retry once after 30 min, failed runs recorded, no duplicate daily chain on restart (duplicate Nov 11 job cancelled).
- Same day, alert c9afb670 (a staff/AI-sent GHL email said "job placement assistance is included ... connections with recruiters" and "scheduled cohorts with specific start dates"): the check worked (flagged, AI kept it flagged, alert in 2 min). Source is on the GHL side, not Cora. OPEN: Ali to decide whether recruiter connections is a real feature and what we may say; Kes to find the source in the GHL KB / Conversation AI; correction to the lead.
- Open with Ali: five hand-edited surfaces - proposal to state rules not dates (orientation first Monday; Open House 1st and 3rd Thursday) and one permanent RSVP short link. Not confirmed with Ali.
- Tests: new `test_audit_widened_terms.py`, `test_audit_digest.py`, extended `test_meaning_check.py`; full suite 2439 pass + the same 7 unrelated failures.

### 2026-11-12 (later) - Deployment status and what is next
- DEPLOYED: merged into `feat/ghl-call-conversation-sync` (6fcf34b), pushed, Hetzner rebuilt with `docker compose up -d --build`; 13 services up, no errors in the first minutes of logs.
- VERIFIED live (read-only, nothing sent): the six added words are active; "we don't guarantee placement, but everyone gets hired" now flags as ['placement', 'hired']; "fit around your full-time job" does not flag; the digest builds from real data (Nov 12 preview = 1 cleared message).
- NOT VERIFIED yet: the first real digest email (expected Nov 13 after 8 AM Central, for Nov 12, to Kes and Ali); how the new words behave on real staff / GHL sends; the voice-call audit is NOT widened (not replayed against call transcripts).
- Two-week watch (Ali's condition, to ~Nov 26): compare real digest volume with the projected ~2 flags a week and tell Ali.
- NEXT - "Part 2" (not started, nothing built): the five hand-edited surfaces (Synthflow inbound agent, AI receptionist, GHL knowledge base, GHL Conversation AI prompt, GHL snippets) should state RULES instead of dates: orientation = first Monday of the month, 6:30 to 8:00 PM Central; Open House = 1st and 3rd Thursday of every month (Nov 19, Dec 3, Dec 17 all fit). Outbound voice agents would compute the next Open House from the same rule, replacing the hard-coded `OPEN_HOUSES` list. One permanent RSVP short link (GHL Trigger Link or short address on our domain) redirecting to the current Eventbrite page, plus a GHL Custom Value for GHL templates; the Synthflow agents carry the short link as plain text.
- Part 2 consequences to build once Ali confirms: drop the fixed date list; reminder email fires after every Open House (twice a month); remove the "no clear Open House date" alert; the Settings "Next Open House date" becomes redundant.
- Part 2 blockers (questions to Ali): is "1st and 3rd Thursday" a real recurring commitment and at what time; who owns a cancellation or move; is Eventbrite one page per event or one page for the series; does our GHL plan support editable Trigger Links; do GHL's Conversation AI prompt / knowledge base resolve `{{custom_values...}}`. Ali's Nov 11 reply approved Part 1 only; I could not confirm he has seen Part 2.
- Still open from the Nov 12 alert (c9afb670): Ali decides whether "connections with recruiters" is a real feature and what we may say; Kes finds where the GHL email text came from (GHL knowledge base / Conversation AI / a staff or outside AI tool) and sends the lead a correction; resolve the alert.
- Left uncommitted on purpose: `execution/explorer_queue_bucket_check.py`, `tests/unit/test_explorer_queue_live_feed.py` (Explorer work, unrelated).

### 2026-11-12 (later still) - Part 2 plan SAVED (Ali answered Nov 12; nothing built yet)
Ali's answers: the five hand-edited surfaces carry NO dates (agreed). Open House cadence = 1st and 3rd Thursday, 6:30 PM Central (he checked all 25 Open Houses since Aug 2024: every one 6:30 PM Central). It is a NEW commitment: history is one a month, mostly the 3rd Thursday; Dec 2026 is the first month with two (Dec 3, Dec 17); November has only Nov 19.
- GO-LIVE RULE: the standing wording ("1st and 3rd Thursday, 6:30 PM Central") must NOT go live before Dec 1 (false in November). Either dated Dec 1, or behind a flag flipped that morning.
- JACKIE OWNS cancellations and moves, and re-pointing the RSVP link. Build two controls she can flip: (1) cancel/move switch: agents stop naming a date and say "join the next one" with the link; (2) re-point the permanent short link to the next Eventbrite event. Nothing may depend on someone being awake to maintain it.
- EVENTBRITE: one page PER EVENT (ids: Nov 19 2004289439668, Dec 3 2004289647289, Dec 17 2004289832844), so the short link is re-pointed twice a month unless Eventbrite recurring events can hold the series on one page (Kes checks, ~20 min). Keep the new title convention "Colaberry AI Systems Architect Accelerator Open House" with NO date in the title.
- BUILD (after Kes says go): the Dec-1 flag, Jackie's two controls, outbound agents compute the Open House from the 1st/3rd-Thursday rule (replaces `OPEN_HOUSES`), reminder email after every Open House, drop the "no clear date" alert and the Settings single-date dependence, tests, spec/32 update.
- KES ACTIONS: (1) Eventbrite recurring-event check; (2) confirm Dec 1 go-live approach with Ali; (3) hand-edit the five surfaces: Nov 20 (after Nov 19 passes: show Dec 3 and Dec 17 and set the Settings "Next Open House date" to the December date), then switch them to the standing wording on Dec 2 (Ali's earliest is Dec 1); (4) brief Jackie on her two controls; (5) confirm where she flips them (dashboard Settings suggested; a GHL Trigger Link needs her GHL access); (6) check GHL plan supports editable Trigger Links and whether Conversation AI / KB resolve `{{custom_values...}}`.
- Reminders set on Kes's calendar (calendar is Eastern): Nov 20 9:00 AM Eastern (set next Open House to Dec 3 everywhere) and Dec 2 9:00 AM Eastern (switch the five surfaces to the standing wording).
- DECISION (Kes, 2026-11-12): use option B for the RSVP link: ONE fixed link on our own domain (e.g. ourdomain/openhouse) goes into the GHL prompts, snippets, knowledge base, Synthflow agents and emails. Cora keeps a short list (Open House date + its Eventbrite link, added once by Jackie in the dashboard); a click redirects to the next Open House not yet past (proposed cutover 8 PM Central, not confirmed), skips a date Jackie cancels, and falls back to the Eventbrite organizer page when no event is available. Nobody re-points a link twice a month. NOT BUILT. Open inputs: which domain/short address; cutover time; Jackie's dashboard access.

### PART 2 TASK LIST BY DATE (saved 2026-11-12; nothing below is built unless marked)
**Any time before Nov 20 (no date dependency)**
- [ ] Ask Jackie for the permanent RSVP link (or what exists today) and her dashboard access; Kes checks Eventbrite recurring events (~20 min); Kes checks GHL plan supports editable Trigger Links / whether prompts resolve `{{custom_values...}}`.
- [ ] Choose the domain/short address for the fixed link (`ourdomain/openhouse`) and the cutover time (proposed 8 PM Central).
- [ ] CODE (needs Kes's "go"; can ship dark): Cora-hosted fixed link that redirects to the next not-yet-past Open House, a dashboard list for Jackie (date + Eventbrite link), a cancel switch per date, fallback to the Eventbrite organizer page; the Dec-1 flag for the standing wording; outbound agents compute the Open House from the 1st/3rd-Thursday rule; reminder after every Open House; remove the "no clear date" alert; tests; spec/32 update. The fixed link is date-independent, so it can be put in the five hand-edited surfaces as soon as it works.
**Nov 20, 9 AM Eastern (calendar reminder set; Cora also emails Kes + Jackie at 9 AM Central)**
- [ ] Settings: next Open House date = Dec 3, RSVP link = Dec 3 Eventbrite page (event 2004289647289) - or the fixed link if already built.
- [ ] Hand-edit the five surfaces (Synthflow inbound, AI receptionist, GHL KB, GHL Conversation AI prompt, GHL snippets): remove Nov 12 and Nov 19; show Dec 3 and Dec 17 (6:30 PM Central). Do NOT use the standing wording yet.
**Dec 1-2 (calendar reminder Dec 2, 9 AM Eastern; Ali: not before Dec 1)**
- [ ] Flip the Dec-1 flag (outbound agents + dashboard wording).
- [ ] Hand-edit the five surfaces to the standing wording: "Open Houses are held the 1st and 3rd Thursday of every month at 6:30 PM Central. Join the next one" + the fixed RSVP link. Orientation stays "first Monday, 6:30 to 8:00 PM Central".
- [ ] Check: Jackie's controls work; fixed link lands on the Dec 3 page; Dec 3 Open House is the next day.

## 2026-11-16 - wrong-date false alarm fixed and deployed
- Alert 8c87d3d8 (lead +16463777364) was a false positive: an Open House date (Nov 19, correct) after the word "classes" was read as a class start while none is scheduled. Cora wrote the email; GHL only delivered it.
- Fix (b1352e2, merged into feat/ghl-call-conversation-sync, Hetzner rebuilt): rule engine keeps such a date as an Open House date; AI judge prompt has no-class-scheduled examples; every judge verdict + reasons is logged (`date_judge: verdict=`).
- Verified live: the real email no longer flags in the production worker. Not verified: the AI judge replayed on it; check `docker compose logs | grep date_judge` after the next flagged message.
- Alert 8c87d3d8 still needs a Dismiss on the Wrong Dates page (do not send the correction).

## 2026-11-17 - callback alert read our own quoted email; fixed and deployed
- Incident: lead (cnc2435) replied "Stop" to the Open House invite. GHL's message LIST returns our quoted email as an inbound email's body, so Cora told Rose the lead wanted to attend (row 995c341e, approved on the dashboard, staff email sent).
- Fix (663db48 + ac206ef, merged into feat/ghl-call-conversation-sync, Hetzner rebuilt): reads the message itself, keeps only the lead's words, skips leads whose reply opens with a stop request or who texted STOP after. The staff email goes to the staff member only (CC to the alert address is opt-in: `callback_followup_cc_alert_address`). The shadow-week "waiting for approval" notice still goes to the alert address.
- Verified live: replaying the real message through the deployed code reads "Stop Best regards, Elijah Choy" and flags it as a stop request. The first deploy missed it (sign-off on the same line); ac206ef fixed that.
- Not done: Rose has not been told to ignore the old alert (Kes to tell her). The GHL list-body quirk may also affect other inbound-email readers (opt-out handling, content audit) - not checked.

## 2026-11-17 - support@colaberry.com copies to Ali set up in Zendesk (outside Cora)
- Finding: support@colaberry.com is active and runs on Zendesk (brand "Colaberry Careers"), not GHL. Kes's test email got auto-reply ticket 20336912.
- Ali's ask: see what comes into support@ and what goes out. Done in Zendesk by Kes: two email targets to ali@colaberry.com ("Ali copy", "Ali copy - replies") and two triggers in category "Copy Ali" ("Copy to Ali - incoming": ticket created; "Copy to Ali - replies sent": ticket updated + public comment + current user is an agent). A first version keyed on "assignee is current user" would have missed replies by other agents; replaced.
- Verified: test emails from both targets reached Kes's inbox with the right subjects ("Support ticket 20331986: ..." and "REPLY SENT - ticket 20331986: ..."). NOT verified: the end-to-end path with a real email and a real agent reply, and that both triggers show Active.
- Known gap: a student's own follow-up reply is not copied (only new tickets and agent replies). A third trigger can add it if Ali wants it.
- Draft email to Ali with the summary saved in Kes's Gmail (not confirmed sent).
- Config how-to: `docs/zendesk-support-copy-to-ali.md`.
- Also this session: wrote a note for Ali on the 75-second call spacing (why the Synthflow call-record webhook does not drop silently); the file is scratch only, not in the repo.

## 2026-11-18 - daily "who staff reached" push to Ali: built locally, OFF, not deployed
- Ali's endpoint is live (use `enterprise.colaberry.ai/api/v1/explorer-growth/contact-activity` with https; the URL in his first email was rewritten by his mailer to a tracker). Branch `feat/explorer-contact-activity-push`.
- Built: `app/services/explorer_contact_activity.py` (file builder + client), a pre-tagging step in `explorer_queue_sync`, `execution/explorer_contact_activity_push.py` (dry-run / `--send`), setting `explorer_contact_activity_url`, spec/49 addendum, 26 new tests (all pass). Full unit suite: 2485 pass, 7 fail - the same 7 fail on the untouched branch (admin routes, cadence cap, ghl task payload, inbound task), so not caused by this.
- Production sizing (read-only): all staff trailing 14 days = 482 connected calls / 370 contacts (superseded by the Rose-only decision below: 366 calls / 320 contacts).
- NOT done: not committed, not deployed, nothing sent to Ali, flag off, URL not in the server env. Next: Kes approves -> commit/merge -> Hetzner rebuild -> dry-run file -> one real file with Ali -> enable flag -> Ali turns tagging on.
- Decision (Kes, 2026-11-18): ROSE ONLY. Rows limited to Roselen's GHL user id via setting `explorer_contact_activity_rep_user_ids` (empty = all staff). Prod check: Rose = 366 connected calls / 320 contacts in 14 days; calls with no rep recorded (65) are excluded. 28 tests pass.
- Not changed: Ali's agent "Edu: Cory" is separate from Cora's; no Cora call-request endpoint is being built (Ali agreed).
- Draft reply to Ali saved in Kes's Gmail (unsent at time of writing): acknowledges the URL fix, states Rose only, first file = trailing 14 days, then daily; asks when he can watch the first real file. Nothing for Ali to build.
- Deploy order (nothing waits on Ali until step 4): 1) commit/merge/Hetzner rebuild with the push OFF (no behaviour change); 2) set `EXPLORER_CONTACT_ACTIVITY_URL` in the server env (never print the token); 3) dry-run file inspected by Kes; 4) with Ali watching, ONE real `--send`; Ali checks what it wrote; 5) switch `explorer_contact_activity_enabled` on; 6) Ali turns tagging on.
- Tests: 28 pass (new file); full suite not re-run after the Rose-only change.

## 2026-11-19 - FINDING: "connected call" includes voicemails; first real push to Ali is ON HOLD
- Deployed 2026-11-19 (commit 78cca0f) to Hetzner with the push OFF; URL set in server env, token present (non-empty check only). Nothing sent to Ali.
- Kes spotted that Rose's voicemail ("OH invite sent. LVM.") counted as contacted. Root cause: `call_connected` = status completed AND duration >= 20 s (staff_call_quality_jobs.py), so any call that reaches a voicemail and leaves a 20+ s message counts. Whisper transcripts have no speaker labels, so no phrase rule is reliable.
- Analysis (read-only; judge = gpt-4o-mini run in the worker container, labels only, nothing written): Rose, 15 days, 409 connected calls: 329 voicemail, 80 human. Of 330 contacts in the 14-day window only 59 had a real outbound conversation; 266 were voicemail only; 5 were inbound calls that reached Cora's AI (direction = inbound), not "Rose reached them". The earlier dry-run file (322 contacts) is WRONG for Ali and must not be sent. Both of Kes's examples labelled correctly (Happy Love = voicemail, Christina Myles = human).
- Related: the Explorer tagging drain (ent-out-connected-call / removing ent-priority-call after a "connected" call) uses the same flag, so it has the same flaw (still off in production).
- Proposed fix (needs Kes approval, schema change): store a per-call "answered by a human" result (judged once at scan time, outbound only), backfill the last 30 days, and have both the push and the tagging use it. Unclear/failure = not counted (a missed contact only means Rose may re-call someone; a wrongly counted voicemail hides a lead for 7 days).
- Files for Kes (Downloads, hold names/phones, delete after use): explorer_REAL_CONVERSATIONS.csv (Ali format, 59 rows), explorer_review_with_names_KES_ONLY.csv.
- 2026-11-19 later: Kes approved the permanent fix, INCLUDING tagging. BUILT on branch `feat/human-answered-call-judge` locally, NOT committed/deployed: migration 0035 (`answered_by_human`), `app/core/human_answer_judge.py`, scan hook, nightly judge step (judge -> push -> tag), push + tag drain both use `reached_conditions()`, `execution/backfill_human_answer.py` (dry run / `--apply`), spec/49 addendum, ~25 new/updated tests. Full unit suite: 2508 pass, same 7 pre-existing failures. Still not covered (flagged to Kes): callback follow-up closure and dashboard counts still use `call_connected`.

## 2026-11-19 (night) - voicemail fix + Explorer push DEPLOYED; first real file sent to Ali
Supersedes the "built locally / not deployed / ON HOLD" notes above (2026-11-18 and earlier 2026-11-19 sections).
- **Deployed to Hetzner** from feat/ghl-call-conversation-sync: commit 78cca0f (daily push to Ali, Rose only) and 71a9a15 (live-person judge). Migration 0035 ran (`staff_call_quality.answered_by_human`). All services up after rebuild. Server env has `EXPLORER_CONTACT_ACTIVITY_URL` (https://enterprise.colaberry.ai/api/v1/explorer-growth/contact-activity); token present (non-empty check only, never printed).
- **Decisions (Kes):** Rose only (her GHL user id, setting `explorer_contact_activity_rep_user_ids`, empty = all staff); "contacted" = a live person answered, voicemail does not count; fix to include the tagging.
- **Root cause found by Kes:** `call_connected` = completed AND >= 20 s, so a voicemail with a left message counted. Rose, 15 days: 409 connected calls, ~329 voicemail / 80 human. Old 322-row dry-run file was wrong and was never sent.
- **Fix:** `app/core/human_answer_judge.py` (gpt-4o-mini, `openai_model_human_answer`); judged at scan time (outbound only) and as the first step of the nightly `explorer_queue_sync` (judge -> push -> tag; failure never stops the job). Shared rule `reached_conditions()` = connected + outbound + live person; used by the push and the tag drain. Fail-safe: error -> NULL (retried, never counts), unclear -> false, inbound never counts. Backfill tool `execution/backfill_human_answer.py`: 798 calls (30 days) judged, 0 pending. Tests: full unit suite 2508 pass, same 7 pre-existing failures.
- **Verification by Kes:** new dry-run file = 59 contacts (not 322); both example leads correct (Happy Love voicemail excluded, Christina Myles included); spot-checked against GHL, "checks out". My earlier manual read of the transcripts overlapped 56 of 59.
- **FIRST REAL FILE SENT 2026-11-19 01:49 UTC** (trailing 14 days, Rose, live conversations): rows=59, batches=1, received 59, matched 28, unmatched 31, written 28, unchanged 0, rejected_future 0. Success time recorded (`explorer_contact_activity_last_success_at`). Unmatched is 53%, higher than expected: Ali says contacts outside his 1,080 Explorer profiles come back unmatched by design; the reason for the 31 is NOT yet confirmed (our tool prints counts only; his reply carries a sample of up to 100 ids).
- **Ali's rules confirmed (his 7:31 PM email):** row schema strict (only the two fields, anything extra = 400); empty rows array = 400, so we skip the post when there are zero rows (already how the code works); cap 2000 rows (we batch 500); writes are forward-only so a resend is safe; no need for him to watch the first send.
- **NOT done / state now:** daily push switch `explorer_contact_activity_enabled` is still OFF (deliberately held until Ali reads his side); Ali's tagging is still OFF. Reply draft to Ali (counts + live-person change + two questions) is in Kes's Gmail, unsent at time of writing.
- **Next:** (1) Kes sends the draft; (2) Ali reads the 31 unmatched and confirms the 28 written; (3) switch the daily push on; (4) Ali turns tagging on (first run roughly 119 leads before the voicemail correction - expect it to change); (5) Rose's Smart List filter confirmation before the first tagging run.
- **Kes decided to do afterwards (same voicemail flaw, still live):** callback follow-up (closes a callback obligation after the first "connected" call, `callback_followup.py`) and dashboard "connected" counts. Not changed.
- **Housekeeping:** delete the Downloads CSVs holding names/phones (explorer_v2_with_names_KES_ONLY.csv and the older review files). Server holds /tmp/explorer_dryrun*.csv (contact ids only).

## 2026-11-19 (late) - Zendesk copies confirmed working by Ali; one rename pending
- Ali confirmed both kinds of copy arrive (3 incoming, 2 REPLY SENT, ticket numbers match, incl. Kes's own test 20336914). Removed from the "not yet confirmed" list; `docs/zendesk-support-copy-to-ali.md` updated.
- His one request: rename the Zendesk sender "Colaberry Careers" to "Colaberry Support" (support@ carries job applications and general inquiries). Zendesk admin change by Kes, NOT done yet. Nothing in the repo or Cora depends on the name.
- UPDATE 2026-11-19: Kes renamed the Zendesk sender to "Colaberry Support" and confirmed it worked. `docs/zendesk-support-copy-to-ali.md` marked done. Reply to Ali's 3:09 PM EST email (support@ copies confirmed) drafted in Kes's Gmail.
- Also confirmed from Gmail: Kes SENT the Explorer correction reply (00:00 UTC) and the "first file sent: 59 rows, 28 matched" email (01:59 UTC) to Ali on 2026-11-19. Awaiting Ali's read of the 31 unmatched.
- 2026-11-19: Kes wants Ali to also receive lead/student replies. Trigger C + a third email target ("Ali copy - follow-ups") specified in `docs/zendesk-support-copy-to-ali.md`; Kes CREATED it 2026-11-19 ("Done"). Ali's reply draft (unsent, in Kes's Gmail) tells him what was added and what to verify himself. Not yet confirmed by Ali.

## 2026-11-19 (late) - Ali verified the first file; daily window widened to 8 days
- Ali's reply: logs agree (59/28/31/28, 120 ms); the 28 are genuine (weekday pattern, none future/out of window); only 7 of the 28 fall inside his 7-day suppression so the first file removed 7 people from the pool, the rest is correct history; base rate says 31 unmatched is normal (8,297 leads with a GHL id, only ~807 reach an Explorer profile; pool now 1,137 profiles). He said do NOT hold the daily switch for him. He asked for the 31 unmatched ids (we only had counts).
- His flagged gap: a contact unmatched today who joins the Explorer list later never gets the earlier call time. Kes decided: build the 8-day trailing window (no need to ask Ali). Built on branch feat/explorer-push-8day-window: daily window = trailing 8 days (first push 14, post-outage reaches back to last success, cap 14); `--days N` override; `--send` prints unmatched ids. 34 tests pass in the push test file.
- Kes noted a product question for later (Ali's rule): should a fresh Explorer sign-up right after Rose's call reset the 7-day suppression? Not asked of Ali per Kes.
- Daily switch `explorer_contact_activity_enabled` still OFF pending Kes's go after the resend.

## 2026-11-19 (evening) - 8-day window deployed, resend done, DAILY PUSH SWITCHED ON
- 8-day trailing window deployed to Hetzner (commit b9c26ec). Resent the 14-day file as a repeat: received 59, matched 28, unmatched 31, written 0, unchanged 28 (confirms Ali's forward-only repeat-safe behavior). The 31 unmatched GHL ids were captured (tool now prints them) and saved for Kes to give Ali; reply draft to Ali (ids + 8-day window + switch-on) is in Kes's Gmail, unsent at time of writing.
- **`explorer_contact_activity_enabled` = TRUE (set 2026-11-19 ~16:55 UTC, by Kes's approval).** Next `explorer_queue_sync` run: 2026-11-20 12:37 UTC (6:37 AM CT); it judges new calls, pushes the trailing 8 days, then runs tagging only if `explorer_queue_tagging_enabled` is on (it is OFF). A failed push skips tagging and raises `explorer_contact_activity_failed`.
- Tagging in GHL remains OFF on our side; before turning it on: Rose's Smart List filter confirmation, and tell Ali the day before.
- To verify the first nightly run: worker log line "explorer_contact_activity: pushed rows=...", `explorer_contact_activity_last_success_at` advanced past 2026-11-20 12:37 UTC, no `explorer_contact_activity_failed` exception on the dashboard.
- CORRECTION 2026-11-19 (checked in production): earlier notes saying "tagging is OFF on our side" were wrong. `explorer_queue_tagging_enabled` is TRUE in app_config and the nightly job has run daily (21 runs, last 2026-11-19 12:37 UTC), but it reads a fixture file (`EXPLORER_QUEUE_FEED_PATH` = execution/fixtures/explorer_queue_test_feed.json, 5 test contacts in Cora's location; `explorer_queue_feed_url` unset), so no real lead has been tagged. REAL go-live = unset the feed path and set the live feed URL (Ali's feed, Bearer CORA_SERVICE_TOKEN) AFTER Rose's Smart List exists. Until then Rose has no tag-driven list. Reply draft to Ali corrected to say this.
- Rose's Smart List filter (spec/49 decision 11): has `ent-priority-call` AND has none of the `ent-out-` tags; sort by custom field Score (contact.score) high to low; optional filter on `ent-stage-*`. She applies `ent-out-not-interested` / `ent-out-enrolled` / `ent-out-wrong-number` / `ent-out-callback` by hand; the job adds `ent-out-connected-call` overnight after a live conversation (voicemail/no-answer keep the contact on the list).

## 2026-11-19 (afternoon) - Rose's GHL Smart List created
- Kes created the saved Smart List "Explorer call queue (Rose)" in Cora's sub-account (ttBtJmxoLwjf18lIvvVD) and shared it with Rose only. Filter: Tag is `ent-priority-call` AND Tag is not any of `ent-out-callback`, `ent-out-connected-call`, `ent-out-not-interested`, `ent-out-enrolled`, `ent-out-wrong-number` (the last two tags created in GHL Settings first). Sorted by Score high to low; columns Tags and Score shown. Currently shows only the test contacts (2 of the 5 Fake_* contacts); real feed not connected yet. NOT yet verified: that "Is not" with several tags excludes a contact carrying any one of them (Kes was to test by tagging a Fake contact).
- Open question to Ali (in unsent draft): share the list with Taiwo too? If Taiwo calls from it, the push's rep filter (`explorer_contact_activity_rep_user_ids`, Rose only) needs Taiwo's GHL user id added (`93bhNRgb5pzSoHmaSimH`) so Taiwo's live conversations also suppress.
- Go-live plan: Ali says when his live feed is ready -> dry run against the live feed (no GHL writes; counts + tags) -> Kes approves -> unset EXPLORER_QUEUE_FEED_PATH and set the live feed URL -> next nightly run (6:37 AM CT) tags real leads. Ali gets a day's notice.

## 2026-11-20 - Course renamed to "Forward Deployed AI Engineer Accelerator"; Open House Dec 3 link
- Kes: the course is now "Forward Deployed AI Engineer Accelerator" (was "AI Systems Architect Accelerator"). Replaced everywhere in the repo except this history file: offer default name (`app/core/offer.py`), message-generator brand block, call-scoring prompt, student-summary prompt, content-judge example, specs 32/37/38, knowledge base, GHL Conversation AI prompt, three Synthflow prompts, sales/support scripts, and test fixtures. 675 related unit tests pass (full suite not re-run; 7 unrelated failures were already present).
- Production `app_config` has NO `offer_name` override, so the code default takes effect on deploy.
- Open House: production Settings already held Dec 3, 2026 and the new Eventbrite link (event 2004289647289). Replaced the stale Nov 19 link/date in the Synthflow prompts, knowledge base and GHL prompt docs. Dates in Synthflow prompts render from `app/core/orientation.py` (already lists Dec 3 and Dec 17).
- Kes still pastes the updated text into: Synthflow cold, warm and inbound agents, GHL Conversation AI prompt, GHL knowledge base; and searches GHL snippets/workflows/templates/reminders for the old name.
- DONE 2026-11-20 (deployed 5ad0eaa): "ai systems architect" added to the default forbidden terms in `app/core/offer.py` (retired name, per `directives/runbooks/course-change.md`); verified live in a worker. Test added. Repo copy of the GHL Conversation AI prompt now says the Open House RSVP link goes by email only (Kes pastes the matching section into GHL).
- Outcomes plan: Ali replied he can send account-created dates for all 8,317 shared contacts; the paid date exists only on his side. Draft sent to Ali asking for one CSV (ghl_contact_id, explorer_account_created_at, ai_course_first_paid_at, paid_course_name, optional lead_created_at). A separate Cora outcomes table is proposed, NOT built, awaiting Kes's approval.

## 2026-11-20 (afternoon) - Open House rolls forward; monitor judges by send day; staff wording
- Ali's email "one setting to fix": date was already set to Dec 3 at 7:57 AM CT (before his email). The 32 wrong-date alerts at 7:58 were FALSE: all were emails sent Nov 19 naming Nov 19 (correct when sent), flagged because the monitor judged the last 24 h of messages against the current setting (it protected only messages sent before a date was CLEARED, not before it was CHANGED). 13 got an unneeded correction email, 19 dismissed. Nov 20 12:00:52 AM clear -> 9 AM first message: no lead got the no-date wording.
- Built (spec/32 addendum): Open House dates generated from the 1st/3rd Thursday rule, 6:30 PM CT, Dec 2026 through 2027 (`app/core/orientation.py`); `expire_past_dates` rolls `next_open_house_date` to the next date and clears `live_open_house_link`; roll email to Kes, Ali, Jackie (`open_house_date_rolled`); date-without-link prompt wording ("RSVP link will be sent"); monitor `_open_house_expectation`; staff "date cleared" email says $0 not "free" (deployed earlier, 5cdc605).
- Tests: 2523 pass, same 7 unrelated failures. DB-backed roll tests in test_date_expiry.py are skipped without WRONG_DATE_TEST_DATABASE_URL, so the roll was verified on the server in a rolled-back transaction after deploy (see below).
- Open: Eventbrite API token request to Ali (list org events -> next event's link); Eventbrite recurring "event schedule" as an alternative; after-6:30-PM rule NOT added.

## 2026-11-20 (evening) - Ali: feed ready, Taiwo yes, 31 unmatched explained, first nightly push verified; live-feed dry run done
- **Ali's email (5:15 PM):** (1) Live feed is ready: 200 OK, 189 people in `reach_out`, first-page snapshot moves with the population (205 yesterday), so the stable check is the unjoinable share (13 of 189, steady across two days; if it jumps, linkage broke upstream and it is Ali's to fix). Token provisioned, no token or wrong token = 401. (2) **Yes to Taiwo, as ONE change:** share the Smart List with him AND add his conversations to the daily push (a manager who picks up the phone would otherwise leave people unsuppressed and get them emailed as if nobody called; leaving him out fails silently). (3) The 31 unmatched ids are not faults: no record of them anywhere in Ali's database (control id found, the 31 in no table; case/space variants and duplicate-lead cases ruled out). Middle group (known leads that are not Explorer learners) was empty: Rose's file had 28 learners and 31 strangers, so once the Smart List goes live her queue becomes a different population than today's. (4) This morning's push ran correctly at 6:37:48 CT, advanced one profile, the re-push of the other 28 moved nothing (forward-only rule works on real traffic); Ali now holds 29 call timestamps.
- **Verified on our side (not just claimed):** `explorer_contact_activity_last_success_at` = 2026-11-20T12:37:47Z (= 6:37:47 AM CT) and zero `explorer_contact_activity_failed` exceptions today. Matches Ali.
- **Dry run against the LIVE feed (read-only, no GHL writes, no DB writes), `execution.explorer_queue_bucket_check`, feed URL `https://enterprise.colaberry.ai/api/v1/explorer-growth/outreach` (host is .ai, not .com; passed as a one-off env var, `EXPLORER_QUEUE_FEED_URL` is still NOT set on the server):** pulled 190 | would tag 123 | skip 13 no GHL link (matches Ali's 13) | skip 42 AI Campaign = Yes | skip 12 contact in a different GHL sub-account | unreadable 0. Ali's email did not mention the 42 or the 12: report both to him. The full cycle dry run (also computes already-tagged / would-untag) has NOT been run yet.
- **Open decision (Kes), Ali's question:** Rose's Smart List excludes `ent-out-connected-call`, so a person she reaches leaves her queue for good, while Ali's email suppression reopens after 7 days. Two policies nobody chose together. Ali will not change his side without Kes's answer. Not yet answered or sent to Ali.
- **Taiwo, pending Kes:** add his GHL user id (`93bhNRgb5pzSoHmaSimH`, from an earlier lookup, re-verify before use) to `EXPLORER_CONTACT_ACTIVITY_REP_USER_IDS` in the server `.env` (currently Rose only; needs a worker restart, no rebuild) at the same time Kes shares the Smart List with him. Not done yet.
- **Go-live still needs:** Rose confirms the Smart List; full cycle dry run on the live feed; Kes's go; unset `EXPLORER_QUEUE_FEED_PATH` and set `EXPLORER_QUEUE_FEED_URL`; tell Ali a day before. 4 sub-points to check first: the 12 wrong-sub-account and 42 AI-Campaign skips look right to Ali; that the Smart List's "Is not" multi-tag filter works.
- **DECISION 2026-11-20 (Kes):** call policy = KEEP AS IS. One live conversation per person from Rose's list (callback tag brings someone back); Ali's 7-day email suppression unchanged; Ali asked not to change his side. **Evaluate 2-3 weeks after the real list goes live:** compare account creation after call / after email only / after both; if people need a second call, propose repeat-call re-entry with a cap and exclusions (no account yet; no not-interested / wrong-number / do-not-call / enrolled tags; no callback pending; max live conversations per person). Reply to Ali drafted (threaded in his "feed is ready" email), not yet sent. Taiwo change still pending Kes sharing the Smart List.
- **FULL CYCLE DRY RUN on the LIVE feed, 2026-11-20 6:55 PM CT (Kes "go"):** `run_explorer_queue_cycle(mode="dry")` with an explicit `LiveFeed` (feed URL still not set on the server), ledger run a8d03edf (dry_run = true, no GHL writes): fetched 190 | would tag 123 | would untag 4 | skipped no GHL link 13 | skipped AI Campaign = Yes 42 | skipped no access (other sub-account) 12 | status completed. The 4 "untag" are the 4 still-active test contacts from the fixture era (5 test contacts in `explorer_queue_contacts`, 1 drained); they are not in the live feed, so the first real run would remove their tags. Nightly runs on 11-18, 11-19, 11-20 were all 5-row fixture runs, tagging 0.
- **Taiwo added (Kes, 2026-11-20), built locally, NOT committed/deployed:** default of `explorer_contact_activity_rep_user_ids` is now Rose `0swBv9tBNeXeYXPYFBSx` + Taiwo `93bhNRgb5pzSoHmaSimH` (id confirmed in repo specs/code as Taiwo Oludimimu; production calls table shows 849 calls, 651 connected, 29 judged live-person in the last 30 days). The server `.env` has no override, so a deploy applies it. Analysis (campaign effect) will include Taiwo's calls as well as Rose's. The Smart List is shared with Taiwo once the build is complete (Kes).
- **Taiwo DEPLOYED 2026-11-20 (commit 1df6b0d, Hetzner rebuilt):** push now covers 2 rep ids (Rose + Taiwo). Dry-run file for the 8-day window (nothing sent): 23 rows. The next nightly push (2026-11-21 12:37 UTC = 6:37 AM CT) is the first to include Taiwo. Smart List still to be shared with Taiwo by Kes when the build is complete; Ali is told by the drafted reply.

## 2026-11-20 (night, ~9:20 PM CT) - REAL TAGGING SWITCHED ON for the live feed (Kes: "I need this started tonight")
- On Hetzner: `EXPLORER_QUEUE_FEED_PATH` removed from `.env` (old line kept in `/opt/cora-recap-engine/.env.bak.pre-live-feed`, mode 600), `EXPLORER_QUEUE_FEED_URL=https://enterprise.colaberry.ai/api/v1/explorer-growth/outreach` added, `worker-quality` recreated (no rebuild). `build_feed` now returns `LiveFeed` (verified in the container). Flags: `explorer_queue_tagging_enabled` true, `ghl_writes_enabled` true.
- First real run: the nightly `explorer_queue_sync` at 2026-11-21 12:37 UTC (6:37 AM CT). Expected (from the full dry run): ~123 contacts tagged, ~4 test contacts untagged, 13 / 42 / 12 skipped. Kes waived the "Rose confirms the Smart List" and "day's notice to Ali" gates (Ali's reply draft was still unsent at switch time; Kes to send it). The Smart List Rose sees tomorrow will hold the newly tagged people.
- **To verify after the run:** run ledger row (dry_run = false, tagged ~123), `explorer_queue_skips`, one or two contacts in GHL carry `ent-priority-call` + stage/score tags and a Score, and the nightly push line still completes.
- **To switch OFF (rollback):** in `.env` restore the old FEED_PATH line from the backup and delete the FEED_URL line, then `docker compose up -d worker-quality`; or set `explorer_queue_tagging_enabled` false in app_config (stops writes at once). Tags already written stay until removed by hand or by a later run.

## 2026-11-21 (later) - first real Explorer run checked; feed now read in pages

- First real tagging run (6:38-6:41 AM CT): fetched 187, tagged 120, untagged 4 (old test contacts), skipped 13 no GHL link / 43 AI campaign / 11 other sub-account, 0 failed, push succeeded. Ali's side matched (13 no-link, 2 profiles advanced, 31 call timestamps).
- Ali: `limit` 200 is a PAGE SIZE, not a daily limit; the pool was 205 on 2026-11-19. Old code read one page only (people past 200 never tagged; the exits-off guard already protected against wrongly removing people when exactly 200 came back).
- Fix: `LiveFeed.fetch` reads pages with `offset` until offset + count reaches `total` (probed read-only on the live feed first: offset/total/snapshot supported), de-duplicates, continuous ranks, `complete=False` on page cap (10) / early empty page / rows short of total. `explorer_queue_runs.feed_capped` now means "read incomplete". 8 new tests; spec 49 addendum.
- Verify on the 2026-11-22 6:37 AM CT run: rows_fetched equals Ali's total, feed_capped false.

## 2026-11-21 (night) - Explorer call exclusion built (branch feat/explorer-call-exclusion, NOT merged/deployed)

- Finding: all 100 checkable people on Rose's list were dialed by Cora's AI (219 calls, 3 reached), first call usually within hours of sign-up, because GHL's Contact Created workflow sends every new lead with a phone to the New Lead campaign. Also: the two cold-lead tag workflows swap people every 45 days (re-calls), and the "ai cold leads ii" webhook sends `phone_number` while Cora reads only `phone` (unverified in GHL).
- Built (spec/51): `check_is_explorer` guard at `enter_campaign` and at dial time; refuses contacts tagged `ai explorer` (settings `explorer_call_exclusion_tags`, switch `explorer_call_exclusion_enabled`). Full suite 2545 passed, same 7 unrelated failures as before.
- Open: Ali has not said whether `ai explorer` is on the contact at creation or added after enrollment (draft question to Ali); 29 scheduled New Lead calls (14 Ali-pool no-account, 15 outside) left to run; GHL workflow branch to skip `ai explorer` is Kes's to do.

- 2026-11-21 (night): merged into feat/ghl-call-conversation-sync (2c71754), pushed, Hetzner redeployed. Live check (read-only): guard on, tag "ai explorer"; 9 of 10 sampled Rose-list contacts refused (the 1 allowed lacks the tag), 5 of 5 untagged controls allowed. Not yet seen on a real new sign-up.

## 2026-11-21 (late) - Does Cora's calling lead to bookings / Explorer accounts? Analysis, and Explorer call exclusion status

**Question (Ali):** do we need the current level of Synthflow calling? Outcome measures, per Kes: booking, and Explorer account creation (not enrollment: there is no enrollment date anywhere, see below). Staff (Rose/Taiwo) calls are a separate topic and are NOT part of the Cora question.

**Data and method (all read-only):** Cora AI outbound calls (ColdLead/NewLead agents) matched to GHL contacts by last 10 digits of the phone (covers roughly 9,000 of the 11,000 people dialed); Ali's file (8,333 contacts: `ghl_contact_id`, `explorer_account_created_at`, `lead_created_at`); GHL tags read across all 16,853 contacts in the main sub-account.

**Findings**
- Volume since July 2025: about 62,948 AI outbound calls, 37,878 minutes (630 hours), 10,958 people; 1,452 ever had a real conversation (completed, 60s+); 86 bookings ever.
- Bookings are only recorded from April 2026 (0 in every earlier month; 77 since 1 Sep). Dividing recent bookings by all-time calls hides the drop-off, so rates must use the period where bookings are recorded.
- New AI class era (calls from 23 Aug 2026; date split is an ASSUMPTION, calls carry no course label): 22,953 calls, 13,261 min, 77 first bookings (0.34%). By attempt number: 1st 1.38% (42 min/booking), 2nd-3rd 0.60% (94), 4th-6th 0.34% (156), 7th+ 0.13% (464). Attempts 7+ are 62% of recent calls and 23% of bookings.
- Data Analytics era (10 Apr-22 Aug 2026): 20,116 calls, 9 bookings; too thin to read. The DA class is closed.
- Recommendation (sent to Kes, in draft to Ali): cap attempts at 6 per person; keep a random 20% on the current schedule for 4-6 weeks; judge on bookings first, account creation for Explorer people from Ali's weekly file; the Synthflow price per minute is not in our records, so no dollar figure yet.
- Account creation since 19 Oct 2026 (the week Explorer sign-ups jumped to 204), excluding people who already had an account at Cora's first call (206 excluded): Cora-called 2,758 people, 7 made an account within 14 days (0.3%). Explorer-tagged and called: 4 of 58 (6.9%); Explorer-tagged and never called: 3 of 286 (1.0%) (Fisher p about 0.02, but 7 accounts in all and the never-called group is not random). Bookings among the 2,758: 15 (0.5%); New Lead 4 of 81, Cold Lead 11 of 2,677; none of the 15 made an account afterwards.
- The 100 checkable people on Rose's first list were ALL dialed by Cora's AI (219 calls, median 1, max 5; 3 reached). For the 87 with a known account date, the first Cora call came AFTER the account in 86 (0-11 hours later): Cora's calls follow sign-up, they did not create the account.
- Ali's file: 704 of 820 accounts were created the same day as the lead. `explorer_account_created_at` means "enrollment record first created", not a separate account; no payment data (29 paid learners, dropped on purpose).
- Enrollment cannot be measured: GHL "Enrollment Date" is empty on all 16,853 contacts; `staff_call_quality.ghl_enrollment_date` empty on all 15,451 rows; tags carry no date. 1.7% of AI-dialed people carry an enrolled tag (3 of the 86 who booked). Called-vs-never-called enrollment rates (2.4% vs 19.3%) are selection effects (calls go to people who have not enrolled), not evidence either way.
- Staff calls (for reference only): 448 people in Ali's pool; 371 of the 384 with an account had it before the first staff call.

**GHL-side facts learned (workflows are not in this repo)**
- "Contact Created" workflow: lead + phone -> sets AI Campaign = Yes, Name New_Lead, logs to a Google Sheet, POSTs to `/v1/webhooks/leads/new_lead`. This is how every new sign-up reached Cora's New Lead calls.
- "ai cold leads" and "ai cold leads ii" tag workflows swap people every 45 days and re-send them to the cold_lead webhook each time (likely source of the very high attempt counts; unproven). The "ii" workflow is described as sending `phone_number`, but `call_intake.py` reads only `phone` (unverified in GHL).
- The pasted description of one workflow contained the webhook secret in plain text (it is now in the session transcript). Not rotated; Kes to decide.
- Cora pause switches: `outbound_campaigns_paused` (all campaigns, holds scheduled calls) and `cold_lead_campaign_paused`; there is no new-lead-only switch.
- `ai explorer` tag: on 110 of Rose's 120 contacts; source "api v1" on 117. Whether Ali's system applies it at creation or later is asked in a draft to Ali (answer pending).

**Explorer call exclusion (spec/51) - status:** merged and deployed (2c71754). Cora's AI campaigns refuse any contact tagged `ai explorer`, at campaign entry and again just before dialing (cancels the job). Fails open if GHL is down; switch `explorer_call_exclusion_enabled`; tags `explorer_call_exclusion_tags`. Live check: 9 of 10 sampled Rose-list contacts refused, 5 of 5 untagged controls allowed. Full suite 2545 passed, same 7 unrelated failures. Not yet seen on a real new sign-up. Limits: 10 of 120 on Rose's list lack the tag; two extra GHL reads per dial; the 29 already-scheduled New Lead calls (14 in Ali's pool with no account, 15 outside it, none on Rose's list) were left to run; GHL still marks new Explorer contacts AI Campaign = Yes, which keeps them off Rose's list until the GHL branch is added.

**Open / next**
1. Kes to send the drafts to Ali (tables and cap-at-6 recommendation; the `ai explorer` timing question was sent).
2. Kes: in GHL's Contact Created workflow add a first branch "tag includes ai explorer -> no actions"; check the `phone_number` vs `phone` field on the "ai cold leads ii" webhook; decide on rotating the webhook secret.
3. Verify the exclusion on the first real new sign-up (tagged contact skipped, untagged contact called); verify the 2026-11-22 6:37 AM CT run (rows read equals Ali's total, feed_capped false).
4. Get the Synthflow price per minute to turn the cap-at-6 saving into dollars.
5. Not built: a Cora outcomes table; a random call/no-call test on pre-account Explorer leads (Kes/Ali decision); recording enrollment dates going forward (tag-add timestamp capture).

## 2026-11-21 (late) - GHL outbound lead workflows documented

The three GHL workflows that feed Cora's AI calls (Contact Created -> New Lead; tag "ai cold leads" -> Cold Lead; tag "ai cold leads ii" -> Cold Lead) are now written up step by step in `directives/spec/52_ghl_outbound_lead_workflows.md` (triggers, branches, field updates, Google Sheet rows, waits and send windows, drip sizes, webhook URLs and body keys, the 45-day tag swap, settings). It is a copy of GHL's own description pasted by Kes, not checked in the GHL editor; update it when the workflows change. The webhook secret is deliberately not recorded (it was exposed in the pasted text; rotating it is advisable). Key points: workflow 1 sends every new lead with a phone to New Lead at creation; the two cold-lead workflows swap the tag every 45 days, re-sending people each time; workflow 3 reportedly sends `phone_number` while Cora reads only `phone` (unverified); no GHL-side Explorer guard yet.

## 2026-11-21 (late) - Shared outbound voice agent: Ali confirmed, test plan written

Ali confirmed Kes's proposal (2026-11-20, 5:14 PM) and approved steps 2 and 3: Kes creates the four contact fields (`call_purpose`, `call_organization`, `call_script`, `call_facts`), the new Voice AI agent and a workflow pinned to ONE test contact, then makes one real test call. Ali added two checks: the wrong-person path must share nothing from the facts, and voicemail must leave only the short message. Ali corrected that the GHL_WRITE_MODE shadow switches exist only in Kes's interview-notification app; his side builds everything from scratch and his agents hold anything composed for a real person until a person approves it (pending call, not an instant call). Two questions from Ali, answers pending Kes: who builds the content scan (suggested: his side) and whether the confirmation question wording changes (no). Plan with checklist, owners, constraints and rollback: `directives/spec/53_shared_voice_agent_test_plan.md`. Not built; nothing placed or changed in GHL yet. Needs: a test contact and a time inside 8 AM to 8 PM.

- 2026-11-22: Ali answered the tag-timing question: his sign-up code creates the GHL contact with NO tags (src-/brand- tags follow as separate requests), his tag builder cannot write "ai explorer", and our nightly job does not write it either (verified: it writes only ent- tags); something in GHL applies it (432 of the latest 600 contacts; 2 of 14 contacts created since 20 Nov). The guard leaked: 5 of 19 people called since midnight UTC carry the tag now; it cancelled 1 call in 14 hours. Fix asked of Ali (draft reply): one fixed hyphenated tag `ai-explorer` in his contact-create call. Cora side: exclusion list now "ai explorer,ai-explorer" (39d7974, deployed; no effect until Ali ships the tag). Kes adds an ai-explorer path to the GHL Contact Created workflow. Ali also noted: the reach-out feed drops people with null or older-than-14-day activity, so Rose's list never includes sign-ups who never log in.

## 2026-11-22 - Second real Explorer run checked; paging fix confirmed on live data

- Run at 6:41 AM CT (real, not dry): read 175 people (Ali's total was 177 when rechecked later; one page, so the multi-page path is still untested on real data), feed_capped false, 0 failed. Rose's list: 3 newly tagged, 1 already tagged, 13 removed (all exit reason left_feed), 110 open now (120 the day before). Skipped: 11 no GHL link, 43 AI campaign, 11 other sub-account. The nightly push to Ali succeeded (explorer_contact_activity_last_success_at 12:41:36 UTC).
- Not checked: that Taiwo's calls are in the push (only that it succeeded); why the 13 left Ali's feed; tags on the 3 new contacts in GHL.
- Verify still open: the first night the list passes 200 should show rows read above 200 with feed_capped false.

## 2026-11-22 - Outbound attempt cap built (branch feat/outbound-attempt-cap, NOT merged/deployed)

Decision (Kes, after Ali agreed the current level of calling is not needed): cap Cora's AI outbound attempts at 6 per person, counted over lifetime (the basis of the analysis), with an AI-class guarantee (anyone with fewer than 3 attempts since 2026-08-23 may still be called) and a 10% uncapped holdout (hash of the phone number) as the comparison group. Built as spec/54: `app/core/attempt_cap.py`, checks in `enter_campaign` (stops the 45-day cold-lead re-sends) and at dial time in `launch_outbound_call_job` (cancels the job, no alert); five settings, fails open. Read-only preview on 2026-11-22 data: 2,879 people blocked (before holdout), 1,833 allowed by the guarantee, 110 of 185 scheduled calls would be cancelled. Tests: attempt cap 19 new, plus campaign and dial-time cases; affected files 111 passed. Why 23 Aug: first appearance of the AI class in call prompts (not verified as the exact switch date). To read after 4 to 6 weeks: bookings (and Explorer account creation) for capped vs holdout. Reply to Ali (thanks, cap set at 6, weekly file and cohort yes) not yet drafted.
- Callback exemption (spec/54 addition): a call the LEAD asked for (callback_request, callback_with_time, transfer_requested; same set as the daily-cap exemption in call_policy) is never stopped by the attempt cap. Found while answering "what stops calls once the cap is reached": callbacks are scheduled as launch_outbound_call jobs and would otherwise have been cancelled.
- Holdout kept at 10% (Kes did not ask for 0%). Decision to deploy: Kes, 2026-11-22.

- 2026-11-22 (later): attempt cap MERGED and DEPLOYED (87bfbe3). Live check (read-only): settings cap 6, era 2026-08-23, guarantee 3, holdout 10%; of 183 pending calls, 95 would be cancelled at dial time and 21 are in the holdout; a sample person with 12+ attempts outside the holdout is blocked. Draft reply to Ali created (thanks, cap live, guarantee, callback exemption, 10% holdout and the 4-6 week read, file and cohort yes). Still to do: read capped vs holdout bookings after 4-6 weeks; confirm in the logs that "attempt cap reached" lines appear and bookings per week do not fall by more than calls; Synthflow price per minute still unknown.

## 2026-11-23 - Attempt cap: weekly comparison built; commitments to Ali (code NOT deployed, NOT committed)
Ali's holdout reply (2026-11-22): at six weeks the 10% holdout would hold about 3 to 4 bookings, too few to tell "no cost" from "halved". Kes agreed; draft reply created (unsent when written). Correction made in the reply: the holdout only keeps the calls the cap would stop (about 15 of 110), so it collects about one booking in six weeks, and the cap's worst-case cost is bounded by the attempt-7+ bookings (about 18 in 91 days, from the 2026-11-21 analysis).
- Built `execution/attempt_cap_weekly_report.py` (read-only) + 10 unit tests (29 pass with the cap tests; ruff clean). Run read-only on the live data via stdin to the worker container (no deploy): go-live assumed 2026-11-22 17:10 UTC; 2,390 people capped and 283 in the holdout at go-live; first partial week (about 9 hours): 30 calls, 7 reached, 1 booking, none in either cohort group; baseline 2,156 calls, 263 reached, 10.8 bookings a week. Switch-off check: TOO EARLY (needs 2 complete weeks).
- Spec 54 got a Monitoring section with the commitments.
- Commitments: (1) keep the 10% holdout; read bookings at 6 and 12 months (about 2027-05-22 and 2027-11-22). (2) Weekly capped vs holdout read on calls, reached and bookings per 1,000 people; first report about 2026-11-30. (3) Switch-off check: PROPOSED flag at bookings 30+ points below calls vs the 4-week baseline, after 2 complete weeks; Kes to confirm the 30 points.
- Not done: deploy of the report file (read-only run works without it); decision on the threshold; a recurring schedule (Kes runs it or asks).

### REMINDER - run the attempt cap weekly report (Kes)
Run every Monday morning (first full report: **Mon 2026-11-30**; the cap went live Sun 2026-11-22 17:10 UTC, so week 1 closes 2026-11-29):
```
ssh root@204.168.245.238
cd /opt/cora-recap-engine
docker compose exec -T worker-quality python -m execution.attempt_cap_weekly_report
```
Check: (1) capped-group calls are near zero (callbacks exempt); anything larger is a leak; (2) "Switch-off check" - it says TOO EARLY until 2 complete weeks (Mon 2026-12-07); a REVIEW flag means look at bookings vs calls, then decide on `outbound_attempt_cap_enabled=false` and tell Ali; (3) reached calls per 1,000 people, capped vs holdout. First weekly note to Ali is promised after week 1 (about 2026-11-30). Holdout bookings read: about 2027-05-22 and 2027-11-22. The 30-point flag threshold is still PROPOSED: Kes to confirm. Append each week's numbers to this file.

- 2026-11-23: weekly attempt-cap report MERGED into feat/ghl-call-conversation-sync (911eb42), pushed, Hetzner redeployed. Verified after deploy: all services up, dashboard API health 200, no errors in the quality worker log, and `python -m execution.attempt_cap_weekly_report` runs in the container (2,390 capped, 283 holdout, partial week 1: 30 calls, none from either group). Reply to Ali updated (still an unsent draft when written).

### 2026-11-23 (later) - connected-calls count added to the weekly report (NOT yet committed or deployed)
Ali asked for a count of calls that connected, both groups, week 1 = first week with any connected call, and a plain 'no connected calls' message instead of comparing zeros. Built in `execution/attempt_cap_weekly_report.py` (`connected` = completed or hangup_on_voicemail), 12 tests pass, ruff clean, spec 54 updated. Live read-only run (code piped into the container, nothing deployed): 48 calls since go-live, 44 connected, 12 reached; none from either cap group yet. Ali's 'nothing connects since 2 Oct' is about a different Synthflow agent, not Cora's. Waiting on Kes's go to commit and deploy; Ali reply draft to be updated.

### 2026-11-23 (evening) - weekly attempt-cap report: booking counts behind the flag + Edu: Cory line (Ali's two additions)
- Ali confirmed the 30-point switch-off threshold (spec 54 updated).
- `execution/attempt_cap_weekly_report.py`: (1) the switch-off check always prints weekly bookings before go-live and week by week since; (2) a separate line for the Synthflow agent "Edu: Cory - Outbound" (number ending 2568), read-only from Synthflow: attempts, connected, answered, failed per week and the last connected call; prints FIRST CONNECTED CALL when it stops being zero; if Synthflow cannot be read the line says so and the report still prints.
- Tests: 17 in `tests/unit/test_attempt_cap_weekly_report.py`, ruff clean. Deployed to Hetzner 2026-11-23 (verification below).
- Note: the 2568 line's week 1 includes Kes's own test call of 2026-11-23 (failed after 5 s).

## 2026-11-25 - Ali's two replies analysed against our data; to-do and query list (NOTHING BUILT)
Context: Ali's replies of 2026-11-24 (tag at creation; call fields and the 11-vs-26 count) and his field reply (ent_lead_journey_summary, key contact.ent_lead_journey_summary, created by Kes 2026-11-24/25). Checked read-only against production DB, GHL and the earlier thread.
- CONSISTENT with our data: the 42 of 160 AI-Campaign skips on 11-24 (run: 160 fetched, 42); strict push validation (matches our earlier note that an unknown field bounced a push); tag-at-creation timing (hyphen tag appears only on contacts created from 2026-11-23 afternoon UTC onward).
- CONFLICT 1: on 11-20 Ali said call time keeps people from being EMAILED (his reason for adding Taiwo); on 11-24 he says no email sender reads the call time. Ask which is true.
- CONFLICT 2 (tag): after the 11-23 cutover, of 39 contacts created by his path (source api v1), 12 carry ai-explorer, 20 carry ONLY the spaced "ai explorer", 7 none (all open-house sign-ups). If every Explorer sign-up got the hyphen tag at creation, the 20 should not exist. Do NOT narrow Cora's guard to the hyphen tag alone (Ali asked "ai-explorer and nothing else"); production already matches BOTH (settings default "ai explorer,ai-explorer", deployed 39d7974, so his "change the refusal" request is already done).
- 11 vs 26: probably not a fault. Of the 30 people Rose/Taiwo reached in the last 8 days, 0 are in the Explorer queue table; the earlier first file was 53% unmatched. Real finding: staff are still reaching people from OUTSIDE the Explorer queue list. Needs the unmatched id list to prove (push response is not stored; a repeat send prints it; repeat is safe but is a send to Ali, Kes approval needed).
- Ali's outcome list lacks `enrolled`, which Rose's tags use (ent-out-enrolled). Staff-call outcomes other than reached/voicemail/no_answer come only from Rose's ent-out tags.
- Ali declined call summary and duration for now. The staff-call summary column is a coaching score, not a lead summary (do not send).
- Open numbers not checkable by us: 932 of 1,251 profiles carry a GHL id (vs 13 of 189 unjoinable in the feed on 11-20); his call tables near empty.
TO DO / QUERIES: (1) Kes: tell Ali the new field key; (2) Kes: approve repeat push to get unmatched ids; (3) ask Ali the email-vs-call-time conflict; (4) ask Ali about the 20 spaced-only api v1 contacts; (5) tell Ali the guard already matches both spellings, and we keep both; (6) tell Ali `enrolled` is missing from his outcome list; (7) decide whether Cora's calls go in `caller=cora_ai` (it would reset his 7-day call window for people Cora called); (8) after Ali deploys optional fields: build reached/call_outcome/caller push; (9) the 42 AI-Campaign back catalog needs a clearing plan; (10) confirm Taiwo's Smart List and test call; (11) staff are not yet calling from the Explorer queue (0 of 30).

- REMINDER (Kes, 2026-11-25): send the unsent Gmail draft to Rose and Taiwo about `ent_lead_journey_summary` only after Ali's first write lands; check read-only that the field has values first.

### 2026-11-25 (close-out) - what was done, what was dropped
- DONE: Ali's replies analysed against production data (see entry above). Live guard read back: on, tags "ai explorer,ai-explorer" (so his request to match ai-explorer was already met). Repeat 8-day push sent with Kes's approval (30 rows: 14 matched, 16 unmatched, 4 written, 10 unchanged; the 16 unmatched GHL ids are in the reply to Ali). New GHL field recreated by Kes: `ent_lead_journey_summary`, key `contact.ent_lead_journey_summary` (verified in GHL; old key deleted); Ali writes it (email journey, intent, next step, avoid line) before the 6:37 AM CT queue build.
- Reply to Ali SENT by Kes: answers on the guard (keep both spellings), field key and token test, agreed fields (reached, call_outcome, caller; add `enrolled`; nothing added to the live send until Ali says his side is deployed), the 16 unmatched ids, and four questions (email vs call time; 20 spaced-only sign-ups; Cora calls and his 7-day window; plan for the 42 AI-Campaign contacts).
- DROPPED (Kes, 2026-11-26): the follow-up email about existing-contact tags and the call-policy restatement (no value; guard already covers both spellings, the 11-20 policy decision already sent); the check for GHL workflows that fire on contact update. Spec 55 (daily summary feed) put on hold: Ali declined summaries.
- STILL OPEN: Ali's answers to the four questions; Ali's token test and first write to the new field; email to Rose and Taiwo about the field (draft unsent, send only after the first write, check the field has values read-only first); Ali's deploy day for the three push fields, then build; plan for the 42 back catalog; staff are still reaching people outside the Explorer queue (0 of 30 in the last 8 days were on the list); Taiwo's Smart List and test call; weekly attempt-cap report Monday 2026-11-30.
- Superseded items in the earlier 2026-11-25 entry: to-do (2) done, (11) unchanged; the staff-call summary is not to be sent.

## 2026-11-26/27 - Ali's third reply, exposure check, content-flag alert, tag question (NOTHING BUILT, nothing written to GHL)
- Decisions by Kes: Ali should build a 7-day email pause after a connected Rose/Taiwo call; Cora's calls are sent with `caller=cora_ai`; the 16 unmatched ids go to Ali with email addresses for lookup only (do not forward or store). Kes asked Ali whether we should tag existing Rose-list leads with `ai-explorer` until his build is done (item 6 of the reply).
- Exposure check (read-only, run properly against Ali's live reach-out feed): feed 158 people, 141 in our GHL location, 135 carry an exclusion tag now, 6 carry none. Cora called 9 feed people (14 calls); all 9 are tagged now; none of the 6 untagged was called. Wider: 617 people called by Cora since 2026-11-23 18:12 UTC; 42 carry the tag now (61 calls); 33 of those 42 are not in the feed. NOT known: whether tags landed before or after those calls. The first count (a queue-tag proxy) missed the AI-Campaign people and was corrected.
- First-email timing (sample of 60 contacts created 2-9 days ago): 40 got an email after creation, median 501 minutes, none within 15 minutes; 35 of 40 came from GHL workflows, 5 from the app.
- Voice-AI content-flag alert: real violation on Kes's own test call; the wording "registration is free to start" came from `call_facts` ("free" is banned by the TWC rule). Open: remove the wording in GHL (Kes) and tell Ali his content scan must block "free", retired courses and employment claims; resolve the alert.
- Tag question: either spelling works for Cora's guard (checked at campaign entry and again before dialing); risk only if non-Explorers get tagged; GHL workflows triggered by tag-added were not checked (not visible through the API). Tagging the 6 untagged feed people needs a dry-run list and Kes's go-ahead first.
- Reply draft to Ali (UNSENT, in his thread) holds: tag stats, request for a list of Explorer sign-ups since Nov 18 lacking the tag, 7-day email pause, `caller=cora_ai`, the 42 AI-Campaign plan, field and token test, item 6, the 16 unmatched ids. Stale drafts (old-field email, valueless follow-up) still to delete.
- STILL OPEN: unchanged from the 2026-11-25 close-out, plus: Ali's list of untagged sign-ups, his deploy day for the email pause, tagging the 6 feed people, the content-flag wording fix. Weekly attempt-cap report Monday 2026-11-30.

## 2026-11-29 - Calling hours narrowed (LIVE); holiday call pause built (branch feat/holiday-call-pause, NOT committed/deployed)
- Ali (2026-11-28): no calls after 9 PM lead-local; pause calls on federal holidays, 24 and 31 December. Check showed the window was 8 AM to 10 PM and call records carry US/Central for almost every lead.
- LIVE (settings only, about 5:26 PM CT, Kes approved): New Lead and Cold Lead start hour 10, end hour 20 (were 8 and 22), via set_config_value, 4 audit rows. Window function checked at the boundaries. Not yet seen deferring a real call. 94 launch jobs were pending, 52 timed outside the new hours (re-checked at dial time). Texts using the same window follow it too.
- Kes rejected area codes for lead timezone (people move). Earlier area-code counts (about 1,770 of 23,700 calls outside 8 AM to 9 PM in 90 days) are rough estimates only; do not quote them as fact.
- Synthflow log: 205 calls on Thanksgiving (26 Nov) all "queue", none shown connected; cause unconfirmed. Calls connected from about 8 AM CT on 27 Nov.
- Built (spec/56): holiday pause for calls only, lead-requested callbacks included; switch holiday_call_pause_enabled. 20 new tests pass; full suite 2611 passed, 7 failures that also fail without the change (one is a date-dependent cadence test with a hard-coded October date).
- Open: Kes's test approval, then merge + deploy (needed before 24 December); reply to Ali (not sent); per-person location source; state-law check.
- Later 2026-11-29: Kes asked for an extra-dates setting and automatic updates. Built (still NOT committed/deployed): Settings-page field `holiday_call_pause_extra_dates` (bad dates refused); daily `holiday_calendar_sync` job reading OPM holidays.ics (add-only, bad downloads rejected, alerts). Reader run read-only on the real OPM file from the server: 110 events 2021-2030, nothing for 2026-2030 outside the built-in rules. 43 holiday tests pass; full suite 2634 passed, same 7 failures; dashboard type check passes. Not done: Settings page not viewed in a browser; sync job not run in production. Executive-order closures are not in the OPM file.
- Session-only check scheduled for 2026-11-30 11:07 AM Eastern: verify the 10-20 CT window overnight.
- Later 2026-11-29: Kes cancelled Monday's scheduled check (job b91b0d11 deleted) and asked for a violation alert that fires once. Built (NOT committed/deployed): app/services/calling_violation_alert.py, alert types calling_window_violation and holiday_call_violation, one email each until Resolved (acknowledged still counts as open). 22 tests pass; full suite 2656 passed, same 7 failures; its queries run on production Postgres read-only (30 days in 0.4 s). Not run end to end in production, no real alert email sent. Email recipients as configured: Kes, cc Ali. Note: production has 34 acknowledged, unresolved alerts, so Resolve matters. The 10-8 CT window has NOT been verified against overnight calls.

## 2026-11-29 (evening) - RELEASED: holiday pause, extra dates, calendar sync, calling-rule alert (cecbec6)
- Kes "ship it". Merged into feat/ghl-call-conversation-sync, pushed, Hetzner rebuilt. Pre-merge full suite 2656 passed, 7 failures also present without the change.
- Invariant check: main's one extra commit 534124e (merge of PR #2) has no file difference from its second parent, which is in the production branch (closes the earlier "not investigated" item). Server has a mode-only change on scripts/server_disk_hygiene.sh (untouched).
- Verified live (about 6:20 PM CT): services up, no error log lines; holiday_calendar_sync completed, next run queued; 55 synced dates saved; no new exceptions; calls closed at noon on 24, 25, 31 Dec 2026 and 1 Jan 2027, open on 23 Dec; calling-rule alert marker set 6:18 PM CT (calls after it are judged); no violation alerts.
- NOT verified: a real overnight deferral under the 10-8 window; a real alert email; the Settings page in a browser (text is in the built app); a real holiday on the dialer.
- Still open: reply to Ali (not sent); per-person location source; state-law check; 34 acknowledged unresolved alerts (an acknowledged calling-rule alert blocks new emails until Resolved).

## 2026-11-29 (about 7:33 PM CT) - 8 queued Explorer calls cancelled (Kes)
- Previewed with the live Explorer guard: 8 of 94 pending launch jobs were for contacts tagged ai-explorer (all New Lead, due 30 Nov and 1 Dec, no lead-requested callbacks). Cancelled with cancel_job, one audit_log row each (action cancel_explorer_call). Recheck: 86 pending, 0 Explorer-tagged (the guard fails open, so a failed GHL read would not show).
- Same evening, read-only: GHL contact timezone filled on 3,976 of 16,980 contacts (1 of the newest 500) and the dialer does not read it. A narrow-only GHL timezone rule was proposed, not built.
- Ali's tag backfill: 905 contacts carry ai-explorer in the main sub-account against Ali's 977; 350 carry only "ai explorer"; ent_lead_journey_summary empty. Reply to Ali drafted in Gmail (unsent). Kes: tell Rose/Taiwo about the field only after the first value appears.
- Later 2026-11-29: Kes asked for a rule in CLAUDE.md: update PROGRESS.md BEFORE any commit, push or deploy (same commit; after a deploy add live-check results and commit/push that note). Added under Session Continuity. It is a written instruction, not an automated check. Docs-only change; no deploy needed, no tests run.
- Correction to the release entry above: the calling-hours reply to Ali WAS sent (Sun 6:53 PM CT, seen in the Gmail thread). Open: the 10-8 window and the dialer's Explorer refusal are still not seen on a real call.

## 2026-11-29 (night) - Contact-activity call fields: step 1 (spec/49 addendum)
- Ali (about 7:27 PM CT): reached / call_outcome / caller accepted; strict (one bad name or value rejects the whole batch); ANY call row currently pauses Ali's email 7 days, and he asked whether that is wrong for no-answers. Kes agrees only reached Rose/Taiwo calls should pause it.
- Built: same rows as before also carry reached=true, call_outcome="reached", caller (rose|taiwo). Switch explorer_contact_activity_call_fields_enabled, default OFF. Operator tool: --call-fields, --limit N (does not record the success time). No-answer, voicemail and Cora rows not sent.
- Tests before commit: contact-activity file 43 passed; full suite 2665 passed, 7 failures seen in earlier runs. Read-only preview with the new code on live data: 19 rows old and new, same people and times; callers 17 rose, 2 taiwo.
- Kes approved release and a test send. Next: deploy with switch off, one-row test send, then Ali confirms stored values before the switch goes on.
- DEPLOYED about 8:07 PM CT (42a6355), switch OFF (no app_config row). Services up; no error log lines in api, dashboard-api and the five workers checked.
- One-row test sent 8:07 PM CT (--call-fields --limit 1, caller rose): accepted, received 1, matched 0, unmatched 1, written 0, rejected_future 0. So the field names and the rose value passed Ali's strict check, but NOTHING was stored (contact unknown to Ali): stored values are NOT verified and the taiwo value is untested. Success mark unchanged (2026-11-29T12:52:31Z).
- Switch stays OFF. Open: a test row that Ali can match; Ali to confirm stored values; reply to Ali (draft); pause rule (only reached Rose/Taiwo), queue effect, time field for unconnected calls.
- Kes clarified (night): both extra questions removed from the Ali draft (queue drop-off is Ali's side and already clear; last_connected_call_at = when a person was reached, which is what we send). This closes the 'queue effect' and 'time field' open items above. No code change. Still open: a test row Ali can match, Ali's check of stored values, the pause-rule change, switch stays off.
- 8:27 PM CT, Kes approved ("do it"): manual send of all 19 rows with the call fields (--call-fields --send), preview checked first (19 unique, all reached, 17 rose / 2 taiwo). Result: accepted; matched 11, unmatched 8, written 0, unchanged 11, rejected_future 0. Both caller values pass Ali's strict check. NOT verified: whether the new fields were stored (counts only); both taiwo rows unmatched. Switch still OFF; success mark now 2026-11-30T02:27:38Z. Ali draft updated with the result and the 11 matched ids (unsent). Next: Ali checks stored values, then the switch.
- Ali reply SENT by Kes 8:31 PM CT (verified in the Gmail thread; supersedes "unsent" above): pause only for reached Rose/Taiwo calls; test results and the 11 matched ids; asks Ali to check the stored fields. WAITING on Ali: that check and the pause change. Call-fields switch stays OFF until then. Nothing else pending on our side for this item.

## 2026-11-30 - Journey field live (read-only check)
- 8:23 AM CT: ent_lead_journey_summary filled on 901 contacts, all tagged ai-explorer (Ali expected 909; 5 of 906 tagged had none). No replies, no recommended next step, no other person's email/phone found. 854 cards say "No contact in portal records" (325 of them also list sent emails). "Last contacted" matched Rose's call dates on the 11 contacts checked. Rose and Taiwo told (Ali cc'd); both acknowledged.
- Ali (Nov 29, 9:58 PM CT): none of the call fields were stored on the 11 contacts because the call times were unchanged; Ali to change that gate. Pause rule (only reached Rose/Taiwo) accepted.

## 2026-12-01 - Cora catch-up tool and Explorer-only daily push (spec/49 addenda)
- Ali (7:09 AM CT) asked for `caller` on the next push; 42 stored timestamps carry none of the three fields. Does not clearly say the storage gate is fixed.
- Kes: one-time cora_ai catch-up for tagged Explorers Cora reached before Nov 29 whom Rose/Taiwo never reached; voicemails and no-answers ignored; rule B: Cora's call must also be the last attempt by anyone (they have not enrolled, a later missed attempt means a new conversation is needed). Rule B applies to the catch-up only.
- Preview history: 73 (too loose on review: screeners, a greeting, lone "Hello?"), 56 after the 3-real-words rule, 53 after Kes removed 3 doubtful, 6 under rule B. The 6 are in a scratch file only; NOT sent. Review used masked excerpts; one spelled-out email slipped past the masking into the session output.
- Daily push and staff resend now send ONLY contacts tagged ai-explorer or "ai explorer" at send time (setting explorer_contact_activity_explorers_only, default on). Live read-only preview about 9:50 AM CT: next push 14 rows (all Rose), 8 left out; 30-day 76 (73 Rose, 3 Taiwo), 50 left out. A tag-lookup error fails the whole push.
- Tests before commit: full suite 2721 passed, 7 failures seen in earlier runs, 117 skipped. Not tested: the catch-up command's send step against Ali's endpoint.
- Kes said "deploy": merge, deploy, then switch explorer_contact_activity_call_fields_enabled ON. No backfill until the Dec 2 push (6:56 AM CT) is confirmed and Ali confirms the three fields are stored.
- DEPLOYED 2026-12-01 (8918a9a), checked by 09:54 CT: all services up, no error log lines since the deploy, dashboard settings page answers 200. Live preview before switching: 14 rows, 8 left out, 0 untagged on a second tag check. Switch explorer_contact_activity_call_fields_enabled turned ON (set_config_value). After: 14 rows, all with the three fields, all rose, 0 untagged. Success mark unchanged (12:55:02Z); next job pending 12-02 06:56 CT. Nothing sent by this work. NOT verified: a real send with the filter; Ali storing the fields; the catch-up command on the server. Next: check the Dec 2 push, then Ali's confirmation, then Kes's approval for the backfill (30-day staff resend and the 6 rule-B Cora rows).

## 2026-12-01 - Email opt-outs were read from our own quoted text
- Report (Kes): a lead was put up for a call-back although they had written "Stop fucking emailing me" (30 Nov). No DND had been set.
- Causes: delivery_sync passed on the conversation LIST body (our quoted email), so the opt-out check did not see the reply (no email_reply opt-out in the 60 days checked, 127 sms_reply); swearing between "stop" and "emailing" made the wording unclear; the call-back check skipped only certain openings.
- Fix: each new inbound email is read as a message and the quote cut; swearing ignored in stop wording; stop / not interested / wrong person emails are not put up for a call-back unless a call is asked for (specs 36 and 50).
- Effect once live: email replies can now set GHL DND automatically (the existing spec/36 rule).
- Past emails (read-only, 111 stored, current rules): 10 matched as possible opt-out or not interested; 8 blocked on all channels; 2 could still be emailed. Rules that miss a wording entirely would not show it. Old emails are not re-processed.
- Jay: Kes approved; email-only DND applied 2026-12-01 11:51 AM CT through apply_dnd and read back from GHL as ['email'].
- Open: the 3 Nov "Unsubscribe" lead (GHL contact j8Iw60TLlvGmiYEdsvZU) has SMS DND only; not changed, needs Kes's approval.
- Tests before commit: related files 191 passed, 12 skipped; full suite 2738 passed, 117 skipped, 7 failures that also happen without the code change. The DB-backed sync tests were skipped.
- Kes said "deploy".
- DEPLOYED 2026-12-01 about 11:53 AM CT (874f6be). Checked 11:54 CT: services up; no ERROR / Traceback lines and no delivery_sync / optout log lines since the deploy; a sync pass after the deploy finished with last_error none (20 conversations, 1 reply, 0 errors). In the running worker the new step, on Jay's real email (treated as new, nothing written), read the lead's words and classified a high-confidence email opt-out. Jay's DND still ['email']. The Jay apply time above was first written as 12:51 PM; 11:51 AM CT is correct.
- NOT verified: a NEW inbound email going through the live sync to an automatic DND; the asks_to_stop answer from the real model.

## 2026-12-02 - Spec 57 written: New Lead calls through the GHL shared voice agent (docs only, nothing built)
- Kes asked for an analysis of moving outbound New Lead calls to the GHL shared voice agent (reference app read-only at `C:\Users\keset\sharedvoiceagent`, permission given by Kes for this session). Read: its README, SPEC, WORKFLOW, BUILD_GUIDE, PROGRESS, agent prompt, caller, gates, client and config code (not its `.env`), and Cora's campaign entry, dial job, mode flags, dashboard pause routes, spec 39, 52 and 54.
- Kes's design decisions: on/off at Cora only (Cora sends or does not send a call request; the GHL workflow stays published); Cora runs all checks and lead protection before a call and reads GHL conversation and notes after; transfers and bookings are required (GHL agent already shows five transfer actions and one booking action, Kes's screenshot, untested); callback when the requested person is off shift or a transfer fails.
- Wrote `directives/spec/57_new_lead_calls_via_shared_voice_agent.md` (DRAFT): three-position `new_lead_dialer` setting (synthflow default, shared_voice_agent, off), optional test allowlist, 15 acceptance criteria, constraints, eight build chunks, rollout with real-call tests, cost table, open items. Branch `feat/shared-voice-agent-new-lead-calls` cut from `feat/ghl-call-conversation-sync`.
- Cost: web search prices only (GHL about $0.08 to $0.13 a minute all in, Synthflow about $0.08 to $0.16; sources disagree, Cora's Synthflow rate not in our records). New Lead volume 305 calls in 30 days as of 2026-10-24 (spec 39); current volume and average length not pulled.
- NOT verified: where GHL stores the transcript and summary (only the Voice AI call log is proven); the transfer and booking actions; whether the agent can see the current time; the live staff roster values; the workflow call window. No tests run, no GHL call made, no code changed.
- Open: Kes to decide whether held New Lead jobs expire after 24 hours when the switch is off; Ali to say whether his approval-hold and content-scan requirement applies when Cora is the caller; build not started.

## 2026-12-02 - Spec 57 C1 built: New Lead dialer switch (branch feat/shared-voice-agent-new-lead-calls, not pushed, not deployed)
- Built: setting `new_lead_dialer` (`synthflow` default, `off`; `shared_voice_agent` is refused by the dashboard and reads as `synthflow` until C3). `off` holds New Lead jobs (released to pending, retry in 60 seconds, nothing dropped) at the top of `launch_outbound_call_job`, next to the pause switches and before the checks that read GHL. The campaign is read from the payload, then the lead's stored campaign, so voicemail retries and requeued jobs are held too. Cold Lead and Inbound ignore it. Unknown or missing values act as `synthflow`. Changes go through the existing `POST /dashboard/mode` and write the usual audit row. New "New Lead Dialer" card on System Controls.
- Tests: `tests/unit/test_new_lead_dialer.py` (39 pass; the two hold tests fail with the job change removed). Full unit suite 2777 passed, 117 skipped, 7 failed; the same 7 fail on the unchanged code (admin queues x2, cadence cap x1, GHL task payload x2, inbound CRM task x2). Dashboard UI type-check clean. Ruff: no new findings in the changed files (29 existing).
- Checked locally (Kes, 2026-12-02): local Docker (database, queue store, pooler, migration, dashboard service only; no workers) plus the web page run with `npm run dev`. Kes switched the dialer Off and back to Synthflow from the page after pasting the dashboard token on the Settings page; the greyed GHL button stayed disabled. A server-side probe also showed Off and Synthflow saved with audit rows, the shared agent refused with 422, and no token refused with 403. The probe left two audit rows with reason "probe" in the LOCAL database only.
- Local run notes: Docker's compose build is refused by buildx ("additional privileges requested ... dashboard-ui\Dockerfile"), so images were built with plain `docker build`. The compose file logs to journald, which Windows Docker lacks; a local-only override outside the repo was used. The Docker web page image cannot reach the dashboard service because `.env` sets `DASHBOARD_API_URL=http://localhost:8001`; run the page with `npm run dev` locally instead.
- NOT verified: a held call on a real worker and database (the hold is tested with mocks only); nothing deployed. Deploying means `docker compose up -d --build` on Hetzner after Kes's go.
- Open: Kes to decide whether held New Lead jobs expire after 24 hours while the switch is off (recommended yes; not built). Next is C2 (Cora-side GHL adapter), which needs a new table and Kes's approval of the design first.

## 2026-12-02 - Spec 57 C2 built: Cora-side GHL handoff for the shared voice agent (not pushed, not deployed, connected to nothing)
- Kes approved the table design on 2026-12-02. Built: table `shared_voice_handoffs` (migration 0036; model `SharedVoiceHandoff`; unique per job id, per reference and per GHL call id; no phone, email or name stored), `GHLClient.find_contact_exact` (exact phone or email through GHL's duplicate check; the old `search_contact_by_phone` is fuzzy), and `app/services/shared_voice_handoff.py` (`hand_off_call`). Nothing calls it until C3 wires the dial step, so no call can be placed by it today.
- Behaviour: refuses (returns `shadow`) unless `shadow_mode_enabled` is false AND `ghl_writes_enabled` is true; looks a phone-shaped Cora contact id up by exact phone (a GHL id is used directly; a phone that disagrees with the contact is refused); claims and commits the row BEFORE the write; writes purpose, organization, script, then facts last with a `SVC-<UTC stamp>-<6 hex>` reference line (format kept: the GHL agent's prompt recognises it); reads the value back (`readback_mismatch` reported, not hidden); replay of a handed-off job never writes again, even if a newer call overwrote the facts; a pending row under 120 seconds old is left to its worker; an older pending or failed row is reconciled by reading GHL for its reference and re-written with the same reference only if absent; only a short error code is stored.
- Tests: `tests/unit/test_shared_voice_handoff.py` (43 pass). Three deliberate bugs (facts not last, shadow lock removed, replay re-writes) were each caught; the replay case was first missed and a test was added. Full unit suite 2820 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code: admin queues x2, cadence cap, GHL task payload x2, inbound CRM task x2). Ruff clean on the new files. Migration 0036 checked on the local Postgres: upgrade, downgrade, upgrade, table matches the design. The migration file was copied into the local dashboard container for that check only (the image does not contain it).
- NOT verified: the exact-match lookup against the real GHL account through Cora's client; any live write (none made); the 4,000-character field limit; behaviour on the Hetzner database. Deploying needs `docker compose up -d --build` on Hetzner (the migrate step creates the table) after Kes's go; nothing is deployed.
- Open: Kes to decide whether held New Lead jobs expire after 24 hours while the dialer switch is off (recommended yes; not built). Next: C3 (routing at the dial step and the test list), with C6 (after-call reader) brought forward as Kes approved on 2026-12-02.

## 2026-12-02 - Spec 57 C3 built: routing at the dial step and the canary list (not pushed, not deployed)
- Built: `shared_voice_agent` is now selectable for `new_lead_dialer` (the dashboard refuses it when `GHL_API_KEY` is unset); new setting `new_lead_shared_agent_allowlist` (comma-separated contact ids or phone numbers, validated: 3 to 40 characters per entry, at most 200; phones match by last 10 digits, ids exactly and case-sensitively), editable on System Controls with an audit row. In `launch_outbound_call_job`, after every existing check and the shadow-mode block, `choose_dialer` picks the dialer: Cold Lead and Inbound always Synthflow; New Lead goes to the shared agent only for a lead on the list. A new helper hands the call to `hand_off_call` (C2) and ends the job by outcome: handed off or already handed off = completed (read-back mismatch also raises a critical exception); another worker holds it = released 60 s; GHL writes not live = held 300 s, never Synthflow; refused = warning exception and failed job, no retry; GHL failure or crash = critical exception, failed job, re-raised so the queue retries.
- Decision changed from the first draft of spec 57: an EMPTY canary list means NOBODY, not everyone, until the real-call verification (C8) is done and Kes says go; then `ALLOWLIST_EMPTY_MEANS_EVERYONE` in `app/core/new_lead_dialer.py` is switched on. Reason: C3 to C7 are unfinished.
- Call content is an INTERIM bare template (`app/core/shared_voice_content.py`, version `interim-c3`): first call from Colaberry, a team member will follow up, no program, price or date. Real wording and the on-shift list are C5; Kes must approve before any canary call.
- Tests: `tests/unit/test_new_lead_shared_agent_routing.py` (38) and the updated `tests/unit/test_new_lead_dialer.py` (48) pass; three deliberate bugs were caught (list ignored, empty means everyone, no return after the handoff). Full unit suite 2867 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code). UI type-check clean. Ruff: one existing finding in `mode_flags.py` (unused import), none new.
- NOT verified: the new dashboard controls in a browser (the local dashboard service image still has the C1 code; rebuild needed to see them); a real handoff through the job and database; any live write. Nothing deployed.
- Known gaps: Cora's daily cap and attempt cap do not count shared-agent calls until C6 creates call records; no calling-window or one-call-per-day pre-check (C4); transfers, bookings and the callback rule are not in the content (C5, C7). Exception records for this path use the lead's Cora id as the entity id (phone-shaped, as for every existing exception); the details and error text never hold a number.
- Open: Kes to decide whether held New Lead jobs expire after 24 hours while the dialer is off (recommended yes; not built). Next: C6 (after-call reader, first step one real test call to see where GHL stores the transcript), then C4, C5, C7, C8.

## 2026-12-02 - Spec 57 C6 built: after-call reader for the GHL shared voice agent (not pushed, not deployed)
- Decision by Kes (2026-12-02): a held call never expires, it has to be placed (spec 57 section 2 updated; also saved to the project notes). Not built into any hold logic. Not checked: whether released held jobs keep Cora's 75-second call spacing after a long hold (consider a release-rate limit before go-live).
- Findings (read-only, Kes's own test contact, metadata only): the GHL conversation holds only a "completed" call record (subType VOICE_AI, a duration, no transcript or summary); the Voice AI call log, fetched per contact with the normal key, holds the transcript ("human:" / "bot:" lines, the same shape Cora reads), summary, duration, agent id and `executedCallActions` (a list; transfer and booking shapes not yet seen). GHL notes not checked. The shared agent id inferred from the five documented test calls (24 to 29 Nov) is `6b039903795bad597568a7ca`; the interview agent's call carries another id.
- Built: `GHLClient.list_voice_call_logs(contact_id=...)`; `app/core/shared_voice_result.py` (match the earliest call log after the write that no other handoff owns and, when configured, made by the shared agent; status rule: short person-side voicemail greeting = `voicemail`, nobody spoke and 5 s or less = `no-answer`, else `completed`; Synthflow-shaped payload with Cora's lead id, campaign New Lead, `dialer` = `shared_voice_agent`, raw GHL actions kept under `ghl_executed_call_actions`); `app/services/shared_voice_ingest.py` (one reader job per handoff created in the same transaction as the handoff, restored on replay; claim the call id on the handoff row, unique, and schedule Cora's `process_call_event` in ONE transaction); `app/worker/jobs/shared_voice_jobs.py` (job `ingest_shared_voice_call`, registered in the worker; looks at 3, 5, 10, 15, 30 minutes then hourly for up to 36 hours; one warning `shared_voice_no_result` after that; a crash reschedules in 15 minutes and alerts only on attempts 3 and 12); setting `GHL_SHARED_VOICE_AGENT_ID` (in `.env.example`, NOT set anywhere; without it the reader accepts any agent's call log and logs a warning).
- Tests: `tests/unit/test_shared_voice_result.py` (55 pass). Seven deliberate bugs were caught (latest instead of earliest, taken call ids ignored after an extra test was added, never giving up, no reader at handoff, voicemail never detected, a crash ending the chain, GHL contact id instead of Cora's). Full unit suite 2922 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code). Ruff clean on the new files (existing findings elsewhere unchanged).
- NOT verified: a real call through the worker end to end; analysis, voicemail tiers and caps beyond storing the call record with these payloads; the status rules beyond 2 voicemail and 3 normal test calls (C8 re-checks, including a no-answer and a carrier recording); transfer, booking and no-answer entries in the call log. Nothing deployed; deploying means `docker compose up -d --build` on Hetzner after Kes's go (no schema change in C6).
- Open: Kes to confirm the shared agent id and set `GHL_SHARED_VOICE_AGENT_ID`. Next: C4 (calling windows, enabled days, one call per contact per day), C5 (call wording, on-shift list, callback rule; needs Kes's approval of the wording), C7 (transfer and booking outcomes), then C8 real-call verification.

## 2026-12-02 - Spec 57 C4 built: pre-send rules for the GHL shared voice agent (not pushed, not deployed)
- Built: `app/core/shared_agent_schedule.py` (GHL window and enabled days in Central time, daylight saving handled; settings `shared_agent_active_days` (0 = Monday), `shared_agent_active_start_hour`, `shared_agent_active_end_hour`, defaults Mon to Fri, 10 to 20 per Kes's reports of 2026-11-28 and 2026-11-29, NOT confirmed in GHL; unusable values fall back to the narrow default, never to always open); `app/services/shared_agent_preflight.py`, run in the dial job just before the handoff, can only HOLD: (1) GHL window and days, (2) another handoff for the same lead outstanding or within 24 hours (database), (3) a Voice AI call to the contact in the last 24 hours by ANY agent (one GHL read; a read error holds the job 10 minutes, it never sends). A held job is released until the moment the rule allows (at least 60 s), re-runs every check on return, and never expires (Kes, 2026-12-02). A replay of a job already handed off is never held; a retry after a failed write skips the contact checks but keeps the window. `resolve_ghl_contact` is now a public function of the handoff service. New "GHL Shared Voice Agent - Calling Window" card on the Settings page; the Settings save refuses a bad window.
- Tests: `tests/unit/test_shared_agent_preflight.py` (66 pass); the C3 routing tests were updated to stub the preflight. Seven deliberate bugs were caught (window ignored, replay not exempt, GHL read error lets it go, 24-hour rule ignored, other-handoff check removed, garbage days fail open, the job ignoring a hold). Full unit suite 2988 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code). UI type-check clean. Ruff clean on the new files (existing findings elsewhere unchanged).
- NOT verified: the new Settings card in a browser; GHL's real behaviour for a request outside its window or for a second call in a day (the 22 to 25 hour hold was seen on 23 to 25 Nov); whether a placed call can be missing from GHL's call logs. Nothing deployed (no schema change in C4; deploying means `docker compose up -d --build` on Hetzner after Kes's go).
- Open: Kes to confirm in GHL the workflow window and the enabled days (Saturday), and to confirm the shared agent id for `GHL_SHARED_VOICE_AGENT_ID` (inferred `6b039903795bad597568a7ca`, not set anywhere); whether released held jobs keep the 75-second call spacing after a long hold. Next: C5 (call wording, on-shift list, callback rule; needs Kes's approval of the wording) and C7 (transfer and booking outcomes), then C8 real-call verification.

## 2026-12-02 - Spec 57: shared agent window default and the C5 wording draft (not pushed, not deployed)
- **Window default changed to every day, 10 to 20 Central.** Kes showed the GHL workflow `Shared_Voice_Agent` Settings (screenshot): time window 10:00 AM to 8:00 PM, all seven days ticked, and stated the voice agent itself runs 24/7, so the workflow window is the only GHL limit. `DEFAULT_DAYS` in `app/core/shared_agent_schedule.py` is now Mon to Sun (was Mon to Fri, a caution while the agent's own days were unseen); the dial job's fallback and the Settings card default match; spec 57 updated. Tests updated (preflight and schedule 70, routing 38). Full unit suite 2994 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code). UI type-check clean.
- **C5 wording DRAFT** (`docs/shared-voice-agent-new-lead-wording-DRAFT.md`, NOT approved, NOT built): the four GHL fields only (organization, purpose, script, facts), lean, with two dynamic placeholders Cora will fill on every call: `{{STAFF_NOW}}` (who is ON SHIFT now per team, or "nobody on; next <name> <day time>", about 115 to 160 characters; prototyped from the live roster in a scratch script, NOT in the repo) and `{{NEXT_ORIENTATION}}`. Facts are copied or shortened from the live New Lead script; Kes confirmed the facts 2026-12-02.
- **Known facts recorded (Kes, 2026-12-02; also in the project notes):** Rose (Roselen Flores) = Admissions, Taiwo (Taiwo Oludimimu) = IPBC and payments, Support = Balakrishna K, Farhat Beig, Balamurali Kasula; every staff member on shift can take a live transfer OR a callback on the shared agent (the Synthflow-era callback-only defaults stay for Synthflow). The shared-agent on-shift block therefore passes no callback-only teams.
- **Live schedule read from the production dashboard** (read-only, names and hours only, 2026-12-02): Balakrishna Mon-Fri 4:30 AM-12:30 PM; Farhat Mon-Fri 2-10 PM (the 12-8 PM in the old script section 6 is out of date); Balamurali Mon-Fri 6 PM-2 AM and Sat 9 AM-1 AM; Admissions and IPBC Mon-Fri 9-5 in code; nobody Sunday.
- **Findings, NOT fixed:** (1) the dashboard saves the payments person under `ipbc_payment_assistants` (Taiwo Oludimimu is saved there) but the per-call on-shift note (`outbound_jobs._availability_note`) and the staff-sender check (`delivery_sync`) read `ipbc_assistants`, which is never saved, so both fall back to the built-in default (Taiwo); nothing is visibly wrong today but a change of payments person would not follow. Fixing it touches live call logic: propose as a separate change after C5, needs Kes's approval. (2) GHL calendars (read-only look): seven calendars; Taiwo's and the two round-robin Admissions calendars have Mon-Fri 9-5 hours; the three support calendars show no open hours in what could be read; overnight shifts (Balamurali 6 PM-2 AM) likely cannot sit in one calendar block (not verified). The voice agent's single Appointment Booking Action was NOT seen; the calendar it books decides where callbacks land. Needed from Kes: a screenshot of that action's settings.
- NOT verified: the new window defaults on a real call; the C5 wording against the live GHL agent prompt; the field length limit (assumed 4,000 characters); GHL's behaviour for transfers, bookings and no-answers (C7 and C8).
- Open: Kes to approve the C5 wording ("build C5" next); share the Appointment Booking Action settings; held-job release spacing after a long hold not checked; `GHL_SHARED_VOICE_AGENT_ID` still not set (inferred `6b039903795bad597568a7ca`).

## 2026-12-02 - Spec 57 C5 built: approved New Lead wording and live staff shifts for the GHL shared voice agent (not pushed, not deployed)
- Kes approved the wording and confirmed the facts. The wording is `docs/shared-voice-agent-new-lead-prompt.md` (renamed from the DRAFT file; four `## name` sections and nothing else), read by `app/core/shared_voice_content.py` (version `c5-v1`, replaces `interim-c3`). Filled per call: `{{STAFF}}` (new `app/core/shared_voice_staff.py`: weekly shifts per team plus an `At call start` line; on shift only with at least 15 minutes left; "Roselen" shown as Rose; names and support shifts from the dashboard; Admissions and IPBC/payments Mon-Fri 9-5 Central) and `{{NEXT_ORIENTATION}}`. The dial job reads the payments person from `ipbc_payment_assistants` (fallback `ipbc_assistants`). A broken file, unfilled placeholder or a field over 3,900 characters raises a critical exception and nothing is sent.
- Transfer rule on this agent (Kes): anyone on shift can take a live transfer or a callback. Synthflow calls keep their callback-only rules (unchanged).
- Tests: `tests/unit/test_shared_voice_content.py` (65 pass); the interim-wording test moved out of the routing tests. Five deliberate bugs were caught (no 15-minute margin, old payments key only, unfilled placeholder allowed, orientation date not filled, Roselen not shortened). Full unit suite 3058 passed, 117 skipped, 7 failed (the same 7 as on the unchanged code). Ruff clean on the new files. Built field sizes on a sample Monday: script about 2,200 characters, facts about 2,000.
- NOT verified: whether the GHL agent knows the current time during a call (its Timezone setting not seen; GHL's field limit assumed 4,000); the wording against the live GHL agent prompt; the file inside a built image; the five transfer actions and the booking action. No call placed, nothing deployed.
- Open before real calls: Kes to confirm the agent's Timezone is Central and share the Appointment Booking Action settings (it decides which calendar callbacks land on; support calendars showed no open hours); set `GHL_SHARED_VOICE_AGENT_ID` (inferred `6b039903795bad597568a7ca`); `ipbc_assistants` mismatch in the older on-shift note and staff-sender check not fixed; held-job release spacing not checked. Next: C7 (transfer and booking outcomes, best shaped by one real test call, needs Kes's go), then C8.
- Branch note: this work is committed as one commit on `feat/spec57-shared-voice-agent` for pushing; the earlier local branch `feat/shared-voice-agent-new-lead-calls` is not to be pushed.

## 2026-12-03 - Shared voice agent: agent id, booking calendars, release plan (Kes approved release "A")
- Kes confirmed the shared voice agent id `6b039903795bad597568a7ca` in GHL (agent `shared_voice_caller`). To be set as `GHL_SHARED_VOICE_AGENT_ID` in the server `.env` at deploy.
- Kes showed the agent's Appointment Booking Action: five staff calendars selected (the same ids Cora's callback booking holds), intent text routes Admissions, IPBC/payment and support; it collects email, phone, full name and notes. Kes states the agent's time zone is Central.
- Free slots read (read-only) showed three support calendars off the shift hours (schedules entered in India time and out by one or two hours). Kes corrected the schedules in GHL; read again for 7 to 13 Dec: all five calendars match the shifts (spec 57 updated).
- Wrote `docs/release-plan-spec57-shared-voice-agent.md`: approval A (merge, deploy with the New Lead dialer on Synthflow, checks, rollback that downgrades migration 0036 BEFORE removing the code) and approval B (one test call to Kes's own contact). Kes approved A only.
- Full unit suite before this commit: 3058 passed, 117 skipped, 7 failed (the same 7 as without this work).
- NOT verified: how GHL reports a transfer, a booking or a no-answer; whether the GHL workflow limits which contacts it accepts; whether the agent prompt forbids asking for email.

## 2026-12-03 - Release A, part 1: spec 57 merged into the production branch; NOT yet deployed
- Merged `feat/spec57-shared-voice-agent` into `feat/ghl-call-conversation-sync` (merge abe8d64) and pushed. Full unit suite on the merged result: 3058 passed, 117 skipped, 7 failed (the same 7 as without this work).
- NOT deployed. This session could not log in to the server (one key was refused; further attempts were stopped by the session's permission rules). The server is unchanged: no backup taken, `GHL_SHARED_VOICE_AGENT_ID` not added, no rebuild, migration 0036 not run, no post-deploy checks.
- Next: the server steps in `docs/release-plan-spec57-shared-voice-agent.md` section 3 (backup first), then section 4 checks. Until then the production branch is ahead of what is running.
- Any other deploy from this branch before then would also ship spec 57 (dialer defaults to Synthflow) and run migration 0036.

## 2026-12-03 - Release A, part 2: spec 57 DEPLOYED (about 11:25 PM Central on 2026-12-02); New Lead dialer still Synthflow
- Server login used the documented plain `ssh` command (an explicitly named key had been refused). Server was at 874f6be before; now 19131fc on `feat/ghl-call-conversation-sync`. The older file-mode change on `scripts/server_disk_hygiene.sh` is untouched.
- Backup first: `/root/backups/pre-0036-20261203-0524.sql.gz` (243 MB, gzip test passed, "dump complete" marker present). Added `GHL_SHARED_VOICE_AGENT_ID` to the server `.env`. Rebuilt with `docker compose up -d --build` (exit 0). Migration ran 0035 -> 0036.
- Checked after deploy (to 11:27 PM Central): all services up; api, dashboard API and System Controls page answer 200; 0 ERROR / Traceback / CRITICAL / unknown-job lines; agent id present inside a worker; reader job `ingest_shared_voice_call` registered; the C5 wording loads in the built image (script 2298 and facts 1999 characters) and the staff block built from the live settings matches the roster; `shared_voice_handoffs` 0 rows; no dialer setting saved, so the dialer reads `synthflow` with an empty test list; other switches unchanged; open exceptions 0, failed jobs 0; pending launch jobs 135 before, 136 after.
- NOT verified: a Synthflow New Lead or Cold Lead call placed after this deploy (it was outside calling hours; check in the morning); the 30-minute soak in the plan; the new cards viewed in a browser; anything on the shared agent path with real calls (approval B not given).
- Noted, not changed: the server `.env` holds `CORA_INBOUND_WEBHOOK_SECRET` on three lines with the same value; the release plan's test command now takes the last one.
- Next: morning check of Synthflow calls; then approval B (one test call to Kes's own contact), after Kes confirms the agent prompt allows asking for email.

## 2026-12-03 - Morning check after the spec 57 deploy (read-only, 11:05 AM Central)
- Since the deploy: 8 outbound calls recorded, all Cold Lead through Synthflow (2 completed, 6 hangup_on_voicemail); 13 dial jobs completed; no failed jobs; no open exceptions; no ERROR / Traceback / CRITICAL lines in the last 8 hours; no handoff rows; no dialer setting saved (reads `synthflow`). This closes the "next real Synthflow call" check for Cold Lead. No New Lead call and no inbound call had been recorded yet.

## 2026-12-03 - First manual test calls on the shared voice agent; do-not-call false positive found
- Two manual calls requested by Kes, each by writing the four call fields through Cora's handoff service (not through the dial step; dialer left on `synthflow`, test list empty): (1) Kes's own test contact, 11:13 AM Central; Cora's do-not-call mark and attempt cap would have blocked the normal path and were NOT changed. (2) a number Kes gave (the 29 Nov wrong-person test contact, saved first name "John three"), 11:21 AM Central, after all of Cora's protections read clear.
- Call 1 happened (27 s) and was read back into Cora (C6 works end to end). The agent greeted "Kes", heard "This is Gus", said wrong number and ended; no booking or transfer tested; `executedCallActions` empty.
- BUG (serious): Cora labelled call 1 `do_not_call` because of the AGENT's own opening line ("You can say 'stop calling' at any time"). `detect_intent` on the agent lines alone returns do_not_call (0.9); on the person's lines alone nothing. Every connected shared-agent call read back would be marked an opt-out. Kes's record was already do-not-call; its status is now closed; GHL DND on that contact is not set.
- Containment: the result reader for call 2 was cancelled before it ran (audit `result_reader_held`); no shared reader is pending; the second contact has no Cora lead state and no GHL DND. Call 2 had not appeared in GHL's voice call log when checked. Do NOT place or read further shared-agent calls until fixed; do NOT switch `new_lead_dialer` to the shared agent.
- Proposed fix (needs Kes's approval): for shared-agent calls, run opt-out intents on the person's lines only; add tests using this transcript; deploy; then re-schedule the held reader for call 2.

## 2026-12-03 - Workflow-triggered test call analysed (booking worked, transfer to Rose not answered)
- Call to Kes's test contact started 11:59:48 AM Central from the number ending 4947 (shared agent; started by Kes from the GHL workflow, so Cora holds no handoff or record). Read-only: voice call log, actions, appointment, free slots, conversation.
- Booking: `APPOINTMENT_BOOKING` ran 12:02:15; appointment confirmed on Balakrishna's calendar, Fri 12-04 4:30-5:00 AM Central; that slot is no longer free. The agent picked the first slot when told "any time" and did not say the time zone. No follow-up with Rose was booked.
- Transfer: `CALL_TRANSFER` `admissions_transfer_roselen` ran 12:02:39 to Rose's number (the one on Rose's own contact record). Agent part 162 s, conversation call 232 s. `agentTransferOccurred` false (meaning for a human transfer not proven). Nothing follows in the transcript: no callback was offered. GHL's summary wrongly says the transfer happened.
- C7 data: GHL lists actions in `executedCallActions` (actionType APPOINTMENT_BOOKING / CALL_TRANSFER, actionName, executedAt); no success or failure field was seen on the action.
- Other: the agent never asked "Am I speaking with Kes?", took "Yes, I'm interested" as confirmation, then read the full email and phone aloud. The reference code was not read. The do-not-call detector bug is still unfixed; this transcript has the same opening line.
- Second number (manual call 2): shared agent call at 11:25:02 AM lasted 2 s; a different agent has a 21 s call from that contact at 11:25:44.
- CORRECTION (Kes, 2026-12-03): Rose confirmed receiving the transfer; Rose was on another call and did not pick up. The transfer number is therefore a working line. Transfer handling is set aside for now at Kes's direction.

## 2026-12-03 - Do-not-call fix for shared agent calls built on `fix/shared-agent-optout-lead-words` (not committed, not deployed)
- Kes: build it for calls placed through GHL only, no change on the Synthflow side (the name-question greeting change was set aside by Kes).
- `detect_intent(lead_words_only=True)` for calls tagged `dialer = shared_voice_agent` (new `lead_words`, continuation lines follow the speaker); `run_call_analysis` passes the flag; default unchanged for Synthflow.
- Tests: `tests/unit/test_shared_agent_optout.py` (22 pass); four deliberate bugs caught (flag not passed, detector ignores it, wrapped lines dropped, applied to every call). Replay of today's real shared agent calls: old rule do_not_call on 3, new rule 0. Full unit suite 3080 passed, 117 skipped, 7 failed (the same 7 as without this work). No new lint findings.
- Not verified: the AI analysis (full transcript) on these calls; live behaviour until deployed. The held result reader for the second manual call is still cancelled.

## 2026-12-03 - HANDOFF: where spec 57 (GHL shared voice agent) stands, midday Central

**Live (deployed, production `feat/ghl-call-conversation-sync`, pushed at a7b8c32)**
- Spec 57 C1 to C6 deployed 2026-12-02 about 11:25 PM Central. `new_lead_dialer` = `synthflow` (nothing saved), test list empty, `GHL_SHARED_VOICE_AGENT_ID` set on the server. Synthflow Cold Lead calls confirmed normal this morning.
- LIVE BUG until the fix below is deployed: a shared agent call read back into Cora is labelled do-not-call because of the agent's own opening line. Do not switch the dialer to the shared agent, and do not re-schedule the held reader, before deploying.

**Built, NOT committed, NOT deployed (branch `fix/shared-agent-optout-lead-words`, cut from the production branch)**
- Changed: `app/core/intent_detection.py`, `app/worker/jobs/ai_jobs.py`, `directives/spec/57_...md`, `PROGRESS.md`; new `tests/unit/test_shared_agent_optout.py`. Full suite 3080 passed, 117 skipped, 7 known failures. No schema change. Waiting for Kes's "commit and deploy".
- After deploy: re-schedule the cancelled reader for the second manual call (dial job de5c854b-912d-4b24-b51c-8a483392832f, audit `result_reader_held`) and confirm no contact was marked do-not-call.

**Manual test calls today**
- 11:16 AM Central, Kes's contact: agent heard "This is Gus" and ended. 11:25 AM, second number: shared agent call 2 s, then a different agent 21 s. 11:27 AM, Kes's contact: voicemail/phone menu, 36 s.
- 11:59 AM, started by Kes from the GHL workflow: booking confirmed (Balakrishna, Fri 12-04 4:30 AM Central); transfer to Rose reached Rose, who was on another call; no callback offered; the agent never asked "Am I speaking with ...?" and read the full email and phone aloud.
- Cora's do-not-call mark on Kes's own test record and the attempt cap were not changed; Kes's record status is now `closed`.

**Decisions waiting on Kes**
1. "commit and deploy" the do-not-call fix (recommended first).
2. C7 design (recommended): for every transfer attempt on a shared agent call, Cora creates a task for that staff member ("if you did not speak, call back now"); no AI redial. GHL showed no reliable answered/unanswered flag.
3. Script additions (wording needs approval): say before transferring that the team will call back if they cannot pick up; say "Central time" when offering slots; confirm only the last four digits of the phone and do not read the email aloud.

**Kes set aside:** the "Am I speaking with {{contact.first_name}}?" greeting change; transfer handling until the C7 decision.

**Other open items (not started):** C7 booking/transfer results into Cora; C8 staged rollout (Ali to say whether the approval-hold and content-check requirement applies); voicemail/phone-menu detection for shared agent calls (the 11:27 menu was not recognised); older on-shift note reads `ipbc_assistants` while Settings saves `ipbc_payment_assistants`; release spacing of held jobs after a long pause; the production server's webhook secret appears on three lines with one value; a parked item has a calendar reminder on 2026-12-17.

## 2026-12-03 - Do-not-call fix DEPLOYED (about 12:59 PM Central) and the held result released
- Commit 23735f9, merged into `feat/ghl-call-conversation-sync` (50825dd); full suite on the merge 3080 passed, 117 skipped, 7 known failures. No schema change. Database backup `/root/backups/pre-optout-fix-*.sql.gz` (243 MB, complete). Server 19131fc -> 50825dd.
- Checked: all services up; api and dashboard 200; no error lines; new rule present in the worker; dialer still `synthflow` (nothing saved); no open exceptions; no failed jobs.
- Released the held reader for the second manual call (2 s, "Will try to connect you"): read as completed, intent `partial_engagement`, lead marked cold, no retry; follow-up jobs completed; no call or message queued; no open task on the contact; Cora added only its transcript note (1:01 PM). Do-not-call count unchanged (2454) and the contact is not marked. A text, a call and a "TEST ACCOUNT." note on that contact at 12:25-12:27 PM carry a staff user and are not Cora's.
- Not verified: a shared agent call with a real conversation read back under the new rule on the live server (only the replay before deploy); the AI analysis step on shared agent transcripts. The 2 s screener-style call was classed `completed`, not voicemail/no-answer: add to the voicemail/phone-menu detection item.
- This closes the "LIVE BUG" in the handoff above.

## 2026-12-03 - Spec 57 C7 built on `feat/shared-agent-c7-outcomes` (not committed, not deployed)
- Kes approved C7 including "a task after every transfer attempt".
- Shared agent calls: a booking counts only when an appointment made during the call is found on the contact; every transfer attempt gives the person rung a "CHECK TRANSFER" task; a request for a person or a booking that goes nowhere gives a "CALL BACK NOW" task; none of these schedules an AI redial; stop request or wrong number still outranks everything. Synthflow calls unchanged. No database change.
- Gap closed: before this, a text-detected request for a person on a shared agent call would have scheduled another AI call 2 hours later (read from code; real leads not exposed, dialer is Synthflow).
- Read-only production check for the data shapes. The appointment booked on the 11:59 AM test call now shows `cancelled` in GHL (who cancelled it was not checked).
- Tests: `tests/unit/test_shared_agent_outcomes.py` (69 pass), eight deliberate bugs caught. Full unit suite: 3149 passed, 117 skipped, 7 failed (the same 7 as before this work). No new lint findings.
- Not verified: a live call end to end; a failed booking's shape in GHL. Not in C7: voicemail / call-screener detection, script wording, C8.

## 2026-12-03 - C7 addition: email to the staff member rung, one reminder (not committed, not deployed)
- Kes approved. "CHECK TRANSFER" task created -> email to that staff member; task still open after 1 working hour of their shift -> one reminder. Completing the task is the confirmation. Silent in shadow mode / writes off / paused.
- Found (read-only production): 0 of 4,963 task records hold a GHL task id (pre-existing; fixed for the shared path only). The task description Cora builds is never sent to GHL (pre-existing `build_task_payload`); staff see the title and the email.
- Tests: `tests/unit/test_shared_transfer_notice.py` (31 pass), seven deliberate bugs caught. Full unit suite: 7 failed, 3180 passed, 117 skipped, 2 warnings (the same 7 as before this work). No new lint findings.
- Not verified: a real email or reminder; GHL's reply shape on task creation. Holidays not considered in the reminder timing.

## 2026-12-03 - C7 and the staff email: Kes approved "commit and deploy"
- Local tests rerun before commit: C7 and notice files 100 pass, preflight (window and one call per 24 h) 72 pass; full unit suite 3180 passed, 117 skipped, the same 7 pre-existing failures.
- Kes confirmed the GHL call cap: one call per person per day. Live since C4 as a rolling 24 h per GHL contact. Open item (not built): also match by phone number, for a person with two contact records; recommended before real leads use the shared agent.
- To be done in this step: commit, merge into `feat/ghl-call-conversation-sync`, push, deploy. No database change; New Lead dialer stays on Synthflow. Results in the next note.

## 2026-12-03 - C7 and the staff email DEPLOYED (about 1:35 PM Central)
- Commit 2a8b019, merge aff82f1 on `feat/ghl-call-conversation-sync`, pushed. Database backed up first (243 MB, integrity checked). No database change.
- Live checks about 40 minutes after the restart: all services up; api health 200 (also on the public address) and dashboard API health 200; frontend 200 from inside its container; new notice job registered on the callbacks queue; New Lead dialer still `synthflow`; shadow off, GHL writes on, not paused; SMTP enabled with a sender; call task creation on; 0 open exceptions, 0 failed jobs in 15 min, 0 overdue jobs, 0 error lines since the rebuild; 31 jobs completed in 5 min and 20 calls recorded in 30 min.
- Not verified live: any shared agent call through C7, a real task, staff email or reminder; the dashboard pages in a browser.
- Next: a test call that books and transfers, after about noon Central on 2026-12-04 (one call per person per 24 h); tell Rose first. Open: phone-number match for the one-call cap; task descriptions not sent to GHL; voicemail / call-screener detection; script wording; C8.


## 2026-12-03 - Explorer staff-call catch-up SENT (spec/49; run only, no code change)
- Dec 2 6:56 AM CT push checked: Ali confirmed all three call fields stored on all 14 contacts, call times matching. Ali: the outreach-list drop is expected (only people active in the last 14 days stay).
- Kes said "send". 30-day Rose/Taiwo catch-up sent 2:32 PM CT (--days 30 --call-fields --send): 76 rows, 54 left out (no Explorer tag), 1 batch, matched 58, unmatched 18, written 11, unchanged 15, rejected_future 0. By caller: matched 57 rose + 1 taiwo; unmatched 16 rose + 2 taiwo. Success mark now 2026-12-03T20:32:44Z.
- NOT verified: that Ali stored the fields from this send (the other 32 matched are probably the "enriched" ones, but our tool does not read that count). No Taiwo row confirmed as stored yet.
- Held: the 6 Cora (cora_ai) rows, until Ali says the pause rule that leaves Cora out is live; re-check who qualifies before sending.


## 2026-12-03 - Cold Lead GHL switch built locally (spec/57 section 10; branch feat/shared-agent-cold-lead; NOT committed, NOT deployed)
- Confirmed from code: the released shared-agent switch moves New Lead only.
- Built: separate `cold_lead_dialer` and test list; dashboard now has one card per campaign ("New Lead calls: GHL or Synthflow", "Cold Lead calls: GHL or Synthflow"); Cold Lead call wording draft; Cold Lead agent label. Defaults are Synthflow, so a deploy changes no live calling.
- Open: Kes to approve the Cold Lead wording; browser check of the dashboard; no real Cold Lead call through GHL yet.
- Local check ready 2026-12-03: dashboard API rebuilt in Docker, page served by the local `npm run dev` on port 3000; page and settings endpoint answer 200; local shadow mode on, call workers stopped, both dialers synthflow. Not production. Kes's browser check pending.

## 2026-12-03 - Cold Lead GHL switch: approved for commit and deploy
- Kes checked the local page (screenshot: both campaign cards render, both on Synthflow, empty test lists) and said "commit and deploy" after being asked to do so once happy with the Cold Lead wording. Click-through of save/switch buttons not reported.
- Tests: 3202 passed, 117 skipped, 7 known earlier failures; frontend type check clean.

## 2026-12-03 - Cold Lead GHL switch DEPLOYED (merge da15f71)
- Deployed about 4:05 PM CT. Backup first: /root/backups/pre-cold-switch-20261203-2202.sql.gz (243M, gzip test ok).
- Live checks about 4:26 PM CT: all services up, api and dashboard-api health 200, public health 200, system-controls page 200; no failed jobs, exceptions or overdue jobs in 30 min; 0 error lines since restart; 4 outbound call jobs completed in 20 min; 0 shared-agent handoffs.
- Live settings: both dialers synthflow, both GHL test lists empty, shadow off, GHL writes on, nothing paused. Cold wording cold-v1 and New Lead c5-v1 load in the worker.
- Not verified: the production page viewed in a browser; any real Cold Lead call through GHL.
- Next: test call to a listed test contact (after about noon CT 2026-12-04, tell Rose first); phone-number match for the one-call-per-day cap before real leads.

## 2026-12-03 - Cold Lead to GHL without a test list (branch feat/cold-lead-ghl-all)
- Kes: "No test list. Go to production with cold leads via GHL." An empty Cold Lead list now means every Cold Lead (a non-empty list still limits it). New Lead unchanged. The Cold card's wording says so.
- Production already has `cold_lead_dialer` = shared_voice_agent with an empty list, so DEPLOYING THIS STARTS GHL calling for all Cold Leads. Rollback: set the Cold Lead card to Synthflow.
- Tests: 3203 passed, 117 skipped, 7 known earlier failures; frontend type check clean.
- Kes confirmed deploy in writing about 6 PM CT, accepting that these are untested calls to real leads and that the open approval-hold / content-check item (spec/57 C8) is not closed. Result in the next note.

## 2026-12-03 - Cold Lead to GHL for all leads DEPLOYED (about 6:01 PM CT, merge 0f84d31) - FIRST CALLS LOOK WRONG
- Backup first: /root/backups/pre-cold-all-20261203-2359.sql.gz (244M, gzip test ok). Services up; health 200 (also public) about 6:09 PM; no error lines, exceptions or failed jobs.
- Routing works: 4 Cold Lead handoffs 6:02-6:16 PM, 0 Synthflow cold calls after 6:03 PM; 13 cold calls still pending today.
- First 3 results (read about 6:19 PM): each 4-5 s, no conversation. Two carried a "please try your call again later" recording and were classed completed / partial_engagement (2 staff tasks created); one was classed no-answer. No text or email queued to these leads. No next call queued for them. The recording appears in about 2% of the last 7 days of Synthflow cold calls (phrase search).
- Recommended to Kes: set the Cold Lead switch back to Synthflow until the cause is known (at this note it is still on shared_voice_agent). Not checked: why the recording plays (caller number, carrier), the 4th result.
- Seen in logs: scheduled texts are being blocked by the opt-out guard (24 h opt-out rate too high).

## 2026-12-03 - Shared agent voicemail rule (branch fix/shared-agent-voicemail; NOT committed, NOT deployed)
- CORRECTION to the "FIRST CALLS LOOK WRONG" note above: per Kes, the short calls are the agent hanging up on voicemail as designed, and the "try your call again later" recording means voicemail. The advice to switch Cold Lead back to Synthflow was withdrawn. The real gap was Cora recording them as answered.
- Built: see spec/57 voicemail rule. Tests: 3217 passed, 117 skipped, 7 known earlier failures. Replay of 9 real shared agent calls: 8 now voicemail (5 were "completed", 1 "no-answer", 1 already voicemail, plus an earlier screener); the one real conversation stays completed.
- Not done: records already misread are unchanged.
- Added call-screener wording (the 43 s call at 7:50 PM, where the agent talked to a screener). Kes: "add the screener, then commit and deploy".
- Day close (8:58 PM CT): 13 Cold Lead GHL handoffs, 8 with results, 5 (7:05-7:51 PM) with none and no error logged; 94 cold calls queued for 12-04 from 11:00 AM; no failed jobs or exceptions since 6 PM. New Lead dialer off (Kes: new leads are Explorers handled by Rose/Taiwo).

## 2026-12-03 - Shared agent voicemail rule DEPLOYED (about 9:03 PM CT, merge 6ebebe6)
- Tests before commit: 3220 passed, 117 skipped, 7 known earlier failures. All 10 real shared agent calls replayed: 9 read as voicemail, the one real conversation stays completed.
- Backup first: /root/backups/pre-voicemail-20261204-0302.sql.gz (244M, gzip test ok).
- Live checks 9:07 PM CT: all services up; api, dashboard-api, public health and page 200; 0 error lines; no failed jobs, exceptions or overdue jobs; new rule confirmed in a worker. Switches: cold = shared_voice_agent, new = off, shadow off, nothing paused.
- Not verified: a new live GHL call read under the rule (none due until 11:00 AM CT 12-04). 5 handoffs from 7:05-7:51 PM still have no result; their readers are pending (next look 9:13 PM).
- Not done: records misread before this deploy are unchanged.

## 2026-12-04 - Off-hours GHL calls triaged; screener rule fixed (NOT committed, NOT deployed)
- Alert "called outside allowed hours" was correct: 3 calls handed to GHL the evening of 12-03 were placed 7:25-8:03 AM CT. Why GHL held them is unverified. 2 more handoffs from 12-03 evening still had no result at 10:30 AM.
- Bug found: the 12-03 screener rule read a real 146 s conversation (ended "not interested") as voicemail. With Kes's approval, Cora's not-interested handling was applied to that one lead at 10:57 AM CT: 4 queued jobs cancelled, lead closed, GHL accepted AI Campaign=No.
- Kes: stay on GHL, no switch back to Synthflow. Kes set the voice agent hours to 10 AM-8 PM CT, matching the workflow. GHL screens still include Saturday and Sunday; Cora's cold window is weekdays only.
- Fix built on branch fix/shared-agent-screener-person (spec/57 correction). Tests: 3229 passed, 117 skipped, 7 known earlier failures; ruff clean on the changed file. Replay of 20 real shared agent calls: the misread conversation becomes completed, 2 recordings from this morning become voicemail, the other differences are 12-03 records saved before the voicemail rule.
- Not done: no deploy; stored records unchanged; the "please continue only if you wish to proceed" screener still reads as completed.

## 2026-12-04 - "Not interested" handling verified (read only; gaps NOT fixed)
- Answered calls: works. 24 people in 60 days, all closed, nothing queued now.
- Text replies: the opt-out step gets the GHL contact id while Cora's lead is keyed by phone, so the Cora lead is not closed and its jobs are not cancelled (6 replies; 5 have a lead record, none closed; 2 were called afterwards).
- A closed lead is restarted if GHL sends it to a campaign again (enter_campaign and the dial job do not check "closed"): 2 of the 24 were called again weeks later.
- By code: a long or unclear "not interested" reply waits for review without being closed.
- Fix proposed to Kes; waiting for approval.

## 2026-12-04 - "Not interested" cool-off and reply matching built (NOT committed, NOT deployed)
- Kes: "not interested" removes all remaining steps of the cycle; the person may be recontacted after about 2 months.
- Cause confirmed: all lead rows are keyed by phone; replies carry the GHL id. Correction to the note above: follow-up texts and emails after a text "not interested" were already withheld at send time; calls and the lead record were the gap.
- Built: spec/36 addendum 2026-12-04. No migration; no records changed. Past "not interested" replies are honoured by the new checks through the phone stored on their record.

## 2026-12-04 - Approved for deploy: screener fix and "not interested" cool-off
- Kes: "deploy". Final tests: 3241 passed, 131 skipped, 7 known earlier failures; opt-out and cool-off database tests passed on a temporary local database. Read-only preview on live data: of 206 people with a queued call, the new check stops 2 (wrong number / invalid).

## 2026-12-04 - Deploy of 98e93ad (11:44 AM CT) broke web requests; hotfix approved
- The rebuild pulled opentelemetry-api 1.46.0 (released 17:20 UTC, 11:20 AM CT): every api / dashboard-api request returned 500 (TypeError in get_logger). Workers unaffected. Reproduced locally; 1.45.1 works.
- Fix: cap opentelemetry-api<1.46 in pyproject.toml. Kes approved commit and redeploy.
- Open: requests received while down need checking (log saved on the server); dependencies are not locked, so any rebuild can pull a breaking release.

## 2026-12-04 - DEPLOYED: screener fix, "not interested" cool-off, and the hotfix (d91a4f6)
- 11:44 AM CT first deploy (98e93ad). Backup: /root/backups/pre-not-interested-20261204-1143.sql.gz (244M, gzip test ok). Web requests failed until 12:42 PM CT (about 58 minutes).
- 12:42 PM CT hotfix live: api, dashboard-api, public health and dashboard page 200; all services up; no failed, overdue or stuck jobs, no new exceptions; no 500s since restart. New screener rule reads the misread call as completed.
- Lost while down: 82 campaign intake requests (78 Cold Lead, 4 New Lead) got an error. Request bodies are not logged; they need re-sending from GHL. Failed-request log on the server: /root/backups/api-500-window-20261204.log. No intake request had arrived in the 3 minutes after the restart.
- Found, older than this deploy: delivery_sync hits "value too long for type character varying(12)" in the content audit, which aborts the transaction; the 12:42 run had 22 errors across 24 conversations and 0 replies. Seen in database logs from 11-20; today from 8:57 AM CT. Whether skipped replies are read later is NOT verified.
- Not covered: the lead from the misread call is closed with GHL AI Campaign=No but has no "not interested" record, so the cool-off does not hold a GHL re-send for that one lead.
- No live reply or new campaign entry has been observed going through the new code.
- Open: lock dependency versions.

## 2026-12-04 - Reply reading repaired and library versions locked (branch fix/reply-sync-and-version-lock; NOT committed, NOT deployed)
- Cause: staff-recipient emails were saved under a 16-character kind into a 12-character column; the refused insert aborted the whole pass (spec/35 correction). In database logs since at least 11-20.
- Read-only search of the last 72 h in GHL: 27 inbound texts/emails, 1 never stored: a "Stop" text at 12:40 PM CT 12-04. GHL already has permanent SMS do-not-disturb on that contact; no jobs queued. Older than 72 h not checked.
- Kes "go": recorded "not interested" on the misread 7:29 call (1 row, audit entry); the cool-off now holds that lead.
- Version lock: constraints.txt (55 pins from the healthy production image); Dockerfile installs with it; local image build imports the services and serves a request.
- Tests: 244 passed on a temporary database across reply, audit, opt-out and cool-off files; 1 content-flag alert test fails there both with and without this change (not investigated).
- Local test (Kes: "test here"): fake GHL replay of a staff email then a "Not interested" text. Live code: 4 errors, text not stored, lead active, call queued. With the fix: 0 errors, text stored, lead closed, call cancelled. Locked image: api and dashboard-api /health 200 on a temporary database. Reply, audit, opt-out, cool-off and screener tests: 325 passed, 1 known failure (content-flag alert, fails without the change too). Temporary containers removed.

## 2026-12-04 - Approved for deploy: reply-reading fix and version lock
- Kes: "deploy". Pre-deploy: the two reply/audit test files as quoted gave 131 passed, 14 skipped (database cases); full suite 3242 passed, 133 skipped, 7 known earlier failures; local replay and locked-image health checks passed (above). One content-alert database test fails with and without the change.

## 2026-12-04 - DEPLOYED: reply-reading fix and version lock (merge 7ee7776, about 1:51 PM CT)
- Backup first: /root/backups/pre-reply-sync-20261204-1348.sql.gz (244M, gzip test ok). Images built and a request served from the new image before switching.
- Live: all services up; api, dashboard-api, public health and dashboard page 200; no web 500s, error lines or database errors in the minutes after the switch. Two reply-reading runs: 0 errors, 14 conversations each, replies 2 and 2.
- Lead intake accepted again: 38 campaign-entry call jobs created after 12:42 PM CT (30 Cold Lead, 8 New Lead); none during the 11:44-12:42 outage. Whether any are re-sends of the 82 failed requests is unknown.
- Read-only search of the last 72 h repeated: still only the 12:40 "Stop" text unstored (GHL SMS do-not-disturb already permanent). Older than 72 h not checked.
- A do-not-call said on a 1:10 PM CT call was applied: lead closed, do-not-call set, no queued jobs, GHL opt-out recorded.
- Open: 82 failed intake requests; early-hours GHL dialing; handoffs without results; one content-flag alert database test fails (older).

## 2026-12-04 - Cold Lead stall fixed: New Lead "Off" now stops New Lead (branch fix/new-lead-off-stops-booking; approved for deploy)
- Found in the 2:30 PM CT hourly check: no Cold Lead call reached GHL from 1:30 to 2:31 PM CT. Cause (read-only dry run): with New Lead Off since 12-03, every held New Lead call was put back in the queue every 60 seconds (hold added 12-02, spec/57 C1). The held calls bunched in the same 5-minute slots; the call-slot rebalancer (unchanged since 10-26) counts every pending call and kept pushing Cold Lead calls later. Dry run: 105 Cold Lead calls moved with the 21 held New Lead calls present, 0 without.
- Kes approved: 22 waiting New Lead calls cancelled (21 at about 2:38 PM CT, 1 more later; audit rows, ids in /root/backups/new-lead-cancelled-20261204*.txt). Cold Lead handoffs resumed at 2:31 PM CT, about one a minute after that; 0 overdue at 3:29 PM CT. 19 of the 21 had no Explorer tag: Rose/Taiwo to cover, or nobody calls them.
- Change (Kes: stop scheduling too, the campaign is not needed): New Lead Off books no call at entry (audit `campaign_entry_skipped`, reason `new_lead_off`) and a New Lead call that still reaches the dial step is cancelled (audit `new_lead_call_cancelled`), never held and never sent to Synthflow. Switching back on calls new arrivals only. Cold Lead Off unchanged (still holds). Replaces "a held call never expires" for New Lead. Dashboard New Lead Off wording updated; spec/57 correction added.
- Tests: 149 passed in the changed files; full suite 3246 passed, 133 skipped, the 7 known earlier failures; ruff app unchanged at 56; dashboard type check clean.
- Open: a re-engaged Cold Lead person is switched to New Lead, so while New Lead is off they are not called (same as under the hold). 14 older handoffs without results not traced.

## 2026-12-04 - DEPLOYED: New Lead Off stops New Lead (8c4619d, about 3:32 PM CT)
- Backup first: /root/backups/pre-new-lead-off-20261204-2131.sql.gz (244M, gzip test ok). Images built and the new api image served /health 200 before switching. The ssh session dropped during `up -d`; the switch had completed (all services up on 8c4619d).
- Live at 3:53 PM CT: public health, dashboard page and dashboard-api 200; running code contains the change; 8 Cold Lead handoffs to GHL since the switch (latest 3:52); 0 New Lead calls waiting or booked; 0 overdue calls; 0 failed jobs; 0 new exceptions. No new lead arrived yet, so the entry skip (`new_lead_off`) and the dial-time cancel have not been seen live.
- One GHL contact-search timeout in a dashboard-api background lookup (GHL slow; all dashboard endpoints 200); not related to this change.

## 2026-12-04 - "Free" removed from GHL call wording; spoken web address never flagged (branch fix/call-wording-no-free; approved for deploy)
- Five ghl_content_flag alerts (12-04, 7:54 AM to 3:34 PM CT calls) verified real: the shared agent said "free" because Cora's own call steps and facts said "the free Explorer plan" / "(free start)" (3 times each, confirmed in the live-built fields and on two flagged contacts' GHL fields). Kes's pasted GHL agent prompt has no "free".
- Kes: remove "free" from call steps and facts; keep it only inside the address training.colaberry.com/start-free; a spoken address must never be flagged. Wording v2 (c5-v2, cold-v2) for Cold Lead and New Lead. Voice audit now also exempts the address path ("slash start dash free") and "start dash free" opening an agent turn (address cut between turns, seen on a real 12-04 call). Specs 35 and 57 updated.
- Tests: 127 passed in the changed areas; full suite 3255 passed, 133 skipped, the 7 known earlier failures; ruff app unchanged at 56. Read-only replay of 3 days of transcripts: the new rule exempts only the cut-in-two address; every other agent "free" stays flagged.
- Not done: the alert line still says "fix it in GHL Voice AI" for the shared agent (the source was Cora's wording); other GHL agents outside Cora also said "free" in the last 3 days.

## 2026-12-04 - DEPLOYED: no "free" in call wording (d5e934c, about 4:36 PM CT)
- Backup first: /root/backups/pre-no-free-20261204-2235.sql.gz (244M, gzip test ok). New image served /health 200 and built Cold Lead wording cold-v2 with 0 "free" outside the address before switching.
- Live: all services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch. First call handed to GHL after the switch (4:37 PM CT): its facts and steps fields in GHL hold 0 "free" outside the address, address kept.
- Kes approved: the 5 verified ghl_content_flag alerts resolved (audit rows, operator kes). Five older acknowledged content alerts left as they were.
- Watch: the agent may still say "free" on its own; those calls are still flagged (correctly).

## 2026-12-04 - The "free" ban stated in every prompt (branch fix/ban-free-in-every-prompt; approved for deploy)
- Kes: nothing told the agents not to say "free"; the ban must be stated everywhere, in any parameter or prompt, except the web address.
- One sentence, offer.FREE_WORD_RULE, now verbatim in: GHL shared agent call steps (c5-v3, cold-v3), Synthflow cold, warm and inbound scripts (which no longer say "free" outside the address; "at no cost" became "$0"), GHL texting prompt, the SMS and email writers, and the vm_sms_notice, vm_followup_generator, vm_content_generator and student_summary_generator families. Judges and classifiers left out on purpose (they write nothing a lead sees).
- tests/unit/test_free_word_rule.py (22 checks) fails if any prompt loses the rule. Full suite 3276 passed, 133 skipped, the 7 known earlier failures; ruff app unchanged at 56.
- Kes reports the GHL agent's own prompt updated in GHL (not read by Cora). Synthflow inbound agent: push with execution/update_synthflow_inbound_prompt.py at deploy.

## 2026-12-04 - DEPLOYED: the "free" ban stated in every prompt (4dd2968, about 4:58 PM CT)
- Backup first: /root/backups/pre-free-rule-20261204-2257.sql.gz (244M, gzip test ok). New image served /health 200 and built cold-v3 with the rule in the call steps before switching.
- Live: all services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- Synthflow inbound agent (f98454c1) updated with Kes's go: dry run showed only the rule, "at no cost" -> "$0", and refreshed orientation / Open House dates (the live prompt still listed the past 12-03 Open House). --apply backed up the old prompt (/root/backups/synthflow-inbound-backup-20261204/), sent only the prompt, read it back: "prompt updated and verified; no other agent setting changed."
- Newest GHL handoff after the switch: its call_script field carries the rule; call_facts has no "free" outside the address. One other 4:58 PM handoff's steps field lacked the rule (most likely written by the old worker during the switch minute; recheck in the next hourly report).
- Kes reports the GHL agent's own prompt updated in GHL; Cora cannot read that prompt (GHL refuses agent reads with Cora's keys), so it is not verified here.

## 2026-12-04 - Unanswered GHL calls read from the conversation (branch fix/shared-voice-unanswered-calls; approved for deploy)
- Found: 32 handoffs had no result. GHL placed 26 of those calls but none connected (11 failed, 8 busy, 7 no answer). GHL writes no Voice AI call log for an unconnected call; it is only an outbound call record in the contact's conversation (meta.call.status). Cora's reader only read Voice AI logs, so these were invisible: hourly reports and the 12-04 Basecamp update under-counted unanswered calls. There is no GHL webhook; Cora polls.
- Fix: when no Voice AI log matches, the reader reads the conversation (conversations-scoped key) and, if the first outbound call after the field write never connected and is at least 10 minutes old, records it (call id ghlmsg-<message id>). Cora's call processing logs it with no follow-up, the same as Synthflow's busy / no-answer / failed. A Voice AI log always wins; an unreadable conversation means look again.
- Tests: 16 new checks in tests/unit/test_shared_voice_result.py; reader suites 164 passed; full suite 3290 passed, 133 skipped, the 7 known earlier failures. Spec 57 correction note added.
- Read-only dry run on live data (old image, new rule): would record exactly 11 failed, 8 busy, 7 no-answer; 8 left waiting (4 with no call in GHL, the rest recent). Oldest unread handoff 12-03 7:05 PM CT, inside the 36-hour window, so the deploy picks all of them up on their next look.
- Basecamp correction posted for Ali (comment 10578054584).
- Open: 4 handoffs with no call at all in the GHL conversation (GHL not yet dialed, or workflow did not fire).

## 2026-12-04 - DEPLOYED: unanswered GHL calls read from the conversation (4c2a93b, about 5:47 PM CT)
- Backup first: /root/backups/pre-unanswered-20261204-2345.sql.gz (244M, gzip test ok). New image checked before the switch: the new rule and the reader's conversation input present.
- Live: all services up; public health, dashboard page and dashboard-api 200; no tracebacks in the first 10 minutes.
- Right after the switch: 0 calls recorded from conversations, 32 handoffs waiting (expected: each waiting handoff is read again on its own schedule, up to an hour apart). Confirmation of the 26 being recorded follows in the next note or hourly report.

## 2026-12-04 - Numbers GHL cannot dial are never handed over (branch fix/skip-numbers-ghl-cannot-dial; approved for deploy)
- Found: 4 handoffs had no call at all in GHL. Kes's GHL execution logs: "Contact has invalid phone number" and "Cross-country calling not allowed. Caller country: US, Contact country: CA" (3 Canadian area codes, 1 impossible area code). A refused call leaves nothing Cora can read; GHL's workflow-log API answers 403 "workflow API is not enabled for location" even after Kes added the workflows.logs scope.
- Fix: inside the handoff, before any claim or write, Cora checks the number on the GHL contact with Google's phonenumbers library (new dependency, pinned 9.0.40). Invalid, or outside app_config shared_agent_callable_countries (default US), returns not_dialable: the running dial job is cancelled, an audit row shared_voice_not_dialable keeps the reason, no alert. Allowing Canada later = set the config to "US,CA".
- Tests: tests/unit/test_phone_region.py (23) and 2 dial-job checks; related suites 200 passed; full suite 3315 passed, 133 skipped, the 7 known earlier failures. Spec 57 note added.
- Live dry run (read-only, throwaway container): handed to GHL 165 = 161 ok, 3 Canada, 1 invalid; waiting Cold Lead 173 = 167 ok, 4 Canada, 2 invalid; connected calls that would have been blocked: 0.
- Known: Puerto Rico counts as outside the US (unverified how GHL treats it; none in current lists). No dashboard switch for the country setting yet.

## 2026-12-04 - DEPLOYED: numbers GHL cannot dial are never handed over (35eac2a, about 6:12 PM CT)
- Backup first: /root/backups/pre-dialable-20261205-0011.sql.gz (244M, gzip test ok). New image checked before the switch: phonenumbers 9.0.40 installed; US ok, Canada and invalid numbers flagged.
- Live: all services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- At deploy time: 0 calls skipped yet (the 4 Canadian and 2 invalid waiting calls had not come due). Unanswered-calls fix (4c2a93b) progress: 14 recorded from conversations so far (5 failed, 5 no-answer, 4 busy), backlog still being read.
- Hourly report (session scratch script) now shows calls skipped for numbers GHL cannot dial, and unanswered calls recorded from conversations.
- Open: the 4 already-handed no-call handoffs will still raise the 36-hour no-result warning (they were handed over before this fix); resolve those alerts when they appear.

## 2026-12-05 - No GHL handoff after 6:45 PM Central; undialable handoffs not waited for (branch fix/ghl-late-calls-and-not-dialable-results; approved for deploy)
- Found: 6 Cold Lead calls rang at 7:25-8:17 AM Central on 12-04 and 12-05 (Saturday), raising a critical calling_window_violation alert. All were Eastern numbers handed to GHL between 7:00 and 7:51 PM Central: GHL holds a call that would ring after 8 PM in the person's time zone and rings it the next morning, any day. They ran that late because the cadence repeats a call 2 days later at the same clock time, and some were pushed later by the slot rebalancer. GHL was not backed up (about 33 handoffs an hour, dialed in about 3 minutes).
- Fix 1 (Kes: one cutoff for every call): the pre-call check holds any call at or after 6:45 PM Central and sends it to 10 AM on the next day both GHL and the campaign allow (Cold Lead Mon-Fri: Friday evening -> Monday). Plus, at deploy, Cold Lead booking window end 20 -> 19 (app_config cold_lead_active_end_hour). A first version used per-time-zone cutoffs; Kes rejected it as backwards.
- Fix 2: the result reader closes a handoff whose number GHL cannot dial (invalid, or outside shared_agent_callable_countries) at its first empty look (error not_dialable:<reason>, no alert) instead of a 36-hour shared_voice_no_result warning.
- Tests: tests/unit/test_ghl_late_calls.py; related suites 249 passed; full suite 3335 passed, 133 skipped, the 7 known earlier failures. Dry run on 203 real handoffs: all 6 next-morning calls prevented, about 13 calls a day moved to the next weekday morning.

## 2026-12-05 - DEPLOYED: 6:45 PM Central last handoff + undialable handoffs not waited for (dc7673e, about 9:25 AM CT Sat)
- Backup first: /root/backups/pre-late-cutoff-20261205-1524.sql.gz (245M, gzip test ok). New image checked before the switch: 6:44 PM not late, 6:45 PM late, Friday 7 PM -> Monday 10:00.
- Live: all services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- With Kes's go: app_config cold_lead_active_end_hour 20 -> 19 (set_config_value, audit row, updated_by kes). Resolved, as operator kes with notes and audit rows: the shared_voice_no_result alert (Canadian number, Thu 7:15 PM handoff; resolved email sent by the normal path) and the calling_window_violation alert (6 early calls). After: 0 open exceptions, 0 open calling alerts.
- Fix 2 seen live: the Fri 10:15 invalid-number handoff closed itself (not_dialable:phone_invalid). The two Canadian handoffs (Fri 10:20, 3:39 PM) close at their next look.
- Still waiting at 9:27 AM Sat: two Friday-evening handoffs (7:00 PM Central-area number, 7:10 PM Eastern number) already inside GHL; GHL may still ring them today. If it does after the resolve, the calling-hours alert reopens by design (calls after the resolve).

## 2026-12-05 - Open House reminder goes to Kes only (branch fix/open-house-reminder-kes-only; approved for deploy)
- Kes: the Eventbrite / RSVP-link reminder (day after each Open House) and the daily "no clear Open House date" alert go to his address only; Jackie removed. Recipients = alert_email_to only (on the server: one address, Kes).
- Not changed: the Open House roll notice (open_house_date_rolled) still goes to Kes, Ali and Jackie.
- Spec 32 recipients line updated. Tests: Open House reminder, roll and date-expiry 36 passed, 15 skipped (Postgres-only, skipped before too).

## 2026-12-05 - DEPLOYED: Open House reminder to Kes only (21f328b, about 9:46 AM CT Sat)
- Backup first: /root/backups/pre-oh-reminder-20261205-1545.sql.gz (245M, gzip test ok). New image checked before the switch with the live settings: 1 recipient, Jackie not included.
- Live: 8 restarted services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- Next send: the day after the next Open House (not observed yet).

## 2026-12-05 - Open House roll notice: Jackie removed (branch fix/open-house-roll-notice-no-jackie; approved for deploy)
- Kes: the roll notice (open_house_date_rolled: date moved to the next Open House, old RSVP link cleared, set the new Eventbrite link) now goes to Kes (alert_email_to) and Ali only. Jackie's address is gone from app code (unused JACKIE constant removed).
- Spec 32 updated. Tests: Open House roll, date-expiry and reminder 36 passed, 15 skipped (Postgres-only, skipped before too).

## 2026-12-05 - DEPLOYED: Open House roll notice to Kes and Ali (86b6a09, about 10:17 AM CT Sat)
- Backup first: /root/backups/pre-roll-notice-20261205-1616.sql.gz (245M, gzip test ok). New image checked with live settings before the switch: 2 roll recipients (Kes, Ali), Jackie not included.
- Live: 13 services up; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- Next send: when the next Open House date passes and rolls (not observed yet).

## 2026-12-06 - GHL result reader: stuck "ringing" and calls dropped at pickup (branch fix/ghl-reader-stuck-and-dropped-calls)
- Found (Kes pasted two resolved shared_voice_no_result alerts, Sun 12-06): both Friday-evening handoffs WERE called by GHL. 7:00 PM handoff: called 7:03 PM, conversation record "completed", 1 second, no Voice AI log (picked up, dropped before the agent spoke). 7:10 PM handoff (Eastern number, held overnight): called Sat 9:10 AM, conversation record call status stuck on "ringing" while the message status is "failed". The reader recognised neither, so both waited 36 hours and warned. 2 of 203 handoffs.
- Fix (app/core/shared_voice_result.py): a non-final call status (ringing, in-progress, initiated, queued, blank) falls back to the message's own status; a "completed" record of 3 seconds or less with no Voice AI log, at least 60 minutes old, is recorded as no-answer, end reason dropped_at_pickup (no follow-up, no alert). Threshold from live data: 60 of 60 calls that reached the agent showed 6+ seconds in the conversation record.
- Tests: 11 new cases in tests/unit/test_shared_voice_result.py (one existing test given a realistic 40-second duration); reader, late-call and handoff suites 169 passed; full suite 3347 passed, 133 skipped, the same 7 known earlier failures. Read-only dry run of the new reader on the live timed-out handoffs: 7:00 PM -> no-answer/dropped_at_pickup, 7:10 PM -> failed, Thursday Canadian handoff -> nothing (no call was made), as expected.
- Spec 57: CORRECTION 2026-12-06 note.
- Not done: the two Friday handoffs are not re-read (their reader stopped at 36 hours); recording them needs a one-off approved data step.

## 2026-12-06 - DEPLOYED: GHL reader reads stuck "ringing" and dropped-at-pickup calls (07755c3, about 10:25 AM CT Sun)
- Backup first: /root/backups/pre-reader-dropped-20261206-1622.sql.gz (245M, gzip test ok). New image checked before the switch: completed 1 s -> no-answer, ringing + failed -> failed, completed 6 s left alone.
- Live: all 13 services running; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- With Kes's go, the two Friday-evening handoffs were re-read once through the normal reader (ingest_handoff_result on the new code; audit action shared_voice_result_recorded_late, operator kes): both ingested from the conversation, and process_call_event scheduled for each. Their 36-hour alerts were already resolved. After: 0 open exceptions, 0 active alerts.
- Processed live: Fri 7:03 PM call -> no-answer, end reason dropped_at_pickup; Sat 9:10 AM call -> failed. Both Cold Lead, no follow-up, as designed.

## 2026-12-08 - GHL call sorting: cut-off voicemail greetings are voicemail (branch fix/ghl-voicemail-fragments; approved for deploy)
- Found (Kes asked about the dashboard): Cold Lead pickup showed 44% for the week of 12-07 (Synthflow weeks: 11-14%). Reading all 93 "completed" calls: about 11-15 reached a person. The rest were voicemail scraps the agent hung up on in 2-7 seconds (part of a number, "Message for <name>", "Not available. At the tone"), screeners whose recording started mid-sentence, and 8 silent 42-67 second calls. Each went to call analysis -> partial_engagement -> lead marked cold, no further calls (instead of the next voicemail step).
- Fix (app/core/shared_voice_result.py, classify_call): the person's side is judged sentence by sentence; voicemail when every sentence is machine wording (screener, greeting, recording, cut-off fragment, 2+ numbers read out) or filler and at least one is machine wording. Any sentence a person would say keeps it a conversation. A call where the person's side never speaks is voicemail at any length (replaces the 25-second limit of 12-03; Kes approved with the deploy).
- Tests: 39 new real-call cases (25 voicemail, 14 people) and 2 silent-call cases updated in tests/unit/test_shared_voice_result.py; 146 passed; full suite 3384 passed, 133 skipped, the same 7 known earlier failures. Read-only dry run on all 329 GHL calls: 71 of 93 (week of 12-07) and 71 of 94 (week of 11-30) move to voicemail; no real conversation moves.
- Spec 57: CORRECTION 2026-12-08 note.
- Not fixed: a name read out before "is not available", a recorded Bible verse, a reservations line, a business receptionist still read as answered.
- Not done: the 142 past calls keep their old label and their leads stay cold until an approved repair (dry run next).

## 2026-12-08 - DEPLOYED: GHL cut-off voicemail greetings are voicemail (5ea5ef3, about 7:45 AM CT Tue)
- Backup first: /root/backups/pre-vm-fragments-20261208-1343.sql.gz (246M, gzip test ok). New image checked before the switch: "Four seven" 2 s -> voicemail, "Hello? Who is this?" -> completed, silent 65 s -> voicemail.
- Live: all 13 services running; public health, dashboard page and dashboard-api 200; no tracebacks after the switch.
- Repair dry run (read-only): 142 past GHL calls would be relabelled (12-03: 7, 12-04: 62, 12-05: 2, 12-07: 71), one per lead. 139 Cold Lead leads would get their missed voicemail step (82 first retry call in about 2 hours, 46 retry in 2 days, both with the missed-call text/email; 13 final step, campaign closed in GHL). Relabel only: 1 closed lead, 2 leads already finished, 1 New Lead lead (New Lead is off). Waiting for Kes's approval.

## 2026-12-08 - DONE: false-pickup repair (Kes approved, about 7:50 AM CT Tue)
- Backup first: /root/backups/pre-false-pickup-repair-20261208-1349.sql.gz (246M, gzip test ok). One-off script mirroring process_voicemail_tier, one commit per lead, idempotent (skips calls already relabelled), audit action false_pickup_repaired (operator kes, old status/intent/tier kept in context).
- Done: 142 GHL calls relabelled voicemail (intent cleared). 125 Cold Lead retry calls booked through the normal slot-aware path (80 first retry, 13 second, 32 third); 13 leads at their last step got the normal finalization (AI Campaign = No in GHL); 4 relabel only (closed or finished leads, 1 New Lead call). Kes's choice: NO missed-call texts or emails (calls were 1-5 days old).
- After: 0 false pickups left by the new rules; 142 audit rows; no new exceptions, no tracebacks. Week of 12-07 Cold Lead now 211 calls, 22 answered (10%), 146 voicemail (69%).
- Retry call times: 80 today 9-11 AM CT (the 9 AM ones move to 10 AM by the window check), 45 Thu 12-10 7-8 AM CT (move to 10 AM the same way).
- Not verified: the 13 GHL AI Campaign = No writes (no error raised; not read back from GHL).

## 2026-12-08 - Explorer Call Queue page: report at the top (branch feat/explorer-queue-dashboard; approved for deploy)
- Kes asked for an Explorer report on the dashboard. The existing /explorer-queue page now opens with: last 7 days (on the list, added, came off, staff calls, reached), is it running (switch, last run, next run, last send to Ali, open errors), who is waiting (never called by time on the list, stage, score band, callback hold), why people came off (7 days / all time), a 14-day trend, and rows of Ali's ranking not added (last run). Counts only. Older sections kept below.
- Code: dashboard_metrics.get_explorer_queue_report / get_explorer_queue_health; /dashboard/explorer-queue returns them as report / health; ExplorerQueueReport.tsx. Spec 49: "Dashboard report" section.
- Tests: 2 new in tests/unit/test_explorer_queue_dashboard.py; full suite 3389 passed, 133 skipped, the same 7 known failures; UI type check passes. Read-only run on live data: 47 on the list (30 never called), 15 added and 68 came off in 7 days, 36 staff calls, 7 reached; 174 listed since Nov 4, 127 came off (120 left Ali's ranking, 6 reached, 1 not interested).

## 2026-12-08 - DEPLOYED: Explorer Call Queue report (efa220e, about 8:35 AM CT Tue)
- Backup first: /root/backups/pre-explorer-report-20261208-1431.sql.gz (246M, gzip test ok). New image checked before the switch on live data (47 on the list, 15 added, 68 came off, 36 staff calls, 7 reached; 0 open errors).
- Live: all 13 services running; /explorer-queue page 200; /dashboard/explorer-queue returns report and health with the same numbers; dashboard-api and public health 200; no tracebacks. The live frontend build contains the new report.
- Not checked: the page as drawn in a browser (no browser here); Kes to look.

## 2026-12-09 - Second round of GHL false pickups (branch fix/ghl-false-pickups-round2; Kes approved commit, push and deploy)
- Problem: on 12-08, 25 of the 33 Cold Lead calls read as answered were machines (greeting scraps, call screeners, a phone menu). Each went to call analysis, came back partial_engagement, and the lead was marked cold with no retry. GHL gives no machine/voicemail outcome: the Voice AI call log has none, the conversation call record says "completed", and the Voice AI dashboard showed "Completed" for these calls (checked read-only 12-09).
- Fix (classify_call, transcript only): recording-only wording settles a short call even beside a stray scrap; new screener, greeting and menu wording; "(unintelligible audio)" only = voicemail so the lead keeps its retry (Kes's choice); a refusal ("stop calling", "wrong number", "not interested", ...) is never relabelled. Spec 57: CORRECTION 2026-12-09.
- Compared against a second detector built on GHL's AI call summary (Kes asked; scratch only, not committed). On all 503 GHL calls with a transcript: transcript rules missed about 15 machines and 0 people; summary missed about 78 machines (silent calls, network recordings and screeners described as "the user") and called 1 real person a machine. Transcript rules kept. Possible follow-up, not built: the summary as a backup on calls of 10 s or less (about 12 more machines, 0 errors on this data, but tuned on it; test on new days first).
- Tests: tests/unit/test_shared_voice_result.py 179 passed (19 new voicemail shapes, 14 must-stay-a-person); full suite 3421 passed, the same 7 known failures as before the change; ruff clean on changed files.
- Repair dry run (read-only, new rules loaded in memory): 23 calls (12-08: 18, 12-07: 2, 12-04: 3), one per Cold Lead lead, every one read and confirmed a machine. Step: 22 retry calls (15 in about 2 hours, 7 in 2 days), 1 final step (AI Campaign = No in GHL). Not run: needs Kes's approval after deploy; no texts or emails, as on 12-08.
- Open: 2 real conversations from 12-04 are still stored as voicemail from an older rule (the new rule reads them correctly); not relabelled.

## 2026-12-09 - DEPLOYED: second round of GHL false pickups (b192ddc, about 7:25 AM CT Wed)
- Backup first: /root/backups/pre-false-pickups-r2-20261209-1323.sql.gz (247M, gzip test ok). Merged into feat/ghl-call-conversation-sync (fast-forward) and pushed; Hetzner rebuilt with up -d --build.
- Live: 13 of 13 services running; api and dashboard-api health 200; no tracebacks after the switch. New image checked: "replay your message ... continue recording" -> voicemail, "Stop calling." -> completed, "leave your name ... why you're calling" -> voicemail, "Speaking." -> completed, "(unintelligible audio)" -> voicemail.
- Not done: the repair of the 23 past calls (waiting for Kes's approval). Not checked: a new live GHL call through the new rules (none yet since the deploy).

## 2026-12-09 - DONE: false-pickup repair round 2 (Kes approved, about 7:27 AM CT Wed)
- Backup first: /root/backups/pre-false-pickup-repair-r2-20261209-1325.sql.gz (247M, gzip test ok). Dry run on the live rules just before: 23, same breakdown as the pre-deploy dry run.
- Done (same one-off method as 12-08, audit action false_pickup_repaired, reason "false pickup round 2"): 23 GHL calls relabelled voicemail; 22 Cold Lead retry calls booked through the normal path (15 Wed about 9 AM CT, moved to 10 AM by the window check; 7 Fri about 7 AM CT, moved to 10 AM the same way); 1 lead at its last step got the normal finalization (AI Campaign = No in GHL). No texts or emails.
- After: 0 false pickups left by the live rules; 23 audit rows; no new exceptions, no tracebacks.
- Not verified: the 1 GHL AI Campaign = No write (no error raised; not read back from GHL).

## 2026-12-09 - Dec 4 GHL calls verified (read only, no records changed)
- All 183 Dec 4 GHL calls checked against the live rules (131 voicemail, 18 completed, 11 no-answer, 13 failed, 10 busy; 65 already relabelled by the 12-08/12-09 repairs). Only 2 stored labels differ from the live rules, both real people stored as voicemail by the 12-03 screener rule:
  - 7:29 AM, 146 s, ended "not interested": already handled on 12-04 with Kes's approval (lead closed, AI Campaign = No). Outcome correct; only the label is off. Left as is.
  - 11:21 AM, 50 s, screener then "Hi. Hello? Yes." and the call ended: the lead stayed on the voicemail cadence (called again 12-07, one call pending). Re-analysing would likely mark it cold with no retry, so left as is.
- Standing (Kes, 12-09): if the transcript rules show new misses, adding GHL's AI call summary as a backup check is approved. Settled facts, do not re-ask: GHL runs on Central time; GHL calls cut off at 6:45 PM Central and Cold Lead booking ends at 7 PM (12-05).

## 2026-12-09 - Monday's 14 GHL "no result" alerts: triaged, resolved, and one email per problem (branch fix/one-alert-per-exception-type; Kes approved commit, push and deploy)
- Found (read only): of 226 handoffs on Mon 12-07, GHL never placed 14 (13 in a row 1:00-1:16 PM CT, plus 11:52 AM). Fields written and verified; GHL shows no Voice AI log and no conversation call record after the write; no GHL activity in the 24 h before, so not the one-call-a-day rule. Most likely the GHL workflow did not fire for about 16 minutes (GHL side, unverified; GHL workflow history would show it). Leads not stuck: 13 have a call booked 12-09 10-11 AM CT, 1 is closed.
- The reader correctly waited 36 h and raised shared_voice_no_result, but the new_exception alert emailed once per row: 14 emails to Kes and Ali for one problem.
- Done (Kes approved): the 14 open exceptions resolved as kes with one note and an audit row each (same writes as the dashboard Resolve), ONE resolved email for the group. 0 open after.
- Fix (app/services/alerting.py _evaluate_new_exceptions): while another OPEN exception of the same type was already emailed, a new one is recorded but not emailed; after all of that type are resolved, the next emails again. Spec 30 updated.
- Tests: 4 new in tests/unit/test_alerting.py (36 passed); full suite 3425 passed, the same 7 known failures; ruff clean. The new query replayed on live data inside a rolled-back transaction: it runs on Postgres and would send 0 further emails for Monday's 14.

## 2026-12-09 - DEPLOYED: one new_exception email per problem (5b2232a, about 7:45 AM CT Wed)
- Backup first: /root/backups/pre-one-alert-20261209-1344.sql.gz (247M, gzip test ok). Merged into feat/ghl-call-conversation-sync and pushed; Hetzner rebuilt with up -d --build.
- Live: 13 of 13 services running; api and dashboard-api health 200 (the first probe ran while the rebuild was still restarting the api and was refused; re-checked once up); new rule present in the worker image; no tracebacks after the switch.
- Not checked: a real new exception going through the new rule (none since the deploy). Expect: the first of a type emails, a second of that type while the first is open does not.

## 2026-12-09 - Explorer feed came back without GHL links; 47 taken off Rose's list (branch fix/explorer-feed-without-links; Kes approved commit, push and deploy)
- Found (read only): the 7:05 AM CT run read 105 feed rows, all with ghl_url empty (skipped_no_ghl_url 105), so it matched no one and added ent-out-left-queue to all 47 tagged contacts (exit left_feed). Drained contacts never re-enter by the job, so they stay off until restored by hand.
- Ali's feed never had name or ai_summary (docstring: "The payload has no name/email"); the GHL summary column fills from "reasons". Only ghl_url is missing.
- Rose's Smart List filter (saved by Kes): ent-priority-call Is, and Is not ent-out-left-queue / ent-out-connected-call / ent-out-enrolled / ent-out-not-interested / ent-out-wrong-number.
- Done (Kes approved): 4 contacts that left the feed 11-22..11-30 without the tag were tagged ent-out-left-queue, read back 4/4, audit action explorer_left_queue_tag_backfill. List now empty (correct for today).
- Email to Ali asking to restore ghl_url on every row: sent by Kes 12-09.
- Fix: left_feed exits now also need the feed read to the end (result.complete; previously only logged) and at least half the rows with a usable GHL link (FEED_MIN_LINKED_SHARE 0.5; normal days 80-92%). Otherwise the run records "feed links missing: n of total ..." and the daily job raises one explorer_feed_links_missing warning exception. Spec 49 addendum.
- Tests: 5 new in tests/unit/test_explorer_queue_service.py; full suite 3430 passed, the same 7 known failures (also fail without this change); ruff clean on changed files.
- Open: after Ali restores ghl_url, dry run then restore the 47 (remove ent-out-left-queue in GHL, clear drained_at/exit_reason) - needs Kes's go.

## 2026-12-09 - DEPLOYED: Explorer feed-links safety check (5b105b4, about 9:15 AM CT Wed)
- Backup first: /root/backups/pre-explorer-links-20261209-1513.sql.gz (247M, gzip test ok). Merged into feat/ghl-call-conversation-sync (fast-forward) and pushed; Hetzner rebuilt with up -d --build.
- Live: 13 of 13 services running; api and dashboard-api health 200; worker image has FEED_MIN_LINKED_SHARE 0.5; no tracebacks after the switch. Next Explorer run pending Thu 12-10 7:05 AM CT.
- Not checked: a real run through the new check (first is 12-10 7:05 AM). If Ali has not restored ghl_url by then, expect no left-feed exits and one explorer_feed_links_missing email.

## 2026-12-09 - Explorer status after deploy (Kes)
- Email to Ali sent (by Kes). Restoring the 47 is ON HOLD until Ali replies and restores ghl_url; then dry run, then Kes's go.

## 2026-12-10 - Explorer: feed still without links; 41 of the 47 restored to Rose's list (Kes approved)
- Alert 315dd1f3 (explorer_feed_links_missing, 13:07 UTC) was correct: run 0faaebd1 read 107 rows, 0 with ghl_url, removed nobody. Re-read of the live feed at 14:38 UTC: 107 rows, complete, 0 with ghl_url. No reply from Ali since 12-09. Leave the alert open until links return.
- Matched the 47 drained on 12-09 to today's feed by enrollment_id (stored for all 47): 41 still in the feed, 6 not (kept off).
- New one-off `execution/explorer_restore_left_feed.py` (preview -> CSV -> `--apply` reads that CSV and re-checks each contact) + `tests/unit/test_explorer_restore_left_feed.py` (8 pass, ruff clean). Hold rules: not in feed, AI Campaign = Yes, queue tag missing, left-queue tag already removed, connected-call or Rose outcome tag, connected call after tagged_at.
- Applied ~15:00 UTC (script copied into the running worker-quality container, not deployed): restored 41, held 0, failed 0. Removed ent-out-left-queue; wrote today's score (34 lower, 7 same; range 0-56), band (4 mid->low, 1 high->mid), 1 stage change, why-now text; cleared drained_at/exit_reason. Audit action explorer_left_feed_restore (41 rows).
- Verified independently: DB 41 open with today's score 41/41; 6 held still left_feed; fresh GHL read of all 47 matches Rose's filter (41 on, 6 off), 0 mismatches. Open contacts total 41.
- While links are missing the nightly run cannot refresh these 41 (no link to match) but also removes no one; connected-call exits still work.
- Not committed: the script, test and this note. Open: Ali to restore ghl_url; first run after his fix should show >= 50% linked rows and refresh scores. 61 feed people new to the list cannot be added until links return.

## 2026-12-10 (later) - Nudge to Ali sent; dashboard alert is the same one
- Kes sent the follow-up to Ali in the 12-09 thread "Explorer ranking feed: ghl_url is empty since this morning": still 0 of 107 rows with ghl_url; 41 of 47 put back by enrollment_id, 6 no longer in the feed; nobody new (61) can be added and scores cannot refresh until ghl_url returns; asked him to restore it and say when.
- Dashboard card "explorer feed links missing" (job 39b1d217) is alert 315dd1f3, the only explorer exception in 3 days (status open). Not a new problem.
- Re-read of the live feed at 15:45 UTC: 109 rows, complete, 0 with ghl_url. Still not fixed.
- Keep the alert OPEN (Resolve would re-raise it at the next 7:05 AM CT run while links are missing). Resolve it only after a run shows >= 50% linked rows.

## 2026-12-10 (evening) - Content alerts: 3 staff false alarms traced; "one decision per message" fix built (branch fix/content-check-decide-once, NOT committed)
- Five ghl_content_flag alerts (21:46-23:54 UTC). Cause of the staff ones: GHL Voice AI agents email an "AI Call Recap" to 6 staff contacts after every call (Narendra/trillionsquare, Sohail, "test test1" on aleem@, cora@, amitav@, Shveta). Two recaps at 23:24 UTC: shared_voice_caller's 5-second voicemail to a lead (no hits) and the AI Receptionist's 375-second call with "Marq" (he rang back: "You called me"). The Marq recap quotes the agent DENYING outcomes ("we don't guarantee jobs or placements"): employment words are flagged even in staff mail (Ali 2026-10-15), so it went to the judge.
- Root bug: all 6 copies were cleared 2-0 at 23:25; later passes judged 3 copies again (the judge's cache is in memory only), they split 1-1 and each raised an alert (23:39, 23:49, 23:54). 30-day check: 3 of 20 flags were on already-cleared messages (all today).
- Lead alerts (real, not changed by the fix): Andrew Anderson email from the Conversation AI bot says "free AI learning resources" / "learn for free" -> fix the Conversation AI prompt/KB in GHL (Kes). Patrick Akina outbound call (agent ...68a7ca): "free" only in denials while the caller insisted; suggest the agent never repeats the word; he asked for a human at the end (transfer not checked).
- Fix: `delivery_sync._already_decided` + `DECIDED_KINDS`: a text/email with a content_flag / content_ok / content_int row for the same channel and id is not scanned, judged or alerted again; opt-out-answer flags and staff_seen do not count; unreadable -> check again (fail closed); own savepoint. Spec 35 addendum.
- Tests: new tests/unit/test_content_check_decide_once.py, 14 pass (SQLite stands in for channel_events); both regression tests fail with the guard off. Full unit suite 3452 passed, 133 skipped, same 7 known failures (admin queues, cadence, GHL task payload, inbound CRM task); ruff clean. Query checked read-only on production Postgres: 7 of 7 cases correct.
- Not done: commit, merge, deploy (needs Kes's go). The 5 active alerts stay until resolved on the dashboard (3 staff: resolve now; Andrew: after the GHL text fix; Patrick: after the prompt line).

## 2026-12-11 - DEPLOYED: content check decides each message once (34ea883, 02:57 UTC = 8:57 PM CT Thu 12-10)
- Merged fix/content-check-decide-once into feat/ghl-call-conversation-sync (fast-forward), pushed; Hetzner `git pull && docker compose up -d --build`. No migration, no backup needed (no schema change). Server working tree has a pre-existing local edit to scripts/server_disk_hygiene.sh (left alone; pull was clean).
- Live: 13 of 13 services up; api and dashboard-api health 200; `_already_decided` present in worker-quality, worker-default, api and dashboard-api images. Delivery sync ran after the switch (channel_sync_state updated 03:05:36 UTC); 0 tracebacks in all container logs since 02:57:30; 0 new ghl_content_flag alerts and 0 messages with both a flag and a clear since the deploy.
- Not checked yet: a real re-walk of an already-decided message being skipped (needs a flagged message to come back through a later pass). Check tomorrow with the query in the 12-10 evening entry's debrief (no message id with both content_flag and content_ok after 02:57 UTC).
- Open: Kes resolves the 3 staff alerts; Andrew Anderson alert after the Conversation AI "free" text is fixed in GHL; Patrick Akina alert after the voice agent prompt line; whether Patrick was transferred to a person is unchecked. CLAUDE.md local edit ("Never Email Leads") is Kes's, not committed.

## 2026-12-11 - Who "called" staff on 12-10: nobody; recap emails after two real lead calls (read only)
- No staff member was called. The 6 staff contacts (Narendra/trillionsquare, Sohail, "test test1" on aleem@, cora@, amitav@, Shveta) only received GHL "AI Call Recap" emails at 23:24 UTC.
- Recap "Marq": Rose (GHL user 0swBv9tBNeXeYXPYFBSx) called Marq (cold lead since 2024-12-18, tags cold lead / affordability) at 23:09 UTC, 5 s, during her evening session (60 outbound calls from 22:00 UTC). He rang back the main number at 23:17 ("You called me"); the AI Receptionist (agent 6a97318a65c4b663f8b154a1) took the 375 s call and arranged a team follow-up. Real lead, not a test.
- Recap "Staria Singleton": shared_voice_caller (from +19452454947, the same agent as the Patrick Akina call) left a 5 s voicemail on a lead. Real AI call, not a test.
- The "test test1" contact (aleem@colaberry.com) is a recap recipient, not someone running a test.
- UNVERIFIED: that every Voice AI call emails these 6 (the agents' notification settings return 401 "token is not authorized for this scope" with our key); inferred from both 12-10 recaps going to the same 6 and the same pattern on 2026-10-14.
- Open: someone should follow up with Marq (the AI Receptionist promised it); changing the recap list (e.g. drop "test test1", add Rose) is Kes's choice in each agent's GHL notification settings.

## 2026-12-11 - shared_voice_no_result e15621bb was a 4-second pickup-drop; limit raised to 5 s (branch fix/shared-voice-dropped-5s, NOT committed)
- Alert e15621bb (04:24 UTC): handoff be7c3409 (Cold Lead, +1972 number, GHL contact SJSTeEO9gMdn7o3FxxXU; a stale-recovery re-try) written 2026-12-09 16:10 UTC. GHL dialed at 16:13:20: "completed", 4 s, no Voice AI log = dropped before the agent spoke. The 12-06 rule only covered 3 s or less, so it waited 36 h and warned. False alarm; lead already closed as no_answer with nothing scheduled (correct). The same contact's earlier handoff a7729e2f (12-07) was in the known 12-07 GHL gap.
- 7-day sweep of all 15 give-ups (read-only): 14 are the 12-07 GHL gap; this is the only one from the 4-5 s gap. Calls with a Voice AI log ran 6 to 30 s.
- Fix: `shared_voice_result.DROPPED_MAX_SECONDS` 3 -> 5 (comment updated); 60-min settle, no-answer / dropped_at_pickup, no follow-up, no alert unchanged; 6 s+ without a log still waits. Spec 57 correction added.
- Tests: test_shared_voice_result.py 183 pass (4 and 5 s now dropped, 6 and 7 s still wait, 12-09 regression, guard that the limit stays under 6); the new cases fail at the old limit of 3. Full unit suite 3456 passed, 133 skipped, same 7 known failures; ruff clean.
- Not done: commit, merge, deploy (needs Kes's go). Kes can resolve alert e15621bb now.

## 2026-12-11 - DEPLOYED: shared voice dropped-at-pickup limit 5 s (cf8a968, 04:50 UTC = 10:50 PM CT Thu 12-10)
- Merged fix/shared-voice-dropped-5s into feat/ghl-call-conversation-sync (fast-forward), pushed; Hetzner `git pull && docker compose up -d --build`. No migration.
- Live (04:53 UTC): all services up; api and dashboard-api health 200; DROPPED_MAX_SECONDS = 5 in worker-default, worker-quality, worker-ai, worker-callbacks and worker-retries; 0 tracebacks since the switch.
- Not checked yet: a real 4-5 s dropped call being recorded (no result-reader jobs ran overnight: no handoffs after 6:45 PM CT). Check after the 12-11 daytime calls with the two queries in the 12-11 debrief (give-ups after 04:50 UTC should only be real GHL gaps).
- Open: Kes resolves alert e15621bb.

## 2026-12-11 - Voice "free" alert on a vendor's call was a false alarm; checker fixed (branch fix/free-rule-caller-echo)
- Alert (14:38 UTC): AI Receptionist call at 14:35 UTC, 79 s. The caller, a vendor, asked for the general manager "about a free vending machine for drinks and snacks"; the agent later asked about "the free vending machine". Nothing of Colaberry's was called free: no GHL prompt change needed. Meaning check split 1-1, so the flag stayed.
- Cause: the "free" rule had no "only repeats what the lead said" exemption (course and employment rules do), and for voice calls the judge saw only the caller's last line ("New Jersey.").
- Fix: `content_judge._RULE_FREE` now clears repeating or asking about something the caller called free that is not Colaberry's (two examples, including "Is the class free?" / "Yes, the class is free" -> broken). `voice_audit._caller_context` gives the judge earlier caller lines that used a flagged word plus the last line (at most 400 chars, last line never cut). Texts/emails unchanged. Spec 35 updated.
- Tests: 4 new (vending-call regression, no-earlier-line, length limit, rule text); test_voice_audit + test_meaning_check 59 pass. Full unit suite 3460 passed, 133 skipped, same 7 known failures; ruff clean on changed files. Live read-only check on the server with the real model: the real call cleared 3 of 3 runs (6 of 6 reads); "Yes, our AI class is free" stayed flagged 3 of 3 (6 of 6).
- Open: Kes resolves this alert (the call is already decided and will not be re-checked).

## 2026-12-11 - DEPLOYED: voice "free" caller-echo fix (8b7dce7, 15:45 UTC = 9:45 AM CT)
- Merged fix/free-rule-caller-echo into feat/ghl-call-conversation-sync (fast-forward), pushed; Hetzner `git pull && docker compose up -d --build`. No migration.
- Live: 13 of 13 services running; api and dashboard-api health 200; new caller-context helper and new free-rule wording present in worker-quality and worker-default; 0 tracebacks in the first 3 minutes.
- Not checked yet: a real call going through the new check. No voice call has been audited since 14:38 UTC (no new AI Receptionist call logs yet). Check later: `select kind, count(*) from channel_events where channel='voice' and checked_at > '2026-12-11 15:45:22+00' group by 1;` should show voice_seen rows, and content_ok rows only for calls where the agent repeated the caller.
- Open: Kes resolves the vending-call alert.

## 2026-12-13 - One lead's stored phone corrected (Kes approved); all lead numbers checked against GHL
- Cause of one shared_voice_no_result alert: a lead's `lead_state.normalized_phone` held a former outbound caller ID (saved since April), so voicemail retries targeted our own line. Changed that one row to the lead's own number; audit_log action `phone_corrected`. No code change, no deploy, no jobs created.
- Read-only check of all 9,081 lead_state rows (all phone-keyed) against 17,144 GHL contacts: 0 rows where stored phone differs from the lead key; 3 numbers not on any GHL contact (1 obvious test, 2 from May, nothing pending); 2 rows are our own outbound lines (nothing pending).
- Limit: only 828 leads have a recorded GHL contact link; the rest were matched by number, not by person. How April saved the caller ID was not traced.

## 2026-12-13 - Explorer Cora (cora_ai) catch-up SENT (spec/49; run only, no code change)
- Ali (Dec 13, 9:09 PM CT): his pause rule is live since 9:10 AM CT Dec 12; only reached rows with caller rose/taiwo pause his email. Cora rows, no-answers and voicemails do not. He offered (optional) Cora calls in the daily send; not taken up (Explorers are no longer AI-dialed since spec 51).
- Recheck (preview, read-only, server at 8b7dce7): 1361 tagged, 732 Cora-called, 81 staff-reached, 50 later attempt, 0 judge failures, rows=5 (was 6 on Dec 1; which one dropped is unknown, the Dec 1 ids were not recorded). Call dates: 2025-10-11, 2026-11-09, -10, -13, -27. CSV on server /tmp/cora-recheck-20261213.csv.
- Kes said send. Sent 2026-12-14 02:54 UTC (8:54 PM CT Dec 13): rows=5, matched 5, written 5, unmatched 0, unchanged 0, rejected 0; 0 dropped at send-time recheck.
- Reply to Ali sent by Kes 2026-12-14 03:11 UTC (9:11 PM CT Dec 13): 5 Cora calls sent and stored; Cora stays out of the daily send for now.
- Not asked (Kes removed it from the reply): confirmation that the Taiwo contact (27MtMGGXCXkk5nIVikwB) from the Dec 3 catch-up is stored with caller = taiwo. Still unconfirmed; low risk (1 Taiwo row vs 57 Rose). Not an open action unless Kes revives it. Not checked: why one Cora call to a tagged Explorer is dated Nov 27 (after spec 51); likely tagged later.

## 2026-12-14 - Explorer alert explorer_feed_links_missing (0b1d59d7, 13:12 UTC): mostly a false alarm; fix built (branch fix/explorer-left-feed-by-enrollment; Kes approved commit, push and deploy)
- Found (read only): links returned 12-11 (not a repeat of 12-09). Run fc4db0c3 read 111 rows, complete: 55 linked here, 13 other sub-account, 43 no link. 55 < 55.5 (50% rule) blocked left-feed exits. Link share has drifted: 70% (12-11), 56%, 52%, 49.5% (12-14).
- Live feed vs Rose's 33 open: 30 matched by link, 0 lost a link, 3 not in the feed at all (real leavers, held one day by the check). All 33 have a stored enrollment_id.
- Fix: left_feed exit now needs the contact's own enrollment_id absent from a complete feed, and at least half the rows carrying an enrollment_id (FEED_MIN_ID_SHARE). Link share only logged. Alert renamed explorer_feed_ids_missing. Spec 49 addendum 12-14.
- Tests: test_explorer_queue_service.py 23 pass; two deliberate breaks caught; full unit suite 3462 passed, 133 skipped, the same 7 known failures; ruff clean.
- Expected on first run after deploy: the 3 leavers exit as left_feed; no alert while ids are present. Open: 43 rows (39%) without a link, including Ali's ranks 1, 5, 6, 7, cannot be added to Rose's list (Ali's feed). Old alert 0b1d59d7 to resolve after deploy.

## 2026-12-14 - DEPLOYED: Explorer left-feed by enrollment id (f8bbb9a, about 9:31 AM CT Mon)
- Backup first: /root/backups/pre-explorer-enrollment-20261214-1530.sql.gz (250M, gzip test ok). Merged into feat/ghl-call-conversation-sync and pushed; Hetzner rebuilt with up -d --build.
- Live: 13 of 13 services running; api and dashboard-api health 200; worker image has FEED_MIN_ID_SHARE and explorer_feed_ids_missing; 0 error/traceback log lines in 5 min; 0 new exceptions and 0 failed jobs in 30 min; 18 jobs completed in 10 min. Next Explorer run pending 2026-12-15 13:11 UTC (7:11 AM CT).
- Not checked yet: a real run through the new rule. Expect the 3 leavers to exit as left_feed and no alert. Kes to resolve alert 0b1d59d7 on the dashboard.

## 2026-12-14 - Unanswered-email check: context, declines, summaries, notice wording (branch fix/unanswered-email-context; Kes approved commit, push and deploy)
- Trigger: card 7b07edad (Christopher Christopher). He replied "No. You make millions..." on 12-13 9:04 PM CT to our "still interested?" email; the card and Kes's notice read "Call-back request ... Staff needed: Roselen Flores"; summary invented "unhappy with the training process". Shadow mode: nothing sent. Kes to reject the card; draft to Rose ("no call needed") saved in Gmail, not sent.
- Cause: the model saw only his words (quote cut since 11-17), no context; the notice subject was fixed text from the call-only days; no decline field.
- Built (spec 50 addendum 12-14): our last message as labelled context (quoted part, else our last outbound email/text before theirs); declines_offer -> opt-out review as not_interested, no card; summary limited to what they wrote; email-card notice "Unanswered email waiting for review", "Who should reply". Call cards and the staff email after approval unchanged.
- Tests: new test_unanswered_email_context.py 11 pass; four deliberate breaks caught; full unit suite 3473 passed, 133 skipped, same 7 known failures; ruff clean. Real model, 4 emails: his -> decline with context (summary accurate); "call me tomorrow 2 pm" -> call; "paid, cannot log in" -> follow up; "Not right now, maybe next year" -> decline (to review).
- Cost: one extra GHL conversation read per email only when it quotes nothing; model call unchanged in number.

## 2026-12-14 - DEPLOYED: unanswered-email context, declines, summaries, wording (40392c6, about 11:08 AM CT Mon)
- Backup first: /root/backups/pre-email-context-20261214-1706.sql.gz (250M, gzip test ok). Merged into feat/ghl-call-conversation-sync and pushed; Hetzner rebuilt with up -d --build.
- Live: 13 of 13 services running; api and dashboard-api health 200; new code present in the worker images; 0 error/traceback log lines in 4 min; 0 new exceptions and 0 failed jobs in 10 min; 19 jobs completed in 4 min.
- Not checked yet: a real unanswered email through the new path (new notice wording, a decline landing on the opt-out review list). Card 7b07edad (Christopher) unchanged: Kes to reject it.

## 2026-12-14 - Ali confirmed the Explorer call fields (email 6:36 AM CT)
- Taiwo contact 27MtMGGXCXkk5nIVikwB stored with reached = true, call_outcome = reached, caller = taiwo. CLOSES the "Taiwo unconfirmed" item of 12-03 and 12-13. Ali now holds Dec 8 3:12 PM CT (later Taiwo call via the daily send; he keeps the most recent); our staff_call_quality shows a connected Taiwo call at 2026-12-08 21:12:49Z, matching.
- All 5 Cora (cora_ai) rows stored, written 8:54 PM CT Dec 13; none paused his outreach (pause rule working).
- Ali agrees Cora stays out of the daily send. Daily push unchanged. Nothing open on this thread.

## 2026-12-16 - Call quality: GHL week (Dec 7-13) vs Synthflow weeks (Nov 9-15, Nov 16-22), Cold Lead only (read only, nothing changed)
- Volume: GHL 1,241 calls / 741 leads; Synthflow 1,966 / 1,039 (Nov 9-15) and 1,169 / 653 (Nov 16-22). GHL placed 1,243 of 1,261 handoffs (18 never placed: 14 = the 12-07 1:00-1:16 PM gap); handoff to dial about 3 min.
- Answered: GHL 9.3%, Synthflow 12.1% / 10.8%. Busy+failed: GHL 202 (16%) vs Synthflow 51 (2.6%) and 45 (3.8%) - UNEXPLAINED, not investigated.
- Live people (transcript text check, approximate): GHL about 59 of 116 answered; Synthflow about 34 of 237 (most Synthflow "completed" were screeners, phone menus, conference lines; 6 machine calls ran 5+ min, 148 min total, one 45 min).
- Bookings: GHL 0; Synthflow 1 and 9 (the 9 read and look real). GHL agent offered a callback/booking to a live person in 1 call; Synthflow in 7 (Nov 9-15). Transfers: GHL 1 attempt (Patrick Akina, Rose task, outcome unconfirmed: GHL reports no success/failure); Synthflow 2 (1 connected, 1 busy).
- Quality read (all GHL calls 25 s+, Synthflow 60 s+): GHL agent waits on call screeners ("I'll stay on the line") in 16 calls; 6 calls with a blank first name ("Am I speaking with ?"); orientation date given inconsistently (12-07 calls: "tonight, Dec 7"; another: "Jan 4"). GHL says "free" in 1 call vs Synthflow 39. Do-not-call: GHL 13 vs Synthflow 4 (GHL opens with "you can say stop calling at any time"). Calvin asked for an email, stored as partial_engagement (GHL intent misses some requests).
- Alerts/exceptions: GHL week 18 shared_voice_no_result (+7 exception_spike emails from them), 1 content flag on a GHL Cold Lead call (Patrick, "free" in denials); Synthflow week 4 call_transfer_failed alerts, 0 Cold Lead call exceptions. GHL cannot raise transfer-failed alerts (no result data).
- Not verified: whether the Gbenga callback request (12-11) got a callback; Patrick transfer outcome; cause of GHL busy/failed rate.

## 2026-12-16 (later) - Kes's three follow-ups on the GHL vs Synthflow comparison
Kes's inputs: (1) booking is only for leads who ask for a person or an in-depth discussion, never pushed: assess who asked and did not get one; (2) call screeners: handle them, never leave a message; (3) blank names and busy/failed: verify (approved).
- (1) Read all 1,652 GHL calls with a transcript (12-03..12-15), searched what the lead said for requests, read every candidate in full. Asked for a person or a callback: 4. June Haygood 12-15 asked for an admissions adviser and was BOOKED (first confirmed GHL booking). Patrick Akina 12-10 asked for a human: transfer to Rose tried, CHECK TRANSFER task + email + reminder, and a staff member texted/emailed him that evening and called him 12-11 (45 s) - handled. Gbenga Oyefeso 12-11 (+1720...) said "Please call me back"; the agent said "I'll set up a callback" but booked nothing; the AI redial was cancelled (by design), the only task is the AI-written "Follow-Up: Warm Lead Interested in Admissions" for Rose, open, due date 1970-01-02, and nobody has contacted him in 5 days; lead stored as cold. Delicia Rayford 12-11 (+1314...) 10 s call, "please call me" then dropped: no task, no contact since, stored as cold. Others asked for more detail/price/email/link and the agent answered; Ali Wasiqi 12-04 was offered an admissions call and declined. No one asked for a booking that the agent then failed to put on the calendar; the gap is after the call.
- Root causes (not fixed, need Kes's approval): (a) `shared_voice_actions.followup_reason` gives no staff task for `callback_request` (only transfer, unconfirmed booking, unconnected person request), and `callback_followup.process_call` also skips it for GHL calls; (b) AI-written task due dates are computed by the AI from `call_start_time_ms`; GHL calls send an ISO time, `int()` fails, the AI gets 0 -> 1970 (208 GHL analyses with 1970 dates); Synthflow analyses also show wrong years (2024, 2025, 2027), so it is older than GHL.
- (2) Built on branch fix/ghl-agent-call-screeners (cut from feat/ghl-call-conversation-sync, NOT committed): screener rule at the top of the Cold Lead call steps (wording cold-v4), spec 57 correction 2026-12-16, new test. Script 3,715 chars with the live 239-char staff block (limit 3,900, itself unverified for GHL). GHL's idle check-in setting is outside Cora.
- (3a) Blank names: 57 GHL calls opened "Hi , ... Am I speaking with ?"; 55 of the 57 GHL contacts have no first/last name (and almost no email). Cora sends no name; the greeting lives in the GHL agent. Fix options for Kes: a fallback greeting in GHL, or a script line for nameless contacts.
- (3b) Busy/failed: "failed" is mostly bad numbers (54 of these leads also failed on Synthflow). "Busy" spiked 12-08..12-11 (123 of 153), 4-5 a day on 12-14/15; not related to call volume; the same leads mostly reach voicemail on other GHL calls, so the phones work (likely declined or carrier-rejected; cause unverified). BIGGER FINDING, pre-existing: Cora treats busy / no-answer / failed as final with no retry (call_processing `_FAILED_STATUSES`), although the dashboard runbook says no-answer schedules a retry. GHL period: 114 busy, 55 no-answer, 91 failed leads never called again; Synthflow November: 88, 196, 396. Not changed (retry rules are approval-gated).
- Correction to the earlier entry: the orientation dates the agent gave matched the date Cora supplied at the time; not an agent error.

## 2026-12-16 (evening) - Callback requests on GHL calls: checked in GHL, scanner built (same branch fix/ghl-agent-call-screeners, NOT committed)
- Kes: the screener fix belongs in GHL. How the repo change works: Cora writes call_purpose / call_organization / call_script / call_facts onto the GHL contact before every call and the GHL agent's prompt reads them, so the cold-v4 screener step IS text the GHL agent reads. The opening and identity check live in the agent's own prompt in GHL, so paste-ready text for that prompt was given to Kes (chat, 12-16). Kes to choose: keep both or only the GHL prompt.
- GHL conversations read 12-16 (conversations key, read-only): Gbenga Oyefeso and Delicia Rayford have NO staff call, text or email since their 12-11 AI calls; Gbenga's only task is the 1970-dated AI task for Rose, open. Patrick Akina: staff text + email 12-10 evening, staff call 12-11 (45 s). June Haygood: booked on the call 12-15, staff emails, texts and two calls the same day.
- Built (spec/50 addendum 2026-12-16): `app/core/callback_request.py` (deterministic: the lead's words only, negations and phone-menu sentences excluded, day + AM/PM clock extraction); `callback_followup.run_ghl_callback_check` on the alert cycle every 15 min (`ghl_callback_check_minutes`): answered GHL calls 30 business minutes to 72 h old, skips booked-on-call, transfer tried, stop / wrong number, an appointment after the call, any staff call/text/email after the call; otherwise `follow_up` (same ledger as spec/50, so never twice). Unreadable GHL reads put the request up rather than lose it. `alerting.py` runs it after the unanswered-email check.
- Evals: detector on all 1,652 GHL transcripts -> exactly Patrick, Gbenga, Delicia (0 false alarms); on the Synthflow week's 237 answered calls 2 phone-menu false alarms found and fixed (now 0). Tests: test_callback_request.py 34, test_ghl_callback_check.py 16; full unit suite 3524 passed, 133 skipped, the same 7 known failures; ruff clean. Read-only dry run on production (new code loaded in memory, follow-up replaced by a recorder, nothing written): 146 answered GHL calls in 7 days -> would put up Gbenga and Delicia, Patrick skipped (transfer task).
- Production state: `callback_followup_enabled` is OFF, so after deploy each request waits on the dashboard call-back card for approval; approving emails Rose (or books at a clear free time).
- Not done (needs Kes): commit / merge / deploy; one-off history load for the 12-11 calls (lookback 7 days; the normal 72 h window no longer covers them); someone should call Gbenga and Delicia now regardless.

## 2026-12-16 - DEPLOYED: GHL call callback check + call-screener step (e749d13)
- Merged fix/ghl-agent-call-screeners into feat/ghl-call-conversation-sync (fast-forward), pushed; Hetzner `git pull && docker compose up -d --build`. No migration, no backup needed (no schema change). Server's pre-existing local edit to scripts/server_disk_hygiene.sh left alone.
- Live: 13 of 13 services running; api and dashboard-api health 200; `run_ghl_callback_check`, `app.core.callback_request` and wording cold-v4 present in worker-default, worker-quality and worker-callbacks; 0 tracebacks in the first minutes after the switch.
- Catch-up run (Kes approved; lookback 7 days, rows dated at the call, no "waiting for approval" email): 147 answered GHL calls seen, 2 put up, 1 skipped (Patrick, transfer task), 0 errors. Dashboard call-back card: Gbenga Oyefeso (12-11 11:59 AM CT) and Delicia Rayford (12-11 3:00 PM CT), both Rose, email_staff / no_time, dry_run, approval pending. `callback_followup_enabled` is still OFF: nothing booked or emailed until Kes approves each row.
- Not checked yet: a scheduled (non-forced) run on the alert cycle putting up a NEW request (none since deploy); the cold-v4 screener step on a live screened call. Open: Kes pastes the screener text into the GHL agent's own prompt; Gbenga and Delicia still need a person to call.

## 2026-12-16 - GHL Reporting screens reconciled with Cora data (read-only, no code change)
- Kes shared GHL Call report (Dec 10-16), Appointment report (Nov 16-Dec 16, by date added), and the Lead Attribution / Opportunity Statistic custom reports. Reconciled with call_events, staff_call_quality and live GHL reads (calendars/events, contact search):
  - Call report outgoing 1,416: agent "Unknown" 1,185 = the GHL voice agent (Cora call_events 1,179 calls / 705 leads vs GHL 707); Rose 227, Taiwo 4. Busy 90 vs Cora 91, no-answer 35 = 35. "Answered 86%" counts voicemail pick-ups (Cora: 861 voicemail, 135 completed). Incoming 89 = staff_call_quality inbound 89 (48 connected); source "Unknown" = no tracking numbers.
  - Appointment report: 38 appointments added, statuses exact (16 showed, 19 no-show, 2 confirmed, 1 cancelled); 36 on "Admissions - Schedule a Call". Channel "Other 33" = createdBy third_party (API: Cora/Synthflow) 22 + conversations_ai 9 + voice_ai 2; "User 4" = Rose from the contact page; "Booked by link 1" = booking widget.
  - Lead Attribution: 165 contacts this month, 22 last 7 days, 60 no phone, 83 no email exact; "Top sources 109" = only contacts with attributionSource (417 of 526 have none, mostly "api v1" Explorer sign-ups). Opportunity report not reconciled (no opportunities scope); revenue $0 because no deal values are set.
- FINDING: no "api v1" (Explorer sign-up) contacts created in GHL since Dec 6 (8-25/day before; 0 Dec 7-15). signup_intake sync runs fine hourly. Either sign-ups stopped or Ali's platform stopped creating/tagging GHL contacts. Not verified which; needs Ali. Implication: Explorer guard relies on that tag; the GHL-side enrollment comparison (Dec 4-15) is unmeasurable.
- Explorer status check (read-only, 12-16): daily run completes every morning (~7:11 AM CT, live, no errors); today 117 feed rows, 1 added, 2 exited, 54 without a GHL link (35 on 12-11 -> 39, 41, 43, 45, 54: rising, likely the same Dec 6 break as the missing new contacts), 18 AI Campaign, 14 other sub-account. List open: 25 (scores written today for 24); 16 of the 25 never called by staff since tagged (oldest waiting since 11-21). Staff calls to listed Explorers: 12-10 14, 12-11 22, 12-14 2, 12-15 0, 12-16 0 so far; human reached ~4 in 10 days. Daily send to Ali succeeded today 13:11 UTC (nothing new to send).
- 16 never-called on Rose's list (read-only, 12-16): 15 have a phone, 1 email only; 0 Call DND (4 have SMS DND only), all carry ent-priority-call, no ent-out tags, AI Campaign not Yes -> 15 callable by Rose now.
- The no-link rows (55 of 118 at re-read): feed has no name/email, so no GHL lookup possible. Not less engaged: median score 16 vs 8 (linked), median rank 40 vs 77, last active median 5 days vs 11, includes 5 NEW_EXPLORER (0 among linked); all 55 "No contact in portal records"; none ever on Rose's list. 45 of 55 have Ali lead_id above every linked row's (max 26234) -> newer records (inference: lead_id assigned in sign-up order). Fits "no api v1 GHL contacts since Dec 6": their GHL contact was never created. 10 older ones (lead_id 10412-26168) lack a link for another reason. Ask Ali: GHL contact creation since ~Dec 6, plus links for the 10 older.
- Opportunities (read via contact search, 12-16): of 526 contacts created Nov 16-Dec 16, 349 carry an opportunity (353 cards: 264 open, 86 lost, 3 won), 349 in one pipeline (V47fnZwUJRJj3ia81bQN), 258 of them Explorer sign-ups (api v1); 0 with a dollar value. Pipeline names not readable (contacts key lacks opportunities scope, 401).
- CORRECTION (same day): opportunities are NOT created at sign-up. They follow staff call-outcome tags via GHL tag workflows (names read via workflows list; contents not readable): stage 333f43 open = "left voicemail" (197/199), 96a815 = "cold lead" (29/31), f44339 = "voicemail box full" (21/21), 9db8b1 = "warm lead" (5/5), e1ec6e lost = "do not contact" (86/86), 919d66 won = "enrolled student" (3/3); 8 cards from "instagram lead"/"attended open house". Every card in the 4 open call stages belongs to a staff-called contact. Outcomes without an automation (call failed 85, no answer 38, voicemail not set up 9) create no card: 135 staff-called new contacts have none. Example Dominic Peter (O63Q3T7lq5bh89I2BTYn, 12-14): staffing vendor who called the AI receptionist; Rose left a voicemail + Open House invite, tag "left voicemail" -> card in Admissions Pipeline / Left Voicemail.

## 2026-12-16 - Dashboard sign-in by email link (viewer / operator) + HTTPS address (spec 58; branch feat/dashboard-viewer-login; BUILT, NOT committed or deployed)
- Kes approved (12-16): personal logins with roles, the whole Analytics section for viewers (first: Taiwo, Ali's "everyone uses Claude Code" push), HTTPS address. Same day Kes switched the design from personal keys to links emailed to an allowed-people list, managed in Settings, with Kes as the first operator. Directive: directives/spec/58_dashboard_personal_logins.md.
- Backend: migration 0037 adds dashboard_users (email, name, role, added/changed/removed by and when, last seen) and dashboard_login_tokens (link 15 min single use / session 30 days; SHA-256 only). app/api/access.py (pure rules, viewer GET allow-list, deny by default); app/services/dashboard_access.py (people, links, sessions, the email); app/api/routes/dashboard_auth.py (public request-link / redeem / logout; operator-only /dashboard/access/users add, role, remove); app/api/deps.py checks the session on every /dashboard request, role read live from the person's row. Same answer for unknown emails; max 5 links per person per hour; operators cannot remove or demote themselves. Settings saves now record the signed-in person's name (the typed name counts only for the master key). execution/dashboard_users.py add|list|remove by email (first operator / recovery). Old unused DASHBOARD_READ_AUTH_REQUIRED setting removed.
- Frontend: /login asks for an email; /login/verify shows Continue (POST, so mail scanners cannot use the link; no referrer); /auth/request, /auth/verify (HttpOnly cookie cora_session), /auth/logout (ends the session on the API too); proxy.ts gate on every page; server-rendered pages forward the visitor's own cookie; viewers see Analytics only and no action buttons; Settings > Dashboard access (add / change role / remove, removed people listed for audit).
- Infra: Caddy serves https://dashboard.204-168-245-238.sslip.io (free certificate); ports 3000 and 8001 bound to 127.0.0.1.
- Tests: tests/unit/test_dashboard_access.py 55 pass; dashboard v2 and wrong-date tests sign in; ruff clean on changed files; frontend type check and production build pass. Full unit suite 3579 passed, 133 skipped, the same 7 known older failures (admin queues x2, cadence x1, GHL adapter x2, inbound call x2).
- Local golden path (real dashboard API + real frontend, throwaway SQLite store, email replaced by a file): unknown email -> "check your email", nothing sent; allowed email -> one link; opening the link does not sign in, Continue does and returns to the page asked for; reused link -> "expired"; operator -> everything incl. Dashboard access; operator added a viewer; viewer -> Analytics pages 200, operator pages -> home, settings/access/db API and adding people -> 403, header "read-only"; removal -> viewer signed out at once and no new link sent; self-removal refused; sign out -> old cookie refused; no tokens in either server log.
- Not verified: a real email delivered (needs the server's SMTP); live HTTPS certificate.
- Not done: commit, merge, deploy, server .env (FRONTEND_URL / ALLOW_ORIGINS -> https://dashboard.204-168-245-238.sslip.io, WS_URL -> wss://...), adding Kes as operator on the server with the CLI (his address never in a committed file), adding Taiwo (Kes, from Settings), live checks.
- Open item (pre-existing, not changed): the sales-outcome form still records a typed "updated_by" name rather than the signed-in person.
- DEPLOYED 2026-12-16 ~20:40 UTC. Committed 387b67e on feat/dashboard-viewer-login, fast-forward merged into feat/ghl-call-conversation-sync, pushed. Backup first: /root/backups/pre-dashboard-login-20261216-2038.sql.gz (253M, gzip test ok); .env copy /root/backups/env-pre-dashboard-login-20261216-2038. Server .env: FRONTEND_URL and ALLOW_ORIGINS -> https://dashboard.204-168-245-238.sslip.io, WS_URL -> wss://dashboard.204-168-245-238.sslip.io. `up -d --build`; migration 0036 -> 0037 ran, both tables present.
- Deploy gotcha: Caddy is not rebuilt by `up -d --build` and its single-file Caddyfile mount kept the old copy after `git pull` (a reload read the old file). `docker compose restart caddy` picked up the new file (a few seconds' gap on the webhook host too). Do the same after any future Caddyfile change.
- Live checks (from outside): certificate issued by Let's Encrypt, verifies; home -> sign-in page ("Email me a sign-in link"); /dashboard/voice-performance and /dashboard/settings without sign-in -> 401; webhook host /health 200; unknown email -> "check your email"; ports 3000 and 8001 refuse outside connections (now 127.0.0.1 only).
- Kes added as operator with the server command (address not recorded here). NOT yet verified: a real sign-in email arriving (Kes to request the link himself), Settings > Dashboard access on the live site, the live-activity websocket over the new address. Next: Kes signs in, then adds Taiwo as Viewer in Settings.

## 2026-12-16 - Admissions call & appointment report for Taiwo (spec 59; branch feat/admissions-call-report; BUILT, NOT committed or deployed)
- Request: Taiwo's "Admissions Call & Appointment Dashboard" requirements (weekly executive report). Kes approved (12-16) the first build: call volume, true outcomes, connect/answer rates, failed calls, appointments, detail tables, PDF + CSV; a database change for per-call GHL status; week = Wednesday-Tuesday, Central. Kes added: fill what GHL does not record from the comment staff write in the GHL conversation after a call (Rose writes "LVM.", "MBF.", "MB not set up", "Connected call...", "Call failed to connect."); say plainly what cannot be had. Directive: directives/spec/59_admissions_call_report.md.
- Built: migration 0038 (staff_call_quality + ghl_call_status, ghl_sub_type, staff_note, staff_note_at, staff_note_user_id); app/core/admissions_report.py (fixed wording rules, comment-to-call linking, one outcome per call with its source: GHL status > staff comment > live-person check > Cora's own AI call record, periods, KPIs, failed-call follow-up, appointment KPIs, CSV); app/services/admissions_report.py (fills the new columns from GHL conversations; report assembly; appointments read live from GHL, cached 5 min; advisor update = appointment notes, else the advisor's comment within 48 h); staff call scan stores status and links comments every cycle; read-only GHL helpers (calendars, events, appointment notes, contact notes); GET /dashboard/admissions-report + calls.csv + appointments.csv (viewers allowed); page /admissions-report with "Admissions Report" tile in Analytics, filters, Download PDF (print layout), CSV buttons; execution/backfill_call_outcomes.py (dry run by default, --apply).
- Real-data check before deploy (read-only, in memory; week Wed 12-09 to Tue 12-15 vs the week before): 1,695 calls placed (AI 1,383, staff 312), 98 received. Rose's comments linked to 276 of 312 staff calls, outcome from the comment for 246 (165 LVM, 23 MBF, 13 not set up, 38 connected). AI calls matched to Cora's own record 2,005 of 2,014; "under 20 s, unclear" fell from 895 to 16 after adding that match. Connect rate 8.3% (prev 10.4%); voicemail reach 74%; inbound answered by staff 15.3% (prev 35.9%); first-time callers 57 both weeks (checked in SQL: coincidence), staff answered 8. Failed 100 (prev 59): 96 have no reason anywhere. Appointments that week 4 booked, 3 held (1 showed); no GHL appointment notes found.
- Fixes from the check: "LV." accepted as LVM; "DnD enabled for SMS" no longer read as a do-not-call reason for a failed call.
- Cannot be had (stated on the page): LVM vs MBF for AI agent calls (the AI does not record it); failure reasons (GHL gives none; only when a comment says so); "rescheduled" (GHL keeps no such status); lead source (Enterprise contacts not reaching GHL since ~Dec 6; deferred); names for staff outside the directory (GHL user list not readable with our key; shown as "Other staff (id)").
- Tests: tests/unit/test_admissions_report.py 70 pass; related suites 635 pass with the known 3 GHL-adapter/inbound failures; earlier full run 3,642 passed, 133 skipped, same 7 known failures; ruff clean on new files; frontend type check and production build pass. Page NOT yet viewed in a browser.
- Kes (12-16): appointments come from GHL calendars; default = the Admissions calendars (Admissions - Schedule a Call, Aleem - Call with an Admissions Advisor, Taiwo - Schedule a Meeting); "All calendars" and single calendars stay in the filter because bookings can land on any calendar. 71 tests pass after this change.
- Kes approved commit, deploy and backfill (12-16).
- DEPLOYED 2026-12-16 ~22:55 UTC: f1af470 merged into feat/ghl-call-conversation-sync and pushed; backup /root/backups/pre-admissions-report-20261216-2254.sql.gz (253M, gzip test ok); `up -d --build`; migration 0037 -> 0038 ran. Backfill started: `python -m execution.backfill_call_outcomes --since 2026-11-01 --apply` in worker-default (log /tmp/backfill59.log on the server).
- Live check (inside dashboard-api, master key, nothing printed): report, CSVs, month view all 200; appointments week 12-09..15 = 4 booked, 3 held, 1 showed (same as the pre-deploy check); default scope "Admissions calendars". Found: 16-24 s per load because the appointment cache key held the current time (never hit) and GHL was read in 31-day pieces. Fixed: whole-day cache key, 190-day pieces (a 194-day read was verified). Test added (72 pass).
- Fix deployed ~23:20 UTC (5ce897e, dashboard-api rebuilt only, so the backfill was not interrupted): week load 16 s -> ~4-6 s, month ~10 s.
- Backfill finished: 2,391 conversations, 0 errors. Since 2026-11-01: 4,766 of 4,775 calls have GHL's status; 1,704 of 2,266 staff calls (75%) have a linked comment.
- Live figures for Wed 12-09 to Tue 12-15 now equal the pre-deploy check: 1,695 placed, 98 received, connect rate 8.3%, voicemail reach 74%, inbound answered by staff 15.3%, 140 connected, 165 LVM, 23 MBF, 13 not set up, 1,053 voicemail (type not recorded), 100 failed, 16 under 20 s, 1 not recorded. Appointments (Admissions calendars) 4 booked, 3 held, show rate 33%.
- NOT verified: the page in a browser (layout, PDF print, CSV download through the HTTPS address with a viewer login). Next: Kes opens Admissions Report, then Taiwo.

## 2026-12-17 - Content alert: 6 "AI Call Recap" emails (false alarm; fixed in GHL, no code change)
- Alert (16:06 UTC): 6 emails flagged for "free, hiring, jobs, guarantee a job". All 6 were one GHL "AI Call Recap: David Duchovny" email sent to the 6 internal contacts (Shveta, Amitav, Cora, Narendra, Sohail, "test test1"). Read in GHL: it quotes a 128 s call by shared_voice_caller (agent ...68a7ca) where the caller asked "how are you gonna help us to guarantee a job?" and the agent answered correctly (Colaberry "can't promise or guarantee any job or salary outcome... hiring decisions are always up to employers"). "free" came from the start-free web address. The call itself was checked by the voice audit and passed.
- Why it alerted: staff-only email is recorded quietly (content_int), but employment wording is still flagged for staff mail (Ali 2026-10-15), and the AI judge misread the disclaimer as a job claim (0 of 2 reads cleared it). One call -> 6 alert lines.
- Source: not a workflow (messages are source "app", no workflow id); it is the Voice AI agent's post-call notification. Our GHL keys cannot read Voice AI agent settings (401).
- Fix (Kes, 2026-12-17): turned off the post-call recap email in shared_voice_caller's post-call settings in GHL. Kes: no code change needed. Action: Resolve the alert on the dashboard.
- Not checked: whether the AI Receptionist agent still sends recaps (earlier recaps also came from it, e.g. 10-14 and 12-10); if one arrives with employment wording, the same alert will fire.

## 2026-12-17 - Alert shared_voice_ingest_failed: call result reader hung on a garbled transcript (fixed, spec 57)
- Alert d38cc670 (22:54 UTC): handoff 2c788b44 (Cold Lead, GHL contact ABv8mlChbyhEjY3CKsx3). GHL placed the call 22:23 UTC, 313 s, call log and transcript present. The reader found it, then hung in classify_call: the person side was 28 "(unintelligible)" markers and one word, and the "unintelligible only" pattern doubled its run time per marker (reproduced: 12 markers 6 s). RQ killed it at 180 s on attempts 2-5 (22:35, 22:54, 23:12, 23:30); other handoffs read in ~1 s. Verdict: real problem, code bug.
- Fix (branch fix/shared-voice-unintelligible-regex-hang): `_unintelligible_only` removes the markers and looks for a word character; same meaning as before (0 disagreements with the old pattern on 20,000 random inputs). Tests added (old-rule cases; 28 markers with/without a word under 1 s). Spec 57: Correction 2026-12-17.
- Tests: test_shared_voice_result.py 195 pass. Full unit suite 3,663 pass, 7 fail; the same 7 fail without this change (admin queues, cadence cap, GHL task payload, inbound CRM task), not caused by it. ruff clean on changed files (287 older errors elsewhere, unchanged).
- Checked on the server before deploy (new rule in memory only): the real call classifies as completed in 0.0003 s.
- Open: after a crash the reader retries every 15 min with no end; a cap is a possible later ticket. The new rule is not deployed until the note below says so.
- Deployed 2026-12-18 ~01:55 UTC (a694872, `docker compose up -d --build`, all services rebuilt). Live checks 02:31 UTC: all 13 services up; api and dashboard-api health 200; worker-default runs the new code; 0 tracebacks since deploy. Handoff 2c788b44 was read on attempt 13 (01:55:17): ghl_call_id 6b2460e0d297dfc3c5ccdab1, process_call_event completed with call status completed.
- A second alert for the same handoff (bc0ee1c5, attempt 12, 01:39 UTC) fired before the deploy. Action: Resolve both alerts (d38cc670, bc0ee1c5) on the dashboard.
- Not checked: the call's downstream result (intent, follow-up) in the dashboard. Server note: /opt/cora-recap-engine has an uncommitted local change to scripts/server_disk_hygiene.sh (there before this deploy, left as is).
- Done 2026-12-18 02:33 UTC: both alerts (d38cc670, bc0ee1c5) resolved as kes with the fix note, same steps as the dashboard Resolve button (audit line + resolved email to the alert inbox, Ali cc). Email step reported no failure; arrival not checked.

## 2026-12-21 - Unanswered-email check: a vendor selling to Colaberry is not a lead (spec 50)
- Kes flagged two call-back rows that should not exist: Tina Miller (tax/accounting pitch, row d680ab53, source 4tGJ9KBI7wyatvFIzHJj) and Grant Wilson (estimating/takeoff pitch, "keep us in mind" after our "no", row 9cdedbc1, source hS09TIb9zeAquRioWyJb). Both dry_run / approval pending; nothing booked or sent.
- Root cause: the email prompt told the AI every writer is a lead or student, so a pitch read as "waiting for an answer"; Tina's offer of a consultation read as callback_wanted=yes. 3 of the 8 rows rejected in the last 30 days were the same kind of pitch.
- Fix (branch fix/unanswered-email-vendor-pitches): the prompt asks `selling_to_us` (yes when the writer sells their own services to Colaberry; no when they ask about our training, even if they mention their business). Checked first in run_unanswered_email_check: yes -> skipped_vendor, no row, no staff email, no opt-out review. Missing or unclear -> treated as a lead.
- Tests: test_callback_followup.py + test_unanswered_email_context.py 142 pass (7 new); full unit suite 3,670 pass, the same 7 known failures; ruff clean.
- Eval (server, new prompt in memory, real model): all 10 email rows of the last 30 days -> 5 pitches marked yes, 5 genuine marked no (10/10).
- Deployed 2026-12-21 ~18:35 UTC (5444b6d merged into feat/ghl-call-conversation-sync, pushed, `docker compose up -d --build`). Live checks 18:36 UTC: all 13 services up, api and dashboard-api health 200, worker-default runs the new prompt (selling_to_us present), 0 tracebacks in 3 min. Not checked yet: a real vendor email being skipped live (none since deploy).
- Open: Tina's and Grant's rows still need closing as "Not genuine" (dashboard). Known, not fixed: skipped emails (declines, now vendors) have no ledger row, so they are re-read each 30-min check within the 72-hour lookback.

## 2026-12-21 - Explorer GHL contacts restored by Ali (read-only check)
- Ali (email 12-21 18:07 UTC): GHL contact creation back on; 222 sign-ups since Dec 6 now have a contact tagged ai-explorer; 8 of the older lead IDs linked; 12398 rejected by GHL (Ali investigating); asks for the tenth ID (Kes's 12-17 email listed nine).
- GHL read: 179 contacts added 12-21 (almost all 17:00-18:00 UTC) carry ai-explorer (guard accepts "ai explorer" and "ai-explorer"); 77 older contacts updated today. 171 of 179 also carry src-open_house / brand-open_house (Ali's platform's normal Open House tags, spec 40); source is empty, not "api v1".
- Today's Explorer run (13:16 UTC) was before Ali's fix: 65 without a GHL link. Older unlinked IDs today: 10412, 12853, 21770, 21773, 23929, 24427, 24428. The "tenth" from 12-16 (10657) has not appeared since 12-17; 21773 appeared 12-18 -> the ID to send Ali is 21773.
- Next: after the 12-22 run (~13:15 UTC) check skipped_no_ghl_url falls from 65 to near 0 (only 12398 expected).

## 2026-12-22 - Explorer conversation insights built (spec 60), not committed or deployed
- Ali asked what Explorers ask, need and prioritise. Method settled by four accuracy checks today: the AI (gpt-4o, temperature 0) copies facts and the Explorer's own words; fixed rules decide final intent (interested / not now / not interested / unclear). Check 4: 10/10 on 15 new calls, 33/39 (85%) overall.
- Built on branch feat/explorer-conversation-insights: decision logic (app/core/explorer_insights.py), new table explorer_call_insights (migration 0039), service, daily job at 14:00 UTC (off until app_config explorer_insights_enabled = true), backfill script (dry run by default), API + CSVs (viewer access), dashboard page /explorer-insights with a home tile. OpenAI client gained an optional temperature setting.
- Tests: 35 new (21 logic, 14 service/job), all pass. Full unit suite 3,705 pass, the same 7 known failures. ruff clean on changed files (older errors elsewhere unchanged). Frontend type check and production build pass.
- Not verified: the SQL against the real database (table does not exist until the migration runs); the page with real data. Both need the deploy, then the dry run.
- Next (after Kes's go): commit, merge, deploy (migration 0039 runs), backfill dry run, then --apply (~$5), hand-check 20 calls, turn the daily flag on, then draft the findings report (staff feedback to Kes, marketing findings to Ali).
- Deployed 2026-12-22 ~17:05 UTC (38f43aa merged into feat/ghl-call-conversation-sync, pushed; backup /root/backups/pre-explorer-insights-20261222-1703.sql.gz, 256M, gzip test ok; `up -d --build`; migration 0038 -> 0039 ran). Live checks: all services up, api and dashboard-api health 200, alembic 0039, explorer_call_insights empty, explorer_insights_daily pending for 2026-12-23 14:00 UTC (no-op while the flag is off), 0 tracebacks.
- Dry run (12 s, no AI, nothing written): 1,591 Explorers in GHL; 4,232 calls since 07-01 for 1,043 people. Staff 2,217 outbound + 40 inbound; GHL voice agent 177 inbound + 8 outbound; Cora AI 1,729 outbound + 61 inbound. Settled by rules 3,808 (voicemail 2,117, no answer 717, too short 483, busy/failed 437, existing student 49, no transcript 5); 424 calls (231 people) to read by AI (~$4-5).
- Found, not investigated: 202 Cora AI outbound calls between 11-22 and 12-18 went to people who are Explorers today, although Explorers are excluded from AI dialing since 11-21 (spec 51). Possibly tagged Explorer after the call (Ali's 12-21 restore added/updated 256 contacts); not checked.
- Not done yet: --apply backfill, hand check of 20 calls, turning on explorer_insights_enabled, page check with real data.
- Full read done 2026-12-22 ~18:30 UTC (`backfill_explorer_insights --apply --batch 100`, 43 batches): 4,232 calls stored, 3,808 settled by rules, 424 read by gpt-4o, 0 errors. 248 real conversations with 164 people. Intent per call: interested 155, unclear 47, not now 27, not interested 19. AI found 176 more non-conversations (transfer/hold 56, call screener 33, voicemail 32, existing student 21, barely spoke 19, other 15). Not done: hand check of 20 calls (the "interested" share looks high, check first), daily flag still off, page not opened with real data.
- The 202 Cora AI calls to Explorers after 11-21 (read-only check): all placed by Cora's own dialer to the same person (the call record's contact field holds the phone number, not a GHL id; not duplicates). Today the guard's GHL lookup finds the Explorer contact with its tag for 203 of 204, so it would block them now. 186 were New Lead calls 11-22 to 12-03, most within 24 h of sign-up: the known tag-arrives-late gap (11-22 note). 16 Cold Lead calls; the 8 in December went to 4 people never on Rose's list and never skipped by the guard, consistent with their tag arriving in Ali's 12-21 restore. No Cora AI call to an Explorer since 12-18. Tag history is not available in GHL, so "tag added after the call" is inferred, not proven.
- Hand check 2026-12-22 (20 random calls, 10 of them "interested"): 17/20 agree (85%, at the pass line). Errors: 2 inbound callers asking for discontinued courses (data analytics, Python/Power BI) counted interested; 1 frustrated caller ending the call with the AI agent counted not interested. Fixes proposed in spec 60 (prompt definitions + new version, re-read 424 calls ~$5); not made. Daily flag still off.
- ei-v2 built 2026-12-22 on branch fix/explorer-insights-intent-v2 (not committed, not deployed): fixes from the hand check (discontinued-course asks, annoyance is not a "no", being sent steps is not a next step, "no time now", agent words rejected as quotes) + a "asked for a discontinued course" count on the page. Re-check on 20 + 5 staff calls: 24/25 agree. Tests 42 Explorer insights tests pass; full suite 3,712 pass, the same 7 known failures; ruff clean on changed files; frontend build OK. Deploying makes the job/backfill re-read all 424 calls (~$5).
- ei-v2 deployed 2026-12-22 ~19:10 UTC (f898a68 merged into feat/ghl-call-conversation-sync, pushed, `up -d --build`; no schema change). Live checks: all services up, api and dashboard-api health 200, workers on ei-v2, 0 tracebacks. Re-read done: 4,243 calls (11 new since the first read), 428 by AI, 0 errors; 253 conversations with 164 people.
- v2 totals per person (latest conversation): interested 75, unclear 45, not now 30, not interested 14 (per call: 127 / 73 / 38 / 15; v1 had 155 interested calls). Top questions: cost 65, course content 39, schedule 29, job outcomes 19. Blockers: money 24, time 11. Open House: 11 attended, 9 signed up and missed, 38 signed up; 5 people with a before/after change. 36 conversations asked for a course no longer offered. Playbook: 117 people "asked us to stop" (stop tags / DND), 794 never reached. AI vs staff tag disagreements: 9.
- Report builds in ~10 s on first load (GHL Explorer sweep; cached 10 min). Daily flag explorer_insights_enabled still OFF (Kes to decide). Page not yet looked at in a browser.

## 2026-12-23 - Explorer insights daily reading turned on (spec 60)
- Kes approved 12-23. app_config explorer_insights_enabled = true, set 00:43 UTC through set_config_value in worker-quality (updated_by kes; audit_log row written, old value none). No code change, no redeploy.
- The job reads new Explorer calls each day at 14:00 UTC, settles non-conversations by rules, sends real conversations to gpt-4o (ei-v2), and writes only to explorer_call_insights. No contact, GHL or dialing changes. Last 14 days: 233 calls, 15 conversations (about 1 AI read a day). Cap 200 calls per run.
- First live run: 2026-12-23 14:00 UTC (job pending, confirmed). Not verified yet: its result (check scheduled_jobs status, the logged counts, no explorer_insights_* exceptions).
- Ali email: Gmail draft (not sent) with the analysis attached as Explorer_Call_Analysis_Dec2026.md and the "Data Analytics with AI" course pitch. The page /explorer-insights has still not been opened in a browser.

## 2026-12-23 - Home page: Admissions Report and Explorer Conversations moved to the end of Analytics
- Kes asked for the two tiles at the bottom right of the Analytics section. dashboard-ui/app/page.tsx: the two entries moved from first to last (after Sign-up Intake). No other change. The grid is auto-fill, so they are the last two tiles; exactly bottom-right only when the last row is full (depends on screen width).
- Checks: frontend type check passes; no tests depend on tile order. Not viewed in a browser before deploy. Frontend-only: redeploy rebuilds the frontend service only.
- Deployed 2026-12-23 ~01:00 UTC (e843125 merged into feat/ghl-call-conversation-sync, pushed; server `git pull && docker compose up -d --build frontend`; dashboard-api restarted with it as a dependency). Live checks: all services up, dashboard-api health 200, 0 errors in frontend/dashboard-api logs, built home page has the tiles in the new order (Sign-up Intake, Admissions Report, Explorer Conversations last). Not checked: the page in a browser (home page needs login).

## 2026-12-28 - Content alert on Bisrat Yemane's call: false alarm, filter fix built (spec 35)
- Alert cff5d832 (20:32 UTC), Cold Lead call 6b32c6646815ddda7379b45a by the shared voice agent. Transcript read in full: "free" appears only inside the approved spoken address (3 times); the rest says "$0 to start" / "no payment needed". Verdict: false alarm.
- Root cause: the transcript wrote "start-free" with a non-breaking hyphen (U+2011); the filter knew only "-". The meaning check then called "$0 to start" free and kept the flag.
- Fix (branch fix/start-free-link-hyphens): calls accept look-alike hyphens in the spoken address; listed words ("full-stack") match with any of them on all channels. The TYPED link with such a hyphen stays a filter hit on purpose: it returns 404.
- Tried and dropped: a "$0 to start is allowed" line in the meaning-check prompt (did not clear the call, let a real violation through 3 of 6 times).
- Tests: 13 new cases in test_voice_audit.py and test_offer_terms.py; full unit suite 3,725 pass, the same 7 known failures (confirmed on the code without this change); ruff clean on changed files. Replay in memory on the server: 498 recent calls, the only changed result is this call (flagged -> clear).
- Alert resolved 2026-12-29 00:55 UTC as kes through the dashboard's own resolve action (audit row fdff0146); 0 active alerts. That action sends no email.
- Open, older gap, not fixed: the meaning check clears "Start free today at training.colaberry.com/start-free" (6 of 6 reads).
- Deployed 2026-12-29 ~01:03 UTC (72fab74 merged into feat/ghl-call-conversation-sync, pushed, `docker compose up -d --build`; no schema change). Live checks to 01:04 UTC: all services up, api and dashboard-api health 200, fix present in api, dashboard-api, worker-default and worker-quality; the live filter clears the 12-28 call and still flags "free to start"; 0 tracebacks, 4 jobs completed and 0 failed, 0 active alerts, 0 open exceptions. Not checked yet: a new call going through the audit (none scanned since the deploy).
