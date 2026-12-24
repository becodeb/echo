import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { UsageTracker } from "./components/UsageTracker";
import { AuthProvider } from "./state/auth";
import "@fontsource-variable/nunito";
import "./index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: false },
  },
});

// PWA: el pedido de instalar llega una vez, al cargar; se guarda para el botón
// "Instalar Echo" de /instalar (pages/Install.tsx).
window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  (window as unknown as { echoInstallPrompt?: Event }).echoInstallPrompt = event;
});

// PWA: registrar service worker (solo producción)
if ("serviceWorker" in navigator && import.meta.env.PROD) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <BrowserRouter>
          <UsageTracker />
          <App />
        </BrowserRouter>
      </AuthProvider>
    </QueryClientProvider>
  </StrictMode>,
);
