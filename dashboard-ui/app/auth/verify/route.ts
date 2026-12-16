/**
 * POST /auth/verify (spec/58): swap the emailed link token for a 30-day session, kept in an HttpOnly cookie.
 * Reached only by pressing "Continue" on /login/verify, so email security scanners that open links cannot use it up.
 */
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { NEXT_COOKIE, SESSION_COOKIE, SESSION_MAX_AGE, isHttps, publicUrl, safeNext } from "@/lib/session";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8001";

export async function POST(request: NextRequest) {
  const form = await request.formData();
  const token = String(form.get("token") ?? "").trim();
  let session: { session_token: string; max_age_seconds?: number } | null = null;
  if (token) {
    try {
      const r = await fetch(`${API}/dashboard/auth/redeem`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
        cache: "no-store",
      });
      if (r.ok) session = await r.json();
    } catch {
      session = null;
    }
  }
  if (!session?.session_token) {
    const u = publicUrl(request.headers, request.nextUrl, "/login");
    u.searchParams.set("error", "expired");
    return NextResponse.redirect(u, 303);
  }
  const next = safeNext(request.cookies.get(NEXT_COOKIE)?.value);
  const res = NextResponse.redirect(publicUrl(request.headers, request.nextUrl, next), 303);
  res.cookies.set(SESSION_COOKIE, session.session_token, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps(request.headers, request.nextUrl),
    path: "/",
    maxAge: session.max_age_seconds ?? SESSION_MAX_AGE,
  });
  res.cookies.delete(NEXT_COOKIE);
  return res;
}
