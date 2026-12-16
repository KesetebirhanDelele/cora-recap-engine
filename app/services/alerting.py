"""
Alerting service — evaluates health metrics against thresholds, deduplicates
alert state, and dispatches SMTP email notifications.

Called from app/worker/jobs/metrics_jobs.py once per 60-second metrics cycle.
Non-fatal: all exceptions are caught and logged; the metrics cycle must not
fail due to alerting errors.

Alert types (all thresholds settings-driven):
  queue_lag_exceeded    — queue_lag_seconds > ALERT_QUEUE_LAG_THRESHOLD_SECONDS
  error_rate_spike      — error_rate > ALERT_ERROR_RATE_THRESHOLD
  exception_spike       — open_exception_count >= ALERT_EXCEPTION_SPIKE_THRESHOLD
  worker_offline        — active_workers == 0
  ghl_auth_failure      — open exceptions of type 'ghl_auth_failed' >= 1
  intake_auth_failure   — open exceptions of type 'intake_auth_failed' >= 1
                          (GHL lead-intake webhook rejecting on auth)
  outbound_calls_stalled — leads have been overdue a call (a
                          launch_outbound_call job pending/claimed/running,
                          run_at since before "now - ALERT_OUTBOUND_STALL_HOURS")
                          and 0 have completed in that same window, during
                          an active, unpaused campaign whose current wake
                          session is also at least ALERT_OUTBOUND_STALL_HOURS
                          old (so sleep-carryover backlogs and same-day
                          pileups both get the full window to clear before
                          paging)
  calling_window_violation / holiday_call_violation — (spec/56) a Cora call
                          outside calling hours or on a no-call date. One alert
                          and one email per problem until a person resolves it
                          (app/services/calling_violation_alert.py)
  duplicate_rate_spike  — (not yet computable; reserved for future metric)
  new_exception         — (spec/30) one email per newly-opened exceptions row,
                          any type/severity — the per-incident counterpart to
                          exception_spike's aggregate threshold. To Kes.
  sales_queue_urgent    — (spec/30) one email per lead newly showing "urgent"
                          sales priority (see dashboard_metrics._compute_sales_priority),
                          routed to Rose (admissions) and/or Taiwo (payment/IPBC)
                          by transcript keyword, or by name if the caller asked
                          for one of them specifically. Fires exactly once per
                          lead, ever — not tracked against resolution (the
                          Sales Queue itself is the mechanism for that).

Deduplication key: (alert_type, status='active').
  - If an active row for the same alert_type was created within
    ALERT_DEDUP_WINDOW_SECONDS: update last_seen_at only; skip email.
  - If no such row: insert new active row; send email.
  - Resolution: if condition clears, resolve all active rows for that type.
"""
from __future__ import annotations

import logging
import re
import smtplib
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# ── Delayed-email debounce (2026-09-11) ─────────────────────────────────────
#
# Kes: most of these clear themselves before anyone needs to act — don't
# email until a problem has actually persisted. Calibrated against real
# alert_events history (median time from created_at to resolved_at):
#   webhook_drop_detected   4.5 min  (n=31)
#   error_rate_spike        7.5 min  (n=15)
#   queue_lag_exceeded      9.6 min  (n=46, heavily right-skewed — some
#                            persist for days, but the median blip clears
#                            fast)
#   exception_spike         ~9.5h    (n=26) — rarely self-heals quickly, but
#                            still worth a short debounce for the rare
#                            instant blip
# Deliberately NOT delayed: outbound_calls_stalled (the flatlined-pipeline
# backstop — see PROGRESS.md 2026-09-08's 12-day silent outage, the reason
# this alert exists at all; only 2 historical samples besides, too little to
# calibrate), worker_offline (zero workers is unambiguous and severe, never
# seen a resolved row in history), ghl_auth_failure / intake_auth_failure
# (an auth failure doesn't self-heal — waiting only delays the fix).
_ALERT_EMAIL_DELAY_SECONDS: dict[str, int] = {
    "queue_lag_exceeded": 900,
    "webhook_drop_detected": 900,
    "error_rate_spike": 900,
    "exception_spike": 300,
}

# ── Alert definitions ─────────────────────────────────────────────────────────

_ALERT_DEFINITIONS = [
    {
        "alert_type": "queue_lag_exceeded",
        "severity": "critical",
        "metric_key": "queue_lag_seconds",
        "threshold_setting": "alert_queue_lag_threshold_seconds",
        "condition": "gt",
        "message_template": "Queue lag is {value:.0f}s, threshold is {threshold:.0f}s",
    },
    {
        "alert_type": "error_rate_spike",
        "severity": "warning",
        "metric_key": "error_rate",
        "threshold_setting": "alert_error_rate_threshold",
        "condition": "gt",
        "message_template": "Error rate is {value:.1%}, threshold is {threshold:.1%}",
    },
    {
        "alert_type": "exception_spike",
        "severity": "warning",
        "metric_key": "open_exception_count",
        "threshold_setting": "alert_exception_spike_threshold",
        "condition": "gte",
        "message_template": "Open exceptions: {value:.0f}, threshold is {threshold:.0f}",
    },
    {
        "alert_type": "worker_offline",
        "severity": "critical",
        "metric_key": "active_workers",
        "threshold_setting": None,   # threshold = 0 (must be > 0)
        "condition": "eq_zero",
        "message_template": "No active workers detected",
    },
]


def _is_breached(condition: str, value: float | None, threshold: float) -> bool:
    """Return True if the alert condition is met."""
    if value is None:
        return False
    if condition == "gt":
        return value > threshold
    if condition == "gte":
        return value >= threshold
    if condition == "eq_zero":
        return value == 0
    return False


# ── Main entry point ──────────────────────────────────────────────────────────

def evaluate_alerts(session: Session, settings: Any) -> None:
    """
    Evaluate all alert conditions against the current health metrics.
    Called once per metrics cycle (60 seconds).

    Non-fatal: exceptions are caught per-alert; no alert failure propagates up.
    """
    from app.services.dashboard_metrics import get_health

    try:
        health = get_health(session)
    except Exception as exc:
        logger.error("alerting: failed to compute health for alert eval: %s", exc)
        return

    now = datetime.now(tz=timezone.utc)
    dedup_window = timedelta(seconds=settings.alert_dedup_window_seconds)

    # Also check ghl_auth_failure separately (exception-type query)
    try:
        _evaluate_ghl_auth_failure(session, settings, now, dedup_window)
    except Exception as exc:
        logger.error("alerting: ghl_auth_failure eval failed: %s", exc)

    try:
        _evaluate_webhook_drop(session, settings, now, dedup_window)
    except Exception as exc:
        logger.error("alerting: webhook_drop eval failed: %s", exc)

    try:
        _evaluate_intake_auth_failure(session, settings, now, dedup_window)
    except Exception as exc:
        logger.error("alerting: intake_auth_failure eval failed: %s", exc)

    try:
        _evaluate_outbound_stall(session, settings, now, dedup_window)
    except Exception as exc:
        logger.error("alerting: outbound_stall eval failed: %s", exc)

    try:
        _evaluate_quality_scan_stale(session, settings, now, dedup_window)
    except Exception as exc:
        logger.error("alerting: quality_scan_stale eval failed: %s", exc)

    try:
        _evaluate_new_exceptions(session, settings, now)
    except Exception as exc:
        logger.error("alerting: new_exceptions eval failed: %s", exc)

    try:
        _evaluate_sales_queue_urgent(session, settings, now)
    except Exception as exc:
        logger.error("alerting: sales_queue_urgent eval failed: %s", exc)

    try:
        from app.services.date_expiry import expire_past_dates
        expire_past_dates(session, settings, now)
    except Exception as exc:
        logger.error("alerting: date_expiry failed: %s", exc)

    try:
        from app.services.open_house_reminder import run_open_house_reminders
        run_open_house_reminders(session, settings, now)
    except Exception as exc:
        logger.error("alerting: open_house_reminder failed: %s", exc)

    try:
        from app.services.audit_digest import run_audit_digest
        run_audit_digest(session, settings, now)
    except Exception as exc:
        logger.error("alerting: audit_digest failed: %s", exc)

    try:
        from app.services.wrong_date_monitor import scan_wrong_dates
        scan_wrong_dates(session, settings, now)
    except Exception as exc:
        logger.error("alerting: wrong_date scan failed: %s", exc)

    # Opt-out reconciliation (spec/36): leads Cora marked do-not-call vs GHL's real DND, a few per cycle.
    try:
        from app.core.app_config import get_str as _gs
        if _gs("optout_reconcile_enabled", session, settings, "true").lower() in ("true", "1", "yes"):
            from app.services.optout import reconcile_step, retry_failed
            retry_failed(session, settings)
            from app.services.optout import triage_unclear
            triage_unclear(session, settings, limit=5)
            reconcile_step(session, settings, limit=15, budget_seconds=12.0)
    except Exception as exc:
        session.rollback()
        logger.error("alerting: opt-out reconcile failed: %s", exc)

    # Delivery health (spec/35): read GHL delivery status + replies, then the scheduled silence check.
    try:
        from app.services.delivery_sync import sync as _delivery_sync
        _delivery_sync(session, settings, now)
    except Exception as exc:
        session.rollback()
        logger.error("alerting: delivery sync failed: %s", exc)
    # Voice-call audit (spec/35): what GHL's AI Receptionist / Voice AI agents said on calls. Own try so a failure here
    # (it raises its own ghl_voice_audit_error alert) never stops the other checks.
    try:
        from app.services.voice_audit import audit_voice_calls
        audit_voice_calls(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: voice audit failed: %s", exc)
    try:
        from app.services import optout as _optout_svc
        from app.services.channel_health import mark_no_address
        mark_no_address(session, _optout_svc._ghl(settings), now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: no-email-address check failed: %s", exc)
    try:
        from app.services.channel_health import run_silence_check
        run_silence_check(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: channel silence check failed: %s", exc)
    try:
        from app.services.channel_health import run_content_flag_check
        run_content_flag_check(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: content flag check failed: %s", exc)
    try:
        from app.services.callback_followup import (
            refresh_missing_names,
            run_unanswered_email_check,
            update_contacted,
        )
        run_unanswered_email_check(session, settings, now)
        update_contacted(session, settings, now)
        refresh_missing_names(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: unanswered-email follow-up failed: %s", exc)
    try:
        # spec/50 addendum 2026-12-16: a callback request on a GHL voice agent call that nobody handled
        from app.services.callback_followup import run_ghl_callback_check
        run_ghl_callback_check(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: GHL callback check failed: %s", exc)
    try:
        from app.services.transfer_alert import run_transfer_failure_check
        run_transfer_failure_check(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: failed-transfer check failed: %s", exc)
    try:
        from app.services import sms_guard
        sms_guard.evaluate(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: sms opt-out guard failed: %s", exc)

    # Calling-hours and holiday violations (spec/56): one alert per problem, however many calls.
    try:
        from app.services.calling_violation_alert import run_calling_violation_check
        run_calling_violation_check(session, settings, now)
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.error("alerting: calling-rules check failed: %s", exc)

    for defn in _ALERT_DEFINITIONS:
        try:
            _evaluate_single_alert(
                session=session,
                settings=settings,
                defn=defn,
                health=health,
                now=now,
                dedup_window=dedup_window,
            )
        except Exception as exc:
            logger.error(
                "alerting: alert eval failed for %s: %s", defn["alert_type"], exc
            )

    try:
        _send_pending_delayed_alert_emails(session, settings, now)
    except Exception as exc:
        logger.error("alerting: pending_delayed_emails eval failed: %s", exc)


def _send_pending_delayed_alert_emails(session: Session, settings: Any, now: datetime) -> None:
    """
    For alert types in _ALERT_EMAIL_DELAY_SECONDS, the creation path leaves
    email_sent_at NULL instead of emailing right away. Once an active row
    has existed at least that type's delay without resolving, send the
    email here, once. Runs every cycle, independent of which evaluator
    created the row — a row that resolves before crossing its delay never
    gets picked up here at all (status='active' filter), which is the
    whole point: self-healing blips never generate an email.
    """
    for alert_type, delay_seconds in _ALERT_EMAIL_DELAY_SECONDS.items():
        cutoff = now - timedelta(seconds=delay_seconds)
        rows = session.execute(
            text("""
                SELECT id, severity, message
                FROM alert_events
                WHERE alert_type = :t AND status = 'active'
                  AND email_sent_at IS NULL AND created_at <= :cutoff
            """),
            {"t": alert_type, "cutoff": cutoff},
        ).fetchall()
        for row in rows:
            alert_id, severity, message = row
            _send_alert_email(
                settings=settings, alert_id=alert_id, alert_type=alert_type,
                severity=severity, message=message, now=now,
            )
            session.execute(
                text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
                {"now": now, "id": alert_id},
            )


def _evaluate_single_alert(
    session: Session,
    settings: Any,
    defn: dict,
    health: dict,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """Evaluate a single alert definition and upsert alert_events accordingly."""
    from app.models.alert_event import AlertEvent

    alert_type = defn["alert_type"]
    metric_key = defn["metric_key"]
    value = health.get(metric_key)

    threshold_setting = defn.get("threshold_setting")
    threshold: float = (
        float(getattr(settings, threshold_setting))
        if threshold_setting
        else 0.0
    )

    breached = _is_breached(defn["condition"], value, threshold)

    # Find existing active row for this alert type
    existing = session.execute(
        text("""
            SELECT id, created_at, email_sent_at
            FROM alert_events
            WHERE alert_type = :alert_type AND status = 'active'
            ORDER BY created_at DESC
            LIMIT 1
        """),
        {"alert_type": alert_type},
    ).fetchone()

    if breached:
        msg = defn["message_template"].format(
            value=value if value is not None else 0,
            threshold=threshold,
        )
        if existing:
            # Dedup: update last_seen_at only if within window
            if now - existing[1].replace(tzinfo=timezone.utc) < dedup_window:
                session.execute(
                    text("""
                        UPDATE alert_events
                        SET last_seen_at = :now
                        WHERE id = :id
                    """),
                    {"now": now, "id": existing[0]},
                )
                return  # skip email
            # Outside dedup window — treat as new alert burst
        # Insert new active row
        alert_id = str(uuid.uuid4())
        row = AlertEvent(
            id=alert_id,
            alert_type=alert_type,
            severity=defn["severity"],
            status="active",
            current_value=float(value) if value is not None else None,
            threshold=threshold if threshold_setting else None,
            message=msg,
            last_seen_at=now,
            created_at=now,
        )
        session.add(row)
        session.flush()
        if not _ALERT_EMAIL_DELAY_SECONDS.get(alert_type):
            _send_alert_email(settings=settings, alert_id=alert_id, alert_type=alert_type,
                              severity=defn["severity"], message=msg, now=now)
            session.execute(
                text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
                {"now": now, "id": alert_id},
            )
        # else: email_sent_at stays NULL — _send_pending_delayed_alert_emails
        # sends it later only if the condition is still active past the delay.
    else:
        # Condition cleared — resolve any active row. Per Kes (2026-09-11,
        # revised same day): a resolution email only if this alert actually
        # notified anyone in the first place (email_sent_at was set) — one
        # that self-resolved before ever crossing its delay threshold stays
        # completely silent, no email either way.
        if existing:
            session.execute(
                text("""
                    UPDATE alert_events
                    SET status = 'resolved', resolved_at = :now
                    WHERE alert_type = :alert_type AND status = 'active'
                """),
                {"now": now, "alert_type": alert_type},
            )
            if existing[2] is not None:
                _send_alert_email(
                    settings=settings, alert_id=existing[0], alert_type=alert_type,
                    severity=defn["severity"], message=f"Alert {alert_type} resolved",
                    now=now, is_resolution=True,
                )


def _evaluate_ghl_auth_failure(
    session: Session,
    settings: Any,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """Check for open GHL auth-failure exceptions and alert if any found."""
    from app.models.alert_event import AlertEvent

    row = session.execute(text("""
        SELECT COUNT(*) FROM exceptions
        WHERE type = 'ghl_auth_failed' AND status = 'open'
    """)).fetchone()
    count = int(row[0]) if row else 0

    alert_type = "ghl_auth_failure"
    existing = session.execute(
        text("""
            SELECT id, created_at, email_sent_at FROM alert_events
            WHERE alert_type = :alert_type AND status = 'active'
            ORDER BY created_at DESC LIMIT 1
        """),
        {"alert_type": alert_type},
    ).fetchone()

    if count >= 1:
        msg = f"GHL auth failure detected ({count} open exception(s))"
        if existing:
            if now - existing[1].replace(tzinfo=timezone.utc) < dedup_window:
                session.execute(
                    text("UPDATE alert_events SET last_seen_at = :now WHERE id = :id"),
                    {"now": now, "id": existing[0]},
                )
                return
        alert_id = str(uuid.uuid4())
        row_obj = AlertEvent(
            id=alert_id,
            alert_type=alert_type,
            severity="critical",
            status="active",
            current_value=float(count),
            threshold=1.0,
            message=msg,
            last_seen_at=now,
            created_at=now,
        )
        session.add(row_obj)
        session.flush()
        _send_alert_email(settings=settings, alert_id=alert_id, alert_type=alert_type,
                          severity="critical", message=msg, now=now)
        session.execute(
            text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
            {"now": now, "id": alert_id},
        )
    else:
        # Resolution email only if this alert actually notified anyone —
        # see _evaluate_single_alert's matching comment.
        if existing:
            session.execute(
                text("""
                    UPDATE alert_events
                    SET status = 'resolved', resolved_at = :now
                    WHERE alert_type = :alert_type AND status = 'active'
                """),
                {"now": now, "alert_type": alert_type},
            )
            if existing[2] is not None:
                _send_alert_email(
                    settings=settings, alert_id=existing[0], alert_type=alert_type,
                    severity="critical", message=f"Alert {alert_type} resolved",
                    now=now, is_resolution=True,
                )


# ── Shared upsert / resolve helpers (used by the checks below) ────────────────

def _upsert_active_alert(
    session: Session,
    settings: Any,
    now: datetime,
    *,
    alert_type: str,
    severity: str,
    message: str,
    current_value: float | None = None,
    threshold: float | None = None,
) -> None:
    """Insert a new active alert row + one email when this condition is not
    already active; otherwise just advance last_seen_at. One page per
    incident (from onset until it resolves), not one per metrics cycle —
    these checks run every 60s and their conditions persist for the whole
    outage."""
    from app.models.alert_event import AlertEvent

    existing = session.execute(
        text("""
            SELECT id FROM alert_events
            WHERE alert_type = :t AND status = 'active'
            ORDER BY created_at DESC LIMIT 1
        """),
        {"t": alert_type},
    ).fetchone()

    if existing:
        session.execute(
            text("UPDATE alert_events SET last_seen_at = :now WHERE id = :id"),
            {"now": now, "id": existing[0]},
        )
        return

    alert_id = str(uuid.uuid4())
    session.add(AlertEvent(
        id=alert_id,
        alert_type=alert_type,
        severity=severity,
        status="active",
        current_value=current_value,
        threshold=threshold,
        message=message,
        last_seen_at=now,
        created_at=now,
    ))
    session.flush()
    _send_alert_email(settings=settings, alert_id=alert_id, alert_type=alert_type,
                      severity=severity, message=message, now=now)
    session.execute(
        text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
        {"now": now, "id": alert_id},
    )


def _resolve_active_alert(
    session: Session,
    settings: Any,
    now: datetime,
    *,
    alert_type: str,
    severity: str,
) -> None:
    """Resolve any active row for alert_type. No-op when nothing is active.
    Resolution email only if this alert actually notified anyone in the
    first place (email_sent_at was set) — see _evaluate_single_alert's
    matching comment (2026-09-11, revised same day)."""
    existing = session.execute(
        text("""
            SELECT id, email_sent_at FROM alert_events
            WHERE alert_type = :t AND status = 'active'
            ORDER BY created_at DESC LIMIT 1
        """),
        {"t": alert_type},
    ).fetchone()
    if not existing:
        return
    session.execute(
        text("""
            UPDATE alert_events SET status = 'resolved', resolved_at = :now
            WHERE alert_type = :t AND status = 'active'
        """),
        {"now": now, "t": alert_type},
    )
    if existing[1] is not None:
        _send_alert_email(
            settings=settings, alert_id=existing[0], alert_type=alert_type,
            severity=severity, message=f"Alert {alert_type} resolved",
            now=now, is_resolution=True,
        )


# ── Lead-intake auth-failure alert ───────────────────────────────────────────

def _evaluate_intake_auth_failure(
    session: Session,
    settings: Any,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """
    Fire when POST /v1/webhooks/leads is rejecting requests on auth.

    A 401 storm there means whatever is configured to trigger outbound calls
    (GHL workflow actions) is being turned away — no ScheduledJob, no
    call_event, nothing else in this system notices. Driven by the
    deduplicated 'intake_auth_failed' exceptions call_intake.py records.
    """
    alert_type = "intake_auth_failure"
    severity = "critical"

    count = int(session.execute(text("""
        SELECT COUNT(*) FROM exceptions
        WHERE type = 'intake_auth_failed' AND status = 'open'
    """)).scalar() or 0)

    if count >= 1:
        _upsert_active_alert(
            session, settings, now,
            alert_type=alert_type, severity=severity,
            message=(
                f"Lead-intake webhook is rejecting requests on auth "
                f"({count} open). GHL call triggers are being dropped — check the "
                f"X-Cora-Webhook-Secret header on the GHL workflow actions against "
                f"CORA_INBOUND_WEBHOOK_SECRET on the server."
            ),
            current_value=float(count), threshold=1.0,
        )
    else:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)


# ── Outbound-call stall alert ────────────────────────────────────────────────

def _evaluate_quality_scan_stale(
    session: Session,
    settings: Any,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """
    The staff call quality scan runs on its own isolated queue and is excluded from queue lag / stuck-job counts
    (a waiting scan is normal). This is its own health check: when the scan is enabled and NO scan has completed in
    `alert_quality_scan_stale_minutes` (default 60; the scan reschedules itself 15 min after each run and a run takes
    4-12 min), something is wrong with that queue - fire. A scan that is running right now with a live lease is given
    its time (the lease is 15 min).
    """
    alert_type = "staff_quality_scan_stale"
    severity = "warning"
    if not getattr(settings, "staff_call_quality_scan_enabled", False):
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
        return
    minutes = int(getattr(settings, "alert_quality_scan_stale_minutes", 60) or 60)
    last = session.execute(text(
        "SELECT MAX(updated_at) FROM scheduled_jobs WHERE job_type = 'staff_call_quality_scan' AND status = 'completed'")).scalar()
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    running = session.execute(text(
        "SELECT COUNT(*) FROM scheduled_jobs WHERE job_type = 'staff_call_quality_scan' AND status = 'running' "
        "AND lease_expires_at > NOW()")).scalar() or 0
    stale = last is None or (now - last) > timedelta(minutes=minutes)
    if stale and not running:
        age = "never" if last is None else f"{int((now - last).total_seconds() // 60)} min ago"
        _upsert_active_alert(
            session, settings, now, alert_type=alert_type, severity=severity,
            message=f"No staff call quality scan has completed in the last {minutes} min (last completed: {age})",
            current_value=float(minutes), threshold=float(minutes))
    else:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)


def _evaluate_outbound_stall(
    session: Session,
    settings: Any,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """
    Fire when leads are overdue a call — a launch_outbound_call job is
    pending/claimed/running with run_at in the past — and zero have
    completed in ALERT_OUTBOUND_STALL_HOURS, while a campaign is inside its
    active window and outbound calling is not paused.

    Cora's core output is outbound calls, and nothing else alerts on their
    absence: a broken upstream trigger produces no failed job and no
    exception, so the pipeline can flatline silently (it did, 12 days,
    Aug–Sep 2026). This is the backstop for that whole class of failure —
    scoped to "leads are actually waiting," not merely "it's calling hours,"
    so a genuinely empty queue (no leads currently need contacting) stays
    silent instead of paging on quiet days. Note this scoping reintroduces
    part of the original blind spot: if GHL's trigger fails before a lead
    ever reaches Cora (the exact 2026-09-08 failure mode), no
    launch_outbound_call row is ever created, so there's no backlog to
    detect here. That specific case is covered separately by
    intake_auth_failure above, which fires on the 401 itself.

    Sleep-aware thresholds (2026-09-19, two rounds):

    1. "Zero completions in ALERT_OUTBOUND_STALL_HOURS" was trivially true
       the instant a window reopened after an overnight/weekend sleep — no
       call could have completed while every campaign was asleep — so the
       alert paged and self-resolved within 90 seconds of wake-up on a
       healthy pipeline (dabea8f5 incident, backlog of 1 lead). A first fix
       added a short post-wake grace period.

    2. That grace period didn't cover the backlog side: a lead due right
       before sleep (e.g. 9:58pm, window closes 10pm) sat "overdue" all
       night on a pure wall-clock basis, so once the short grace elapsed it
       could immediately look like a real stall despite the pipeline having
       had zero real chance yet. Separately, Cold Lead (Mon–Fri only) jobs
       that come due on a closed day (e.g. Saturday) sit briefly overdue —
       seconds, not hours — before the scheduler reschedules them to the
       next active day; the naive "overdue at all" check on `run_at <= now`
       misread that reschedule handoff as a stalled backlog, firing and
       resolving every 5-15 minutes for hours on a healthy Saturday.

    Both are fixed by a single rule, replacing the standalone grace period:
    a lead only counts as backlog if it's been overdue since *before* the
    current window opened — i.e. `run_at <= now - hours` AND the campaign's
    current wake session itself is at least `hours` old. Either condition
    alone reproduces one of the two bugs above; together, a lead can never
    look stalled until the pipeline has had a full, genuine `hours` of
    awake time to work through it, regardless of whether the backlog is a
    sleep carryover or a same-day pileup, and the seconds-long Cold Lead
    reschedule handoff never gets close to that bar either way.
    """
    alert_type = "outbound_calls_stalled"
    severity = "critical"

    # Deliberately held → silence is expected.
    try:
        from app.core.mode_flags import get_mode_flags
        flags = get_mode_flags(session, settings)
        if flags.system_paused or flags.outbound_campaigns_paused:
            _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
            return
    except Exception as exc:
        logger.warning("outbound_stall: mode-flag read failed, continuing: %s", exc)

    # Outside every campaign's active window (nights / weekends) → expected quiet.
    # Fail toward alerting: if the window check errors, assume active.
    most_recent_wake: datetime | None = None
    try:
        from app.core.campaign_schedule import current_window_start, is_campaign_active
        any_active = False
        wake_times = []
        for campaign in ("New Lead", "Cold Lead"):
            if is_campaign_active(campaign, now, settings, session=session, holidays=True):
                any_active = True
                opened = current_window_start(campaign, now, settings, session=session, holidays=True)
                if opened is not None:
                    wake_times.append(opened)
        if wake_times:
            most_recent_wake = max(wake_times)
    except Exception as exc:
        logger.warning("outbound_stall: active-window check failed, assuming active: %s", exc)
        any_active = True
    if not any_active:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
        return

    hours = int(getattr(settings, "alert_outbound_stall_hours", 4) or 4)
    cutoff = now - timedelta(hours=hours)

    # Campaign's current wake session isn't old enough yet → whatever
    # backlog exists hasn't had its full, fair `hours` to clear (sleep
    # carryover or same-day pileup, doesn't matter which). Resolve rather
    # than fire — see the docstring's "Sleep-aware thresholds" note.
    if most_recent_wake is not None and most_recent_wake > cutoff:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
        return

    completions = int(session.execute(
        text("""
            SELECT COUNT(*) FROM scheduled_jobs
            WHERE job_type = 'launch_outbound_call'
              AND status = 'completed'
              AND updated_at >= :cutoff
        """),
        {"cutoff": cutoff},
    ).scalar() or 0)

    if completions > 0:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
        return

    # Leads overdue since before the current window opened? A lead that
    # became due seconds ago (e.g. a Cold Lead job about to be rescheduled
    # off a closed day) isn't a stall — only one overdue since before the
    # cutoff, same as the completions lookback above, counts as backlog.
    backlog = int(session.execute(
        text("""
            SELECT COUNT(*) FROM scheduled_jobs
            WHERE job_type = 'launch_outbound_call'
              AND status IN ('pending', 'claimed', 'running')
              AND run_at <= :cutoff
        """),
        {"cutoff": cutoff},
    ).scalar() or 0)

    if backlog == 0:
        _resolve_active_alert(session, settings, now, alert_type=alert_type, severity=severity)
        return

    _upsert_active_alert(
        session, settings, now,
        alert_type=alert_type, severity=severity,
        message=(
            f"{backlog} lead(s) overdue a call with zero completions in the last "
            f"{hours}h during an active campaign window. Check the GHL workflow "
            f"triggers, the /v1/webhooks/leads intake endpoint, and the Synthflow "
            f"Make Call workflow."
        ),
        current_value=0.0, threshold=1.0,
    )


# ── Webhook drop alert ────────────────────────────────────────────────────────

def _evaluate_webhook_drop(
    session: Session,
    settings: Any,
    now: datetime,
    dedup_window: timedelta,
) -> None:
    """
    Fire webhook_drop_detected when any 10-min bucket in the last 2 hours has
    < 80% webhook delivery AND >= 5 calls launched.

    Excludes the most recent 20 minutes so in-flight webhooks don't cause
    false positives. Uses the same dedup/resolve pattern as all other alerts.
    """
    from app.models.alert_event import AlertEvent

    row = session.execute(text("""
        SELECT bucket, total, got_webhook,
               total - got_webhook AS missing,
               ROUND(100.0 * got_webhook::numeric / NULLIF(total, 0)) AS webhook_pct
        FROM (
            SELECT
                date_trunc('hour', sj.updated_at)
                    + (EXTRACT(MINUTE FROM sj.updated_at)::int / 10) * INTERVAL '10 minutes' AS bucket,
                COUNT(*) AS total,
                COUNT(
                    CASE WHEN ce.call_id IS NOT NULL OR recovery.id IS NOT NULL OR ignored.id IS NOT NULL THEN 1 END
                ) AS got_webhook
            FROM scheduled_jobs sj
            LEFT JOIN LATERAL (
                SELECT call_id FROM call_events
                WHERE contact_id = sj.payload_json->>'contact_id'
                  AND created_at >= sj.updated_at - INTERVAL '10 minutes'
                  AND created_at <= sj.updated_at + INTERVAL '4 hours'
                LIMIT 1
            ) ce ON true
            LEFT JOIN LATERAL (
                SELECT id FROM audit_log
                WHERE entity_id = sj.payload_json->>'contact_id'
                  AND action IN ('manual_webhook_recovery', 'manual_advance')
                  AND created_at >= sj.updated_at - INTERVAL '30 minutes'
                LIMIT 1
            ) recovery ON true
            LEFT JOIN LATERAL (
                SELECT id FROM audit_log
                WHERE entity_id = sj.id
                  AND action = 'manual_webhook_ignore'
                LIMIT 1
            ) ignored ON true
            WHERE sj.job_type  = 'launch_outbound_call'
              AND sj.status    = 'completed'
              AND sj.updated_at >= NOW() - INTERVAL '2 hours'
              AND sj.updated_at <= NOW() - INTERVAL '20 minutes'
            GROUP BY 1
        ) buckets
        WHERE total >= 5
          AND got_webhook::float / NULLIF(total, 0) < 0.80
        ORDER BY 1 DESC
        LIMIT 1
    """)).fetchone()

    alert_type = "webhook_drop_detected"
    # Check active OR recently-resolved alerts within the 2-hour lookback window.
    # Historical buckets never improve once the window passes, so resolving an alert
    # and having it re-fire on the next cycle is noise, not signal.
    existing = session.execute(
        text("""
            SELECT id, created_at, status, email_sent_at FROM alert_events
            WHERE alert_type = :alert_type
              AND created_at >= NOW() - INTERVAL '2 hours'
            ORDER BY created_at DESC LIMIT 1
        """),
        {"alert_type": alert_type},
    ).fetchone()

    if row:
        bucket_str = str(row[0])
        missing    = int(row[3])
        pct        = int(row[4]) if row[4] is not None else 0
        msg = (
            f"Webhook drop: {missing} missing in bucket {bucket_str} "
            f"({pct}% delivery rate)"
        )
        if existing:
            if existing[2] == "active":
                session.execute(
                    text("UPDATE alert_events SET last_seen_at = :now WHERE id = :id"),
                    {"now": now, "id": existing[0]},
                )
            # Suppress re-fire whether active or recently resolved —
            # the same historical bucket triggered this alert already.
            return
        alert_id = str(uuid.uuid4())
        row_obj = AlertEvent(
            id=alert_id,
            alert_type=alert_type,
            severity="warning",
            status="active",
            current_value=float(missing),
            threshold=None,
            message=msg,
            last_seen_at=now,
            created_at=now,
        )
        session.add(row_obj)
        session.flush()
        if not _ALERT_EMAIL_DELAY_SECONDS.get(alert_type):
            _send_alert_email(
                settings=settings, alert_id=alert_id, alert_type=alert_type,
                severity="warning", message=msg, now=now,
            )
            session.execute(
                text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
                {"now": now, "id": alert_id},
            )
        # else: email_sent_at stays NULL — _send_pending_delayed_alert_emails
        # sends it later only if the condition is still active past the delay.
    else:
        # Resolution email only if this alert actually notified anyone —
        # see _evaluate_single_alert's matching comment. Guard on
        # existing[2] == 'active': `existing` here comes from a 2-hour
        # lookback with no status filter (see the comment above), so a row
        # already resolved in a prior cycle must not re-trigger a
        # resolution email on every subsequent cycle within that window.
        if existing and existing[2] == "active":
            session.execute(
                text("""
                    UPDATE alert_events
                    SET status = 'resolved', resolved_at = :now
                    WHERE alert_type = :alert_type AND status = 'active'
                """),
                {"now": now, "alert_type": alert_type},
            )
            if existing[3] is not None:
                _send_alert_email(
                    settings=settings, alert_id=existing[0], alert_type=alert_type,
                    severity="warning", message=f"Alert {alert_type} resolved",
                    now=now, is_resolution=True,
                )


# ── New-exception alert (spec/30) ───────────────────────────────────────────

# Cap the number of individual exception emails sent per 60s metrics cycle.
# A real outage can open many exceptions at once (e.g. a downstream API
# going down); without a cap, "one email per exception" becomes a mail-bomb
# on top of the outage. exception_spike (the aggregate threshold alert)
# still fires immediately regardless of this cap. Uncaught exceptions catch
# up over the next few cycles.
_NEW_EXCEPTION_BATCH_LIMIT = 20

# An exception already older than this by the time it's first seen is
# treated as pre-existing backlog (seed the ledger, no email) rather than a
# live event. See _evaluate_new_exceptions docstring for why this replaced
# a first-run flag.
_NEW_EXCEPTION_BACKLOG_CUTOFF_SECONDS = 300


def _evaluate_new_exceptions(session: Session, settings: Any, now: datetime) -> None:
    """
    Email once for every newly-opened exceptions row (spec/30), any
    type/severity. Every row in `exceptions` already represents a permanent
    failure — nothing in this codebase auto-retries a failed scheduled_job
    or auto-resolves an exception (see app/worker/exceptions.py: only
    operator dashboard actions call resolve_exception/ignore_exception), so
    unlike the aggregate health-metric alerts above (which debounce via
    _ALERT_EMAIL_DELAY_SECONDS because they genuinely can self-clear), there
    is no self-healing grace period here — every exception this evaluator
    decides is "live" emails immediately.

    Dedup uses alert_events as a per-exception notified-ledger
    (alert_type=f"exception_notified:{exception_id}") rather than a schema
    change to `exceptions` — same trick as _evaluate_sales_queue_urgent.

    Backlog vs. live event is decided per-exception by age, not by whether
    this is the evaluator's first-ever run: an exception is "backlog" (seed
    the ledger silently, no email) only if it's already older than
    _NEW_EXCEPTION_BACKLOG_CUTOFF_SECONDS by the time it's first seen. A
    single first-run boolean (the previous design) can't tell apart two
    different situations:
      - a real backlog flood on first deploy (old exceptions — correctly
        silent), vs.
      - a genuinely brand-new exception that happens to be the very first
        one this evaluator ever sees (must still email — this is exactly
        what got silently swallowed on 2026-09-14, job_id=4ffedaf0-...,
        the internal_comment_note_failed exception that started this).
    Per-exception age also closes a related gap the flag never covered: if
    the metrics worker is ever down for a while and comes back to a pile of
    exceptions that accumulated during the outage, a first-run flag would
    already read False (ledger non-empty from before the outage) and would
    email every accumulated exception at once — the exact flood this
    feature exists to prevent, just triggered by downtime instead of first
    deploy. Age-based backlog detection handles both cases uniformly.
    """
    from app.models.alert_event import AlertEvent

    rows = session.execute(text("""
        SELECT e.id, e.type, e.severity, e.entity_type, e.entity_id, e.context_json, e.created_at
        FROM exceptions e
        WHERE e.status = 'open'
          AND NOT EXISTS (
              SELECT 1 FROM alert_events ae
              WHERE ae.alert_type = 'exception_notified:' || e.id
          )
        ORDER BY e.created_at ASC
        LIMIT :limit
    """), {"limit": _NEW_EXCEPTION_BATCH_LIMIT}).fetchall()

    for row in rows:
        exc_id, exc_type, severity, entity_type, entity_id, context_json, created_at = row
        ledger_id = str(uuid.uuid4())
        session.add(AlertEvent(
            id=ledger_id,
            alert_type=f"exception_notified:{exc_id}",
            severity=severity or "warning",
            status="resolved",  # tombstone — nothing to resolve later, just a sent-marker
            message=f"exception {exc_id} ({exc_type})",
            last_seen_at=now,
            created_at=now,
            resolved_at=now,
        ))
        session.flush()

        # Raw SQL rows come back as naive datetimes representing UTC — same
        # convention _evaluate_single_alert uses for existing[1] above.
        # Missing created_at fails toward alerting (age 0 -> treated as
        # live), matching this module's established "fail toward alerting"
        # convention (see _evaluate_outbound_stall).
        age_seconds = (
            (now - created_at.replace(tzinfo=timezone.utc)).total_seconds()
            if created_at is not None else 0.0
        )
        if age_seconds > _NEW_EXCEPTION_BACKLOG_CUTOFF_SECONDS:
            continue  # pre-existing backlog, not a live event — stay silent

        # One alert per problem (Kes, 2026-11-29; again 2026-12-09 after 14 emails for one GHL outage): while another
        # OPEN exception of the same type was already emailed, this one is the same problem — record it, send nothing.
        # Once every exception of that type is resolved, the next new one emails again.
        already_alerted = session.execute(text("""
            SELECT 1 FROM exceptions e2
            JOIN alert_events ae ON ae.alert_type = 'exception_notified:' || e2.id
            WHERE e2.type = :type AND e2.status = 'open' AND e2.id <> :id
            LIMIT 1
        """), {"type": exc_type, "id": exc_id}).fetchone()
        if already_alerted:
            continue

        detail = ""
        if context_json:
            try:
                parts = [f"{k}={v}" for k, v in list(context_json.items())[:5]]
                detail = " | " + ", ".join(parts)
            except Exception:
                pass
        msg = f"New exception: type={exc_type} entity={entity_type}:{entity_id}{detail}"
        _send_alert_email(
            settings=settings, alert_id=exc_id, alert_type="new_exception",
            severity=severity or "warning", message=msg, now=now,
        )


# ── Sales-queue urgent-notice alert (spec/30) ───────────────────────────────

# Mirrors dashboard_metrics._INTENT_SCORES' always-urgent set (score >= 80
# even with zero recency bonus) — the common case for "this needs a human
# now." Deliberately narrower than the full recency-boosted definition
# dashboard_metrics._compute_sales_priority computes (e.g. a failed_booking
# call < 30 min old can also score >= 80); recomputing that here would mean
# duplicating the recency math in SQL for an edge case. Revisit if that gap
# turns out to matter in practice.
_SALES_QUEUE_URGENT_INTENTS = frozenset({
    "enrolled", "callback_request", "callback_with_time", "booked",
    "re_engaged", "human_transfer_request",
})
_SALES_QUEUE_URGENT_INTENTS_SQL = ",".join(f"'{i}'" for i in sorted(_SALES_QUEUE_URGENT_INTENTS))
_SALES_QUEUE_SCAN_WINDOW_DAYS = 1

# Per Kes (2026-09-11): Rose owns admissions questions, Taiwo owns
# payment/IPBC questions. Free keyword match against the transcript — not a
# controlled vocabulary, easy to extend if a real transcript gets misrouted.
_ADMISSIONS_KEYWORDS = (
    "admission", "admissions", "enroll", "enrollment", "apply", "application",
    "program", "cohort", "curriculum", "start date", "requirement", "prerequisite",
    "scholarship", "orientation", "class schedule",
)
_PAYMENT_KEYWORDS = (
    "payment", "ipbc", "invoice", "bill", "billing", "refund", "installment",
    "tuition", "balance", "financing", "loan", "deposit", "autopay", "auto pay",
    "credit card",
)


def _extract_caller_turns(transcript: str | None) -> str:
    """
    Isolate the caller's own lines ("human:"-prefixed) from a Synthflow
    transcript, for topic/name routing decisions.

    Must not classify on Cora's own scripted lines — the bot's canned
    greeting says "no payment, no pressure" (describing the free preview)
    on nearly every call, both campaigns, which would otherwise false-match
    the payment keyword almost universally. Falls back to the raw
    transcript if no "human:" lines are found (unexpected format — fail
    open rather than classify on nothing).
    """
    if not transcript:
        return ""
    human_lines = [
        line.split(":", 1)[1].strip()
        for line in transcript.splitlines()
        if line.strip().lower().startswith("human:")
    ]
    return " ".join(human_lines) if human_lines else transcript


def _route_sales_queue_recipients(settings: Any, transcript: str | None) -> list[str]:
    """
    Decide who gets the urgent-sales-queue email for one lead.

    Priority: an explicit name mention ("can I talk to Rose") always wins,
    per Kes's instruction — routes to that person regardless of topic.
    Otherwise route by topic keyword (admissions -> Rose, payment/IPBC ->
    Taiwo; both keyword sets hit in the caller's own words -> both, a
    genuine dual-topic call). If no signal at all, default to Rose only
    (revised 2026-09-11, per Kes: strictly either/or, not both) — Sales
    Queue leads are inherently admissions-track calls (New/Cold Lead
    campaigns); Taiwo's payment/IPBC domain is the narrower exception that
    only applies when the caller's words actually raise it.

    Classifies on the caller's words only (_extract_caller_turns) — not
    Cora's own scripted lines, which mention "Admissions" and "payment"
    (the free-preview pitch) on nearly every call regardless of topic. See
    that function's docstring.
    """
    text_lower = _extract_caller_turns(transcript).lower()

    named = []
    if re.search(r"\brose\b", text_lower):
        named.append(settings.alert_email_rose)
    if re.search(r"\btaiwo\b", text_lower):
        named.append(settings.alert_email_taiwo)
    if named:
        return named

    recipients = []
    if any(kw in text_lower for kw in _ADMISSIONS_KEYWORDS):
        recipients.append(settings.alert_email_rose)
    if any(kw in text_lower for kw in _PAYMENT_KEYWORDS):
        recipients.append(settings.alert_email_taiwo)
    if recipients:
        return recipients

    return [settings.alert_email_rose]


def _sales_queue_routing_reason(transcript: str | None) -> str:
    """Human-readable version of _route_sales_queue_recipients' logic, for
    the "why this reached you" line in the friendly email. Kept as a
    separate small function rather than changing that one's return shape,
    to avoid disturbing its existing callers/tests. Classifies on the
    caller's words only — see _extract_caller_turns."""
    text_lower = _extract_caller_turns(transcript).lower()

    named = []
    if re.search(r"\brose\b", text_lower):
        named.append("Rose")
    if re.search(r"\btaiwo\b", text_lower):
        named.append("Taiwo")
    if named:
        return f"the caller asked for {' and '.join(named)} by name"

    admissions_hit = any(kw in text_lower for kw in _ADMISSIONS_KEYWORDS)
    payment_hit = any(kw in text_lower for kw in _PAYMENT_KEYWORDS)
    if admissions_hit and payment_hit:
        return "the call touched both admissions and payment/IPBC topics"
    if admissions_hit:
        return "the call sounded admissions-related"
    if payment_hit:
        return "the call sounded payment/IPBC-related"
    return "the topic wasn't clear from what the caller said, defaulting to admissions"


def _evaluate_sales_queue_urgent(session: Session, settings: Any, now: datetime) -> None:
    """
    Email Rose and/or Taiwo exactly once per lead when it enters "urgent"
    sales priority (spec/30) — a permanent, fire-once notification, not
    tracked against resolution over time. Per Kes, 2026-09-11: whether the
    lead has since been addressed is tracked by a separate mechanism (the
    Sales Queue itself); this alert doesn't re-check that on every cycle to
    decide whether a *resend* is allowed.

    It does still check sales_outcome once, at the moment a lead is first
    considered (the `ls.sales_outcome IS NULL` filter below) — a lead a rep
    already resolved before this cycle ran is skipped, never emailed at
    all. That's a one-time gate at detection time, not ongoing tracking:
    once sent, a contact never re-alerts through this path again regardless
    of what happens to sales_outcome afterward, and a lead resolved after
    the email already went out doesn't get walked back either.

    If Cora already has a pending launch_outbound_call job for this contact
    (e.g. callback_with_time extracted a specific promised time, or any of
    the other urgent intents fell back to a scheduled retry), its run_at is
    included in the message so Rose/Taiwo know a callback is already booked
    and when — not just that the lead is urgent. This only covers callbacks
    Cora itself scheduled; an appointment booked directly in GHL's own
    calendar (not through a Cora phone call) is invisible to Cora — see
    spec/22's "out of scope" note on GHL-native appointment ingestion.

    Dedup uses alert_events with alert_type=f"sales_queue_urgent:{contact_id}"
    — any row at all (regardless of status) means already notified; that
    contact never re-alerts through this path again.

    Gated by settings.alert_sales_queue_enabled (default False) — this is
    the one alert type that emails people other than Kes.
    """
    if not settings.alert_sales_queue_enabled:
        return

    from app.models.alert_event import AlertEvent

    window_start = now - timedelta(days=_SALES_QUEUE_SCAN_WINDOW_DAYS)
    rows = session.execute(text(f"""
        SELECT DISTINCT ON (ce.contact_id)
            ce.contact_id, ce.detected_intent, ce.transcript,
            COALESCE(ce.start_time_utc, ce.created_at) AS call_time,
            sj.run_at AS next_callback_at,
            sj.payload_json->>'intent_reason' AS next_callback_reason,
            COALESCE(ls.normalized_phone, ce.contact_id) AS phone,
            NULLIF(TRIM(ce.raw_payload_json->>'Name'), '') AS lead_name
        FROM call_events ce
        LEFT JOIN lead_state ls ON ls.contact_id = ce.contact_id
        LEFT JOIN LATERAL (
            SELECT run_at, payload_json
            FROM scheduled_jobs
            WHERE job_type = 'launch_outbound_call'
              AND status IN ('pending', 'claimed', 'running')
              AND payload_json->>'contact_id' = ce.contact_id
            ORDER BY run_at ASC
            LIMIT 1
        ) sj ON true
        WHERE ce.detected_intent IN ({_SALES_QUEUE_URGENT_INTENTS_SQL})
          AND COALESCE(ce.duration_seconds, 0) >= 30
          AND ce.transcript IS NOT NULL AND ce.transcript != ''
          AND COALESCE(ce.start_time_utc, ce.created_at) >= :window_start
          AND ls.sales_outcome IS NULL
        ORDER BY ce.contact_id, COALESCE(ce.start_time_utc, ce.created_at) DESC
    """), {"window_start": window_start}).fetchall()

    for row in rows:
        (contact_id, intent, transcript, call_time,
         next_callback_at, next_callback_reason, phone, lead_name) = row
        alert_type = f"sales_queue_urgent:{contact_id}"

        already_sent = session.execute(
            text("SELECT 1 FROM alert_events WHERE alert_type = :t LIMIT 1"),
            {"t": alert_type},
        ).fetchone()
        if already_sent:
            continue  # fire-once — already notified for this lead, ever

        recipients = _route_sales_queue_recipients(settings, transcript)
        routing_reason = _sales_queue_routing_reason(transcript)
        call_time_str = call_time.isoformat() if hasattr(call_time, "isoformat") else str(call_time)

        callback_note = ""
        if next_callback_at is not None:
            cb_str = (
                next_callback_at.isoformat() if hasattr(next_callback_at, "isoformat")
                else str(next_callback_at)
            )
            reason_str = f" (reason: {next_callback_reason})" if next_callback_reason else ""
            callback_note = (
                f"Cora already has a follow-up call scheduled for {cb_str} UTC{reason_str} "
                f"— no need to book a separate one."
            )

        # Internal audit-trail message (alert_events row), distinct from the
        # friendly email body sent to Rose/Taiwo below.
        msg = (
            f"Urgent sales-queue lead — contact_id={contact_id} intent={intent} "
            f"call_time={call_time_str}. {callback_note} Routed to: {', '.join(recipients)} "
            f"({routing_reason})."
        ).strip()
        # status='resolved' from the start — this is a fire-once tombstone
        # (existence alone blocks a resend), not an active/resolved
        # lifecycle like the other alert types track.
        alert_id = str(uuid.uuid4())
        session.add(AlertEvent(
            id=alert_id, alert_type=alert_type, severity="warning", status="resolved",
            message=msg, last_seen_at=now, created_at=now, resolved_at=now,
        ))
        session.flush()

        transcript_excerpt = (transcript or "").strip()[:400]
        if len(transcript or "") > 400:
            transcript_excerpt += "..."

        _send_sales_queue_urgent_email(
            settings=settings, to_addrs=recipients, cc_addrs=None,
            lead_name=lead_name or "", phone=phone, intent=intent,
            call_time_str=call_time_str, transcript_excerpt=transcript_excerpt,
            routing_reason=routing_reason, callback_note=callback_note,
        )
        session.execute(
            text("UPDATE alert_events SET email_sent_at = :now WHERE id = :id"),
            {"now": now, "id": alert_id},
        )


# ── SMTP email sender ─────────────────────────────────────────────────────────

def _smtp_send(
    settings: Any,
    to_addrs: list[str],
    subject: str,
    body: str,
    log_label: str,
    cc_addrs: list[str] | None = None,
    extra_headers: dict[str, str] | None = None,
    raise_on_failure: bool = False,
) -> None:
    """
    raise_on_failure (default False = unchanged behaviour): re-raise instead of swallowing, and also raise when SMTP is disabled or
    sender/recipients are missing, so a caller that must know a mail did not go out (Open House reminder) can react.

    Low-level SMTP send, shared by every alert email (generic system alerts
    and the friendly sales-queue template). Non-fatal: exceptions are
    logged, never raised. Does nothing if smtp_enabled is False or
    from/recipients are missing.
    """
    if not settings.smtp_enabled:
        logger.debug("alerting: SMTP disabled — skipping email for %s", log_label)
        if raise_on_failure:
            raise RuntimeError("SMTP is disabled")
        return

    from_addr = settings.alert_email_from
    to_addrs = [a.strip() for a in to_addrs if a and a.strip()]
    cc_addrs = [a.strip() for a in (cc_addrs or []) if a and a.strip()]
    if not from_addr or not to_addrs:
        logger.warning(
            "alerting: ALERT_EMAIL_FROM or recipient list not configured; skipping email for %s",
            log_label,
        )
        if raise_on_failure:
            raise RuntimeError("sender or recipients not configured")
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_addrs)
    if cc_addrs:
        msg["Cc"] = ", ".join(cc_addrs)
    for _k, _v in (extra_headers or {}).items():     # hidden machine-readable labels (mail rules match these, not the subject)
        msg[_k] = _v
    msg.attach(MIMEText(body, "plain"))

    # RFC 5321 envelope recipients must include Cc addresses explicitly —
    # the Cc header alone only controls what recipients *see* on the mail,
    # it doesn't cause SMTP to actually deliver to them.
    envelope_addrs = to_addrs + [a for a in cc_addrs if a not in to_addrs]

    try:
        for attempt in range(3):
            try:
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
                    if settings.smtp_use_tls:
                        server.starttls()
                    if settings.smtp_username and settings.smtp_password:
                        server.login(settings.smtp_username, settings.smtp_password)
                    server.sendmail(from_addr, envelope_addrs, msg.as_string())
                break
            except (ConnectionError, TimeoutError, OSError) as exc:    # could not reach the mail server: try again, 2 s apart
                if attempt == 2 or isinstance(exc, smtplib.SMTPException):
                    raise
                time.sleep(2)
        logger.info(
            "alerting: email sent for %s (to=%d, cc=%d recipient(s))",
            log_label, len(to_addrs), len(cc_addrs),
        )
    except Exception as exc:
        logger.error("alerting: SMTP send failed for %s: %s", log_label, exc)
        if raise_on_failure:
            raise


def _send_alert_email(
    settings: Any,
    alert_id: str,
    alert_type: str,
    severity: str,
    message: str,
    now: datetime,
    to_override: list[str] | None = None,
    is_resolution: bool = False,
    raise_on_failure: bool = False,
) -> None:
    """
    Send a generic system-alert email (queue lag, exception spike,
    new_exception, etc.) via SMTP.

    is_resolution: send the resolved-notice variant. Per Kes (2026-09-11,
    revised same day): only ever sent for an alert that actually emailed an
    active-alert notice in the first place (email_sent_at was set) — an
    alert that self-resolved before ever notifying anyone stays completely
    silent, no email either way. Callers are responsible for checking that;
    this function just renders whichever variant it's told to.

    to_override: explicit recipient list, bypassing settings.alert_email_to.
    """
    if to_override is not None:
        to_addrs = to_override
    else:
        # alert_email_to is documented as comma-separated for multiple
        # recipients — must split before handing to smtplib, which treats a
        # single un-split string as one (invalid) RCPT TO address.
        to_addrs = (settings.alert_email_to or "").split(",")

    subject_prefix = "[RESOLVED]" if is_resolution else f"[{severity.upper()}]"
    subject = f"{subject_prefix} Cora Alert: {alert_type}"

    body_lines = [
        f"Alert ID: {alert_id}",
        f"Type: {alert_type}",
        f"Severity: {severity}",
        f"Status: {'resolved' if is_resolution else 'active'}",
        f"Message: {message}",
        f"Time: {now.isoformat()}",
        "",
        "This is an automated alert from the Cora Recap Engine.",
        "Log in to the dashboard to view details and take action.",
    ]
    body = "\n".join(body_lines)

    cc = [] if to_override is not None else [a.strip() for a in (getattr(settings, "alert_email_cc", None) or "").split(",") if a.strip()]
    _smtp_send(settings, to_addrs, subject, body, log_label=alert_type, cc_addrs=cc,
               extra_headers=system_alert_headers(alert_type, severity, "resolved" if is_resolution else "active"),
               raise_on_failure=raise_on_failure)


def send_exception_resolved_email(session: Session, settings: Any, exception_id: str, resolved_by: str, note: str = "") -> None:
    """Email a resolved report (what the error was, what was done, who closed it) after an operator resolves an exception by
    hand. Goes to alert_email_to, copying alert_email_cc (Ali). Never raises."""
    try:
        from app.core.alert_resolution import build_resolution_email

        row = session.execute(text(
            "SELECT id, type, severity, entity_type, entity_id, context_json, created_at FROM exceptions WHERE id = :i"),
            {"i": exception_id}).fetchone()
        if row is None:
            return
        exc = {"id": row[0], "type": row[1], "severity": row[2], "entity_type": row[3], "entity_id": row[4],
               "context": row[5] or {}, "created_at": row[6]}
        actions = []
        for a in session.execute(text(
                "SELECT action, operator_id, context_json, created_at FROM audit_log "
                "WHERE entity_type = 'exception' AND entity_id = :i AND action IN ('retry_now', 'retry_with_delay') "
                "ORDER BY created_at"), {"i": exception_id}).fetchall():
            ctx = a[2] or {}
            job_status = None
            if ctx.get("new_job_id"):
                job_status = session.execute(text("SELECT status FROM scheduled_jobs WHERE id = :j"),
                                             {"j": ctx["new_job_id"]}).scalar()
            actions.append({"action": a[0], "operator": a[1], "context": ctx, "at": a[3], "job_status": job_status})
        subject, body = build_resolution_email(exc, actions, resolved_by, note, datetime.now(tz=timezone.utc))
        to = [x.strip() for x in (getattr(settings, "alert_email_to", "") or "").split(",") if x.strip()]
        cc = [x.strip() for x in (getattr(settings, "alert_email_cc", "") or "").split(",") if x.strip()]
        _smtp_send(settings, to, subject, body, log_label="exception_resolved", cc_addrs=cc,
                   extra_headers=system_alert_headers(exc["type"], exc["severity"], "resolved"))
    except Exception as exc_:
        logger.warning("alerting: resolved report failed for %s: %s", exception_id, exc_)


def system_alert_headers(alert_type: str, severity: str, state: str) -> dict[str, str]:
    """Hidden labels on every generic system alert (value `system`; delivery-health alerts use `health`), so a mail rule
    that matches the X-Cora-Alert header keeps both. Keep these names stable - rules are pinned to them."""
    critical = state == "active" and severity.lower() == "critical"
    return {"X-Cora-Alert": "system", "X-Cora-Alert-Type": alert_type, "X-Cora-Alert-Severity": severity.lower(),
            "X-Cora-Alert-State": state, "X-Priority": "1" if critical else "3", "Importance": "high" if critical else "normal"}


def _send_sales_queue_urgent_email(
    settings: Any,
    *,
    to_addrs: list[str],
    cc_addrs: list[str] | None,
    lead_name: str,
    phone: str,
    intent: str,
    call_time_str: str,
    transcript_excerpt: str,
    routing_reason: str,
    callback_note: str,
) -> None:
    """
    Friendly, human-facing email for Rose/Taiwo (not Cora operators) — no
    "Alert ID" / "log in to the dashboard" system-alert framing. Per Kes,
    2026-09-11. No dashboard link — per Kes, 2026-09-11 follow-up: Rose and
    Taiwo look the lead up in GHL directly, not the Cora dashboard.

    cc_addrs: optional CC list. Kes asked to be CC'd (2026-09-11), then
    asked not to be (same day, minutes later) — caller currently always
    passes None. Kept as a parameter rather than removed since this is the
    kind of preference that comes back.
    """
    # Plain hyphen, not an em dash — keeps the Subject header pure ASCII so
    # it isn't RFC 2047 (quoted-printable) encoded by the email library.
    subject = f"Urgent lead needs follow-up - {lead_name or phone}"

    body_lines = [
        f"{lead_name or 'A lead'} needs a follow-up from you.",
        "",
        f"Phone: {phone}",
        f"Called: {call_time_str}",
        f"Why this reached you: {routing_reason}",
    ]
    if callback_note:
        body_lines.append(callback_note.strip())
    body_lines += [
        "",
        "What they said:",
        f'"{transcript_excerpt}"',
        "",
        f"Check this lead's GHL account for full details (look up by phone: {phone}).",
    ]
    body = "\n".join(body_lines)

    _smtp_send(settings, to_addrs, subject, body, log_label=f"sales_queue_urgent:{intent}", cc_addrs=cc_addrs)
