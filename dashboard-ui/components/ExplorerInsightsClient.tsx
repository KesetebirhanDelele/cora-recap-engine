"use client";

/**
 * Explorer conversation insights (spec/60). What Explorers say on calls: reach, why calls were not conversations,
 * final intent, questions / priorities / objections / blockers with their own words, Open House and the change after
 * attending, AI reading vs staff tags, and the engagement playbook (suggestions only; nothing is sent from here).
 * "Download PDF" prints the page; the CSV buttons download the rows behind it (no transcripts, no phone numbers).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import {
  explorerInsightsCsvUrl,
  fetchExplorerInsights,
  type ExplorerInsights,
  type ExplorerInsightsQuery,
  type ExplorerIntent,
  type ExplorerPerson,
  type ExplorerTheme,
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
const axis = { tick: { fontSize: 10, fill: "#94a3b8" }, tickLine: false, axisLine: false } as const;
const MAX_ROWS = 300;

const INTENTS: ExplorerIntent[] = ["interested", "interested_not_now", "not_interested", "unknown"];
const INTENT_LABEL: Record<ExplorerIntent, string> = {
  interested: "Interested", interested_not_now: "Interested, not now", not_interested: "Not interested", unknown: "Unclear",
};
const INTENT_COLOR: Record<ExplorerIntent, string> = {
  interested: "#16a34a", interested_not_now: "#f59e0b", not_interested: "#dc2626", unknown: "#94a3b8",
};
const LABEL: Record<string, string> = {
  cost_payment: "Cost and payment", time_schedule: "Time and schedule", job_outcomes: "Job outcomes",
  course_content: "Course content", background_needed: "Background needed", certificate: "Certificate",
  start_date: "Start date", other: "Other", cost: "Cost", time: "Time", job: "Getting a job", speed: "Speed",
  flexibility: "Flexibility", credential: "Credential", too_expensive: "Too expensive", no_time: "No time",
  unsure_value: "Unsure of value", bad_timing: "Bad timing", money: "Money", time_commitment: "Time commitment",
  school: "School", job_search: "Job search", health_personal: "Health / personal", later_period: "A later date",
  attended: "Attended", signed_up_missed: "Signed up, missed it", signed_up: "Signed up (upcoming)",
  invited_declined: "Invited, declined", not_mentioned: "Not mentioned",
};
const lbl = (k: string) => LABEL[k] ?? k.replace(/_/g, " ");
const intentLbl = (k: ExplorerIntent | null) => (k ? INTENT_LABEL[k] : "–");
const fmtDay = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString("en-US",
  { month: "short", day: "numeric", year: "numeric", timeZone: "America/Chicago" }) : "–");
const pct = (n: number, d: number) => (d ? `${Math.round((100 * n) / d)}%` : "–");

function Kpi({ title, value, sub }: { title: string; value: string | number; sub?: string }) {
  return (
    <div style={{ ...CARD, padding: "0.7rem 0.85rem" }}>
      <div style={{ color: "#64748b", fontSize: "0.72rem", fontWeight: 700, textTransform: "uppercase" }}>{title}</div>
      <div style={{ fontSize: "1.5rem", fontWeight: 800, color: "#0f172a" }}>{value}</div>
      {sub && <div style={{ fontSize: "0.72rem", color: "#64748b" }}>{sub}</div>}
    </div>
  );
}

function BarList({ items, total, color = "#6366f1" }: {
  items: { key: string; label: string; count: number; examples?: string[] }[]; total: number; color?: string;
}) {
  if (!items.length) return <p style={NOTE}>Nothing recorded for this selection.</p>;
  const max = Math.max(...items.map((i) => i.count), 1);
  return (
    <div style={{ display: "grid", gap: "0.45rem" }}>
      {items.map((i) => (
        <div key={i.key}>
          <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.78rem", color: "#1e293b" }}>
            <span>{i.label}</span><span style={{ color: "#64748b" }}>{i.count} · {pct(i.count, total)}</span>
          </div>
          <div style={{ background: "#f1f5f9", borderRadius: 4, height: 8 }}>
            <div style={{ width: `${(100 * i.count) / max}%`, background: color, height: 8, borderRadius: 4 }} />
          </div>
          {i.examples && i.examples.length > 0 && (
            <div style={{ fontSize: "0.72rem", color: "#475569", fontStyle: "italic", marginTop: 2 }}>
              {i.examples.map((e) => `“${e}”`).join("  ·  ")}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function themeItems(t: ExplorerTheme[]) {
  return t.map((x) => ({ key: x.key, label: lbl(x.key), count: x.count, examples: x.examples }));
}

export default function ExplorerInsightsClient() {
  const [q, setQ] = useState<ExplorerInsightsQuery>({});
  const [data, setData] = useState<ExplorerInsights | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [group, setGroup] = useState<string>("");

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await fetchExplorerInsights(q));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [q]);
  useEffect(() => { void load(); }, [load]);

  const stages = useMemo(() => Array.from(new Set((data?.people ?? []).map((p) => p.stage).filter(Boolean))).sort() as string[],
    [data]);
  const people = useMemo(() => (data?.people ?? []).filter((p) => !group || p.group === group), [data, group]);
  const set = (k: keyof ExplorerInsightsQuery, v: string) => setQ((o) => ({ ...o, [k]: v || undefined }));

  return (
    <div style={{ display: "grid", gap: "0.9rem" }}>
      <style>{"@media print { .no-print { display: none !important; } }"}</style>

      <div className="no-print" style={{ ...CARD, display: "flex", flexWrap: "wrap", gap: "0.5rem", alignItems: "center" }}>
        <label style={{ fontSize: "0.8rem" }}>From <input type="date" style={SELECT} value={q.start ?? ""}
          onChange={(e) => set("start", e.target.value)} /></label>
        <label style={{ fontSize: "0.8rem" }}>To <input type="date" style={SELECT} value={q.end ?? ""}
          onChange={(e) => set("end", e.target.value)} /></label>
        <select style={SELECT} value={q.caller ?? ""} onChange={(e) => set("caller", e.target.value)}>
          <option value="">Staff and AI calls</option><option value="staff">Staff calls</option><option value="ai">AI agent calls</option>
        </select>
        <select style={SELECT} value={q.direction ?? ""} onChange={(e) => set("direction", e.target.value)}>
          <option value="">Outbound and inbound</option><option value="outbound">We called them</option>
          <option value="inbound">They called us</option>
        </select>
        <select style={SELECT} value={q.stage ?? ""} onChange={(e) => set("stage", e.target.value)}>
          <option value="">All stages</option><option value="none">No stage tag</option>
          {stages.map((s) => <option key={s} value={s}>{s.replace("ent-stage-", "")}</option>)}
        </select>
        <span style={{ flex: 1 }} />
        <button type="button" style={{ ...BTN, background: "#1e293b", color: "#fff" }} onClick={() => window.print()}>Download PDF</button>
        <a style={BTN} href={explorerInsightsCsvUrl("people", q)}>People CSV</a>
        <a style={BTN} href={explorerInsightsCsvUrl("calls", q)}>Calls CSV</a>
      </div>

      {error && <div style={{ ...CARD, borderColor: "#fecaca", color: "#b91c1c" }}>{error}</div>}
      {loading && !data && <div style={CARD}>Loading…</div>}

      {data && (
        <>
          <p style={{ ...NOTE, margin: 0 }}>
            {fmtDay(data.range.start)} to {fmtDay(data.range.end)} · {data.meta.explorers.toLocaleString()} Explorers in GHL ·
            last read {fmtDay(data.meta.last_analysed)}. The AI copies what each Explorer said; fixed rules turn that into
            the intent. Checked by hand at 85% agreement: read the quotes before acting on one person.
          </p>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "0.6rem" }}>
            <Kpi title="Calls" value={data.funnel.calls.toLocaleString()}
              sub={`${data.funnel.by_direction.inbound ?? 0} inbound · ${data.funnel.by_caller.ai ?? 0} by AI`} />
            <Kpi title="Picked up" value={data.funnel.reached.toLocaleString()} sub={pct(data.funnel.reached, data.funnel.calls) + " of calls"} />
            <Kpi title="Real conversations" value={data.funnel.conversations} sub={pct(data.funnel.conversations, data.funnel.calls) + " of calls"} />
            <Kpi title="People called" value={data.funnel.people_called} />
            <Kpi title="People we talked to" value={data.funnel.people_talked} sub={pct(data.funnel.people_talked, data.funnel.people_called) + " of people called"} />
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: "0.9rem" }}>
            <div style={CARD}>
              <h2 style={H2}>Final intent, per person</h2>
              <BarList total={data.funnel.people_talked} items={INTENTS.map((k) => ({ key: k, label: INTENT_LABEL[k],
                count: data.intent_by_person[k] ?? 0 }))} color="#0ea5e9" />
              <p style={NOTE}>Each person counted once, by their latest real conversation.</p>
            </div>
            <div style={CARD}>
              <h2 style={H2}>Why calls were not a conversation</h2>
              <BarList total={data.funnel.calls - data.funnel.conversations}
                items={data.no_conversation.map((r) => ({ key: r.reason, label: r.label, count: r.count }))} color="#94a3b8" />
            </div>
          </div>

          <div style={CARD}>
            <h2 style={H2}>Conversations by month and intent</h2>
            <div style={{ height: 220 }}>
              <ResponsiveContainer>
                <BarChart data={data.intent_by_month}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" vertical={false} />
                  <XAxis dataKey="month" {...axis} />
                  <YAxis allowDecimals={false} {...axis} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 11 }} />
                  {INTENTS.map((k) => <Bar key={k} dataKey={k} name={INTENT_LABEL[k]} stackId="a" fill={INTENT_COLOR[k]} />)}
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div style={CARD}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.5rem" }}>
              <h2 style={{ ...H2, margin: 0 }}>What they ask, care about and object to</h2>
              <select className="no-print" style={SELECT} value={q.intent ?? ""} onChange={(e) => set("intent", e.target.value)}>
                <option value="">Everyone</option>
                {INTENTS.map((k) => <option key={k} value={k}>{INTENT_LABEL[k]}</option>)}
              </select>
              <span style={{ fontSize: "0.75rem", color: "#64748b" }}>{data.themes_scope.conversations} conversations</span>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: "1rem" }}>
              <div><h3 style={{ ...H2, fontSize: "0.85rem" }}>Questions</h3>
                <BarList total={data.themes_scope.conversations} items={themeItems(data.questions)} /></div>
              <div><h3 style={{ ...H2, fontSize: "0.85rem" }}>Priorities</h3>
                <BarList total={data.themes_scope.conversations} items={themeItems(data.priorities)} color="#16a34a" /></div>
              <div><h3 style={{ ...H2, fontSize: "0.85rem" }}>Objections</h3>
                <BarList total={data.themes_scope.conversations} items={themeItems(data.objections)} color="#dc2626" /></div>
              <div><h3 style={{ ...H2, fontSize: "0.85rem" }}>What holds them back (in their words)</h3>
                <BarList total={data.themes_scope.conversations}
                  items={data.blockers.map((b) => ({ key: b.key, label: lbl(b.key), count: b.count }))} color="#f59e0b" />
                <p style={NOTE}>{data.callbacks} conversations ended with a call-back request.</p>
                <p style={NOTE}>{data.discontinued_asks.conversations} conversations asked for a course Colaberry no longer
                  offers{data.discontinued_asks.examples.length ? `: ${data.discontinued_asks.examples.join(", ")}` : ""}.</p></div>
            </div>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: "0.9rem" }}>
            <div style={CARD}>
              <h2 style={H2}>Open House</h2>
              <BarList total={data.funnel.people_talked} color="#8b5cf6"
                items={Object.entries(data.open_house).filter(([k]) => k !== "not_mentioned")
                  .map(([k, n]) => ({ key: k, label: lbl(k), count: n }))} />
              <p style={NOTE}>From what was said on calls; GHL does not record attendance. People whose calls never
                mentioned an Open House: {data.open_house.not_mentioned ?? 0}.</p>
            </div>
            <div style={CARD}>
              <h2 style={H2}>Change after attending an Open House</h2>
              {data.change_after_open_house.length === 0 ? <p style={NOTE}>No one yet with a conversation both before and after attending.</p> : (
                <table style={{ width: "100%", borderCollapse: "collapse" }}><thead><tr>
                  <th style={TH}>Person</th><th style={TH}>Before</th><th style={TH}>After</th></tr></thead>
                  <tbody>{data.change_after_open_house.map((p) => (
                    <tr key={p.ghl_contact_id}><td style={TD}><PersonLink p={p} /></td>
                      <td style={TD}>{intentLbl(p.change_after_open_house!.before)}</td>
                      <td style={TD}>{intentLbl(p.change_after_open_house!.after)}</td></tr>))}</tbody></table>
              )}
            </div>
          </div>

          <div style={CARD}>
            <h2 style={H2}>Suggested next step per group</h2>
            <table style={{ width: "100%", borderCollapse: "collapse" }}>
              <thead><tr><th style={TH}>Group</th><th style={TH}>People</th><th style={TH}>Suggested action</th>
                <th style={TH}>When</th><th style={TH}>Who</th></tr></thead>
              <tbody>{data.playbook.map((g) => (
                <tr key={g.group} style={{ cursor: "pointer", background: group === g.group ? "#eef2ff" : undefined }}
                  onClick={() => setGroup(group === g.group ? "" : g.group)}>
                  <td style={{ ...TD, fontWeight: 600 }}>{g.label}</td><td style={TD}>{g.people}</td>
                  <td style={TD}>{g.action}</td><td style={TD}>{g.when}</td><td style={TD}>{g.owner}</td></tr>))}</tbody>
            </table>
            <p style={NOTE}>Suggestions only: nothing is sent or tagged from this page. A stop request, a stop tag or
              do-not-disturb always puts the person in “Asked us to stop”. Click a group to list its people.</p>
          </div>

          <div style={CARD}>
            <h2 style={H2}>People{group ? `: ${data.playbook.find((g) => g.group === group)?.label}` : ""} ({people.length})</h2>
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead><tr><th style={TH}>Person</th><th style={TH}>Last conversation</th><th style={TH}>Intent</th>
                  <th style={TH}>Blocker</th><th style={TH}>Open House</th><th style={TH}>Next step</th>
                  <th style={TH}>Staff tags</th><th style={TH}>Their words</th></tr></thead>
                <tbody>{people.slice(0, MAX_ROWS).map((p) => (
                  <tr key={p.ghl_contact_id}>
                    <td style={TD}><PersonLink p={p} /><div style={{ color: "#94a3b8" }}>{p.calls} calls · {p.conversations} talks</div></td>
                    <td style={TD}>{fmtDay(p.last_conversation)}</td>
                    <td style={{ ...TD, color: p.intent ? INTENT_COLOR[p.intent] : "#94a3b8", fontWeight: 600 }}>{intentLbl(p.intent)}</td>
                    <td style={TD}>{p.blocker ? lbl(p.blocker) : "–"}{p.blocker_when ? ` (${p.blocker_when})` : ""}</td>
                    <td style={TD}>{p.open_house === "not_mentioned" ? "–" : lbl(p.open_house)}</td>
                    <td style={TD}>{p.action}{p.callback_when ? ` · asked: ${p.callback_when}` : ""}</td>
                    <td style={TD}>{p.staff_tags.join(", ") || "–"}{p.disagreement &&
                      <div style={{ color: "#b45309" }}>differs: {p.disagreement}</div>}</td>
                    <td style={{ ...TD, fontStyle: "italic", color: "#475569", maxWidth: 320 }}>{p.quote ? `“${p.quote}”` : ""}</td>
                  </tr>))}</tbody>
              </table>
            </div>
            {people.length > MAX_ROWS && <p style={NOTE}>Showing {MAX_ROWS} of {people.length}. The People CSV has everyone.</p>}
          </div>

          <div style={CARD}>
            <h2 style={H2}>AI reading vs staff tags ({data.disagreements.length})</h2>
            <p style={{ ...NOTE, marginTop: 0 }}>People whose words point one way and whose GHL tag points the other.
              Worth a look before anyone acts on the tag.</p>
            {data.disagreements.length > 0 && (
              <table style={{ width: "100%", borderCollapse: "collapse" }}><thead><tr>
                <th style={TH}>Person</th><th style={TH}>Difference</th><th style={TH}>Their words</th></tr></thead>
                <tbody>{data.disagreements.slice(0, MAX_ROWS).map((p) => (
                  <tr key={p.ghl_contact_id}><td style={TD}><PersonLink p={p} /></td><td style={TD}>{p.disagreement}</td>
                    <td style={{ ...TD, fontStyle: "italic" }}>{p.quote ? `“${p.quote}”` : ""}</td></tr>))}</tbody></table>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function PersonLink({ p }: { p: ExplorerPerson }) {
  const name = p.name || "(no name)";
  return p.link ? <a href={p.link} target="_blank" rel="noreferrer" style={{ color: "#1d4ed8" }}>{name}</a> : <span>{name}</span>;
}
