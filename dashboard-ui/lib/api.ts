/**
 * Typed API client for the Cora Dashboard API v2.
 *
 * All data fetching goes through this module — no direct fetch() in component files.
 * Base URL is configured via NEXT_PUBLIC_API_URL (default: http://localhost:8001).
 *
 * Auth (spec/58): in the browser the signed-in person's key travels in the HttpOnly `cora_session` cookie, which
 * same-origin requests carry automatically. On the server (server-rendered pages) the visitor's cookie is forwarded
 * by the provider registered in lib/serverAuth.ts. A 401 in the browser sends the person to /login.
 */

import type {
  ActionResponse,
  AiTimeSeriesResponse,
  AlertsResponse,
  AppConfigResponse,
  BulkIgnoreRequest,
  CampaignOverviewResponse,
  CancelRequest,
  CardMetricsResponse,
  EventsResponse,
  ExceptionAnomaliesResponse,
  ExceptionsResponse,
  ExceptionTrendResponse,
  FinalizeRequest,
  HealthResponse,
  IgnoreRequest,
  IntentCallsResponse,
  LeadDetailResponse,
  LeadLifecycleResponse,
  LeadTraceResponse,
  MetricsResponse,
  RecentCallsResponse,
  ResolveRequest,
  RetryRequest,
  SalesOutcomeRequest,
  SalesOutcomeResponse,
  SaveSettingsRequest,
  SaveSettingsResponse,
  StaffCallQualityResponse,
  TagAiColdLeadsRunsResponse,
  ExplorerQueueResponse,
  CallbackFollowupResponse,
  VoicePerformanceResponse,
  WebhookFailuresResponse,
  WorkerActivityResponse,
  WorkerTrendResponse,
} from "@/types";

// Server-side (SSR/RSC): use full internal URL to reach dashboard-api directly.
// Browser (client components): use same origin so Next.js rewrites proxy the
// request to dashboard-api — avoids CORS entirely and works at any server IP.
const API_URL =
  typeof window === "undefined"
    ? (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8001")
    : window.location.origin;

// ── Request helpers ───────────────────────────────────────────────────────────

// Server-rendered pages: lib/serverAuth.ts registers a provider that forwards the visitor's own session cookie.
type HeaderProvider = () => Promise<Record<string, string>>;
let serverHeaders: HeaderProvider | null = null;
export function registerServerHeaders(fn: HeaderProvider): void {
  serverHeaders = fn;
}

async function authHeaders(): Promise<Record<string, string>> {
  if (typeof window === "undefined") return serverHeaders ? await serverHeaders() : {};
  // Browser: the HttpOnly cookie is sent automatically on same-origin requests.
  return {};
}

function onUnauthorized(status: number): void {
  if (status === 401 && typeof window !== "undefined" && window.location.pathname !== "/login") {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
  }
}

async function get<T>(path: string, params?: Record<string, string>): Promise<T> {
  const url = new URL(path, API_URL);
  if (params) {
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
    });
  }
  const res = await fetch(url.toString(), { cache: "no-store", headers: await authHeaders(), credentials: "same-origin" });
  if (!res.ok) {
    onUnauthorized(res.status);
    throw new ApiError(res.status, await res.text());
  }
  return res.json() as Promise<T>;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const url = new URL(path, API_URL);
  const res = await fetch(url.toString(), {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeaders()) },
    credentials: "same-origin",
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    onUnauthorized(res.status);
    throw new ApiError(res.status, await res.text());
  }
  return res.json() as Promise<T>;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

// ── Endpoint wrappers ─────────────────────────────────────────────────────────

export async function fetchHealth(): Promise<HealthResponse> {
  return get<HealthResponse>("/dashboard/health");
}

export async function fetchWorkerActivity(): Promise<WorkerActivityResponse> {
  return get<WorkerActivityResponse>("/dashboard/worker-activity");
}

export async function fetchWorkerActivityTrend(): Promise<WorkerTrendResponse> {
  return get<WorkerTrendResponse>("/dashboard/worker-activity-trend");
}

export async function fetchMetrics(options?: {
  campaign?: string;
  direction?: string;
  voice_agent?: string;
  from_date?: string;
  to_date?: string;
}): Promise<MetricsResponse> {
  const params: Record<string, string> = {};
  if (options?.campaign)    params.campaign    = options.campaign;
  if (options?.direction)   params.direction   = options.direction;
  if (options?.voice_agent) params.voice_agent = options.voice_agent;
  if (options?.from_date)   params.from_date   = options.from_date;
  if (options?.to_date)     params.to_date     = options.to_date;
  return get<MetricsResponse>("/dashboard/metrics", params);
}

export async function fetchEvents(options?: {
  since?: string;
  limit?: number;
}): Promise<EventsResponse> {
  const params: Record<string, string> = {};
  if (options?.since) params.since = options.since;
  if (options?.limit) params.limit = String(options.limit);
  return get<EventsResponse>("/dashboard/events", params);
}

export async function fetchLeadTrace(
  contactId: string,
  phone?: string
): Promise<LeadTraceResponse> {
  const params: Record<string, string> = {};
  if (phone) params.phone = phone;
  return get<LeadTraceResponse>(`/dashboard/lead/${encodeURIComponent(contactId)}/trace`, params);
}

export async function fetchAlerts(status?: "active" | "resolved" | "acknowledged"): Promise<AlertsResponse> {
  const params: Record<string, string> = {};
  if (status) params.status = status;
  return get<AlertsResponse>("/dashboard/alerts", params);
}

export async function fetchExceptions(options?: {
  status?: "open" | "resolved" | "ignored";
  severity?: string;
  type?: string;
  from_date?: string;
  to_date?: string;
  limit?: number;
  offset?: number;
}): Promise<ExceptionsResponse> {
  const params: Record<string, string> = {};
  if (options?.status)     params.status     = options.status;
  if (options?.severity)   params.severity   = options.severity;
  if (options?.type)       params.type       = options.type;
  if (options?.from_date)  params.from_date  = options.from_date;
  if (options?.to_date)    params.to_date    = options.to_date;
  if (options?.limit)      params.limit      = String(options.limit);
  if (options?.offset)     params.offset     = String(options.offset);
  return get<ExceptionsResponse>("/dashboard/exceptions", params);
}

export async function fetchExceptionTrend(options?: {
  from_date?: string;
  to_date?: string;
}): Promise<ExceptionTrendResponse> {
  const params: Record<string, string> = {};
  if (options?.from_date) params.from_date = options.from_date;
  if (options?.to_date)   params.to_date   = options.to_date;
  return get<ExceptionTrendResponse>("/dashboard/exceptions/trend", params);
}

export async function fetchExceptionAnomalies(): Promise<ExceptionAnomaliesResponse> {
  return get<ExceptionAnomaliesResponse>("/dashboard/exceptions/anomalies");
}

export async function fetchAiTimeSeries(options?: {
  from_date?: string;
  to_date?: string;
}): Promise<AiTimeSeriesResponse> {
  const params: Record<string, string> = {};
  if (options?.from_date) params.from_date = options.from_date;
  if (options?.to_date) params.to_date = options.to_date;
  return get<AiTimeSeriesResponse>("/dashboard/ai-timeseries", params);
}

export async function fetchVoicePerformance(options?: {
  from_date?: string;
  to_date?: string;
  all_time?: boolean;
  wow_mode?: boolean;
  wow_shift?: boolean;
}): Promise<VoicePerformanceResponse> {
  const params: Record<string, string> = {};
  if (options?.from_date) params.from_date = options.from_date;
  if (options?.to_date) params.to_date = options.to_date;
  if (options?.all_time) params.all_time = "true";
  if (options?.wow_mode) params.wow_mode = "true";
  if (options?.wow_shift) params.wow_shift = "true";
  return get<VoicePerformanceResponse>("/dashboard/voice-performance", params);
}

export async function fetchVoicePerformanceEarliestDate(): Promise<string | null> {
  const res = await get<{ monday: string | null }>("/dashboard/voice-performance/earliest-date");
  return res.monday;
}

export async function fetchCampaignOverview(options?: {
  from_date?: string;
  to_date?: string;
}): Promise<CampaignOverviewResponse> {
  const params: Record<string, string> = {};
  if (options?.from_date) params.from_date = options.from_date;
  if (options?.to_date) params.to_date = options.to_date;
  return get<CampaignOverviewResponse>("/dashboard/campaign-overview", params);
}

export async function fetchLeadDetail(contactId: string): Promise<LeadDetailResponse> {
  return get<LeadDetailResponse>(`/dashboard/lead/${encodeURIComponent(contactId)}/detail`);
}

export async function saveSalesOutcome(body: SalesOutcomeRequest): Promise<SalesOutcomeResponse> {
  return post<SalesOutcomeResponse>("/dashboard/sales-queue/outcome", body);
}

export async function fetchSettings(): Promise<AppConfigResponse> {
  return get<AppConfigResponse>("/dashboard/settings");
}

export async function saveSettings(body: SaveSettingsRequest): Promise<SaveSettingsResponse> {
  return post<SaveSettingsResponse>("/dashboard/settings", body);
}

// ── Mode control ──────────────────────────────────────────────────────────────

export interface ModeFlags {
  shadow_mode_enabled: boolean;
  ghl_write_mode: "shadow" | "live";
  ghl_write_shadow_log_only: boolean;
  ghl_write_contact_fields: boolean;
  ghl_write_tasks: boolean;
  ghl_write_summary: boolean;
  ghl_write_campaign_state: boolean;
  ghl_write_finalization: boolean;
  system_paused: boolean;
  outbound_campaigns_paused: boolean;
  cold_lead_campaign_paused: boolean;
  // Who places New Lead calls (spec/57). Only "synthflow" and "off" can be set today.
  new_lead_dialer: "synthflow" | "shared_voice_agent" | "off";
  // Canary list for the shared voice agent: comma-separated contact ids or phone numbers. Empty = nobody (until go-live).
  new_lead_shared_agent_allowlist: string;
  // The same pair for Cold Lead calls, switched independently of New Lead.
  cold_lead_dialer: "synthflow" | "shared_voice_agent" | "off";
  cold_lead_shared_agent_allowlist: string;
  ghl_writes_enabled: boolean;
}

export interface PreflightCheck {
  key: string;
  label: string;
  status: "ok" | "warning" | "error";
  detail: string;
}

export interface LastChanged {
  operator_id: string;
  at: string | null;
  new_value: string;
}

export interface ModeResponse {
  flags: ModeFlags;
  last_changed: Record<string, LastChanged>;
  preflight: PreflightCheck[];
}

export interface UpdateModeRequest {
  flags: Record<string, string>;
  reason?: string;
}

export interface UpdateModeResponse {
  status: string;
  keys_updated: string[];
  flags: ModeFlags;
}

export async function fetchMode(): Promise<ModeResponse> {
  return get<ModeResponse>("/dashboard/mode");
}

export async function updateMode(body: UpdateModeRequest): Promise<UpdateModeResponse> {
  return post<UpdateModeResponse>("/dashboard/mode", body);
}

export async function pauseSystem(): Promise<{ status: string; system_paused: boolean }> {
  return post("/dashboard/mode/pause", {});
}

export async function resumeSystem(): Promise<{ status: string; system_paused: boolean }> {
  return post("/dashboard/mode/resume", {});
}

export async function pauseOutboundCampaigns(): Promise<{ status: string; outbound_campaigns_paused: boolean }> {
  return post("/dashboard/mode/pause-outbound-campaigns", {});
}

export async function resumeOutboundCampaigns(): Promise<{ status: string; outbound_campaigns_paused: boolean }> {
  return post("/dashboard/mode/resume-outbound-campaigns", {});
}

export async function pauseColdLeadCampaign(): Promise<{ status: string; cold_lead_campaign_paused: boolean }> {
  return post("/dashboard/mode/pause-cold-lead-campaign", {});
}

export async function resumeColdLeadCampaign(): Promise<{ status: string; cold_lead_campaign_paused: boolean }> {
  return post("/dashboard/mode/resume-cold-lead-campaign", {});
}

// ── Operator actions ──────────────────────────────────────────────────────────

export async function retryException(body: RetryRequest): Promise<ActionResponse> {
  return post<ActionResponse>("/dashboard/actions/retry", body);
}

export async function cancelLeadJobs(body: CancelRequest): Promise<ActionResponse> {
  return post<ActionResponse>("/dashboard/actions/cancel", body);
}

export async function finalizeLead(body: FinalizeRequest): Promise<ActionResponse> {
  return post<ActionResponse>("/dashboard/actions/finalize", body);
}

export async function resolveException(body: ResolveRequest): Promise<ActionResponse> {
  return post<ActionResponse>("/dashboard/actions/resolve", body);
}

export async function ignoreException(body: IgnoreRequest): Promise<ActionResponse> {
  return post<ActionResponse>("/dashboard/actions/ignore", body);
}

export async function bulkIgnoreExceptions(body: BulkIgnoreRequest): Promise<ActionResponse & { ignored_count: number }> {
  return post<ActionResponse & { ignored_count: number }>("/dashboard/actions/bulk-ignore", body);
}

export async function acknowledgeAlert(alertId: string, note = ""): Promise<{ status: string; alert_id: string; audit_log_id: string | null }> {
  return post("/dashboard/actions/acknowledge-alert", { alert_id: alertId, note });
}

export async function resolveAlert(alertId: string, note = ""): Promise<{ status: string; alert_id: string; audit_log_id: string | null }> {
  return post("/dashboard/actions/resolve-alert", { alert_id: alertId, note });
}

export async function fetchCardMetrics(): Promise<CardMetricsResponse> {
  return get<CardMetricsResponse>("/dashboard/card-metrics");
}

export async function fetchRecentCalls(options?: {
  from_date?: string;
  to_date?: string;
  voice_agent?: string;
  limit?: number;
}): Promise<RecentCallsResponse> {
  const params: Record<string, string> = {};
  if (options?.from_date)    params.from_date    = options.from_date;
  if (options?.to_date)      params.to_date      = options.to_date;
  if (options?.voice_agent)  params.voice_agent  = options.voice_agent;
  if (options?.limit)        params.limit        = String(options.limit);
  return get<RecentCallsResponse>("/dashboard/recent-calls", params);
}

export async function fetchStaffCallQuality(options?: {
  limit?: number;
  from_date?: string;
  to_date?: string;
}): Promise<StaffCallQualityResponse> {
  const params: Record<string, string> = {};
  if (options?.limit)     params.limit     = String(options.limit);
  if (options?.from_date) params.from_date = options.from_date;
  if (options?.to_date)   params.to_date   = options.to_date;
  return get<StaffCallQualityResponse>("/dashboard/staff-call-quality", params);
}

export async function fetchTagAiColdLeadsRuns(limit?: number): Promise<TagAiColdLeadsRunsResponse> {
  const params: Record<string, string> = {};
  if (limit) params.limit = String(limit);
  return get<TagAiColdLeadsRunsResponse>("/dashboard/tag-ai-cold-leads/runs", params);
}

export async function fetchExplorerQueue(limit?: number): Promise<ExplorerQueueResponse> {
  const params: Record<string, string> = {};
  if (limit) params.limit = String(limit);
  return get<ExplorerQueueResponse>("/dashboard/explorer-queue", params);
}

export interface Me {
  name: string;
  role: "viewer" | "operator";
  email: string | null; // null for the master key (scripts)
}

export async function fetchMe(): Promise<Me> {
  return get<Me>("/dashboard/auth/me");
}

// ── Dashboard access: the allowed-people list (spec/58, operators only) ──────

export interface DashboardPerson {
  id: string;
  email: string;
  name: string;
  role: "viewer" | "operator";
  active: boolean;
  created_at: string | null;
  created_by: string | null;
  updated_at: string | null;
  updated_by: string | null;
  removed_at: string | null;
  removed_by: string | null;
  last_seen_at: string | null;
}

export async function fetchDashboardPeople(): Promise<{ users: DashboardPerson[] }> {
  return get<{ users: DashboardPerson[] }>("/dashboard/access/users");
}

export async function addDashboardPerson(email: string, name: string, role: string): Promise<{ user: DashboardPerson }> {
  return post<{ user: DashboardPerson }>("/dashboard/access/users", { email, name, role });
}

export async function setDashboardPersonRole(id: string, role: string): Promise<{ user: DashboardPerson }> {
  return post<{ user: DashboardPerson }>(`/dashboard/access/users/${encodeURIComponent(id)}/role`, { role });
}

export async function removeDashboardPerson(id: string): Promise<{ user: DashboardPerson }> {
  return post<{ user: DashboardPerson }>(`/dashboard/access/users/${encodeURIComponent(id)}/remove`, {});
}

/** The API's error message (FastAPI {"detail": {"error": {"message"}}}) or a fallback. */
export function apiErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    try {
      const m = JSON.parse(err.message)?.detail?.error?.message;
      if (typeof m === "string" && m) return m;
    } catch {
      // not JSON
    }
  }
  return fallback;
}

export async function fetchCallbackFollowups(limit?: number): Promise<CallbackFollowupResponse> {
  const params: Record<string, string> = {};
  if (limit) params.limit = String(limit);
  return get<CallbackFollowupResponse>("/dashboard/callback-followups", params);
}

export async function decideCallbackFollowup(id: string, decision: "approve" | "reject"): Promise<{ ok: boolean; status: string }> {
  return post<{ ok: boolean; status: string }>("/dashboard/actions/callback-followup", { id, decision });
}

export async function fetchIntentCalls(options: {
  intent: string;
  from_date?: string;
  to_date?: string;
  campaign?: string;
  voice_agent?: string;
  direction?: string;
  limit?: number;
}): Promise<IntentCallsResponse> {
  const params: Record<string, string> = { intent: options.intent };
  if (options.from_date)   params.from_date   = options.from_date;
  if (options.to_date)     params.to_date     = options.to_date;
  if (options.campaign)    params.campaign    = options.campaign;
  if (options.voice_agent) params.voice_agent = options.voice_agent;
  if (options.direction)   params.direction   = options.direction;
  if (options.limit)       params.limit       = String(options.limit);
  return get<IntentCallsResponse>("/dashboard/intent-calls", params);
}

export async function fetchDbTables(): Promise<{ tables: { name: string; row_estimate: number }[] }> {
  return get("/dashboard/db/tables");
}

export async function runDbQuery(sql: string): Promise<{
  columns: string[];
  rows: (string | null)[][];
  row_count: number;
  truncated: boolean;
}> {
  return post("/dashboard/db/query", { sql });
}

export async function fetchWebhookFailures(): Promise<WebhookFailuresResponse> {
  return get<WebhookFailuresResponse>("/dashboard/webhook-failures");
}

export async function advanceStaleLeadAction(
  contactId: string,
  outcome: "voicemail" | "no_answer",
): Promise<{ status: string; action: string; tier_from?: string; tier_to?: string; run_at?: string; reason?: string; last_call_status?: string }> {
  return post("/dashboard/actions/advance-stale-lead", { contact_id: contactId, outcome });
}

export async function recoverCallWebhook(
  contactId: string,
  callId: string,
): Promise<{ status: string; action: string; synthflow_call_id: string; call_status: string; campaign_name: string }> {
  return post("/dashboard/actions/recover-call-webhook", { contact_id: contactId, call_id: callId });
}

export async function ignoreWebhookFailure(
  jobId: string,
  contactId: string,
): Promise<{ status: string }> {
  return post("/dashboard/actions/ignore-webhook-failure", { job_id: jobId, contact_id: contactId });
}

export async function fetchLeadLifecycle(options?: {
  status?:   "all" | "active" | "stale" | "finalized" | "vm" | "dnc";
  campaign?: string;
  limit?:    number;
  offset?:   number;
}): Promise<LeadLifecycleResponse> {
  const params: Record<string, string> = {};
  if (options?.status)   params.status   = options.status;
  if (options?.campaign) params.campaign = options.campaign;
  if (options?.limit)    params.limit    = String(options.limit);
  if (options?.offset)   params.offset   = String(options.offset);
  return get<LeadLifecycleResponse>("/dashboard/lead-lifecycle", params);
}

// ── Wrong Date Monitor (spec/32) ──────────────────────────────────────────────

export interface WrongDateItem {
  kind: "class" | "open_house";
  raw: string;
  expected: string;
}

export interface WrongDateIncident {
  id: string;
  contact_id: string;
  channel: "sms" | "email";
  wrong_dates: WrongDateItem[];
  snippet: string;
  expected_class_start: string;
  expected_open_house: string;
  message_sent_at: string | null;
  status: "open" | "corrected" | "dismissed";
  resolved_by: string | null;
  resolved_at: string | null;
  correction_text: string | null;
  created_at: string | null;
}

export interface WrongDatesResponse {
  expected: { class_start: string; open_house: string };
  open_count: number;
  stats: { open: number; closed_24h: number; corrected_24h: number; dismissed_24h: number; new_24h: number };
  correction_preview: string | null;
  correction_previews: { email: string; sms: string };
  correction_email_subject: string;
  sms_enabled: boolean;
  test_available: boolean;
  email_daily_cap: number;
  email_sent_last_24h: number;
  open_leads: number;
  bulk_send_max: number;
  settings_changed_at: string | null;
  open_before_settings_change: number;
  incidents: WrongDateIncident[];
}

export interface OptoutRow {
  id: string; contact_id: string; source: string; kind: string; scope: string; confidence: string;
  decided_by: string; status: string; phrase: string | null; excerpt: string | null; reason: string | null;
  created_at: string | null; resolved_at: string | null; contact_phone: string; contact_email: string;
}

export interface OptoutsResponse {
  counts: Record<string, number>; review_by_source: Record<string, number>;
  review: OptoutRow[]; applied: OptoutRow[]; failed: OptoutRow[]; reconcile_pending: number;
}

export async function fetchOptouts(): Promise<OptoutsResponse> {
  return get<OptoutsResponse>("/dashboard/optouts");
}

export async function applyOptout(action_id: string, scope?: string[]): Promise<{ status: string }> {
  return post("/dashboard/actions/optout-apply", { action_id, scope });
}

export async function dismissOptout(action_id: string): Promise<{ status: string }> {
  return post("/dashboard/actions/optout-dismiss", { action_id });
}

export async function undoOptout(action_id: string): Promise<{ status: string }> {
  return post("/dashboard/actions/optout-undo", { action_id });
}

export async function applyOptoutBatch(source = "reconcile"): Promise<{ applied: number; failed: number; remaining: number }> {
  return post("/dashboard/actions/optout-apply-batch", { source });
}

export interface DeliveryChannel {
  channel: "email" | "sms" | "call"; label: string; level: "green" | "amber" | "red" | "grey"; reasons: string[];
  sent: number; delivered: number; failed: number; unconfirmed: number; no_address?: number; rate: number | null;
  ghl_delivered_24h: number | null; last_delivered_at: string | null; last_handoff_at: string | null;
  muted: string | null; trend: { day: string; sent: number; delivered: number }[];
}

export interface SmsGuardStatus {
  enabled: boolean | null; paused: boolean; optouts?: number; delivered?: number; pct?: number;
  pause_pct?: number; resume_pct?: number; min_sample?: number; resume_max_optouts?: number;
  reason?: string | null; resumes_when?: string; paused_since?: string | null; next_optout_leaves_at?: string | null;
  error?: string;
}

export interface DeliveryHealthResponse {
  channels: DeliveryChannel[];
  sms_guard?: SmsGuardStatus;
  replies: { last_24h: number; last_at: string | null; by_channel: Record<string, number> };
  worst: "green" | "amber" | "red" | "grey"; silence_hours: number; confirm_minutes: number;
  sync: { last_run_at: string | null; last_error: string | null; backfill_done: boolean };
}

export interface DeliveryDetailResponse {
  channel: string; items: { at: string; contact_id: string; phone: string; email: string; state: string; error: string | null }[];
}

export async function fetchDeliveryHealth(): Promise<DeliveryHealthResponse> {
  return get<DeliveryHealthResponse>("/dashboard/delivery-health");
}

export interface SignupCounts {
  signups: number; with_email: number; with_phone: number; with_both: number; with_campaign: number; utm_fb: number; utm_ig: number;
}
export interface SignupDay { day: string; explorer: SignupCounts; open_house: SignupCounts }
export interface SignupAllTime extends SignupCounts { email_pct: number; phone_pct: number; campaign_pct: number }
export interface SignupCumulativeSeg { total: number; with_email: number; with_phone: number }
export interface SignupIntakeResponse {
  days: SignupDay[];
  alltime: { explorer: SignupAllTime; open_house: SignupAllTime };
  cumulative: ({ day: string; explorer?: SignupCumulativeSeg; open_house?: SignupCumulativeSeg })[];
  first_tracked_day: string | null; last_refreshed: string | null; timezone: string;
}

export async function fetchSignupIntake(days = 30): Promise<SignupIntakeResponse> {
  return get<SignupIntakeResponse>(`/dashboard/signup-intake?days=${days}`);
}

export async function fetchDeliveryDetail(channel: string): Promise<DeliveryDetailResponse> {
  return get<DeliveryDetailResponse>(`/dashboard/delivery-health/${channel}`);
}

export interface SmsMonitorRow {
  at: string; source: string; status: string; code: string; segments: number;
  contact_id: string; reason: string; preview: string;
}

export interface SmsMonitorResponse {
  day_resets_at: string; daily_cap: number; hard_max: number; segments_today: number; remaining: number;
  level: "ok" | "warning" | "exhausted"; messages_today: number; blocked_today: number;
  deferred_today: number; failed_today: number; by_source: Record<string, number>;
  by_hour_pacific: Record<string, number>;
  limits: { min_gap_seconds: number; per_minute_cap: number; max_segments_per_message: number };
  recent: SmsMonitorRow[];
}

export async function fetchSmsMonitor(): Promise<SmsMonitorResponse> {
  return get<SmsMonitorResponse>("/dashboard/sms-monitor");
}

export async function fetchWrongDates(
  status: "open" | "corrected" | "dismissed" = "open",
): Promise<WrongDatesResponse> {
  return get<WrongDatesResponse>("/dashboard/wrong-dates", { status });
}

export type CorrectionChannel = "email" | "sms";

export async function sendDateCorrection(
  incidentId: string,
  channel: CorrectionChannel = "email",
): Promise<{
  status: "sent" | "shadow" | "skipped" | "held";
  correction_text: string;
  also_closed?: number;
  reason?: string;
  next_open?: string | null;
}> {
  return post("/dashboard/actions/send-date-correction", { incident_id: incidentId, channel });
}

export async function dismissWrongDate(incidentId: string, note = ""): Promise<{ status: string }> {
  return post("/dashboard/actions/dismiss-wrong-date", { incident_id: incidentId, note });
}

export async function dismissWrongDatesBulk(note = ""): Promise<{ status: string; dismissed: number; cutoff: string }> {
  return post("/dashboard/actions/dismiss-wrong-dates-bulk", { note });
}

export interface BulkSendResult {
  status: "shadow" | "done";
  shadow: boolean;
  sent: number;
  failed: number;
  remaining: number;
  total_leads: number;
  stopped_early?: boolean;
  errors?: string[];
  blocked?: number;               // skipped: DND / STOP / opt-out / do-not-contact (incident closed)
  held?: number;                  // not sent now: outside the sending window or lead replied (stays open)
  next_window_opens?: string | null;
  daily_cap?: number;
  daily_cap_reached?: boolean;
  sent_last_24h?: number;
}

export async function sendDateCorrectionAll(channel: CorrectionChannel = "email"): Promise<BulkSendResult> {
  return post("/dashboard/actions/send-date-correction-all", { channel });
}

export async function sendTestCorrection(
  channel: CorrectionChannel,
): Promise<{ status: "sent" | "skipped" | "shadow"; reason?: string; correction_text?: string }> {
  return post("/dashboard/actions/send-test-correction", { channel });
}

// ── Admissions call & appointment report (spec/59) ───────────────────────────

export interface AdmissionsQuery {
  period: "day" | "week" | "month" | "year" | "custom";
  date?: string;
  start?: string;
  end?: string;
  direction?: string;
  who?: string;
  outcome?: string;
  caller?: string;
  disposition?: string;
  calendar?: string;
}

export interface AdmissionsCallKpis {
  calls_placed: number; calls_placed_per_day: number | null; calls_received: number; calls_received_per_day: number | null;
  ai_calls: number; staff_calls: number; ai_share: number | null; connected: number; connect_rate: number | null;
  voicemail_reach: number | null; inbound_answered: number; inbound_answered_by_staff: number; inbound_missed: number;
  inbound_answer_rate: number | null; first_time_callers: number; first_time_answered: number;
  first_time_answered_by_staff: number; first_time_missed: number; first_time_answer_rate: number | null;
  failed: number; comments_linked: number;
}

export interface AdmissionsCallRow {
  date: string; time: string; lead_name: string; contact_id: string | null; direction: string; who: string;
  outcome: string; outcome_label: string; outcome_source: string; duration_seconds: number;
  first_time_caller: boolean | null; disposition: string; failure_reason: string; comment: string;
}

export interface AdmissionsApptCounts {
  new: number; confirmed: number; showed: number; noshow: number; cancelled: number; rescheduled: number; invalid: number;
  total: number;
}

export interface AdmissionsApptKpis {
  booked: AdmissionsApptCounts; held: AdmissionsApptCounts; show_rate: number | null;
  future: { title: string; start: string; advisor: string }[]; calls_per_booked: number | null; rescheduled_note: string;
}

export interface AdmissionsApptRow {
  lead: string; date_booked: string; appointment_date: string; weekday: string; time: string; advisor: string;
  calendar: string; status: string; update: string; update_source: string;
}

export interface AdmissionsReport {
  period: { kind: string; start: string; end: string; previous_start: string; previous_end: string; timezone: string;
            week_starts: string };
  staff: { id: string; name: string }[];
  coverage: { with_ghl_status: number; calls: number; comments_linked: number; staff_calls: number };
  kpis: AdmissionsCallKpis;
  previous_kpis: AdmissionsCallKpis;
  outcomes: { direction: string; outcome: string; label: string; count: number; pct: number | null; previous: number;
              sources: Record<string, number> }[];
  daily: { date: string; outbound_ai: number; outbound_staff: number; inbound: number; failed: number }[];
  by_staff: { name: string; outbound: number; inbound: number; connected: number; lvm: number; mbf: number;
              vm_not_setup: number; voicemail: number; no_answer: number; busy: number; failed: number;
              connect_rate: number | null; with_comment: number }[];
  failed: { count: number; recovered: number; recovery_rate: number | null; by_reason: { reason: string; count: number }[];
            rows: { time: string; date: string; lead_name: string; contact_id: string | null; who: string; reason: string;
                    comment: string | null; later_attempts: number; last_attempt: string | null;
                    latest_outcome: string | null; recovered: boolean }[] };
  dispositions: { disposition: string; label: string; count: number; previous: number }[];
  calls: AdmissionsCallRow[];
  outcome_labels: Record<string, string>;
  disposition_labels: Record<string, string>;
  appointments: { kpis: AdmissionsApptKpis; previous_kpis: AdmissionsApptKpis; rows: AdmissionsApptRow[];
                  updates_not_loaded: number; calendars: { id: string; name: string }[]; scope: string } | null;
  appointment_error: string | null;
}

function admissionsParams(q: AdmissionsQuery): Record<string, string> {
  const p: Record<string, string> = {};
  Object.entries(q).forEach(([k, v]) => { if (v) p[k] = String(v); });
  return p;
}

export async function fetchAdmissionsReport(q: AdmissionsQuery): Promise<AdmissionsReport> {
  return get<AdmissionsReport>("/dashboard/admissions-report", admissionsParams(q));
}

/** Same-origin link for a CSV download (the session cookie goes with it). */
export function admissionsCsvUrl(kind: "calls" | "appointments", q: AdmissionsQuery): string {
  return `/dashboard/admissions-report/${kind}.csv?${new URLSearchParams(admissionsParams(q)).toString()}`;
}

// ── Explorer conversation insights (spec/60) ─────────────────────────────────

export type ExplorerIntent = "interested" | "interested_not_now" | "not_interested" | "unknown";

export interface ExplorerInsightsQuery {
  start?: string; end?: string; caller?: "" | "staff" | "ai"; direction?: "" | "outbound" | "inbound";
  stage?: string; intent?: "" | ExplorerIntent;
}

export interface ExplorerTheme { key: string; count: number; share: number; examples: string[] }

export interface ExplorerPerson {
  ghl_contact_id: string; name: string | null; link: string | null; stage: string | null;
  calls: number; conversations: number; had_conversation: boolean; intent: ExplorerIntent | null;
  last_conversation: string | null; last_call: string; blocker: string | null; blocker_when: string | null;
  callback: boolean; callback_when: string | null; asked_to_stop: boolean; open_house: string;
  change_after_open_house: { before: ExplorerIntent; after: ExplorerIntent } | null; quote: string;
  staff_tags: string[]; stop_reason: string | null; disagreement: string | null;
  group: string; action: string; action_when: string; owner: string;
}

export interface ExplorerInsights {
  range: { start: string; end: string };
  meta: { explorers: number; prompt_version: string; last_analysed: string | null; since: string; calls_stored: number };
  funnel: { calls: number; reached: number; conversations: number; people_called: number; people_talked: number;
            by_caller: Record<string, number>; by_direction: Record<string, number> };
  no_conversation: { reason: string; label: string; count: number }[];
  intent_by_person: Record<ExplorerIntent, number>;
  intent_by_call: Record<ExplorerIntent, number>;
  intent_by_month: ({ month: string } & Record<ExplorerIntent, number>)[];
  themes_scope: { intent: ExplorerIntent | null; conversations: number };
  questions: ExplorerTheme[]; objections: ExplorerTheme[]; priorities: ExplorerTheme[];
  blockers: { key: string; count: number }[];
  discontinued_asks: { conversations: number; examples: string[] };
  callbacks: number;
  open_house: Record<string, number>;
  change_after_open_house: ExplorerPerson[];
  disagreements: ExplorerPerson[];
  playbook: { group: string; label: string; action: string; when: string; owner: string; people: number }[];
  people: ExplorerPerson[];
}

function insightsParams(q: ExplorerInsightsQuery): Record<string, string> {
  const p: Record<string, string> = {};
  Object.entries(q).forEach(([k, v]) => { if (v) p[k] = String(v); });
  return p;
}

export async function fetchExplorerInsights(q: ExplorerInsightsQuery): Promise<ExplorerInsights> {
  return get<ExplorerInsights>("/dashboard/explorer-insights", insightsParams(q));
}

/** Same-origin link for a CSV download (the session cookie goes with it). */
export function explorerInsightsCsvUrl(kind: "calls" | "people", q: ExplorerInsightsQuery): string {
  return `/dashboard/explorer-insights/${kind}.csv?${new URLSearchParams(insightsParams(q)).toString()}`;
}
