/** Sign-in page (spec/58). Enter your email; if it is on the allowed list, a one-time sign-in link is emailed.
 *  A plain form: works without JavaScript. */
export const dynamic = "force-dynamic";

const card: React.CSSProperties = {
  width: "100%",
  maxWidth: 380,
  background: "#ffffff",
  border: "1px solid #e2e8f0",
  borderRadius: 12,
  padding: "1.75rem",
  boxShadow: "0 1px 3px rgba(0,0,0,0.06)",
  display: "flex",
  flexDirection: "column",
  gap: "0.9rem",
};

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string; error?: string; sent?: string }>;
}) {
  const { next, error, sent } = await searchParams;
  return (
    <main
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: "1rem",
        boxSizing: "border-box",
      }}
    >
      {sent ? (
        <div style={card}>
          <h1 style={{ margin: 0, fontSize: "1.4rem", fontWeight: 800, color: "#0f172a" }}>Check your email</h1>
          <p style={{ margin: 0, fontSize: "0.9rem", color: "#475569", lineHeight: 1.5 }}>
            If that address has access, a sign-in link is on its way. It works once and expires in 15 minutes.
          </p>
          <p style={{ margin: 0, fontSize: "0.85rem", color: "#64748b", lineHeight: 1.5 }}>
            Nothing after a few minutes? Check spam, or ask Kes to add your email in Settings.
          </p>
          <a href="/login" style={{ fontSize: "0.85rem", color: "#1d4ed8" }}>Use a different email</a>
        </div>
      ) : (
        <form method="post" action="/auth/request" style={card}>
          <div>
            <h1 style={{ margin: 0, fontSize: "1.4rem", fontWeight: 800, color: "#0f172a" }}>Cora Dashboard</h1>
            <p style={{ margin: "0.3rem 0 0", fontSize: "0.9rem", color: "#475569" }}>
              Enter your work email and we will send you a sign-in link.
            </p>
          </div>
          {error === "expired" && (
            <p role="alert" style={{ margin: 0, fontSize: "0.85rem", color: "#b91c1c" }}>
              That sign-in link has expired or was already used. Ask for a new one below.
            </p>
          )}
          {error === "unavailable" && (
            <p role="alert" style={{ margin: 0, fontSize: "0.85rem", color: "#b91c1c" }}>
              The dashboard could not be reached. Try again in a minute.
            </p>
          )}
          <label style={{ display: "flex", flexDirection: "column", gap: "0.35rem", fontSize: "0.85rem", fontWeight: 600 }}>
            Email
            <input
              name="email"
              type="email"
              autoComplete="email"
              required
              autoFocus
              style={{ padding: "0.55rem 0.7rem", border: "1px solid #cbd5e1", borderRadius: 6, fontSize: "0.95rem" }}
            />
          </label>
          <input type="hidden" name="next" value={next ?? "/"} />
          <button
            type="submit"
            style={{
              padding: "0.6rem",
              background: "#1e293b",
              color: "#fff",
              border: "none",
              borderRadius: 6,
              fontSize: "0.95rem",
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            Email me a sign-in link
          </button>
        </form>
      )}
    </main>
  );
}
