import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { emptyCatalog, uiCatalogPlugin, uiIdsBabel } from "./vite/uiIds";

// Los nombres de los botones, para medir cuáles se usan (vite/uiIds.ts).
const uiCatalog = emptyCatalog();

export default defineConfig({
  plugins: [react({ babel: { plugins: [uiIdsBabel(uiCatalog)] } }), tailwindcss(), uiCatalogPlugin(uiCatalog)],
  define: {
    // Cambia con cada build: la caché que guarda el navegador (lib/persistCache.ts)
    // no se reusa con otra versión de la app.
    __BUILD_ID__: JSON.stringify(Date.now().toString(36)),
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8787",
        changeOrigin: true,
        ws: true,
      },
    },
  },
  build: {
    target: "es2022",
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ["react", "react-dom", "react-router-dom", "@tanstack/react-query"],
        },
      },
    },
  },
});
