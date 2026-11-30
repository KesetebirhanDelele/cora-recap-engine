# Spec 56: Calling hours and holiday call pause

## Problem
Calls must reach people only between 8 AM and 9 PM their own time, and not on holidays (Ali, 2026-11-28). Before 2026-11-29
the window was 8 AM to 10 PM, and almost every call record carries `timezone = US/Central`, so the window was in effect
Central time for everyone. A phone area code is NOT a reliable location (people keep numbers when they move; Kes, 2026-11-29),
so it must not be used to set a person's timezone.

## Calling hours (stop-gap, live since 2026-11-29, settings only)
`new_lead_active_start_hour` / `cold_lead_active_start_hour` = 10, `..._end_hour` = 20 (end exclusive), read in the call
record's timezone (normally Central). For a person physically in the Eastern, Central, Mountain or Pacific zone this keeps
calls within 8 AM to 9 PM local. NOT covered: Hawaii, Alaska, other time zones, people outside the US.
The same window also defers Cora's texts and other campaign messages that use it.
Rollback: set the four values back to 8 and 22 on the dashboard Settings page (not advised).
Still open: a reliable per-person location source. State rules stricter than 8 AM to 9 PM have not been checked.

## Holiday call pause
- No outbound Cora calls on US federal holidays, 24 December or 31 December. Dates: `app/core/holidays.py`.
- A fixed-date federal holiday on a weekend closes both the date and the observed weekday.
- Judged on the local date in the same timezone as the calling window.
- Applies at dial time to every `launch_outbound_call` job, INCLUDING callbacks the lead asked for (Kes, 2026-11-29): the job
  moves to the next open day. A callback requested for a holiday is therefore late, not dropped.
- Texts and email are not paused (`holidays=False` for those callers).
- The "outbound stall" and call-channel silence alerts treat holidays as closed days.
- Switch: app_config / setting `holiday_call_pause_enabled` (default true).

## Closed-date sources (each can only ADD closed days)
1. Built-in rules (`app/core/holidays.py`). Always apply, with no network.
2. Official federal calendar, OPM `holidays.ics` (published 2021 to 2030). Job `holiday_calendar_sync` runs daily and at
   worker startup, saves this year's and later dates to `holiday_call_pause_synced_dates`. The dialer reads the saved value
   and never goes to the network. Inauguration Day is skipped.
3. `holiday_call_pause_extra_dates` ("YYYY-MM-DD, ..."), edited on the dashboard Settings page. Needed for one-off
   executive-order closures (NOT in the OPM file) and any other day to be paused. The save is refused if an entry is unreadable.

Consequence of add-only: a REMOVED or MOVED federal holiday stays closed under the built-in rule until the code is changed.

### Sync safeguards and alerts (dashboard exceptions, severity warning)
- Download rejected (not a calendar, current year missing or short, over 15 dates in a year, or more than 3 dates in a year
  unknown to the rules): last good copy kept, `holiday_calendar_sync_failed`.
- Download fails: quiet until no success for 7 days (or never succeeded), then `holiday_calendar_sync_failed`.
- The calendar adds a date the rules do not know: calls pause on it, `holiday_calendar_new_date` (once).
- Unreadable entry in the extra dates (written outside the Settings page): ignored, `holiday_extra_dates_unreadable` daily.
- Switch: `holiday_calendar_sync_enabled` (default true). Turning it off keeps the last saved dates.
- After 2030, or if OPM stops publishing, the built-in rules and extra dates still apply.

## Violation alert
`app/services/calling_violation_alert.py`, run in the metrics/alert cycle (about every minute).
- Two alert types, `calling_window_violation` and `holiday_call_violation` (critical). ONE alert and ONE email per type,
  however many calls (Kes, 2026-11-29: "I don't need to get 10 alerts for the same problem"). Fires on the first bad call.
- Open = active OR acknowledged: later bad calls only raise the count. No auto-resolve, no resolved email. After a person
  presses Resolve, only calls made after that moment can open a new alert.
- Bad call: New Lead or Cold Lead outbound, on a no-call date, or outside the configured days and hours, or outside 8 AM to
  9 PM even if the settings were widened. 5 minutes grace at closing. Callbacks are not exempt.
- Evidence: call records (actual start time; they arrive some minutes after the call) plus completed dialer launches.
  The same number within 30 minutes counts once.
- Only calls made after the current rules were first seen are judged (marker `calling_violation_rules_state`), so changing
  the window or adding a date never alerts about the past. A call made between a rule change and the next cycle is skipped.
- Judged in the dialer's timezone (normally Central), NOT where the person is.
- Not seen: GHL workflows or Voice AI, Synthflow campaigns run directly (unless they produce a Cora call record), staff.
- Email goes to the usual system-alert recipients (`alert_email_to`, copying `alert_email_cc`). Only the last 4 digits of a
  number are shown. Switch: `calling_violation_alert_enabled`.
- Tests: `tests/unit/test_calling_violation_alert.py`.

## Not covered
Calls placed outside Cora's dialer (GHL workflows or Voice AI, Synthflow campaigns run directly, staff).

## Acceptance
`tests/unit/test_holiday_call_pause.py`: 24, 25, 31 December 2026 and 1 January 2027 close calls; ordinary days do not;
deferred calls skip holidays and weekends; messages stay open; the switch restores calling.
`tests/unit/test_holiday_calendar_sync.py`: extra dates, typo refusal, bad or failed downloads keep holidays closed, a new
federal date closes calls and is reported once, one daily job chain.
