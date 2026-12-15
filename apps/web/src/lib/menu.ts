import type { MenuMode } from "../api/types";

/**
 * Secciones que esconde cada modo de menú (Ajustes → Organización).
 * Echo tiene la capa de colegios (familias, reportes) y la de empresas
 * (proyectos); cada organización usa una y la otra le quedaba como menú
 * muerto. Sólo se esconden: los datos siguen ahí.
 */
const HIDDEN_BY_MODE: Record<MenuMode, string[]> = {
  colegio: ["/projects"],
  empresa: ["/families", "/reports"],
  ambas: [],
};

export function visibleInMenu(path: string, mode: MenuMode | undefined): boolean {
  return !(HIDDEN_BY_MODE[mode ?? "ambas"] ?? []).includes(path);
}

export const MENU_MODES: { value: MenuMode; label: string; hint: string }[] = [
  { value: "colegio", label: "Colegio", hint: "Familias y reportes; sin proyectos." },
  { value: "empresa", label: "Empresa", hint: "Proyectos; sin familias ni reportes." },
  { value: "ambas", label: "Todo", hint: "Muestra las dos cosas." },
];
