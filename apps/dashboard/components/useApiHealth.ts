"use client";

import { useEffect, useState } from "react";
import { API_BASE_URL, fetchWithTimeout } from "@/lib/api";

/** What the sidebar's light shows: not asked yet, the API answered, or it
 * didn't (down, unreachable, or slower than HEALTH_TIMEOUT_MS). */
export type ApiHealth = "checking" | "ok" | "down";

/** How often the light asks while the tab is in view. Not more: it is a
 * reassurance, not a monitor. */
export const HEALTH_POLL_MS = 60_000;
const HEALTH_TIMEOUT_MS = 5_000;

/** The sidebar's "Server connected" light, made real (it used to be a
 * fixed green "API Connected"): GET /health (no sign-in needed, nothing
 * read from the database) on load, every HEALTH_POLL_MS while the tab is
 * visible, when the tab comes back into view and when the browser goes back
 * online. Asked straight from the browser, like the inbox count: a server
 * action on a timer would share Next's queue with page changes. */
export function useApiHealth(): ApiHealth {
  const [health, setHealth] = useState<ApiHealth>("checking");

  useEffect(() => {
    let live = true;
    let inFlight = false;
    const check = () => {
      if (document.visibilityState !== "visible" || inFlight) return;
      inFlight = true;
      fetchWithTimeout(`${API_BASE_URL}/health`, { cache: "no-store" }, HEALTH_TIMEOUT_MS)
        .then(async (res) => {
          const body = res.ok ? await res.json().catch(() => null) : null;
          if (live) setHealth(body?.status === "ok" ? "ok" : "down");
        })
        .catch(() => {
          if (live) setHealth("down");
        })
        .finally(() => {
          inFlight = false;
        });
    };
    const offline = () => setHealth("down");
    const onVisible = () => {
      if (document.visibilityState === "visible") check();
    };
    check();
    const timer = setInterval(check, HEALTH_POLL_MS);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", check);
    window.addEventListener("offline", offline);
    return () => {
      live = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", check);
      window.removeEventListener("offline", offline);
    };
  }, []);

  return health;
}
