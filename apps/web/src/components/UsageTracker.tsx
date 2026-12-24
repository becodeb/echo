import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { api } from "../api/client";
import { startUsage, trackPage } from "../lib/usage";
import { useAuth } from "../state/auth";

/** Mide el uso mientras hay sesión (lib/usage.ts). No dibuja nada. */
export function UsageTracker() {
  const { user } = useAuth();
  const { pathname, search } = useLocation();
  const userId = user?.id;

  useEffect(() => {
    if (!userId) return;
    // Sin retry: que venza la sesión lo resuelve la app, no una medición.
    return startUsage((body, keepalive) =>
      api("/api/ui-events", { method: "POST", body, keepalive, retry: false }),
    );
  }, [userId]);

  useEffect(() => {
    if (userId) trackPage(pathname, search);
  }, [userId, pathname, search]);

  return null;
}
