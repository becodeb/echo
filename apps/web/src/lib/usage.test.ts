import { describe, expect, it } from "vitest";
import { actionPattern, isMeasured, pagePattern } from "./usage";

const ID = "8f14e45f-ceea-467f-a0e6-1b2c3d4e5f60";

describe("pagePattern", () => {
  it("cambia los ids por :id y deja solo la pestaña", () => {
    expect(pagePattern(`/meetings/${ID}/live`)).toBe("/meetings/:id/live");
    expect(pagePattern(`/meetings/${ID}`, "?tab=minutes&t=900")).toBe("/meetings/:id?tab=minutes");
    expect(pagePattern("/settings/my-drive")).toBe("/settings/my-drive");
    expect(pagePattern("/")).toBe("/");
    expect(pagePattern("/families/")).toBe("/families");
  });

  it("no deja pasar lo que se buscó", () => {
    expect(pagePattern("/search", "?q=Allegra+Munafo")).toBe("/search");
    expect(pagePattern("/families", "?tab=Allegra Munafo")).toBe("/families");
  });
});

describe("actionPattern", () => {
  it("saca ids y parámetros", () => {
    expect(actionPattern("post", `/api/meetings/${ID}/finish?x=1`)).toBe("POST /api/meetings/:id/finish");
    expect(actionPattern("GET", "/api/search?q=Allegra")).toBe("GET /api/search");
  });
});

describe("isMeasured", () => {
  it("deja afuera los links compartidos, lo que no tiene sesión y el panel", () => {
    for (const path of ["/s/abc", "/t/abc", "/login", "/legal/privacidad", "/admin"]) expect(isMeasured(path)).toBe(false);
    for (const path of ["/", "/tasks", "/settings/org"]) expect(isMeasured(path)).toBe(true);
  });
});
