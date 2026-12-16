"use client";

/**
 * Admissions call & appointment report (spec/59). Weekly executive report for Admissions: calls, true outcomes
 * (GHL's status, then the staff comment such as "LVM.", then the live-person check), failed calls, appointments.
 * "Download PDF" prints this page (print layout hides the controls); the CSV buttons download the rows behind it.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import {
  admissionsCsvUrl,
  fetchAdmissionsReport,
  type AdmissionsQuery,
  type AdmissionsReport,
} from "@/lib/api";

const CARD: React.CSSProperties = {
  background: "#ffffff", border: "1px solid #e2e8f0", borderRadius: 8, padding: "0.875rem 1rem",
  boxShadow: "0 1px 3px rgba(0,0,0,0.04)", breakInside: "avoid",
};
const H2: React.CSSProperties = { margin: "0 0 0.6rem", fontSize: "0.95rem", fontWeight: 800, color: "#0f172a" };
const NOTE: React.CSSProperties = { margin: "0.4rem 0 0", fontSize: "0.75rem", color: "#64748b", lineHeight: 1.5 };
const SELECT: React.CSSProperties = {
  border: "1px solid #cbd5e1", borderRadius: 6, padding: "0.3rem 0.45rem", fontSize: "0.8rem", background: "#fff",
};
const BTN: React.CSSProperties = {
  border: "1px solid #cbd5e1", borderRadius: 6, padding: "0.35rem 0.7rem", fontSize: "0.8rem", background: "#fff",
  cursor: "pointer", color: "#1e293b", textDecoration: "none", whiteSpace: "nowrap",
};
const TH: React.CSSProperties = {
  padding: "0.4rem 0.5rem", background: "#f8fafc", borderBottom: "2px solid #e2e8f0", fontSize: "0.7rem", fontWeight: 700,
  color: "#64748b", textTransform: "uppercase", letterSpacing: "0.04em", textAlign: "left", whiteSpace: "nowrap",
};
const TD: React.CSSProperties = { padding: "0.35rem 0.5rem", fontSize: "0.78rem", borderBottom: "1px solid #f1f5f9",
  verticalAlign: "top" };
const COLORS = { ai: "#6366f1", staff: "#0ea5e9", inbound: "#16a34a", failed: "#dc2626" };
const axis = { tick: { fontSize: 10, fill: "#94a3b8" }, tickLine: false, axisLine: false } as const;
const MAX_ROWS = 300;

const PERIODS: { key: AdmissionsQuery["period"]; label: string }[] = [
  { key: "day", label: "Day" }, { key: "week", label: "Week" }, { key: "month", label: "Month" },
  { key: "year", label: "Year" }, { key: "custom", label: "Custom" },
];
const SOURCE_LABEL: Record<string, string> = { ghl: "GHL", comment: "staff comment", judge: "transcript check",
  cora: "Cora's call record",
  none: "nothing recorded" };

function todayCentral(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/Chicago" }).format(new Date());
}

function shift(day: string, period: string, dir: number): string {
  const d = new Date(day + "T12:00:00Z");
  if (period === "day") d.setUTCDate(d.getUTCDate() + dir);
  else if (period === "week") d.setUTCDate(d.getUTCDate() + 7 * dir);
  else if (period === "month") d.setUTCMonth(d.getUTCMonth() + dir, 1);
  else if (period === "year") d.setUTCFullYear(d.getUTCFullYear() + dir, 0, 1);
  return d.toISOString().slice(0, 10);
}

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(1)}%`);
const fmtDay = (iso: string) => new Date(iso + "T12:00:00Z").toLocaleDateString("en-US",
  { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-US",
  { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: "America/Chicago" }) : "–");

function Change({ cur, prev, rate }: { cur: number | null; prev: number | null; rate?: boolean }) {
  if (cur === null || prev === null || cur === undefined || prev === undefined) return <span style={{ color: "#94a3b8" }}>–</span>;
  const diff = cur - prev;
  const text = rate ? `${diff >= 0 ? "+" : ""}${(diff * 100).toFixed(1)} pts`
    : `${diff >= 0 ? "+" : ""}${diff}${prev ? ` (${diff >= 0 ? "+" : ""}${Math.round((100 * diff) / prev)}%)` : ""}`;
  return <span style={{ color: diff === 0 ? "#64748b" : diff > 0 ? "#15803d" : "#b91c1c" }}>{text}</span>;
}

function Kpi({ title, value, prev, cur, prevVal, rate, sub }: {
  title: string; value: string; prev: string; cur: number | null; prevVal: number | null; rate?: boolean; sub?: string;
}) {
  return (
    <div style={{ ...CARD, padding: "0.7rem 0.85rem" }}>
      <div style={{ color: "#64748b", fontSize: "0.72rem", fontWeight: 700, textTransform: "uppercase" }}>{title}</div>
      <div style={{ fontSize: "1.6rem", fontWeight: 800, lineHeight: 1.2 }}>{value}</div>
      <div style={{ fontSize: "0.74rem" }}><Change cur={cur} prev={prevVal} rate={rate} /> <span style={{ color: "#94a3b8" }}>vs {prev}</span></div>
      {sub && <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

export default function AdmissionsReportClient() {
  const [q, setQ] = useState<AdmissionsQuery>({ period: "week", date: todayCentral() });
  const [data, setData] = useState<AdmissionsReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (query: AdmissionsQuery) => {
    if (query.period === "custom" && (!query.start || !query.end)) return;
    setLoading(true);
    setError(null);
    try {
      setData(await fetchAdmissionsReport(query));
    } catch {
      setError("The report could not be loaded. Try again in a minute.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(q); }, [q, load]);

  const set = (patch: Partial<AdmissionsQuery>) => setQ((old) => ({ ...old, ...patch }));
  const k = data?.kpis;
  const pk = data?.previous_kpis;
  const ap = data?.appointments;
  const prevLabel = data ? `${fmtDay(data.period.previous_start)} – ${fmtDay(data.period.previous_end)}` : "";
  const rangeLabel = data ? (data.period.start === data.period.end ? fmtDay(data.period.start)
    : `${fmtDay(data.period.start)} – ${fmtDay(data.period.end)}`) : "";
  const outbound = useMemo(() => (data?.outcomes ?? []).filter((o) => o.direction === "outbound"), [data]);
  const inbound = useMemo(() => (data?.outcomes ?? []).filter((o) => o.direction === "inbound"), [data]);
  const maxOutcome = Math.max(1, ...outbound.map((o) => o.count));

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
      <style>{`
        @media print {
          .no-print { display: none !important; }
          body { background: #fff !important; }
          @page { size: A4 landscape; margin: 10mm; }
        }
      `}</style>

      {/* ── Controls (not printed) ── */}
      <div className="no-print" style={{ ...CARD, display: "flex", flexWrap: "wrap", gap: "0.5rem", alignItems: "center" }}>
        <div style={{ display: "flex", gap: 2 }}>
          {PERIODS.map((p) => (
            <button key={p.key} type="button" onClick={() => set({ period: p.key })}
              style={{ ...BTN, background: q.period === p.key ? "#1e293b" : "#fff", color: q.period === p.key ? "#fff" : "#1e293b" }}>
              {p.label}
            </button>
          ))}
        </div>
        {q.period === "custom" ? (
          <>
            <input type="date" value={q.start ?? ""} onChange={(e) => set({ start: e.target.value })} style={SELECT} aria-label="Start" />
            <span style={{ fontSize: "0.8rem" }}>to</span>
            <input type="date" value={q.end ?? ""} onChange={(e) => set({ end: e.target.value })} style={SELECT} aria-label="End" />
          </>
        ) : (
          <>
            <button type="button" style={BTN} onClick={() => set({ date: shift(q.date ?? todayCentral(), q.period, -1) })}>‹ Previous</button>
            <input type="date" value={q.date ?? ""} onChange={(e) => set({ date: e.target.value })} style={SELECT} aria-label="Any day in the period" />
            <button type="button" style={BTN} onClick={() => set({ date: shift(q.date ?? todayCentral(), q.period, 1) })}>Next ›</button>
          </>
        )}
        <span style={{ flex: 1 }} />
        <button type="button" style={{ ...BTN, background: "#1e293b", color: "#fff" }} onClick={() => window.print()}>Download PDF</button>
        <a style={BTN} href={admissionsCsvUrl("calls", q)}>Calls CSV</a>
        <a style={BTN} href={admissionsCsvUrl("appointments", q)}>Appointments CSV</a>
        <div style={{ flexBasis: "100%", display: "flex", flexWrap: "wrap", gap: "0.4rem" }}>
          <select style={SELECT} value={q.direction ?? ""} onChange={(e) => set({ direction: e.target.value || undefined })} aria-label="Direction">
            <option value="">All directions</option><option value="outbound">Outbound (placed)</option><option value="inbound">Inbound (received)</option>
          </select>
          <select style={SELECT} value={q.who ?? ""} onChange={(e) => set({ who: e.target.value || undefined })} aria-label="Who called">
            <option value="">AI agent and staff</option><option value="ai">AI voice agent</option><option value="staff">All staff</option>
            {(data?.staff ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <select style={SELECT} value={q.outcome ?? ""} onChange={(e) => set({ outcome: e.target.value || undefined })} aria-label="Outcome">
            <option value="">All outcomes</option>
            {Object.entries(data?.outcome_labels ?? {}).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <select style={SELECT} value={q.caller ?? ""} onChange={(e) => set({ caller: e.target.value || undefined })} aria-label="Caller type">
            <option value="">All callers</option><option value="first">First-time callers</option><option value="returning">Returning callers</option>
          </select>
          <select style={SELECT} value={q.disposition ?? ""} onChange={(e) => set({ disposition: e.target.value || undefined })} aria-label="Comment outcome">
            <option value="">All comment outcomes</option>
            {Object.entries(data?.disposition_labels ?? {}).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <select style={SELECT} value={q.calendar ?? ""} onChange={(e) => set({ calendar: e.target.value || undefined })} aria-label="Calendar">
            <option value="">Admissions calendars</option>
            <option value="all">All calendars</option>
            {(ap?.calendars ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </div>
      </div>

      <div>
        <h1 style={{ margin: 0, fontSize: "1.25rem", fontWeight: 800 }}>Admissions calls & appointments{rangeLabel ? `: ${rangeLabel}` : ""}</h1>
        <p style={NOTE}>Central time. Weeks run Wednesday to Tuesday. Compared with {prevLabel || "the previous period"}.
          {loading ? " Loading…" : ""}</p>
        {error && <p role="alert" style={{ ...NOTE, color: "#b91c1c" }}>{error}</p>}
      </div>

      {data && k && pk && (
        <>
          {/* ── KPI header ── */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "0.6rem" }}>
            <Kpi title="Calls placed" value={String(k.calls_placed)} cur={k.calls_placed} prevVal={pk.calls_placed} prev={String(pk.calls_placed)}
              sub={`${k.calls_placed_per_day ?? 0}/day · AI ${k.ai_calls} · staff ${k.staff_calls}`} />
            <Kpi title="Calls received" value={String(k.calls_received)} cur={k.calls_received} prevVal={pk.calls_received} prev={String(pk.calls_received)}
              sub={`${k.calls_received_per_day ?? 0}/day · missed ${k.inbound_missed}`} />
            <Kpi title="Connect rate" value={pct(k.connect_rate)} cur={k.connect_rate} prevVal={pk.connect_rate} prev={pct(pk.connect_rate)} rate
              sub={`${k.connected} spoke to the lead`} />
            <Kpi title="First-time caller answer rate" value={pct(k.first_time_answer_rate)} cur={k.first_time_answer_rate}
              prevVal={pk.first_time_answer_rate} prev={pct(pk.first_time_answer_rate)} rate
              sub={`${k.first_time_callers} first-time · ${k.first_time_missed} missed`} />
            <Kpi title="Appointments booked" value={ap ? String(ap.kpis.booked.total) : "–"} cur={ap?.kpis.booked.total ?? null}
              prevVal={ap?.previous_kpis.booked.total ?? null} prev={ap ? String(ap.previous_kpis.booked.total) : "–"}
              sub={ap?.kpis.calls_per_booked ? `${ap.kpis.calls_per_booked} calls per booking` : undefined} />
            <Kpi title="Show rate" value={pct(ap?.kpis.show_rate)} cur={ap?.kpis.show_rate ?? null} prevVal={ap?.previous_kpis.show_rate ?? null}
              prev={pct(ap?.previous_kpis.show_rate)} rate sub={ap ? `${ap.kpis.held.showed} showed · ${ap.kpis.held.noshow} no-show` : undefined} />
          </div>
          <div style={{ ...CARD, display: "flex", flexWrap: "wrap", gap: "1.25rem", fontSize: "0.82rem" }}>
            <span>Inbound answer rate (staff): <b>{pct(k.inbound_answer_rate)}</b> <Change cur={k.inbound_answer_rate} prev={pk.inbound_answer_rate} rate /></span>
            <span>Voicemail reach: <b>{pct(k.voicemail_reach)}</b> <Change cur={k.voicemail_reach} prev={pk.voicemail_reach} rate /></span>
            <span>AI share of calls placed: <b>{pct(k.ai_share)}</b></span>
            <span>Failed calls: <b>{k.failed}</b> <Change cur={k.failed} prev={pk.failed} /></span>
            <span>Staff calls with a comment: <b>{data.coverage.comments_linked}</b> of {data.coverage.staff_calls}</span>
          </div>
          {data.appointment_error && <p role="alert" style={{ ...NOTE, color: "#b45309" }}>{data.appointment_error}</p>}

          {/* ── Calls per day ── */}
          <div style={CARD}>
            <h2 style={H2}>Calls per day</h2>
            <div style={{ height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={data.daily.map((d) => ({ ...d, label: d.date.slice(5) }))}>
                  <CartesianGrid stroke="#f1f5f9" vertical={false} />
                  <XAxis dataKey="label" {...axis} />
                  <YAxis {...axis} allowDecimals={false} width={32} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11 }} />
                  <Bar dataKey="outbound_ai" name="Placed by AI agent" stackId="o" fill={COLORS.ai} isAnimationActive={false} />
                  <Bar dataKey="outbound_staff" name="Placed by staff" stackId="o" fill={COLORS.staff} isAnimationActive={false} />
                  <Bar dataKey="inbound" name="Received" fill={COLORS.inbound} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* ── Outcomes ── */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: "0.9rem" }}>
            <div style={CARD}>
              <h2 style={H2}>Outbound call outcomes</h2>
              {outbound.map((o) => (
                <div key={o.outcome} style={{ display: "grid", gridTemplateColumns: "170px 1fr 120px", gap: 8, alignItems: "center", fontSize: "0.8rem", marginBottom: 4 }}>
                  <span title={Object.entries(o.sources).map(([s, n]) => `${n} from ${SOURCE_LABEL[s] ?? s}`).join(", ")}>{o.label}</span>
                  <span style={{ background: "#f1f5f9", borderRadius: 4, height: 12 }}>
                    <span style={{ display: "block", height: 12, borderRadius: 4, width: `${(100 * o.count) / maxOutcome}%`,
                      background: o.outcome === "connected" ? "#16a34a" : o.outcome === "failed" ? COLORS.failed : "#94a3b8" }} />
                  </span>
                  <span><b>{o.count}</b> ({pct(o.pct)}) <Change cur={o.count} prev={o.previous} /></span>
                </div>
              ))}
              <p style={NOTE}>Each call has one outcome: GHL&apos;s own result first (busy, no answer, failed), then the comment the
                staff member wrote after the call (LVM, MBF, voicemail not set up, connected), then Cora&apos;s check of the
                recording for a live person, then (AI calls) Cora&apos;s own record of the call. The AI agent does not record whether it left a message or found the box full,
                so its voicemails show as &quot;type not recorded&quot;. Hover an outcome to see where its counts came from.</p>
            </div>
            <div style={CARD}>
              <h2 style={H2}>Inbound calls</h2>
              {inbound.map((o) => (
                <div key={o.outcome} style={{ fontSize: "0.85rem", marginBottom: 4 }}>
                  {o.label}: <b>{o.count}</b> ({pct(o.pct)}) <Change cur={o.count} prev={o.previous} />
                </div>
              ))}
              <div style={{ fontSize: "0.85rem", marginTop: 6 }}>
                Answered by staff: <b>{k.inbound_answered_by_staff}</b> · by the AI receptionist: <b>{k.inbound_answered - k.inbound_answered_by_staff}</b>
              </div>
              <div style={{ fontSize: "0.85rem", marginTop: 4 }}>
                First-time callers: <b>{k.first_time_callers}</b> · answered {k.first_time_answered} (staff {k.first_time_answered_by_staff}) · missed {k.first_time_missed}
              </div>
              <p style={NOTE}>First-time caller = the first inbound call from that person in Cora&apos;s records (since August 2026).</p>
              <h2 style={{ ...H2, marginTop: "0.9rem" }}>Comment outcomes</h2>
              {data.dispositions.map((d) => (
                <div key={d.disposition} style={{ fontSize: "0.85rem", marginBottom: 3 }}>
                  {d.label}: <b>{d.count}</b> <Change cur={d.count} prev={d.previous} />
                </div>
              ))}
              <p style={NOTE}>Read from the staff comment after each call (for example &quot;not interested&quot;, &quot;call back&quot;,
                &quot;enrolled&quot;). Calls without such words are not counted here.</p>
            </div>
          </div>

          {/* ── By staff ── */}
          <div style={{ ...CARD, overflowX: "auto" }}>
            <h2 style={H2}>Who placed the calls</h2>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760 }}>
              <thead><tr>{["Caller", "Placed", "Received", "Connected", "Connect rate", "LVM", "MBF", "VM not set up", "Voicemail (type not recorded)", "No answer", "Busy", "Failed", "With comment"].map((h) => <th key={h} style={TH}>{h}</th>)}</tr></thead>
              <tbody>
                {data.by_staff.map((r) => (
                  <tr key={r.name}>
                    <td style={TD}>{r.name}</td><td style={TD}>{r.outbound}</td><td style={TD}>{r.inbound}</td><td style={TD}>{r.connected}</td>
                    <td style={TD}>{pct(r.connect_rate)}</td><td style={TD}>{r.lvm}</td><td style={TD}>{r.mbf}</td><td style={TD}>{r.vm_not_setup}</td>
                    <td style={TD}>{r.voicemail}</td><td style={TD}>{r.no_answer}</td><td style={TD}>{r.busy}</td><td style={TD}>{r.failed}</td><td style={TD}>{r.with_comment}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* ── Failed calls ── */}
          <div style={{ ...CARD, overflowX: "auto" }}>
            <h2 style={H2}>Failed calls: {data.failed.count}{data.failed.count ? ` · later reached ${data.failed.recovered} (${pct(data.failed.recovery_rate)})` : ""}</h2>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "1rem", fontSize: "0.82rem", marginBottom: 8 }}>
              {data.failed.by_reason.map((r) => <span key={r.reason}>{r.reason}: <b>{r.count}</b></span>)}
            </div>
            <div style={{ height: 140 }} className="no-print">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={data.daily.map((d) => ({ ...d, label: d.date.slice(5) }))}>
                  <XAxis dataKey="label" {...axis} /><YAxis {...axis} allowDecimals={false} width={28} /><Tooltip />
                  <Bar dataKey="failed" name="Failed calls" fill={COLORS.failed} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            {data.failed.rows.length > 0 && (
              <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 760, marginTop: 6 }}>
                <thead><tr>{["When", "Lead", "Placed by", "Reason", "Later attempts", "Last attempt", "Latest outcome", "Reached later"].map((h) => <th key={h} style={TH}>{h}</th>)}</tr></thead>
                <tbody>
                  {data.failed.rows.slice(0, MAX_ROWS).map((r, i) => (
                    <tr key={i}>
                      <td style={TD}>{fmtTime(r.time)}</td><td style={TD}>{r.lead_name || "–"}</td><td style={TD}>{r.who}</td>
                      <td style={TD}>{r.reason}</td><td style={TD}>{r.later_attempts}</td><td style={TD}>{fmtTime(r.last_attempt)}</td>
                      <td style={TD}>{r.latest_outcome ?? "–"}</td><td style={TD}>{r.recovered ? "Yes" : "No"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <p style={NOTE}>GHL records only that a call failed, not why. A reason shows when the staff comment says it
              (disconnected, wrong number, blocked, do-not-call); otherwise &quot;Not recorded by GHL&quot;.</p>
          </div>

          {/* ── Appointments ── */}
          {ap && (
            <div style={{ ...CARD, overflowX: "auto" }}>
              <h2 style={H2}>Appointments ({ap.scope})</h2>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: "0.8rem", fontSize: "0.85rem" }}>
                <div>
                  <b>Booked in this period: {ap.kpis.booked.total}</b> <Change cur={ap.kpis.booked.total} prev={ap.previous_kpis.booked.total} />
                  <div style={{ color: "#64748b", fontSize: "0.78rem" }}>Created in the period, whatever the appointment date.</div>
                  <div>Future appointments: <b>{ap.kpis.future.length}</b></div>
                </div>
                <div>
                  <b>Held in this period: {ap.kpis.held.total}</b>
                  <div>Showed <b>{ap.kpis.held.showed}</b> · No-show <b>{ap.kpis.held.noshow}</b> · Confirmed <b>{ap.kpis.held.confirmed}</b>
                    {" "}· Scheduled <b>{ap.kpis.held.new}</b> · Cancelled <b>{ap.kpis.held.cancelled}</b>{ap.kpis.held.invalid ? <> · Invalid <b>{ap.kpis.held.invalid}</b></> : null}</div>
                  <div>Show rate: <b>{pct(ap.kpis.show_rate)}</b> <Change cur={ap.kpis.show_rate} prev={ap.previous_kpis.show_rate} rate /></div>
                </div>
                {ap.kpis.future.length > 0 && (
                  <div>
                    <b>Upcoming (booked this period)</b>
                    {ap.kpis.future.slice(0, 12).map((f, i) => <div key={i} style={{ fontSize: "0.78rem" }}>{fmtTime(f.start)} · {f.title} · {f.advisor}</div>)}
                  </div>
                )}
              </div>
              <p style={NOTE}>{ap.kpis.rescheduled_note}{ap.updates_not_loaded ? ` Advisor updates were loaded for the 40 most recent appointments; choose a shorter period to see the other ${ap.updates_not_loaded}.` : ""}</p>
              <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 860, marginTop: 6 }}>
                <thead><tr>{["Lead", "Booked", "Appointment", "Advisor", "Calendar", "Status", "Advisor update"].map((h) => <th key={h} style={TH}>{h}</th>)}</tr></thead>
                <tbody>
                  {ap.rows.slice(0, MAX_ROWS).map((r, i) => (
                    <tr key={i}>
                      <td style={TD}>{r.lead}</td><td style={TD}>{r.date_booked}</td>
                      <td style={{ ...TD, whiteSpace: "nowrap" }}>{r.weekday.slice(0, 3)} {r.appointment_date} {r.time}</td>
                      <td style={TD}>{r.advisor}</td><td style={TD}>{r.calendar}</td><td style={TD}>{r.status}</td>
                      <td style={TD}>{r.update || <span style={{ color: "#94a3b8" }}>{r.update_source || "none written"}</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* ── Call detail ── */}
          <div style={{ ...CARD, overflowX: "auto" }}>
            <h2 style={H2}>Calls ({data.calls.length}){data.calls.length > MAX_ROWS ? `: first ${MAX_ROWS} shown, download the CSV for all` : ""}</h2>
            <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 900 }}>
              <thead><tr>{["Date", "Time", "Lead", "Direction", "Who", "Outcome", "From", "Comment"].map((h) => <th key={h} style={TH}>{h}</th>)}</tr></thead>
              <tbody>
                {data.calls.slice(0, MAX_ROWS).map((c, i) => (
                  <tr key={i}>
                    <td style={{ ...TD, whiteSpace: "nowrap" }}>{c.date}</td><td style={TD}>{c.time}</td><td style={TD}>{c.lead_name || "–"}</td>
                    <td style={TD}>{c.direction}{c.first_time_caller ? " (first-time)" : ""}</td><td style={TD}>{c.who || "–"}</td>
                    <td style={TD}>{c.outcome_label}{c.failure_reason ? `: ${c.failure_reason}` : ""}</td>
                    <td style={{ ...TD, color: "#64748b" }}>{SOURCE_LABEL[c.outcome_source] ?? c.outcome_source}</td>
                    <td style={TD}>{c.comment || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p style={NOTE}>Not included yet: lead source (Enterprise vs direct), because Enterprise sign-ups have not been reaching
            GHL since about December 6; and the Explorer / enrollment figures (phase 2).</p>
        </>
      )}
    </div>
  );
}
