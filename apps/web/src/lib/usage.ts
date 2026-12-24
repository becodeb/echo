/**
 * Mediciones de uso: qué pantallas se abren, desde dónde, qué botones se tocan
 * y cuáles se ven y nadie toca. Se leen con /api/usage-report
 * (docs/mediciones.md).
 *
 * No sale de acá ningún contenido: las páginas van como patrón
 * ("/meetings/:id"), los botones con el nombre que les puso el build
 * (vite/uiIds.ts) y las acciones con la ruta sin sus datos. Medir nunca puede
 * romper ni frenar la app: si algo falla, se pierde la medición y listo.
 */

export interface UsageEvent {
  kind: "page" | "leave" | "click" | "action" | "error";
  view: number;
  page: string;
  target?: string;
  from_page?: string;
  via?: "click" | "back" | "direct" | "auto";
  ms?: number;
  ok?: boolean;
  seen?: string[];
}

const FLUSH_EVERY_MS = 15_000;
const LOOK_EVERY_MS = 2_000;
// Un cambio de pantalla se le atribuye al último botón tocado hasta este rato
// después: crear una reunión, por ejemplo, tarda en llevarte a ella.
const ATTRIBUTION_MS = 10_000;
const MAX_QUEUE = 200;
const MAX_SEEN = 400;
const TARGET_CHARS = 160;
// Un pedido con keepalive (el que sobrevive a cerrar la pestaña) admite hasta 64 KB.
const KEEPALIVE_BYTES = 60_000;

const ID_SEGMENT = /^(?=.*\d)[\w-]{6,}$/;

/** "/meetings/8f…/live" → "/meetings/:id/live". De la búsqueda solo queda la pestaña. */
export function pagePattern(pathname: string, search = ""): string {
  const path = pathname
    .split("/")
    .map((segment) => (ID_SEGMENT.test(segment) ? ":id" : segment))
    .join("/")
    .replace(/(.)\/+$/, "$1");
  const tab = new URLSearchParams(search).get("tab");
  return tab && /^[a-z-]{1,24}$/.test(tab) ? `${path}?tab=${tab}` : path;
}

/** "POST /api/meetings/8f…/finish?x=1" → "POST /api/meetings/:id/finish". */
export function actionPattern(method: string, url: string): string {
  return `${method.toUpperCase()} ${pagePattern(url.split("?")[0])}`;
}

/** Pantallas que no se miden: sin sesión, links para gente de afuera y el panel de Becode. */
export function isMeasured(pathname: string): boolean {
  return !/^\/(s|t|login|register|legal|contacto|olvide|restablecer|landing|admin)(\/|$)/.test(pathname);
}

// Lo que hace la app sola, no la persona.
const SILENT_ACTIONS = /\/api\/(ui-events|auth\/refresh|me\/voice\/prompt-seen|notifications\/:id\/read|meetings\/:id\/bookmarks)$/;

type Sender = (body: string, keepalive: boolean) => Promise<unknown>;

interface Current {
  view: number;
  // Cuál es de verdad (dos reuniones seguidas tienen el mismo patrón). No se manda.
  key: string;
  page: string;
  shownAt: number | null;
  seen: Set<string>;
}

let queue: (UsageEvent & { at: number })[] = [];
let current: Current | null = null;
let views = 0;
let lastClick: { target: string; at: number } | null = null;
let wentBack = false;
let sender: Sender | null = null;
let session = "";
// Al irse, el navegador corta los pedidos a medio hacer: no son fallas.
let unloading = false;

function newSession(): string {
  // randomUUID no existe fuera de https (desarrollo en la red local).
  if (crypto.randomUUID) return crypto.randomUUID();
  const hex = [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
}

function push(event: Omit<UsageEvent, "view" | "page">) {
  if (!sender || !current || queue.length >= MAX_QUEUE) return;
  queue.push({ ...event, view: current.view, page: current.page, at: Date.now() });
}

/** Anota los botones que están a la vista ahora. */
function look() {
  if (!current || document.visibilityState !== "visible") return;
  for (const element of document.querySelectorAll<HTMLElement>("[data-ui]")) {
    const id = element.dataset.ui!;
    if (current.seen.size >= MAX_SEEN) return;
    if (current.seen.has(id)) continue;
    const box = element.getBoundingClientRect();
    const inside = box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0
      && box.top < window.innerHeight && box.left < window.innerWidth;
    if (inside && element.checkVisibility?.({ visibilityProperty: true, opacityProperty: true }) !== false) {
      current.seen.add(id);
    }
  }
}

/** Cierra la cuenta del tiempo a la vista y manda lo que se vio. */
function leave() {
  if (!current || current.shownAt == null) return;
  look();
  push({ kind: "leave", ms: Math.round(Date.now() - current.shownAt), seen: [...current.seen] });
  current.shownAt = null;
}

function flush() {
  if (!sender || queue.length === 0) return;
  const now = Date.now();
  const sent = queue;
  const events = sent.map(({ at, ...event }) => ({ ...event, ago_ms: Math.max(0, now - at) }));
  queue = [];
  const body = JSON.stringify({
    session,
    device: window.innerWidth < 768 ? "mobile" : "desktop",
    installed: !!window.matchMedia?.("(display-mode: standalone)").matches,
    events,
  });
  void sender(body, new Blob([body]).size < KEEPALIVE_BYTES).catch((error: { status?: number }) => {
    // Con el token vencido se manda en la próxima, cuando la app ya lo renovó.
    // Cualquier otra falla se descarta: una medición perdida no importa.
    if (error?.status === 401) queue = [...sent, ...queue].slice(0, MAX_QUEUE);
  });
}

export function trackPage(pathname: string, search: string) {
  if (!sender) return;
  if (!isMeasured(pathname)) {
    leave();
    current = null;
    return;
  }
  const page = pagePattern(pathname, search);
  const key = `${pathname} ${page}`;
  if (current?.key === key) {
    wentBack = false;
    return;
  }
  const from = current?.page;
  leave();
  const recent = lastClick && Date.now() - lastClick.at < ATTRIBUTION_MS ? lastClick.target : undefined;
  const via = !from ? "direct" : wentBack ? "back" : recent ? "click" : "auto";
  wentBack = false;
  lastClick = null;
  views += 1;
  current = {
    view: views,
    key,
    page,
    shownAt: document.visibilityState === "visible" ? Date.now() : null,
    seen: new Set(),
  };
  push({ kind: "page", from_page: from, via, target: via === "click" ? recent : undefined });
}

export function trackClick(target: string) {
  const id = target.slice(0, TARGET_CHARS);
  lastClick = { target: id, at: Date.now() };
  push({ kind: "click", target: id });
}

/** Lo llama api/client.ts con cada pedido: lo que se hizo de verdad y si anduvo. */
export function trackAction(method: string, url: string, ok: boolean, ms: number, download = false) {
  if (!sender || !current) return;
  const target = actionPattern(method, url);
  const isSearch = target === "GET /api/search";
  if (method.toUpperCase() === "GET" && ok && !download && !isSearch) return;
  if (SILENT_ACTIONS.test(target) || (!ok && unloading)) return;
  push({ kind: "action", target, ok, ms: Math.round(ms) });
}

/** Empieza a medir; devuelve cómo parar. */
export function startUsage(send: Sender): () => void {
  sender = send;
  session ||= newSession();

  const onClick = (event: MouseEvent) => {
    const element = (event.target as Element | null)?.closest?.<HTMLElement>("[data-ui]");
    if (element?.dataset.ui) trackClick(element.dataset.ui);
  };
  const onBack = () => {
    wentBack = true;
  };
  const onUnload = () => {
    unloading = true;
    // Bajar un archivo también lo dispara, y ahí la página sigue.
    window.setTimeout(() => (unloading = false), 2_000);
  };
  const onVisibility = () => {
    if (document.visibilityState === "hidden") {
      leave();
      flush();
    } else if (current) {
      current.shownAt ??= Date.now();
    }
  };
  const onError = (event: ErrorEvent) => push({ kind: "error", target: event.error?.name });
  const onRejection = (event: PromiseRejectionEvent) => push({ kind: "error", target: event.reason?.name });
  const looking = window.setInterval(look, LOOK_EVERY_MS);
  const flushing = window.setInterval(flush, FLUSH_EVERY_MS);
  // En captura y antes que React: el botón puede desaparecer con el mismo click.
  window.addEventListener("click", onClick, true);
  window.addEventListener("popstate", onBack, true);
  window.addEventListener("beforeunload", onUnload);
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejection);
  return () => {
    leave();
    flush();
    window.clearInterval(looking);
    window.clearInterval(flushing);
    window.removeEventListener("click", onClick, true);
    window.removeEventListener("popstate", onBack, true);
    window.removeEventListener("beforeunload", onUnload);
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejection);
    sender = null;
    current = null;
    queue = [];
  };
}
