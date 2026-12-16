/**
 * POST /auth/request (spec/58): ask the dashboard API to email a sign-in link. The answer is the same whether or not
 * the email is on the allowed list, so the page always says "check your email".
 */
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { NEXT_COOKIE, NEXT_MAX_AGE, isHttps, publicUrl, safeNext } from "@/lib/session";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8001";

export async function POST(request: NextRequest) {
  const form = await request.formData();
  const email = String(form.get("email") ?? "").trim();
  const next = safeNext(String(form.get("next") ?? "/"));
  let failed = false;
  if (email) {
    try {
      const r = await fetch(`${API}/dashboard/auth/request-link`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
        cache: "no-store",
      });
      failed = !r.ok;
    } catch {
      failed = true;
    }
  }
  const u = publicUrl(request.headers, request.nextUrl, "/login");
  u.searchParams.set(failed ? "error" : "sent", failed ? "unavailable" : "1");
  const res = NextResponse.redirect(u, 303);
  res.cookies.set(NEXT_COOKIE, next, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps(request.headers, request.nextUrl),
    path: "/",
    maxAge: NEXT_MAX_AGE,
  });
  return res;
}
