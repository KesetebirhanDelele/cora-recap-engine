"use client";
/**
 * Who is signed in, for client components (spec/58). Read-only screens use it to hide buttons a viewer cannot use;
 * the dashboard API refuses those actions for viewers regardless.
 */
import { useEffect, useState } from "react";
import { fetchMe, type Me } from "@/lib/api";

let cached: Promise<Me | null> | null = null;

export function useMe(): Me | null {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    cached = cached ?? fetchMe().catch(() => null);
    let live = true;
    cached.then((m) => { if (live) setMe(m); });
    return () => { live = false; };
  }, []);
  return me;
}

/** True only once we know the person is an operator (buttons stay hidden while loading). */
export function useIsOperator(): boolean {
  return useMe()?.role === "operator";
}
