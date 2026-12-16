/**
 * Sign-in gate for every dashboard page (spec/58). Runs before a page renders:
 *   - no session cookie            -> /login
 *   - key no longer valid (revoked) -> cookie cleared, /login
 *   - viewer on an operator page    -> home
 * API calls (/dashboard/*) are not gated here; the dashboard API checks every request itself.
 */
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { SESSION_COOKIE, publicUrl, viewerMayOpen } from "@/lib/session";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8001";

function toLogin(request: NextRequest, clear: boolean): NextResponse {
  const url = publicUrl(request.headers, request.nextUrl, "/login");
  const next = request.nextUrl.pathname + request.nextUrl.search;
  if (next !== "/") url.searchParams.set("next", next);
  const res = NextResponse.redirect(url);
  if (clear) res.cookies.delete(SESSION_COOKIE);
  return res;
}

export async function proxy(request: NextRequest) {
  const key = request.cookies.get(SESSION_COOKIE)?.value;
  if (!key) return toLogin(request, false);

  let role: string | null = null;
  try {
    const me = await fetch(`${API}/dashboard/auth/me`, {
      headers: { Authorization: `Bearer ${key}` },
      cache: "no-store",
    });
    if (me.status === 401 || me.status === 403) return toLogin(request, true);
    if (me.ok) role = ((await me.json()) as { role?: string }).role ?? null;
  } catch {
    // API unreachable: let the page render; its own API calls will show the error.
    return NextResponse.next();
  }

  if (role !== "operator" && !viewerMayOpen(request.nextUrl.pathname)) {
    return NextResponse.redirect(publicUrl(request.headers, request.nextUrl, "/"));
  }
  return NextResponse.next();
}

export const config = {
  // Everything except the login page, the sign-in/out handlers, API proxying and Next.js assets.
  matcher: ["/((?!login|auth/|dashboard/|_next/|favicon\\.ico).*)"],
};
