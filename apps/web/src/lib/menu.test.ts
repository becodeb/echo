import { describe, expect, it } from "vitest";
import { visibleInMenu } from "./menu";

describe("visibleInMenu", () => {
  it("sin modo muestra todo", () => {
    for (const path of ["/families", "/reports", "/projects", "/people"]) {
      expect(visibleInMenu(path, undefined)).toBe(true);
    }
  });
  it("colegio esconde proyectos", () => {
    expect(visibleInMenu("/projects", "colegio")).toBe(false);
    expect(visibleInMenu("/families", "colegio")).toBe(true);
  });
  it("empresa esconde familias y reportes, pero no personas", () => {
    expect(visibleInMenu("/families", "empresa")).toBe(false);
    expect(visibleInMenu("/reports", "empresa")).toBe(false);
    expect(visibleInMenu("/people", "empresa")).toBe(true);
  });
});
