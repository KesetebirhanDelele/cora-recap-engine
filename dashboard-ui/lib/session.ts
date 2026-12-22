/**
 * Session constants shared by the proxy, the login handlers and the API helper (spec/58).
 * Keep VIEWER_PAGES in step with the Analytics tiles and with VIEWER_GET_PATHS in app/api/access.py.
 */
export const SESSION_COOKIE = "cora_session";
export const SESSION_MAX_AGE = 60 * 60 * 24 * 30; // 30 days

/** Pages a viewer may open (prefix match). Everything else is operator-only. */
export const VIEWER_PAGES = [
  "/voice-performance-v2",
  "/engagement-analysis",
  "/conversion-funnel",
  "/campaign-overview",
  "/staff-call-quality",
  "/ai-cold-lead-tagging",
  "/explorer-queue",
  "/callback-followups",
  "/signup-intake",
  "/admissions-report",
  "/explorer-insights",
  "/lead/",
];

export function viewerMayOpen(pathname: string): boolean {
  if (pathname === "/") return true;
  return VIEWER_PAGES.some((p) => pathname === p || pathname.startsWith(p.endsWith("/") ? p : p + "/"));
}

/** Only same-site relative paths are allowed as a post-login destination. */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) return "/";
  return next;
}

/** Absolute URL as the visitor sees it. Behind Caddy the request URL is the internal one (http, internal host),
 *  so redirects are built from the forwarded host and scheme. */
export function publicUrl(headers: Headers, fallback: URL, path: string): URL {
  const host = headers.get("x-forwarded-host") ?? headers.get("host") ?? fallback.host;
  const proto = (headers.get("x-forwarded-proto") ?? fallback.protocol.replace(":", "")).split(",")[0].trim();
  return new URL(path, `${proto}://${host}`);
}

export function isHttps(headers: Headers, fallback: URL): boolean {
  return publicUrl(headers, fallback, "/").protocol === "https:";
}

/** Where to go after the emailed link is used (set when the link is requested; HttpOnly, 15 minutes). */
export const NEXT_COOKIE = "cora_next";
export const NEXT_MAX_AGE = 60 * 15;
