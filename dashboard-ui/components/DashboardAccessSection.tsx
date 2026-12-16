"use client";

/**
 * Settings > Dashboard access (spec/58). Operators add the people allowed to sign in (by email), set each person's
 * role and remove access. People sign in with a one-time link emailed to that address; nobody gets a password.
 */
import { useCallback, useEffect, useState } from "react";
import {
  addDashboardPerson,
  apiErrorMessage,
  fetchDashboardPeople,
  removeDashboardPerson,
  setDashboardPersonRole,
  type DashboardPerson,
} from "@/lib/api";
import { useMe } from "@/lib/useMe";

const CARD: React.CSSProperties = {
  background: "#fff", border: "1px solid #e2e8f0", borderRadius: 8, padding: "1.25rem 1.25rem 1rem",
  display: "flex", flexDirection: "column", gap: "0.875rem",
};
const INPUT: React.CSSProperties = {
  border: "1px solid #e2e8f0", borderRadius: 6, padding: "0.4rem 0.65rem", fontSize: "0.875rem",
  color: "#1e293b", background: "#fff", boxSizing: "border-box",
};
const BTN: React.CSSProperties = {
  padding: "0.4rem 0.9rem", borderRadius: 6, border: "1px solid #1e293b", background: "#1e293b", color: "#fff",
  fontSize: "0.82rem", fontWeight: 600, cursor: "pointer",
};
const TH: React.CSSProperties = {
  padding: "0.45rem 0.6rem", background: "#f8fafc", borderBottom: "2px solid #e2e8f0", fontSize: "0.72rem",
  fontWeight: 700, color: "#64748b", textTransform: "uppercase", letterSpacing: "0.06em", textAlign: "left",
};
const TD: React.CSSProperties = { padding: "0.45rem 0.6rem", fontSize: "0.82rem", color: "#1e293b", borderBottom: "1px solid #f1f5f9" };

function fmt(ts: string | null): string {
  if (!ts) return "never";
  const d = new Date(ts.endsWith("Z") || ts.includes("+") ? ts : ts + "Z");
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

export default function DashboardAccessSection() {
  const me = useMe();
  const [people, setPeople] = useState<DashboardPerson[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<"viewer" | "operator">("viewer");
  const [showRemoved, setShowRemoved] = useState(false);

  const load = useCallback(async () => {
    try {
      setPeople((await fetchDashboardPeople()).users);
      setError(null);
    } catch (e) {
      setError(apiErrorMessage(e, "Could not load the access list."));
    }
  }, []);

  useEffect(() => {
    if (me?.role === "operator") void load();
  }, [me, load]);

  if (me && me.role !== "operator") return null;

  async function run(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setNote(null);
    setError(null);
    try {
      await action();
      setNote(done);
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, "That did not work. Try again."));
    } finally {
      setBusy(false);
    }
  }

  async function onAdd(e: React.FormEvent) {
    e.preventDefault();
    const em = email.trim();
    await run(async () => {
      await addDashboardPerson(em, name.trim(), role);
      setEmail("");
      setName("");
      setRole("viewer");
    }, `${em} can now sign in. Tell them to open the dashboard and enter that email.`);
  }

  const shown = (people ?? []).filter((p) => p.active || showRemoved);
  const removedCount = (people ?? []).filter((p) => !p.active).length;

  return (
    <div style={CARD}>
      <div>
        <p style={{ fontSize: "0.92rem", fontWeight: 700, color: "#1e293b", margin: 0 }}>Dashboard access</p>
        <p style={{ fontSize: "0.78rem", color: "#64748b", margin: "0.15rem 0 0", lineHeight: 1.5 }}>
          People on this list sign in with a one-time link emailed to their address. <b>Viewer</b>: the Analytics
          pages only, no buttons that change anything. <b>Operator</b>: everything, including this list. Removing
          someone signs them out at once.
        </p>
      </div>

      <form onSubmit={onAdd} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
        <input type="email" required placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)}
          style={{ ...INPUT, flex: "2 1 220px" }} aria-label="Email" />
        <input type="text" required maxLength={80} placeholder="Name" value={name} onChange={(e) => setName(e.target.value)}
          style={{ ...INPUT, flex: "1 1 140px" }} aria-label="Name" />
        <select value={role} onChange={(e) => setRole(e.target.value as "viewer" | "operator")} style={INPUT} aria-label="Role">
          <option value="viewer">Viewer (read-only)</option>
          <option value="operator">Operator (full)</option>
        </select>
        <button type="submit" disabled={busy} style={{ ...BTN, opacity: busy ? 0.6 : 1 }}>Add person</button>
      </form>

      {note && <p style={{ margin: 0, fontSize: "0.8rem", color: "#15803d" }}>{note}</p>}
      {error && <p role="alert" style={{ margin: 0, fontSize: "0.8rem", color: "#b91c1c" }}>{error}</p>}

      {people === null ? (
        !error && <p style={{ margin: 0, fontSize: "0.8rem", color: "#94a3b8" }}>Loading…</p>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 560 }}>
            <thead>
              <tr>
                {["Name", "Email", "Role", "Last seen", "Added by", ""].map((h) => <th key={h} style={TH}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {shown.length === 0 && (
                <tr><td style={{ ...TD, color: "#94a3b8" }} colSpan={6}>Nobody yet.</td></tr>
              )}
              {shown.map((p) => {
                const isMe = !!me?.email && me.email === p.email;
                return (
                  <tr key={p.id} style={{ opacity: p.active ? 1 : 0.55 }}>
                    <td style={TD}>{p.name}</td>
                    <td style={{ ...TD, fontFamily: "monospace", fontSize: "0.78rem" }}>{p.email}</td>
                    <td style={TD}>
                      {p.active ? (
                        <select value={p.role} disabled={busy || isMe} style={{ ...INPUT, padding: "0.2rem 0.4rem" }}
                          aria-label={`Role for ${p.name}`}
                          onChange={(e) => run(() => setDashboardPersonRole(p.id, e.target.value), `${p.name} is now ${e.target.value === "operator" ? "an operator" : "a viewer"}.`)}>
                          <option value="viewer">Viewer</option>
                          <option value="operator">Operator</option>
                        </select>
                      ) : (
                        `Removed ${fmt(p.removed_at)}`
                      )}
                    </td>
                    <td style={{ ...TD, whiteSpace: "nowrap" }}>{fmt(p.last_seen_at)}</td>
                    <td style={TD}>{p.created_by ?? ""}</td>
                    <td style={{ ...TD, textAlign: "right" }}>
                      {p.active && !isMe && (
                        <button type="button" disabled={busy}
                          onClick={() => {
                            if (window.confirm(`Remove ${p.name}'s access? They are signed out at once.`)) {
                              void run(() => removeDashboardPerson(p.id), `${p.name} no longer has access.`);
                            }
                          }}
                          style={{ ...BTN, background: "#fff", color: "#b91c1c", borderColor: "#fecaca" }}>
                          Remove
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {removedCount > 0 && (
            <button type="button" onClick={() => setShowRemoved(!showRemoved)}
              style={{ marginTop: "0.5rem", background: "none", border: "none", color: "#1d4ed8", fontSize: "0.78rem", cursor: "pointer", padding: 0 }}>
              {showRemoved ? "Hide removed people" : `Show ${removedCount} removed`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
