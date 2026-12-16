/** Landing page for the emailed sign-in link (spec/58). The link only works after "Continue" is pressed (a POST), so
 *  email security scanners that open links cannot use it up. */
import type { Metadata } from "next";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { referrer: "no-referrer" };

export default async function VerifyPage({ searchParams }: { searchParams: Promise<{ token?: string }> }) {
  const { token } = await searchParams;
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
      <form
        method="post"
        action="/auth/verify"
        style={{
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
        }}
      >
        <h1 style={{ margin: 0, fontSize: "1.4rem", fontWeight: 800, color: "#0f172a" }}>Sign in to Cora</h1>
        {token ? (
          <>
            <p style={{ margin: 0, fontSize: "0.9rem", color: "#475569" }}>Press Continue to finish signing in.</p>
            <input type="hidden" name="token" value={token} />
            <button
              type="submit"
              autoFocus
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
              Continue
            </button>
          </>
        ) : (
          <p style={{ margin: 0, fontSize: "0.9rem", color: "#b91c1c" }}>
            This link is incomplete. <a href="/login">Ask for a new one</a>.
          </p>
        )}
      </form>
    </main>
  );
}
