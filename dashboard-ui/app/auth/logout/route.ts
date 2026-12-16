/** GET /auth/logout (spec/58): end the session on the dashboard API, forget the cookie, go back to the login page. */
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { SESSION_COOKIE, publicUrl } from "@/lib/session";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8001";

export async function GET(request: NextRequest) {
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (token) {
    try {
      await fetch(`${API}/dashboard/auth/logout`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
    } catch {
      // the cookie is cleared anyway; the session then simply expires
    }
  }
  const res = NextResponse.redirect(publicUrl(request.headers, request.nextUrl, "/login"), 303);
  res.cookies.delete(SESSION_COOKIE);
  return res;
}
