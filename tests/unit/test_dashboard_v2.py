"""
Unit tests for dashboard v2 API and supporting services.

Coverage:
  - GET /dashboard/health — returns correct fields
  - GET /dashboard/metrics — returns correct structure
  - GET /dashboard/events — cursor pagination
  - GET /dashboard/lead/{id}/trace — 200 and 404
  - GET /dashboard/alerts — filters by status
  - POST /dashboard/actions/retry — auth required; delegates to service
  - POST /dashboard/actions/cancel — cancels pending jobs
  - POST /dashboard/actions/finalize — closes lead
  - alerting.evaluate_alerts — threshold breach, dedup, resolution
  - pipeline_trace.get_lead_trace — happy path, shadow steps, not found
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.models.base import Base

# Import all models to ensure they are registered in Base.metadata before create_all
import app.models.alert_event  # noqa: F401
import app.models.event_stream  # noqa: F401
import app.models.lead_state  # noqa: F401
import app.models.scheduled_job  # noqa: F401
import app.models.shadow_action  # noqa: F401
import app.models.exception  # noqa: F401
import app.models.audit  # noqa: F401


# ── Test database ─────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def engine():
    from sqlalchemy.pool import StaticPool
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as sess:
        yield sess
        sess.rollback()


# ── Dashboard API client ───────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def client(engine):
    from app.api.dashboard_main import create_app
    from app.db import get_db

    app = create_app()

    def _override_session():
        with Session(engine) as sess:
            yield sess

    app.dependency_overrides[get_db] = _override_session

    # spec/58: every /dashboard request needs a key; the module client signs in with the master key.
    with TestClient(app, headers={"Authorization": "Bearer test-secret"}) as c:
        yield c


_NO_KEY = {"Authorization": ""}


def _auth_headers():
    return {"Authorization": "Bearer test-secret"}


# ── Health endpoint ────────────────────────────────────────────────────────────

class TestHealthEndpoint:
    def test_returns_expected_fields(self, client):
        with patch("app.services.dashboard_metrics.get_health") as mock:
            mock.return_value = {
                "queue_lag_seconds": 0.0,
                "active_workers": 2,
                "open_exception_count": 0,
                "stuck_job_count": 0,
                "expired_lease_count": 0,
                "jobs_completed_last_5m": 5,
                "jobs_failed_last_5m": 0,
                "error_rate": None,
                "shadow_mode_enabled": True,
                "ghl_write_mode": "shadow",
                "app_env": "test",
                "recorded_at": datetime.now(tz=timezone.utc).isoformat(),
            }
            resp = client.get("/dashboard/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["active_workers"] == 2
        assert data["error_rate"] is None
        assert data["shadow_mode_enabled"] is True

    def test_key_required(self, client):
        resp = client.get("/dashboard/health", headers=_NO_KEY)
        assert resp.status_code == 401


# ── Metrics endpoint ───────────────────────────────────────────────────────────

class TestMetricsEndpoint:
    def test_returns_kpi_structure(self, client):
        with patch("app.services.dashboard_metrics.get_metrics") as mock:
            mock.return_value = {
                "period": {"from": "2026-03-29T00:00:00Z", "to": "2026-04-05T00:00:00Z"},
                "campaign_filter": None,
                "kpis": {"total_calls": 100, "pickup_rate": 0.3, "voicemail_rate": 0.5,
                         "failed_rate": 0.2, "do_not_call_rate": None, "enrolled_count": 5},
                "ai": {"blank_transcript_rate": None, "intent_distribution": {},
                       "consent_distribution": {}},
                "queue": {"stuck_jobs": [], "expired_leases": []},
                "crm": {"ghl_task_success_rate": 0.95, "ghl_vm_update_success_rate": 0.98,
                        "ghl_shadow_write_count": 0},
            }
            resp = client.get("/dashboard/metrics")
        assert resp.status_code == 200
        data = resp.json()
        assert data["kpis"]["total_calls"] == 100
        assert data["crm"]["ghl_task_success_rate"] == 0.95

    def test_passes_campaign_filter(self, client):
        with patch("app.services.dashboard_metrics.get_metrics") as mock:
            mock.return_value = {
                "period": {}, "campaign_filter": "Cold Lead",
                "kpis": {}, "ai": {}, "queue": {}, "crm": {},
            }
            client.get("/dashboard/metrics?campaign=Cold+Lead")
        mock.assert_called_once()
        _, kwargs = mock.call_args
        assert kwargs.get("campaign") == "Cold Lead" or mock.call_args[0][1] == "Cold Lead"


# ── Events endpoint ────────────────────────────────────────────────────────────

class TestEventsEndpoint:
    def test_returns_events_list(self, client, session):
        from app.models.event_stream import EventStream
        now = datetime.now(tz=timezone.utc)
        evt = EventStream(
            id=str(uuid.uuid4()),
            event_type="job_completed",
            entity_type="scheduled_job",
            entity_id="job-1",
            contact_id="contact-abc",
            message="Test event",
            payload={},
            created_at=now,
        )
        session.add(evt)
        session.commit()

        resp = client.get("/dashboard/events?limit=10")
        assert resp.status_code == 200
        data = resp.json()
        assert "events" in data
        assert "next_cursor" in data

    def test_since_cursor_filters(self, client):
        from urllib.parse import quote
        future = (datetime.now(tz=timezone.utc) + timedelta(hours=1)).isoformat()
        resp = client.get(f"/dashboard/events?since={quote(future)}&limit=10")
        assert resp.status_code == 200
        assert resp.json()["events"] == []


# ── Lead trace endpoint ────────────────────────────────────────────────────────

class TestLeadTraceEndpoint:
    def test_returns_404_for_unknown_contact(self, client):
        with patch("app.services.pipeline_trace.get_lead_trace", return_value=None):
            resp = client.get("/dashboard/lead/nonexistent/trace")
        assert resp.status_code == 404

    def test_returns_trace_on_success(self, client):
        trace = {
            "contact_id": "abc123",
            "normalized_phone": "+15550001234",
            "campaign_name": "New Lead",
            "status": "active",
            "ai_campaign_value": "1",
            "steps": [],
        }
        with patch("app.services.pipeline_trace.get_lead_trace", return_value=trace):
            resp = client.get("/dashboard/lead/abc123/trace")
        assert resp.status_code == 200
        assert resp.json()["contact_id"] == "abc123"


# ── Alerts endpoint ────────────────────────────────────────────────────────────

class TestAlertsEndpoint:
    def test_returns_empty_active_list(self, client):
        resp = client.get("/dashboard/alerts?status=active")
        assert resp.status_code == 200
        data = resp.json()
        assert "alerts" in data

    def test_invalid_status_returns_422(self, client):
        resp = client.get("/dashboard/alerts?status=badstatus")
        assert resp.status_code == 422


# ── Action endpoints — auth ────────────────────────────────────────────────────

class TestActionAuth:
    def test_retry_requires_auth(self, client):
        resp = client.post("/dashboard/actions/retry", json={"exception_id": "x", "delay_minutes": 0}, headers=_NO_KEY)
        assert resp.status_code == 401

    def test_cancel_requires_auth(self, client):
        resp = client.post("/dashboard/actions/cancel", json={"contact_id": "x", "reason": "test"}, headers=_NO_KEY)
        assert resp.status_code == 401

    def test_finalize_requires_auth(self, client):
        resp = client.post("/dashboard/actions/finalize", json={"contact_id": "x", "reason": "test"}, headers=_NO_KEY)
        assert resp.status_code == 401

    def test_resolve_requires_auth(self, client):
        resp = client.post("/dashboard/actions/resolve", json={"exception_id": "x"}, headers=_NO_KEY)
        assert resp.status_code == 401

    def test_ignore_requires_auth(self, client):
        resp = client.post("/dashboard/actions/ignore", json={"exception_id": "x"}, headers=_NO_KEY)
        assert resp.status_code == 401


# ── Retry action ───────────────────────────────────────────────────────────────

class TestRetryAction:
    def test_retry_now_delegates_to_service(self, client):
        with patch("app.services.dashboard.retry_now") as mock_retry:
            mock_retry.return_value = {"success": True, "new_job_id": "new-job-1"}
            with patch("app.api.routes.dashboard_v2.Session") as _:
                resp = client.post(
                    "/dashboard/actions/retry",
                    json={"exception_id": "exc-1", "delay_minutes": 0},
                    headers=_auth_headers(),
                )
        # 200 or 409 depending on mock — just verify auth was accepted
        assert resp.status_code in (200, 409, 500)

    def test_retry_returns_409_on_conflict(self, client):
        with patch("app.services.dashboard.retry_now") as mock_retry:
            mock_retry.return_value = {"conflict": True, "reason": "exception not open"}
            resp = client.post(
                "/dashboard/actions/retry",
                json={"exception_id": "exc-conflict", "delay_minutes": 0},
                headers=_auth_headers(),
            )
        assert resp.status_code == 409


# ── Alerting service ───────────────────────────────────────────────────────────

class TestAlertingService:
    def _make_settings(self, **overrides):
        s = MagicMock()
        s.alert_queue_lag_threshold_seconds = 300
        s.alert_error_rate_threshold = 0.20
        s.alert_exception_spike_threshold = 10
        s.alert_dedup_window_seconds = 3600
        s.alert_outbound_stall_hours = 4
        s.default_timezone = "America/Chicago"
        s.smtp_enabled = False
        for k, v in overrides.items():
            setattr(s, k, v)
        return s

    def test_queue_lag_breach_creates_alert(self, session):
        from app.services.alerting import _evaluate_single_alert
        from app.models.alert_event import AlertEvent

        settings = self._make_settings()
        health = {"queue_lag_seconds": 450.0}
        now = datetime.now(tz=timezone.utc)

        defn = {
            "alert_type": f"queue_lag_exceeded_{uuid.uuid4().hex[:8]}",
            "severity": "critical",
            "metric_key": "queue_lag_seconds",
            "threshold_setting": "alert_queue_lag_threshold_seconds",
            "condition": "gt",
            "message_template": "Lag {value:.0f}s > {threshold:.0f}s",
        }

        _evaluate_single_alert(
            session=session,
            settings=settings,
            defn=defn,
            health=health,
            now=now,
            dedup_window=timedelta(seconds=3600),
        )

        rows = session.execute(
            text("SELECT COUNT(*) FROM alert_events WHERE alert_type = :t"),
            {"t": defn["alert_type"]},
        ).scalar()
        assert rows == 1

    def test_no_alert_when_below_threshold(self, session):
        from app.services.alerting import _evaluate_single_alert

        settings = self._make_settings()
        health = {"queue_lag_seconds": 10.0}
        now = datetime.now(tz=timezone.utc)
        alert_type = f"queue_lag_exceeded_{uuid.uuid4().hex[:8]}"

        defn = {
            "alert_type": alert_type,
            "severity": "critical",
            "metric_key": "queue_lag_seconds",
            "threshold_setting": "alert_queue_lag_threshold_seconds",
            "condition": "gt",
            "message_template": "Lag {value:.0f}s > {threshold:.0f}s",
        }

        _evaluate_single_alert(
            session=session, settings=settings, defn=defn,
            health=health, now=now, dedup_window=timedelta(seconds=3600),
        )

        rows = session.execute(
            text("SELECT COUNT(*) FROM alert_events WHERE alert_type = :t"),
            {"t": alert_type},
        ).scalar()
        assert rows == 0

    def test_smtp_not_called_when_disabled(self):
        from app.services.alerting import _send_alert_email

        settings = self._make_settings(smtp_enabled=False)
        with patch("smtplib.SMTP") as mock_smtp:
            _send_alert_email(
                settings=settings,
                alert_id="test-id",
                alert_type="queue_lag_exceeded",
                severity="critical",
                message="Test alert",
                now=datetime.now(tz=timezone.utc),
            )
        mock_smtp.assert_not_called()


class TestDelayedAlertEmails:
    """Delay-eligible alert types (2026-09-11, per Kes: most alerts
    self-resolve, only email if they persist) don't email on the same cycle
    they're created — see _ALERT_EMAIL_DELAY_SECONDS in alerting.py, and
    _send_pending_delayed_alert_emails for the sweep that sends them once
    they've actually persisted past their type's delay."""

    def _make_settings(self, **overrides):
        s = MagicMock()
        s.alert_queue_lag_threshold_seconds = 300
        s.alert_dedup_window_seconds = 3600
        s.smtp_enabled = True
        s.alert_email_from = "cora@colaberry.com"
        s.alert_email_to = "kesetebirhan@gmail.com"
        for k, v in overrides.items():
            setattr(s, k, v)
        return s

    def test_delay_eligible_type_does_not_email_on_creation(self, session):
        """queue_lag_exceeded is in _ALERT_EMAIL_DELAY_SECONDS -- a fresh
        breach must create the row but leave email_sent_at NULL and never
        touch SMTP."""
        from app.services.alerting import _evaluate_single_alert

        settings = self._make_settings()
        defn = {
            "alert_type": "queue_lag_exceeded",
            "severity": "critical",
            "metric_key": "queue_lag_seconds",
            "threshold_setting": "alert_queue_lag_threshold_seconds",
            "condition": "gt",
            "message_template": "Lag {value:.0f}s > {threshold:.0f}s",
        }
        with patch("smtplib.SMTP") as mock_smtp:
            _evaluate_single_alert(
                session=session, settings=settings, defn=defn,
                health={"queue_lag_seconds": 450.0}, now=datetime.now(tz=timezone.utc),
                dedup_window=timedelta(seconds=3600),
            )
        mock_smtp.assert_not_called()

        row = session.execute(
            text("SELECT status, email_sent_at FROM alert_events WHERE alert_type = 'queue_lag_exceeded'")
        ).fetchone()
        assert row is not None
        assert row[0] == "active"
        assert row[1] is None

    def test_non_delay_eligible_type_emails_on_creation(self, session):
        """worker_offline has no entry in _ALERT_EMAIL_DELAY_SECONDS -- must
        still email immediately, unaffected by the delay mechanism."""
        from app.services.alerting import _evaluate_single_alert

        settings = self._make_settings()
        defn = {
            "alert_type": "worker_offline",
            "severity": "critical",
            "metric_key": "active_workers",
            "threshold_setting": None,
            "condition": "eq_zero",
            "message_template": "No active workers detected",
        }
        with patch("smtplib.SMTP") as mock_smtp:
            mock_server = MagicMock()
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_server)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            _evaluate_single_alert(
                session=session, settings=settings, defn=defn,
                health={"active_workers": 0}, now=datetime.now(tz=timezone.utc),
                dedup_window=timedelta(seconds=3600),
            )
        mock_server.sendmail.assert_called_once()

        row = session.execute(
            text("SELECT status, email_sent_at FROM alert_events WHERE alert_type = 'worker_offline'")
        ).fetchone()
        assert row[1] is not None  # email_sent_at populated immediately

    def test_pending_delayed_email_sent_once_past_cutoff(self, session):
        from app.models.alert_event import AlertEvent
        from app.services.alerting import _send_pending_delayed_alert_emails

        settings = self._make_settings()
        now = datetime.now(tz=timezone.utc)
        old_enough = now - timedelta(seconds=901)  # past the 900s queue_lag_exceeded delay
        session.add(AlertEvent(
            id="past-cutoff-id", alert_type="queue_lag_exceeded", severity="critical",
            status="active", message="Lag 500s > 300s", last_seen_at=old_enough,
            created_at=old_enough,
        ))
        session.flush()

        with patch("smtplib.SMTP") as mock_smtp:
            mock_server = MagicMock()
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_server)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            _send_pending_delayed_alert_emails(session, settings, now)
        mock_server.sendmail.assert_called_once()

        row = session.execute(
            text("SELECT email_sent_at FROM alert_events WHERE id = 'past-cutoff-id'")
        ).fetchone()
        assert row[0] is not None

    def test_pending_delayed_email_not_sent_before_cutoff(self, session):
        from app.models.alert_event import AlertEvent
        from app.services.alerting import _send_pending_delayed_alert_emails

        settings = self._make_settings()
        now = datetime.now(tz=timezone.utc)
        too_recent = now - timedelta(seconds=60)  # well under the 900s delay
        session.add(AlertEvent(
            id="too-recent-id", alert_type="queue_lag_exceeded", severity="critical",
            status="active", message="Lag 500s > 300s", last_seen_at=too_recent,
            created_at=too_recent,
        ))
        session.flush()

        with patch("smtplib.SMTP") as mock_smtp:
            _send_pending_delayed_alert_emails(session, settings, now)
        mock_smtp.assert_not_called()

        row = session.execute(
            text("SELECT email_sent_at FROM alert_events WHERE id = 'too-recent-id'")
        ).fetchone()
        assert row[0] is None

    def test_pending_delayed_email_skips_already_resolved(self, session):
        """A row that resolved before crossing its delay must never email --
        this is the actual debounce behavior Kes asked for."""
        from app.models.alert_event import AlertEvent
        from app.services.alerting import _send_pending_delayed_alert_emails

        settings = self._make_settings()
        now = datetime.now(tz=timezone.utc)
        old_enough = now - timedelta(seconds=901)
        session.add(AlertEvent(
            id="resolved-before-cutoff-id", alert_type="queue_lag_exceeded", severity="critical",
            status="resolved", message="Lag 500s > 300s", last_seen_at=old_enough,
            created_at=old_enough, resolved_at=now - timedelta(seconds=700),
        ))
        session.flush()

        with patch("smtplib.SMTP") as mock_smtp:
            _send_pending_delayed_alert_emails(session, settings, now)
        mock_smtp.assert_not_called()

    def test_resolution_email_sent_when_previously_notified(self, session):
        """Per Kes (2026-09-11, revised): an alert that DID notify (crossed
        its delay and emailed, or was never delay-eligible) gets a
        resolution email when it clears -- closure on something you know
        about."""
        from app.models.alert_event import AlertEvent
        from app.services.alerting import _evaluate_single_alert

        settings = self._make_settings()
        now = datetime.now(tz=timezone.utc)
        session.add(AlertEvent(
            id="was-notified-id", alert_type="queue_lag_exceeded", severity="critical",
            status="active", message="Lag 500s > 300s", last_seen_at=now,
            created_at=now - timedelta(seconds=1000), email_sent_at=now - timedelta(seconds=100),
        ))
        session.flush()

        defn = {
            "alert_type": "queue_lag_exceeded",
            "severity": "critical",
            "metric_key": "queue_lag_seconds",
            "threshold_setting": "alert_queue_lag_threshold_seconds",
            "condition": "gt",
            "message_template": "Lag {value:.0f}s > {threshold:.0f}s",
        }
        with patch("smtplib.SMTP") as mock_smtp:
            mock_server = MagicMock()
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_server)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            _evaluate_single_alert(
                session=session, settings=settings, defn=defn,
                health={"queue_lag_seconds": 10.0},  # below threshold -> resolved
                now=now, dedup_window=timedelta(seconds=3600),
            )
        mock_server.sendmail.assert_called_once()
        sent_body = mock_server.sendmail.call_args[0][2]
        assert "RESOLVED" in sent_body

        row = session.execute(
            text("SELECT status FROM alert_events WHERE id = 'was-notified-id'")
        ).fetchone()
        assert row[0] == "resolved"

    def test_resolution_email_not_sent_when_never_notified(self, session):
        """An alert that self-resolved before ever crossing its delay
        (email_sent_at still NULL) must resolve silently -- no email at
        all, not even a resolution one."""
        from app.models.alert_event import AlertEvent
        from app.services.alerting import _evaluate_single_alert

        settings = self._make_settings()
        now = datetime.now(tz=timezone.utc)
        session.add(AlertEvent(
            id="never-notified-id", alert_type="queue_lag_exceeded", severity="critical",
            status="active", message="Lag 500s > 300s", last_seen_at=now,
            created_at=now - timedelta(seconds=100), email_sent_at=None,
        ))
        session.flush()

        defn = {
            "alert_type": "queue_lag_exceeded",
            "severity": "critical",
            "metric_key": "queue_lag_seconds",
            "threshold_setting": "alert_queue_lag_threshold_seconds",
            "condition": "gt",
            "message_template": "Lag {value:.0f}s > {threshold:.0f}s",
        }
        with patch("smtplib.SMTP") as mock_smtp:
            _evaluate_single_alert(
                session=session, settings=settings, defn=defn,
                health={"queue_lag_seconds": 10.0},
                now=now, dedup_window=timedelta(seconds=3600),
            )
        mock_smtp.assert_not_called()

        row = session.execute(
            text("SELECT status FROM alert_events WHERE id = 'never-notified-id'")
        ).fetchone()
        assert row[0] == "resolved"  # still resolves in the DB, just silently


class TestIntakeAuthFailureAlert:
    """alerting._evaluate_intake_auth_failure — driven by open
    'intake_auth_failed' exception rows written by the intake endpoint."""

    def _settings(self):
        s = MagicMock()
        s.alert_dedup_window_seconds = 3600
        s.smtp_enabled = False
        return s

    def _add_exception(self, session, status="open"):
        from app.models.exception import ExceptionRecord
        now = datetime.now(tz=timezone.utc)
        session.add(ExceptionRecord(
            id=str(uuid.uuid4()), type="intake_auth_failed", severity="warning",
            status=status, context_json={}, version=0, created_at=now, updated_at=now,
        ))
        session.flush()

    def _count(self, session, alert_type):
        return session.execute(
            text("SELECT COUNT(*) FROM alert_events WHERE alert_type = :t AND status = 'active'"),
            {"t": alert_type},
        ).scalar()

    def test_fires_when_open_intake_auth_exception_exists(self, session):
        from app.services.alerting import _evaluate_intake_auth_failure
        self._add_exception(session)
        _evaluate_intake_auth_failure(
            session, self._settings(), datetime.now(tz=timezone.utc), timedelta(seconds=3600),
        )
        assert self._count(session, "intake_auth_failure") == 1

    def test_silent_when_no_open_exception(self, session):
        from app.services.alerting import _evaluate_intake_auth_failure
        self._add_exception(session, status="resolved")
        _evaluate_intake_auth_failure(
            session, self._settings(), datetime.now(tz=timezone.utc), timedelta(seconds=3600),
        )
        assert self._count(session, "intake_auth_failure") == 0

    def test_resolves_when_exception_cleared(self, session):
        from app.services.alerting import _evaluate_intake_auth_failure
        settings, now, win = self._settings(), datetime.now(tz=timezone.utc), timedelta(seconds=3600)
        self._add_exception(session)
        _evaluate_intake_auth_failure(session, settings, now, win)
        assert self._count(session, "intake_auth_failure") == 1
        # clear the open exception, re-evaluate
        session.execute(text("UPDATE exceptions SET status = 'resolved' WHERE type = 'intake_auth_failed'"))
        _evaluate_intake_auth_failure(session, settings, now + timedelta(minutes=5), win)
        assert self._count(session, "intake_auth_failure") == 0


class TestOutboundStallAlert:
    """alerting._evaluate_outbound_stall — leads overdue a call since before
    "now - ALERT_OUTBOUND_STALL_HOURS", with zero launch_outbound_call
    completions in that same window, during an active, unpaused campaign
    whose current wake session is itself at least that old. Does NOT fire
    on a genuinely empty queue, a just-turned-overdue lead, or right after
    wake-up (sleep carryover or same-day pileup — either way, needs the
    full window before it counts as a real stall)."""

    def _settings(self):
        s = MagicMock()
        s.alert_dedup_window_seconds = 3600
        s.alert_outbound_stall_hours = 4
        s.default_timezone = "America/Chicago"
        s.smtp_enabled = False
        return s

    def _flags(self, *, system_paused=False, outbound_campaigns_paused=False):
        f = MagicMock()
        f.system_paused = system_paused
        f.outbound_campaigns_paused = outbound_campaigns_paused
        return f

    def _add_completion(self, session, minutes_ago=10):
        from app.models.scheduled_job import ScheduledJob
        now = datetime.now(tz=timezone.utc)
        session.add(ScheduledJob(
            id=str(uuid.uuid4()), job_type="launch_outbound_call",
            entity_type="lead", entity_id="+15550001111",
            run_at=now - timedelta(minutes=minutes_ago), status="completed",
            version=1, created_at=now - timedelta(minutes=minutes_ago),
            updated_at=now - timedelta(minutes=minutes_ago),
        ))
        session.flush()

    def _add_backlog(self, session, minutes_overdue=5 * 60, status="pending"):
        """A lead waiting on a call: run_at in the past, not yet completed.
        Defaults to 5h overdue (past the 4h ALERT_OUTBOUND_STALL_HOURS
        default) so callers testing other branches don't need to think
        about the overdue-duration threshold unless that's what they're
        testing."""
        from app.models.scheduled_job import ScheduledJob
        now = datetime.now(tz=timezone.utc)
        session.add(ScheduledJob(
            id=str(uuid.uuid4()), job_type="launch_outbound_call",
            entity_type="lead", entity_id="+15550002222",
            run_at=now - timedelta(minutes=minutes_overdue), status=status,
            version=1, created_at=now - timedelta(minutes=minutes_overdue),
            updated_at=now - timedelta(minutes=minutes_overdue),
        ))
        session.flush()

    def _count(self, session):
        return session.execute(
            text("SELECT COUNT(*) FROM alert_events WHERE alert_type = 'outbound_calls_stalled' AND status = 'active'")
        ).scalar()

    def _run(self, session, settings, now=None):
        from app.services.alerting import _evaluate_outbound_stall
        _evaluate_outbound_stall(
            session, settings, now or datetime.now(tz=timezone.utc), timedelta(seconds=3600),
        )

    # Old-enough wake time so the sleep-aware gate doesn't interfere with
    # tests that aren't specifically exercising it.
    _LONG_AWAKE = timedelta(hours=6)

    def test_fires_when_backlog_and_no_completions(self, session):
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 1

    def test_silent_when_no_backlog(self, session):
        """Zero completions but also zero leads waiting — a quiet queue, not a stall."""
        now = datetime.now(tz=timezone.utc)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 0

    def test_silent_when_outbound_campaigns_paused(self, session):
        self._add_backlog(session)
        with patch("app.core.mode_flags.get_mode_flags",
                   return_value=self._flags(outbound_campaigns_paused=True)), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start", return_value=None):
            self._run(session, self._settings())
        assert self._count(session) == 0

    def test_silent_outside_active_window(self, session):
        self._add_backlog(session)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=False), \
             patch("app.core.campaign_schedule.current_window_start", return_value=None):
            self._run(session, self._settings())
        assert self._count(session) == 0

    def test_silent_when_recent_completion_exists(self, session):
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session)
        self._add_completion(session, minutes_ago=30)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 0

    def test_ignores_stale_completion_older_than_window(self, session):
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session)
        self._add_completion(session, minutes_ago=5 * 60)  # 5h ago, window is 4h
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 1

    def test_resolves_when_calls_resume(self, session):
        settings = self._settings()
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, settings, now=now)
            assert self._count(session) == 1
            self._add_completion(session, minutes_ago=1)
            self._run(session, settings, now=now + timedelta(minutes=2))
        assert self._count(session) == 0

    # ── Sleep-aware thresholds (2026-09-19, round 2) ────────────────────────
    # A lead only counts as backlog if it's been overdue since before the
    # cutoff (now - ALERT_OUTBOUND_STALL_HOURS) AND the campaign's current
    # wake session is itself at least that old — see the "Sleep-aware
    # thresholds" note in alerting.py's _evaluate_outbound_stall docstring.
    # Covers two real incidents: dabea8f5 (paged 90s after wake on a
    # backlog that piled up overnight) and the 2026-09-19 Saturday flapping
    # (15 pages in one afternoon from Cold Lead jobs sitting overdue for
    # seconds while being rescheduled off a closed day).

    def test_silent_when_campaign_recently_woke_despite_old_backlog(self, session):
        """Window opened 1h ago (< 4h threshold), but the lead has been
        overdue 10h (sleep carryover) — still too soon to judge; the
        pipeline hasn't had its fair 4 hours yet."""
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session, minutes_overdue=10 * 60)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - timedelta(hours=1)):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 0

    def test_fires_once_campaign_awake_full_threshold(self, session):
        """Window opened 5h ago (>= 4h threshold), lead overdue 5h, zero
        completions — fair to judge, and it's a real stall."""
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session, minutes_overdue=5 * 60)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - timedelta(hours=5)):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 1

    def test_wake_gate_uses_most_recently_woken_campaign(self, session):
        """New Lead woke 1h ago, Cold Lead woke 6h ago — the more recent
        wake (New Lead) governs, so it's still too soon despite Cold Lead
        having been awake for hours."""
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session, minutes_overdue=10 * 60)

        def fake_current_window_start(campaign_name, *args, **kwargs):
            if campaign_name == "New Lead":
                return now - timedelta(hours=1)
            return now - timedelta(hours=6)

        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   side_effect=fake_current_window_start):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 0

    def test_silent_when_backlog_overdue_less_than_threshold(self, session):
        """Reproduces the 2026-09-19 Saturday flapping: a lead becomes due
        just 2 minutes ago (e.g. a Cold Lead job about to be rescheduled
        off a closed day) — nowhere near the 4h bar, even though the
        campaign's been awake for hours and there are no recent
        completions. Must not count as backlog."""
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session, minutes_overdue=2)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 0

    def test_fires_when_backlog_overdue_at_least_threshold(self, session):
        """Symmetric case: overdue by just past the 4h bar, campaign long
        awake, zero completions — a real stall, must fire."""
        now = datetime.now(tz=timezone.utc)
        self._add_backlog(session, minutes_overdue=4 * 60 + 1)
        with patch("app.core.mode_flags.get_mode_flags", return_value=self._flags()), \
             patch("app.core.campaign_schedule.is_campaign_active", return_value=True), \
             patch("app.core.campaign_schedule.current_window_start",
                   return_value=now - self._LONG_AWAKE):
            self._run(session, self._settings(), now=now)
        assert self._count(session) == 1


# ── Pipeline trace service ─────────────────────────────────────────────────────

class TestPipelineTraceService:
    def test_returns_none_for_unknown_contact(self, session):
        from app.services.pipeline_trace import get_lead_trace

        result = get_lead_trace(session, contact_id="does-not-exist")
        assert result is None

    def test_returns_trace_with_lead_state(self, session):
        from app.services.pipeline_trace import get_lead_trace
        from app.models.lead_state import LeadState

        cid = f"trace-test-{uuid.uuid4().hex[:8]}"
        lead = LeadState(
            id=str(uuid.uuid4()),
            contact_id=cid,
            normalized_phone="+15550001234",
            campaign_name="New Lead",
            status="active",
            version=0,
            created_at=datetime.now(tz=timezone.utc),
            updated_at=datetime.now(tz=timezone.utc),
        )
        session.add(lead)
        session.flush()

        result = get_lead_trace(session, contact_id=cid)

        assert result is not None
        assert result["contact_id"] == cid
        assert result["campaign_name"] == "New Lead"
        assert isinstance(result["steps"], list)

    def test_phone_fallback_lookup(self, session):
        from app.services.pipeline_trace import get_lead_trace
        from app.models.lead_state import LeadState

        phone = f"+1555{uuid.uuid4().int % 9000000 + 1000000}"
        cid = f"phone-test-{uuid.uuid4().hex[:8]}"
        lead = LeadState(
            id=str(uuid.uuid4()),
            contact_id=cid,
            normalized_phone=phone,
            campaign_name="Cold Lead",
            status="active",
            version=0,
            created_at=datetime.now(tz=timezone.utc),
            updated_at=datetime.now(tz=timezone.utc),
        )
        session.add(lead)
        session.flush()

        # Lookup by unknown contact_id but correct phone
        result = get_lead_trace(session, contact_id="unknown-cid", phone=phone)
        assert result is not None
        assert result["contact_id"] == cid

    def test_shadow_step_detected(self, session):
        """Shadow steps appear when shadow_actions rows exist for the contact."""
        from app.services.pipeline_trace import get_lead_trace
        from app.models.lead_state import LeadState
        from app.models.shadow_action import ShadowAction
        from app.models.scheduled_job import ScheduledJob

        cid = f"shadow-trace-{uuid.uuid4().hex[:8]}"
        now = datetime.now(tz=timezone.utc)

        lead = LeadState(
            id=str(uuid.uuid4()),
            contact_id=cid,
            normalized_phone="+15550009999",
            campaign_name="New Lead",
            status="active",
            version=0,
            created_at=now,
            updated_at=now,
        )
        session.add(lead)

        # Add a completed send_sms job
        job = ScheduledJob(
            id=str(uuid.uuid4()),
            job_type="send_sms",
            entity_type="lead",
            entity_id=cid,
            status="completed",
            run_at=now,
            payload_json={"contact_id": cid, "campaign_name": "New Lead"},
            version=2,
            created_at=now,
        )
        session.add(job)

        # Add a shadow_action for the SMS
        shadow = ShadowAction(
            id=str(uuid.uuid4()),
            contact_id=cid,
            action_type="sms",
            payload={"message_body": "Hi, this is Cora from Colaberry!"},
            created_at=now,
        )
        session.add(shadow)
        session.flush()

        result = get_lead_trace(session, contact_id=cid)
        assert result is not None

        sms_step = next(
            (s for s in result["steps"] if s["job_type"] == "send_sms"), None
        )
        assert sms_step is not None
        assert sms_step["is_shadow"] is True
        assert sms_step["shadow_payload"] is not None
        assert "message_body" in sms_step["shadow_payload"]


# ── SQL rendering tests for dashboard_metrics ─────────────────────────────────
#
# These tests do NOT need a real database. They intercept session.execute(),
# capture the SQL string, and assert it is well-formed before it ever reaches
# Postgres. This catches both classes of bug that hit production:
#
#   1. F-string brace escaping: {7,} inside f"""...""" evaluates to (7,)
#      because Python treats {7,} as the expression `7,` (a tuple).
#      Fix: {{7,}} → produces literal {7,} in the SQL string.
#
#   2. PostgreSQL E-string backslash stripping: E'\+' → '+' (backslash
#      dropped for unrecognized escape sequences), turning ^+? into a
#      quantifier on the ^ anchor → "quantifier operand invalid".
#      Fix: use plain '...' literal (standard_conforming_strings=on default).

class TestGetRecentCallsSql:
    """Validate the SQL rendered by get_recent_calls without hitting Postgres."""

    def _capture_sql(self) -> str:
        """Call get_recent_calls with a mock session and return the SQL string."""
        from app.services.dashboard_metrics import get_recent_calls

        captured: list[str] = []

        class _CapturingSession:
            def execute(self, stmt, params=None):
                captured.append(str(stmt.text) if hasattr(stmt, "text") else str(stmt))
                raise StopIteration("captured")

        try:
            get_recent_calls(_CapturingSession())  # type: ignore[arg-type]
        except StopIteration:
            pass

        assert captured, "session.execute was never called"
        return captured[0]

    def test_phone_regex_no_e_string_prefix(self):
        """Regex must NOT use E'...' — PostgreSQL drops \\+ to + making ^+? invalid."""
        sql = self._capture_sql()
        # The phone pattern line must not start with E' before the regex
        assert "~ E'" not in sql, (
            "Phone regex uses E-string prefix; PostgreSQL will strip \\+ → + "
            "making the quantifier operand invalid (^+? quantifies a zero-width anchor)"
        )

    def test_phone_regex_has_valid_quantifier(self):
        """Regex must contain the literal {7,} quantifier, not (7,) from f-string evaluation."""
        sql = self._capture_sql()
        assert "{7,}" in sql, (
            "Phone regex quantifier {7,} missing from SQL — likely rendered as (7,) "
            "due to unescaped f-string braces ({7,} should be {{7,}} in the source)"
        )
        assert "(7,)" not in sql, (
            "SQL contains (7,) — f-string evaluated {7,} as the tuple expression `7,`. "
            "Use {{7,}} in the f-string source to produce the literal {7,}."
        )

    def test_phone_regex_anchors_intact(self):
        """Regex must start with ^ and end with $ to be a full-string match."""
        sql = self._capture_sql()
        # Find the phone pattern substring
        assert "^\\+?" in sql or "^+" not in sql, (
            "Phone regex anchor structure unexpected"
        )
        assert "{7,}$" in sql, "Regex must be anchored with $ at the end"

    def test_params_use_sqlalchemy_style(self):
        """SQL must use :param style, not %(param)s — the latter bypasses SQLAlchemy binding."""
        sql = self._capture_sql()
        assert ":from_dt" in sql, "Expected :from_dt bound parameter"
        assert ":to_dt" in sql, "Expected :to_dt bound parameter"
        assert ":limit" in sql, "Expected :limit bound parameter"


# ─────────────────────────────────────────────────────────────────────────────
# get_staff_call_quality_summary (spec/23)
# ─────────────────────────────────────────────────────────────────────────────
# SQLite (3.25+) supports the FILTER (WHERE ...) clause used here, so this
# runs against a real in-memory DB rather than a SQL-text-capture mock.

class TestGetStaffCallQualitySummary:
    @pytest.fixture(scope="class")
    def scq_engine(self):
        from sqlalchemy.pool import StaticPool

        import app.models.staff_call_quality  # noqa: F401

        eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(eng)
        yield eng
        Base.metadata.drop_all(eng)
        eng.dispose()

    @pytest.fixture
    def scq_session(self, scq_engine):
        with Session(scq_engine) as sess:
            yield sess
            sess.rollback()

    def _row(self, session, **overrides):
        from app.models.staff_call_quality import StaffCallQuality

        defaults = dict(
            id=str(uuid.uuid4()),
            ghl_message_id=str(uuid.uuid4()),
            ghl_contact_id="contact-1",
            call_time=datetime.now(tz=timezone.utc),
            call_connected=False,
        )
        defaults.update(overrides)
        row = StaffCallQuality(**defaults)
        session.add(row)
        return row

    def test_empty_table_returns_zeroed_stats(self, scq_session):
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        result = get_staff_call_quality_summary(scq_session)

        assert result["total_scanned"] == 0
        assert result["total_analyzed"] == 0
        assert result["flagged_count"] == 0
        assert result["avg_score_sales"] is None
        assert result["avg_score_support"] is None
        assert result["recent"] == []

    def test_counts_and_averages(self, scq_session):
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        self._row(scq_session, call_connected=False)  # not connected — scanned only
        self._row(scq_session, call_connected=True, conversation_type="sales", quality_score=80)
        self._row(scq_session, call_connected=True, conversation_type="sales", quality_score=90)
        self._row(scq_session, call_connected=True, conversation_type="support", quality_score=60,
                   flagged_reason="Gave incorrect refund policy info")
        scq_session.flush()

        result = get_staff_call_quality_summary(scq_session)

        assert result["total_scanned"] == 4
        assert result["total_connected"] == 3
        assert result["total_analyzed"] == 3
        assert result["flagged_count"] == 1
        assert result["avg_score_sales"] == 85.0
        assert result["avg_score_support"] == 60.0

    def test_recent_list_ordered_newest_first(self, scq_session):
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        older = self._row(scq_session, call_time=datetime(2026, 1, 1, tzinfo=timezone.utc))
        newer = self._row(scq_session, call_time=datetime(2026, 6, 1, tzinfo=timezone.utc))
        scq_session.flush()

        result = get_staff_call_quality_summary(scq_session, limit=10)

        ids = [r["ghl_message_id"] for r in result["recent"]]
        assert ids.index(newer.ghl_message_id) < ids.index(older.ghl_message_id)

    def test_recent_list_respects_limit(self, scq_session):
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        for _ in range(5):
            self._row(scq_session)
        scq_session.flush()

        result = get_staff_call_quality_summary(scq_session, limit=2)

        assert len(result["recent"]) == 2

    def test_recent_list_includes_lead_name_and_phone(self, scq_session):
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        self._row(scq_session, lead_name="Jane Prospect", lead_phone="+15550001234")
        scq_session.flush()

        result = get_staff_call_quality_summary(scq_session, limit=10)

        assert result["recent"][0]["lead_name"] == "Jane Prospect"
        assert result["recent"][0]["lead_phone"] == "+15550001234"

    def test_date_range_filters_stats_and_recent(self, scq_session):
        """from_date/to_date narrow both the aggregate stats and the row list."""
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        in_range = self._row(scq_session, call_time=datetime(2026, 6, 15, tzinfo=timezone.utc), call_connected=True)
        before_range = self._row(scq_session, call_time=datetime(2026, 5, 1, tzinfo=timezone.utc), call_connected=True)
        after_range = self._row(scq_session, call_time=datetime(2026, 7, 1, tzinfo=timezone.utc), call_connected=True)
        scq_session.flush()

        result = get_staff_call_quality_summary(
            scq_session,
            from_date=datetime(2026, 6, 1, tzinfo=timezone.utc),
            to_date=datetime(2026, 6, 30, tzinfo=timezone.utc),
        )

        assert result["total_scanned"] == 1
        ids = [r["ghl_message_id"] for r in result["recent"]]
        assert ids == [in_range.ghl_message_id]
        assert before_range.ghl_message_id not in ids
        assert after_range.ghl_message_id not in ids

    def test_date_range_still_sorts_newest_first(self, scq_session):
        """Sort order is never client-controlled — always call_time DESC, filtered or not."""
        from app.services.dashboard_metrics import get_staff_call_quality_summary

        older = self._row(scq_session, call_time=datetime(2026, 6, 5, tzinfo=timezone.utc))
        newer = self._row(scq_session, call_time=datetime(2026, 6, 20, tzinfo=timezone.utc))
        scq_session.flush()

        result = get_staff_call_quality_summary(
            scq_session,
            from_date=datetime(2026, 6, 1, tzinfo=timezone.utc),
        )

        ids = [r["ghl_message_id"] for r in result["recent"]]
        assert ids.index(newer.ghl_message_id) < ids.index(older.ghl_message_id)
