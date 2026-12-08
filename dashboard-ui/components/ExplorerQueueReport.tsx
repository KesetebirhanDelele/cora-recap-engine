"use client";

import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { ExplorerQueueHealth, ExplorerQueueReport as Report } from "@/types";

// Plain-language names for why someone came off the list (spec/49 exit reasons).
const EXIT_LABEL: Record<string, string> = {
  connected_call: "Reached by staff",
  left_feed: "Left Ali's ranking (enrolled or dropped from it)",
  not_interested: "Not interested",
  enrolled: "Enrolled",
  wrong_number: "Wrong number",
};
const AGE_LABEL: Record<string, string> = {
  under_7d: "Under 7 days", "7_14d": "7–14 days", "14_28d": "14–28 days", over_28d: "Over 28 days",
};
const AGE_ORDER = ["under_7d", "7_14d", "14_28d", "over_28d"] as const;

const card = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 8, padding: "1rem 1.25rem", boxShadow: "0 1px 3px rgba(0,0,0,0.04)" };
const h2 = { fontSize: "0.95rem", fontWeight: 700, color: "#1e293b", margin: "0 0 0.75rem" } as const;
const th = { padding: "0.45rem 0.75rem", textAlign: "left" as const, color: "#64748b", fontWeight: 600 };
const td = { padding: "0.45rem 0.75rem", borderTop: "1px solid #f1f5f9" };

function Tile({ label, value, hint }: { label: string; value: number | string; hint?: string }) {
  return (
    <div style={{ ...card, flex: 1 }}>
      <div style={{ fontSize: "1.6rem", fontWeight: 800, color: "#0f172a", letterSpacing: "-0.02em" }}>{value}</div>
      <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 2 }}>{label}</div>
      {hint && <div style={{ fontSize: "0.7rem", color: "#94a3b8", marginTop: 2 }}>{hint}</div>}
    </div>
  );
}

function ct(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-US", { timeZone: "America/Chicago", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) + " CT";
}

function CountTable({ title, rows }: { title: string; rows: [string, number][] }) {
  return (
    <table style={{ width: "100%", fontSize: "0.82rem", borderCollapse: "collapse" }}>
      <thead><tr><th style={th}>{title}</th><th style={{ ...th, textAlign: "right" }}>People</th></tr></thead>
      <tbody>
        {rows.length === 0
          ? <tr><td style={{ ...td, color: "#94a3b8" }} colSpan={2}>None</td></tr>
          : rows.map(([k, n]) => <tr key={k}><td style={td}>{k}</td><td style={{ ...td, textAlign: "right" }}>{n}</td></tr>)}
      </tbody>
    </table>
  );
}

export default function ExplorerQueueReport({
  report, health, jobLine, lastRunAt, stale,
}: { report: Report; health?: ExplorerQueueHealth; jobLine: string; lastRunAt: string | null; stale: boolean }) {
  const w = report.week;
  const exitKeys = Array.from(new Set([...Object.keys(report.exits.all_time), ...Object.keys(report.exits.week)]))
    .sort((a, b) => (report.exits.all_time[b] ?? 0) - (report.exits.all_time[a] ?? 0));
  const na = report.not_added;
  const sorted = (m: Record<string, number>) => Object.entries(m).sort((a, b) => b[1] - a[1]);

  return (
    <div style={{ marginBottom: "1.75rem" }}>
      {/* 1. Headline: the last 7 days */}
      <div style={{ display: "flex", gap: "0.75rem", marginBottom: "0.5rem" }}>
        <Tile label="On the list now" value={w.on_list} hint={`${report.waiting.never_called} never called`} />
        <Tile label="Added (last 7 days)" value={w.added} />
        <Tile label="Came off (last 7 days)" value={w.left} />
        <Tile label="Staff calls (last 7 days)" value={w.staff_calls} hint="to people while on the list" />
        <Tile label="Reached (last 7 days)" value={w.reached} hint="a live person answered" />
      </div>
      <p style={{ fontSize: "0.75rem", color: "#94a3b8", margin: "0 0 1rem" }}>
        Since {report.all_time.first_listed ? new Date(report.all_time.first_listed).toLocaleDateString("en-US", { timeZone: "America/Chicago", month: "short", day: "numeric" }) : "—"}:{" "}
        {report.all_time.ever_listed} people put on the list, {report.all_time.left} came off.
      </p>

      {/* 2. Is it running */}
      <div style={{ ...card, marginBottom: "1.25rem", fontSize: "0.82rem", color: "#374151", display: "flex", flexWrap: "wrap", gap: "0.4rem 1.5rem" }}>
        <span>Job switch: <strong>{jobLine}</strong></span>
        <span style={{ color: stale ? "#dc2626" : undefined }}>Last nightly run: <strong>{ct(lastRunAt)}</strong>{stale && " — none in 36 hours, check the worker"}</span>
        <span>Next run: <strong>{ct(health?.next_run_at ?? null)}</strong></span>
        <span>Last send to Ali: <strong>{ct(health?.last_push_success_at ?? null)}</strong></span>
        <span style={{ color: (health?.open_exceptions ?? 0) > 0 ? "#dc2626" : undefined }}>Open errors: <strong>{health?.open_exceptions ?? 0}</strong></span>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "1rem", marginBottom: "1.25rem" }}>
        {/* 3. Who is waiting */}
        <div style={card}>
          <h2 style={h2}>Who is waiting</h2>
          <table style={{ width: "100%", fontSize: "0.82rem", borderCollapse: "collapse", marginBottom: "0.75rem" }}>
            <thead><tr><th style={th}>Time on the list</th><th style={{ ...th, textAlign: "right" }}>On the list</th><th style={{ ...th, textAlign: "right" }}>Never called</th></tr></thead>
            <tbody>
              {AGE_ORDER.map((k) => (
                <tr key={k}>
                  <td style={td}>{AGE_LABEL[k]}</td>
                  <td style={{ ...td, textAlign: "right" }}>{report.waiting.by_age[k].on_list}</td>
                  <td style={{ ...td, textAlign: "right", color: report.waiting.by_age[k].never_called > 0 && k !== "under_7d" ? "#b45309" : undefined }}>{report.waiting.by_age[k].never_called}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "0.75rem" }}>
            <CountTable title="Stage" rows={sorted(report.waiting.by_stage).map(([k, n]) => [k.replace(/-/g, " "), n])} />
            <CountTable title="Score band" rows={sorted(report.waiting.by_band)} />
          </div>
          <p style={{ fontSize: "0.75rem", color: "#64748b", margin: "0.6rem 0 0" }}>On callback hold: {report.waiting.callback_hold}</p>
        </div>

        {/* 4. Why people came off */}
        <div style={card}>
          <h2 style={h2}>Why people came off the list</h2>
          <table style={{ width: "100%", fontSize: "0.82rem", borderCollapse: "collapse" }}>
            <thead><tr><th style={th}>Reason</th><th style={{ ...th, textAlign: "right" }}>Last 7 days</th><th style={{ ...th, textAlign: "right" }}>All time</th></tr></thead>
            <tbody>
              {exitKeys.length === 0
                ? <tr><td style={{ ...td, color: "#94a3b8" }} colSpan={3}>Nobody has come off the list yet.</td></tr>
                : exitKeys.map((k) => (
                  <tr key={k}>
                    <td style={td}>{EXIT_LABEL[k] ?? k.replace(/_/g, " ")}</td>
                    <td style={{ ...td, textAlign: "right" }}>{report.exits.week[k] ?? 0}</td>
                    <td style={{ ...td, textAlign: "right" }}>{report.exits.all_time[k] ?? 0}</td>
                  </tr>
                ))}
            </tbody>
          </table>

          {/* 6. Not added, latest run */}
          {na && (
            <>
              <h2 style={{ ...h2, margin: "1.1rem 0 0.5rem" }}>Not added from Ali&apos;s ranking (last run)</h2>
              <p style={{ fontSize: "0.8rem", color: "#374151", margin: 0 }}>
                {na.in_ranking} in the ranking. Not added: AI Campaign = Yes {na.ai_campaign_yes} · no GHL contact {na.no_ghl_contact} · other GHL sub-account {na.other_subaccount}
                {na.failed > 0 && <span style={{ color: "#dc2626" }}> · failed {na.failed}</span>}
              </p>
            </>
          )}
        </div>
      </div>

      {/* 5. Trend */}
      <div style={card}>
        <h2 style={h2}>Last 14 days</h2>
        <div style={{ width: "100%", height: 240 }}>
          <ResponsiveContainer>
            <ComposedChart data={report.trend.map((d) => ({ ...d, label: d.day.slice(5) }))} margin={{ top: 5, right: 10, left: -10, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
              <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64748b" }} />
              <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: "#64748b" }} />
              <Tooltip />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Bar dataKey="added" name="Added" fill="#2563eb" barSize={10} />
              <Bar dataKey="left" name="Came off" fill="#f59e0b" barSize={10} />
              <Line dataKey="on_list" name="On the list (end of day)" stroke="#0f172a" strokeWidth={2} dot={false} />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  );
}
