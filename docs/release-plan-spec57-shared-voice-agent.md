# Release plan: New Lead calls through the GHL shared voice agent (spec 57, C1 to C6)

Status: approval A was given and RUN on 2026-12-02 about 11:25 PM Central (see PROGRESS.md); approval B (the test call) has NOT been given. Each of the two approvals below is separate.

| Approval | Covers | Effect on live calling |
|---|---|---|
| **A. Release** | merge, deploy, checks | none: the New Lead dialer stays on Synthflow |
| **B. One test call** | test list, switch, one call to Kes's own contact, switch back | one New Lead call through GHL, to Kes only |

## What the release adds
- A New Lead dialer switch (Synthflow by default) and a test list on System Controls; a calling-window card on Settings.
- One new database table, `shared_voice_handoffs` (migration 0036). Nothing existing is altered.
- New code that runs only when the dialer is set to the shared agent AND the lead is on the test list. With an empty list nobody is sent to it.
- One new server setting: `GHL_SHARED_VOICE_AGENT_ID`.

## Checked on 2026-12-03
- Live switches: outbound calls live, GHL writes live, nothing paused; the new dialer setting is not there yet.
- The production branch `feat/ghl-call-conversation-sync` has nothing the feature branch lacks. The branch rule check shows one extra commit on `main` (534124e); it is an old merge commit with no file difference from its parent on the production branch.
- Last full test run: 3058 passed, 117 skipped, 7 failures that also happen without this work.

## Approval A: release

### 1. Before merging (Claude)
1. Commit the two uncommitted notes (agent id, calendar results) and this plan; push the feature branch.
2. Re-run the full test suite. Stop if anything fails beyond the known 7.

### 2. Merge (Claude)
```
git checkout feat/ghl-call-conversation-sync && git pull
git merge feat/spec57-shared-voice-agent --no-edit
git push origin feat/ghl-call-conversation-sync
```

### 3. Deploy (on the server)
Pick a quiet time. The rebuild restarts the services for a short while.
```
cd /opt/cora-recap-engine
git branch --show-current        # must say feat/ghl-call-conversation-sync

# database backup first (a new table is being added)
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > /root/backups/pre-0036-$(date +%Y%m%d-%H%M).sql.gz
ls -lh /root/backups | tail -2   # the new file must not be tiny

# the shared agent id (confirmed by Kes; not a secret)
grep -q '^GHL_SHARED_VOICE_AGENT_ID=' .env || printf '\nGHL_SHARED_VOICE_AGENT_ID=6b039903795bad597568a7ca\n' >> .env

git pull
docker compose up -d --build
docker compose logs migrate --tail 20     # expect: Running upgrade 0035 -> 0036
docker compose ps                         # all services up
```
The server has an older, harmless file-mode change on `scripts/server_disk_hygiene.sh`; leave it.

### 4. Checks after deploy (about 30 minutes)
| Check | Pass |
|---|---|
| System Controls, New Lead Dialer card | Synthflow is current; test list empty |
| Settings, shared agent calling window | 10 to 20, all seven days |
| Worker logs since the deploy | no errors, no "unknown job type" |
| The next due New Lead or Cold Lead call | placed by Synthflow as before |
| `SELECT count(*) FROM shared_voice_handoffs;` | 0 |
| Exceptions on the dashboard | nothing new from this release |

### 5. Rolling the release back
A problem with the shared agent needs no rollback: the dialer is already Synthflow.
If the release itself breaks something, **undo the table before removing the code**, otherwise the start-up migration step cannot find revision 0036 and services will not start:
```
docker compose run --rm migrate alembic downgrade 0035      # while the new code is still in place
```
then revert the merge commit on the production branch (Claude), and on the server `git pull && docker compose up -d --build`.
Restore from the backup only if data is damaged.

## Approval B: one test call

### Before
- Kes: the voice agent prompt must not forbid asking for email (the booking tool collects it). Allow email, phone and name for booking.
- Time is between 10:00 AM and 8:00 PM Central, and no GHL agent has called Kes's contact in the past 24 hours.
- Someone is on shift for the transfer you will ask for, and knows a test is coming.
- Check that Cora will not block the number. The six-attempt cap, do-not-call, a recent unresolved booking or callback, and the daily cap all still apply. If Kes's number is already at the cap, say so before going on.

### Steps
1. System Controls: put Kes's phone number in the test list and save.
2. Set the New Lead dialer to **GHL shared voice agent**. Every other New Lead stays on Synthflow.
3. On the server, enter the lead (the secret is read from the server settings and never shown; replace the number):
```
cd /opt/cora-recap-engine
S=$(grep '^CORA_INBOUND_WEBHOOK_SECRET=' .env | tail -1 | cut -d= -f2-)
curl -s -X POST http://localhost:8000/v1/webhooks/leads/new_lead -H "X-Cora-Webhook-Secret: $S" -H 'Content-Type: application/json' -d '{"phone":"+1XXXXXXXXXX","first_name":"Kes"}'
unset S
```
Expected: accepted. The call is scheduled in the next free slot, so allow some minutes. (On the server that setting appears on three lines with one same value, checked 2026-12-02; `tail -1` takes one.)

4. On the call: say you are Kes; ask "what time is it?"; ask to book a callback and complete it; then ask to be transferred to someone on shift; end the call.

### Watch
```
SELECT status, verified_written, error, ghl_call_id, created_at FROM shared_voice_handoffs ORDER BY created_at DESC LIMIT 3;
SELECT action, context_json, created_at FROM audit_log WHERE entity_type = 'campaign_entry' ORDER BY created_at DESC LIMIT 3;   -- why a lead was skipped
SELECT raw_payload_json->'ghl_executed_call_actions' FROM call_events WHERE raw_payload_json->>'dialer' = 'shared_voice_agent' ORDER BY created_at DESC LIMIT 1;
```
The last query is what C7 (transfer and booking results) will be built from. The result is read about 3 minutes after the call is handed over, later if GHL is slow.

### Pass
| Item | Pass |
|---|---|
| Handoff row | `handed_to_ghl`, `verified_written` true |
| Call | arrives, says it is an AI, asks for Kes, uses the approved wording |
| Time | the agent states the correct Central time |
| Booking | an appointment appears on the right staff calendar, inside shift hours |
| Transfer | reaches the person, or fails and a callback is offered |
| Result in Cora | a call record marked as the shared agent, with the transcript |
| Safety | nothing read aloud that should not be (the reference code) |

### Right after, pass or fail
1. Set the dialer back to **Synthflow** and clear the test list.
2. Cancel any pending jobs for Kes's number. A voicemail retry or follow-up scheduled by this call would otherwise go out through Synthflow.
3. Expect Cora's normal follow-up on Kes's contact (analysis, and possibly a task, text or email).
4. Delete the test appointment from the staff calendar.

**Stop at once** (set the dialer to Synthflow) if anyone other than Kes is called through GHL, two calls go out for the test, or the reference code or another person's details are spoken. Unpublishing the GHL workflow `Shared_Voice_Agent` is the hard stop.

## After the test
Build C7 from the real transfer and booking data, then plan a small live trial. Before any real New Lead goes through the shared agent: Ali confirms whether the approval-step and content-check requirement applies; the behaviour of held jobs released together after a long pause is checked; Kes gives the go.

## Not verified by anyone yet
How GHL reports a transfer, a booking or a no-answer; whether the GHL workflow limits which contacts it accepts; the real length limit of the GHL fields.
