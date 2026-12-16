# Spec 58 - Dashboard sign-in by email link (viewer / operator) and HTTPS address

Status: built on branch `feat/dashboard-viewer-login` (2026-12-16). Not deployed.

## Problem
Ali wants staff (first: Taiwo) to read Cora's analytics without database access and without being able to change
anything. The dashboard had one shared operator key and no notion of who is looking. Kes approved (2026-12-16): personal
sign-in with two roles, the whole Analytics section for viewers, and an HTTPS address. Kes then chose (same day) sign-in
by a link emailed to the person, with a Settings list where operators add allowed emails, and Kes as the first operator.

## Rules
1. **Every dashboard page and every `/dashboard/*` request needs a signed-in person.** The only open paths are the login
   pages (`/login`, `/login/verify`), the sign-in handlers (`/auth/*`, `/dashboard/auth/request-link|redeem|logout`),
   static assets and the root `/health` (container health check).
2. **Allowed people.** `dashboard_users`: email (lower-case, unique), name, role, who added / changed / removed them and
   when, last seen. Operators manage it in **Settings > Dashboard access**; the server command below exists for the first
   operator and for recovery. Removing a person keeps the row (audit), ends every session and voids unused links at once.
   Adding a removed email again brings the row back with the new name and role.
3. **Sign-in link.** The person enters their email on `/login`. The answer is always "check your email" (unknown emails
   cannot be probed); only an allowed, active email gets a link, sent after the response. The link
   (`{FRONTEND_URL}/login/verify?token=...`) works once, within 15 minutes. At most 5 links per person per hour; more
   requests are ignored silently. The link page shows a **Continue** button (a POST), so email security scanners that
   open links cannot use it up. The page sends no referrer.
4. **Session.** Continue swaps the link for a session token (30 days) kept in an HttpOnly cookie `cora_session`
   (SameSite=Lax; Secure on HTTPS). The role is read from the person's row on every request, so a role change or removal
   takes effect on the next request. Sign out ends the session on the server too.
5. **Tokens.** `dashboard_login_tokens` (kind `link` or `session`) stores only the SHA-256 of each token. A link token is
   never accepted as a session and a session never as a link. Tokens are never logged.
6. **Master key.** `SECRET_KEY` sent as `Authorization: Bearer` is the operator `admin` (scripts, emergencies). It needs
   no database read.
7. **Roles.**
   - `operator`: everything, including the access list.
   - `viewer`: GET requests on the allow-list below and nothing else. Every POST, the websocket, the access list and any
     GET not on the list answer 403. Deny by default: a new endpoint is operator-only until added to the list.
   An operator cannot remove themself or take their own operator role away (no lock-out by accident).
8. **Viewer allow-list** (the Analytics section, Kes 2026-12-16): `/dashboard/auth/me`, `/health`, `/card-metrics`,
   `/voice-performance`, `/voice-performance/earliest-date`, `/metrics`, `/ai-timeseries`, `/intent-calls`,
   `/recent-calls`, `/campaign-overview`, `/lead/{id}/detail`, `/lead/{id}/trace`, `/staff-call-quality`,
   `/tag-ai-cold-leads/runs`, `/explorer-queue`, `/callback-followups`, `/signup-intake`.
   Kept in `app/api/access.py` (`VIEWER_GET_PATHS`); the matching pages in `dashboard-ui/lib/session.ts` (`VIEWER_PAGES`).
9. **Audit.** The operator id recorded on actions is the signed-in person's name. `X-Operator-Id` is honoured only for
   the master key.
10. **Screens.** Viewers see only the Analytics group on the home page, no alert banner, and no approve / save /
    outcome buttons (the server refuses them anyway). An operator-only page opened by a viewer redirects home.
11. **HTTPS address.** `https://dashboard.204-168-245-238.sslip.io` through Caddy (free certificate, no domain to buy).
    Caddy sends `/dashboard/ws/*` to dashboard-api and everything else to the frontend. Ports 3000 and 8001 are bound to
    127.0.0.1 on the server, so the HTTPS address is the only way in. `FRONTEND_URL` / `ALLOW_ORIGINS` / `WS_URL` move to
    the new address; sign-in links and links in alert emails follow `FRONTEND_URL`.
12. **Email.** Sent with the existing alert SMTP settings (`SMTP_ENABLED`, `ALERT_EMAIL_FROM`). With SMTP off no link
    can be sent, so nobody except the master key can sign in.

## Managing people from the server
Run inside the dashboard-api container:
`python -m execution.dashboard_users add --email <address> --name "<name>" --role operator|viewer`,
`list`, `remove --email <address>`. Never put a real email address in a committed file.

## Must / Must-not
- Must: refuse by default; compare the master key in constant time; store only token hashes; same answer for allowed and
  unknown emails.
- Must not: put a token in a log line, the frontend build or a committed file; sign in on a GET of the link.
- Escalation: anything a viewer needs that is not on the allow-list is added by an operator change to the list, with a test.

## Acceptance
- Not signed in: every page redirects to /login; `/dashboard/*` answers 401.
- Unknown email: "check your email", no email sent. Allowed email: one email with a link to `/login/verify`.
- Opening the link does not sign in; Continue does, once. A second use or a link older than 15 minutes: "expired".
- Viewer: Analytics pages load; home shows only Analytics; POST /dashboard/actions/* and /dashboard/access/* answer 403;
  GET /dashboard/db/tables, /settings, /mode, /exceptions, /alerts answer 403; websocket refused.
- Operator: everything works as before; actions record the person's name; Settings shows Dashboard access.
- Removed person: 401 on the next request; asking for a link sends nothing.
- Sign out: the old cookie no longer works.
- After deploy: the HTTPS address serves the login page with a valid certificate; ports 3000 / 8001 refuse outside
  connections; the first operator receives a link.

## Tests
`tests/unit/test_dashboard_access.py`: email checks, links (allowed only, single use, expiry, hourly limit, hashes only),
sessions (30 days, sign out, link vs session kinds), role change and removal taking effect at once, self-removal blocked,
the email itself, role rules (allow-list, deny by default, path parameters, POST, websocket), audit name, Settings
access endpoints, the server command.
