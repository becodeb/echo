import { trackAction } from "../lib/usage";

/**
 * Cliente HTTP de Echo: access token en memoria, refresh automático con
 * cookie httpOnly, header de organización activa en cada request.
 */

let accessToken: string | null = null;
let activeOrgId: string | null = localStorage.getItem("echo_org") || null;

export function setAccessToken(token: string | null) {
  accessToken = token;
}

export function getAccessToken() {
  return accessToken;
}

export function setActiveOrg(orgId: string | null) {
  activeOrgId = orgId;
  if (orgId) localStorage.setItem("echo_org", orgId);
  else localStorage.removeItem("echo_org");
}

export function getActiveOrg() {
  return activeOrgId;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let refreshPromise: Promise<boolean> | null = null;

async function tryRefresh(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const response = await fetch("/api/auth/refresh", {
          method: "POST",
          headers: { "x-echo-client": "web" },
          credentials: "include",
        });
        // 204: no hay sesión (nadie entró en este navegador).
        if (!response.ok || response.status === 204) return false;
        const data = await response.json();
        accessToken = data.access_token;
        window.dispatchEvent(new CustomEvent("echo:session", { detail: data }));
        return true;
      } catch {
        return false;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

/** Renueva el access token con la cookie de refresh. El WebSocket no pasa por
 *  `api()`, así que nadie lo renovaba durante una reunión: a los 15 minutos
 *  cualquier reconexión fallaba con el token vencido. */
export function refreshAccessToken(): Promise<boolean> {
  return tryRefresh();
}

export async function api<T = unknown>(
  path: string,
  options: RequestInit & { skipOrg?: boolean; retry?: boolean } = {},
): Promise<T> {
  const { skipOrg, retry = true, ...init } = options;
  const headers: Record<string, string> = {
    ...(init.headers as Record<string, string> | undefined),
  };
  if (!(init.body instanceof FormData) && init.body) {
    headers["Content-Type"] = "application/json";
  }
  if (accessToken) headers["Authorization"] = `Bearer ${accessToken}`;
  if (activeOrgId && !skipOrg) headers["X-Organization-Id"] = activeOrgId;
  headers["x-echo-client"] = "web";

  const method = init.method ?? "GET";
  const startedAt = performance.now();
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers, credentials: "include" });
  } catch (error) {
    // Un pedido cancelado a propósito no es una falla.
    if (!init.signal?.aborted) trackAction(method, path, false, performance.now() - startedAt);
    throw error;
  }

  if (response.status === 401 && retry) {
    const refreshed = await tryRefresh();
    if (refreshed) return api<T>(path, { ...options, retry: false });
    window.dispatchEvent(new Event("echo:logout"));
    throw new ApiError(401, "Sesión expirada");
  }
  trackAction(method, path, response.ok, performance.now() - startedAt);

  if (!response.ok) {
    let message = `Error ${response.status}`;
    try {
      const body = await response.json();
      message = body.detail || message;
    } catch {
      /* sin body json */
    }
    throw new ApiError(response.status, message);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function wsUrl(path: string): string {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}${path}`;
}

/** Descarga autenticada de un archivo (un link directo no lleva el token). */
export async function apiDownload(path: string, fallbackName: string, retry = true): Promise<void> {
  const headers: Record<string, string> = { "x-echo-client": "web" };
  if (accessToken) headers["Authorization"] = `Bearer ${accessToken}`;
  if (activeOrgId) headers["X-Organization-Id"] = activeOrgId;
  const startedAt = performance.now();
  const response = await fetch(path, { headers, credentials: "include" });
  if (response.status === 401 && retry && (await tryRefresh())) {
    return apiDownload(path, fallbackName, false);
  }
  trackAction("GET", path, response.ok, performance.now() - startedAt, true);
  if (!response.ok) {
    let message = `Error ${response.status}`;
    try {
      message = (await response.json()).detail || message;
    } catch {
      /* sin body json */
    }
    throw new ApiError(response.status, message);
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  // filename* (UTF-8, percent-encoded) gana aunque venga después del
  // filename="…" de respaldo ASCII; ese va tal cual (un título con "%" hacía
  // tirar a decodeURIComponent).
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  const name = encoded ? decodeURIComponent(encoded[1]) : plain ? plain[1] : fallbackName;
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
