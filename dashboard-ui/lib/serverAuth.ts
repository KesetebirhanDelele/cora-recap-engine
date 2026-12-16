/**
 * Server-only (spec/58): forward the visitor's own session key when a server-rendered page calls the dashboard API.
 * Imported once by app/layout.tsx. cookies() is request-scoped, so each render forwards that request's visitor.
 */
import { cookies } from "next/headers";
import { registerServerHeaders } from "@/lib/api";
import { SESSION_COOKIE } from "@/lib/session";

registerServerHeaders(async (): Promise<Record<string, string>> => {
  const key = (await cookies()).get(SESSION_COOKIE)?.value;
  const headers: Record<string, string> = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  return headers;
});

export {};
