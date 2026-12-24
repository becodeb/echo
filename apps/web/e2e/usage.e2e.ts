import { expect, test, type Page } from "@playwright/test";
import { signUp } from "./helpers";

interface Batch {
  events: { kind: string; page: string; target?: string; via?: string; from_page?: string; seen?: string[]; ok?: boolean }[];
}

/** Como cambiar de pestaña: ahí se manda lo que estaba juntado. */
async function hide(page: Page) {
  const sent = page.waitForResponse((response) => response.url().endsWith("/api/ui-events"));
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect((await sent).status()).toBe(204);
}

test("se mide el recorrido y no viaja ningún contenido", async ({ page }) => {
  const { headers } = await signUp(page);
  const title = "Entrevista con Allegra Munafo";
  const meeting = await (await page.request.post("/api/meetings", { data: { title }, headers })).json();

  const bodies: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/api/ui-events")) bodies.push(request.postData() ?? "");
  });

  await page.goto("/");
  await page.getByRole("navigation", { name: "Secciones" }).getByRole("link", { name: "Reuniones", exact: true }).click();
  await page.getByRole("link", { name: new RegExp(title) }).first().click();
  // Una reunión sin empezar abre la pantalla en vivo.
  await expect(page.getByRole("heading", { name: "Todo listo para empezar" })).toBeVisible();
  await hide(page);
  await page.goto(`/meetings/${meeting.id}?tab=minutes`);
  await page.getByRole("textbox", { name: "Nuevo comentario" }).fill("Texto privado");
  const commented = page.waitForResponse((response) => response.request().method() === "POST" && response.url().endsWith("/api/comments"));
  await page.getByRole("button", { name: "Comentar" }).click();
  await (await commented).finished();
  await expect(page.getByRole("button", { name: "Marcar resuelto" })).toBeVisible();
  await hide(page);

  const events = bodies.flatMap((body) => (JSON.parse(body) as Batch).events);
  const arrival = (path: string) => events.find((event) => event.kind === "page" && event.page === path);
  expect(arrival("/")).toMatchObject({ via: "direct" });
  expect(arrival("/meetings")).toMatchObject({ via: "click", from_page: "/", target: "Menú · Reuniones" });
  expect(arrival("/meetings/:id/live")).toMatchObject({ via: "click", from_page: "/meetings" });
  expect(arrival("/meetings/:id?tab=minutes")).toMatchObject({ via: "direct" });
  expect(events).toContainEqual(expect.objectContaining({ kind: "click", target: "MeetingComments · Comentar" }));
  expect(events.find((event) => event.kind === "action" && event.target?.endsWith("/comments"))).toMatchObject({ ok: true });
  expect(events.find((event) => event.kind === "leave" && event.page === "/")?.seen).toContain("Menú · Agenda");

  for (const secret of ["Allegra", "Munafo", "Texto privado", meeting.id]) {
    expect(bodies.join("\n")).not.toContain(secret);
  }
});
