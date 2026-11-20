// Echo service worker: app-shell cache. NUNCA cachea /api (datos vivos) y
// jamas toca audio (el audio no existe como recurso descargable).
const CACHE = "echo-shell-v2";
const SHELL = ["/", "/manifest.webmanifest", "/favicon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.pathname.startsWith("/api")) return;
  // Las páginas siempre se piden al servidor (sin la caché del navegador): si
  // no, la app instalada abría la versión anterior hasta refrescar. La copia
  // guardada queda solo para cuando no hay conexión.
  const navigation = event.request.mode === "navigate";
  event.respondWith(
    fetch(navigation ? new Request(event.request, { cache: "no-cache" }) : event.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(event.request, copy)).catch(() => {});
        return response;
      })
      .catch(() => caches.match(event.request).then((cached) => cached || caches.match("/")))
  );
});
