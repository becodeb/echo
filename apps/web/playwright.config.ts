import { defineConfig } from "@playwright/test";

/**
 * Pruebas de punta a punta: la web de verdad contra el API de verdad (con
 * Postgres), sin proveedores de IA. Levanta las dos cosas si no están
 * corriendo. El API usa DATABASE_URL; en el CI es una base vacía migrada.
 *
 *   pnpm e2e            (con Postgres y las dependencias del API instaladas)
 */
export default defineConfig({
  testDir: "e2e",
  // .e2e.ts y no .spec.ts: vitest levanta solo los *.spec/*.test.
  testMatch: "**/*.e2e.ts",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  use: {
    baseURL: "http://localhost:5173",
    trace: "off",
    locale: "es-AR",
  },
  webServer: [
    {
      command: "uvicorn echo_api.main:app --port 8787",
      cwd: "../api",
      url: "http://localhost:8787/api/health",
      reuseExistingServer: true,
      env: { ECHO_ENV: "test" },
      timeout: 60_000,
    },
    {
      command: "pnpm dev",
      url: "http://localhost:5173",
      reuseExistingServer: true,
      timeout: 60_000,
    },
  ],
});
