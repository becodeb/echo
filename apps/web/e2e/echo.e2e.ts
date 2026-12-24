import { expect, test } from "@playwright/test";
import { signUp } from "./helpers";

test("el inicio carga con el menú del colegio", async ({ page }) => {
  await signUp(page);
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Secciones" });
  await expect(nav.getByRole("link", { name: "Reuniones", exact: true })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Familias" })).toBeVisible();
});

test("el menú esconde lo que la organización no usa", async ({ page }) => {
  await signUp(page);
  await page.goto("/settings/org");
  const nav = page.getByRole("navigation", { name: "Secciones" });
  await expect(nav.getByRole("link", { name: "Proyectos" })).toBeVisible();

  await page.getByRole("radio", { name: /Colegio/ }).click();
  await expect(nav.getByRole("link", { name: "Proyectos" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Familias" })).toBeVisible();

  await page.getByRole("radio", { name: /Empresa/ }).click();
  await expect(nav.getByRole("link", { name: "Familias" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Reportes" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Proyectos" })).toBeVisible();
});

test("se comenta el acta y se marca resuelto", async ({ page }) => {
  const { headers } = await signUp(page);
  const meeting = await (await page.request.post("/api/meetings", { data: { title: "Entrevista E2E" }, headers })).json();
  await page.goto(`/meetings/${meeting.id}?tab=minutes`);

  const box = page.getByRole("textbox", { name: "Nuevo comentario" });
  await box.fill("Falta agregar lo que dijo la maestra.");
  await page.getByRole("button", { name: "Comentar" }).click();
  await expect(page.getByText("Falta agregar lo que dijo la maestra.")).toBeVisible();

  await page.getByRole("button", { name: "Marcar resuelto" }).click();
  await expect(page.getByText("Falta agregar lo que dijo la maestra.")).toHaveCount(0);
  await page.getByRole("button", { name: /Ver resueltos/ }).click();
  await expect(page.getByText("Falta agregar lo que dijo la maestra.")).toBeVisible();
});

test("el reporte se baja en CSV y abre la hoja para PDF", async ({ page }) => {
  const { headers } = await signUp(page);
  await page.request.post("/api/meetings", { data: { title: "Para el reporte" }, headers });
  await page.goto("/reports");

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "CSV" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/^reporte-echo-.*\.csv$/);

  const pdf = page.getByRole("link", { name: "PDF" });
  await expect(pdf).toHaveAttribute("href", /\/reports\/print\?from=/);
  await page.goto("/reports/print");
  await expect(page.getByRole("heading", { name: "Reporte de reuniones" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Reuniones", exact: true }).first()).toBeVisible();
});

test("la reunión en vivo muestra la pantalla para empezar", async ({ page }) => {
  const { headers } = await signUp(page);
  const meeting = await (await page.request.post("/api/meetings", { data: { title: "En vivo E2E" }, headers })).json();
  await page.goto(`/meetings/${meeting.id}/live`);
  await expect(page.getByRole("heading", { name: "Todo listo para empezar" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Iniciar reunión" })).toBeEnabled();
  await expect(page.getByText("Micrófono", { exact: true }).first()).toBeVisible();
});

test("novedades muestra los cambios con capturas de antes y después", async ({ page }) => {
  await signUp(page);
  await page.goto("/changelog");
  await expect(page.getByRole("heading", { name: "Qué cambió en Echo" })).toBeVisible();
  const card = page.locator("#reportes-csv-pdf");
  // Las capturas se cargan recién al acercarse: hasta entonces no ocupan lugar.
  await card.scrollIntoViewIfNeeded();
  await expect(card.getByRole("img", { name: /antes/ })).toBeVisible();
  await card.getByRole("radio", { name: "Lado a lado" }).first().click();
  await expect(card.getByRole("img", { name: /después/ }).first()).toBeVisible();

  await page.getByRole("radio", { name: "Por dentro" }).click();
  await expect(page.locator("#reportes-csv-pdf")).toHaveCount(0);
  await expect(page.locator("#limpieza")).toBeVisible();
});
