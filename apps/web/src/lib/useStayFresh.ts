import { useEffect } from "react";

/** Cuánto tiene que estar en segundo plano para revisar al volver. */
const AWAY_MS = 60_000;

/** El script principal que cargó esta pestaña (en producción, /assets/index-<hash>.js). */
function loadedEntry(): string | null {
  const script = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]');
  return script ? new URL(script.src, location.href).pathname : null;
}

/** El script principal que sirve hoy el servidor. */
async function servedEntry(): Promise<string | null> {
  const response = await fetch("/index.html", { cache: "no-store" });
  if (!response.ok) return null;
  const match = (await response.text()).match(/<script[^>]+type="module"[^>]+src="([^"]*\/assets\/[^"]+)"/);
  return match ? new URL(match[1], location.href).pathname : null;
}

/**
 * La app instalada en el celular no se vuelve a cargar al abrirla: vuelve la
 * misma pantalla de horas o días atrás. Al volver después de un rato:
 * - se piden de nuevo los datos de la cuenta (ej. el botón Grabar de quien lo tiene);
 * - si salió una versión nueva, se recarga, salvo en medio de una grabación.
 */
export function useStayFresh(refreshSession: () => Promise<void>, active: boolean): void {
  useEffect(() => {
    if (!active) return;
    let hiddenAt = document.visibilityState === "hidden" ? Date.now() : 0;

    const check = async () => {
      void refreshSession().catch(() => {});
      const loaded = loadedEntry();
      if (!loaded) return; // desarrollo: no hay build
      try {
        const served = await servedEntry();
        const recording = /\/meetings\/[^/]+\/live/.test(location.pathname);
        if (served && served !== loaded && !recording) location.reload();
      } catch {
        /* sin conexión: queda la que está */
      }
    };

    const onVisibility = () => {
      if (document.visibilityState === "hidden") {
        hiddenAt = Date.now();
      } else if (hiddenAt && Date.now() - hiddenAt >= AWAY_MS) {
        hiddenAt = 0;
        void check();
      }
    };
    // Android puede congelar la página en vez de ocultarla: al "despertarla"
    // llega pageshow con persisted.
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) void check();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, [refreshSession, active]);
}
