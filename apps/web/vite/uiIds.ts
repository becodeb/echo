import type { Plugin } from "vite";

/**
 * Le pone nombre a cada botón y link durante el build, para medir cuáles se
 * usan (src/lib/usage.ts) sin tener que marcarlos a mano: un botón nuevo ya
 * nace medido.
 *
 * El nombre es "Archivo · Texto" y sale solo de lo que está escrito en el
 * código. Lo que se completa al usar la app (un nombre, un título) queda como
 * "…": por eso es imposible que un dato personal viaje en una medición.
 *
 * - <button>, <a>, <Link>, <Button>… reciben data-ui.
 * - Los controles propios que dibujan su botón adentro (Tabs, Select…) reciben
 *   uiId y lo ponen ellos.
 */

const DIRECT = new Set(["button", "a", "summary", "Link", "NavLink", "Button"]);
const WRAPPERS = new Set([
  "RoundButton", "Switch", "PillSwitch", "Tabs", "Select", "SegmentedToggle", "DotsMenu", "Chip", "ChoiceCards",
]);
const CLICKABLE_INPUTS = new Set(["checkbox", "radio", "file"]);
const MAX_LABEL = 60;

/** Pantallas sin sesión o de Becode: no se miden, así que no van al catálogo. */
const NOT_MEASURED =
  /^(landing\/|admin\/|(Admin|Landing|Login|Register|ForgotPassword|Contact|Legal|SharedView|ExternalTask|GoogleButton|OnboardingOrg)$)/;
const PAGES_NOT_MEASURED = /^\/(admin|login|register|legal|contacto|olvide|restablecer|s|t)(\/|$)|\*/;

// Los nodos de Babel, con lo justo: @babel/types no es dependencia directa.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Node = any;

/** Sin espacios de más ni separadores que quedaron sueltos al sacar los datos. */
const tidy = (text: string) =>
  text
    .replace(/[@<>]/g, "")
    .replace(/\s+/g, " ")
    .replace(/[·…]( ?[·…])+/g, "…")
    .replace(/^[ ·…]+|[ ·]+$/g, "");

/** El texto escrito en el código; "…" donde va un dato. */
function staticText(node: Node): string {
  if (!node) return "";
  switch (node.type) {
    case "JSXText":
      return node.value.replace(/\s+/g, " ");
    case "StringLiteral":
      return node.value;
    case "JSXExpressionContainer":
      return staticText(node.expression);
    case "TemplateLiteral":
      return node.quasis.map((quasi: Node) => quasi.value.cooked ?? "").join("…");
    case "ConditionalExpression": {
      const options = [staticText(node.consequent), staticText(node.alternate)].map(tidy).filter(Boolean);
      return [...new Set(options)].join(" / ");
    }
    case "LogicalExpression":
      return staticText(node.right);
    case "JSXElement":
      return node.openingElement.name.name === "svg" ? "" : ` ${node.children.map(staticText).join("")} `;
    case "JSXFragment":
      return node.children.map(staticText).join("");
    default:
      return "";
  }
}

/** "() => setOpen(true)" → "setOpen". */
function handlerName(node: Node): string {
  if (!node) return "";
  if (node.type === "JSXExpressionContainer") return handlerName(node.expression);
  if (node.type === "Identifier") return node.name;
  if (node.type === "MemberExpression") {
    const owner = handlerName(node.object);
    return owner ? `${owner}.${handlerName(node.property)}` : handlerName(node.property);
  }
  if (node.type === "CallExpression") return handlerName(node.callee);
  if (node.type === "UnaryExpression") return handlerName(node.argument);
  if (node.type === "ArrowFunctionExpression" || node.type === "FunctionExpression") {
    const body = node.body.type === "BlockStatement" ? node.body.body : [node.body];
    for (const statement of body) {
      const name = handlerName(statement.type === "ExpressionStatement" ? statement.expression : statement);
      if (name && !name.startsWith("event.")) return name;
    }
  }
  return "";
}

function labelOf(element: Node): string {
  const attribute = (name: string): Node =>
    element.openingElement.attributes.find((item: Node) => item.type === "JSXAttribute" && item.name.name === name)?.value;
  const candidates = [
    () => (element.children ?? []).map(staticText).join(""),
    ...["aria-label", "ariaLabel", "label", "title"].map((name) => () => staticText(attribute(name))),
    ...["onClick", "onChange"].map((name) => () => handlerName(attribute(name))),
    ...["to", "href"].map((name) => () => staticText(attribute(name)).split("?")[0]),
  ];
  for (const candidate of candidates) {
    const label = tidy(candidate());
    // Un signo suelto no dice nada: se prueba con lo que sigue.
    if (/[\p{L}\d/]/u.test(label)) return label.slice(0, MAX_LABEL).trim();
  }
  return "sin nombre";
}

/** "/repo/src/pages/meeting/MinutesTab.tsx" → "meeting/MinutesTab". */
export function fileKey(path: string): string | null {
  const match = /\/src\/(.+)\.tsx$/.exec(path.replace(/\\/g, "/").split("?")[0]);
  return match ? match[1].replace(/^(pages|components)\//, "") : null;
}

export interface UiCatalog {
  pages: Set<string>;
  controls: Map<string, string[]>;
}

export const emptyCatalog = (): UiCatalog => ({ pages: new Set(), controls: new Map() });

/** Plugin de Babel (va en @vitejs/plugin-react). */
export function uiIdsBabel(catalog: UiCatalog) {
  return ({ types: t }: Node) => ({
    name: "echo-ui-ids",
    visitor: {
      Program(program: Node, state: Node) {
        const file = fileKey(state.filename ?? "");
        if (!file) return;
        const used = new Map<string, number>();
        const ids: string[] = [];
        program.traverse({
          JSXElement(path: Node) {
            const opening = path.node.openingElement;
            const name = opening.name.name;
            const attributes: Node[] = opening.attributes;
            const literal = (key: string) => {
              const value = attributes.find((item) => item.type === "JSXAttribute" && item.name.name === key)?.value;
              return value?.type === "StringLiteral" ? (value.value as string) : undefined;
            };
            if (file === "App" && name === "Route") {
              const route = literal("path");
              if (route && !PAGES_NOT_MEASURED.test(route)) catalog.pages.add(route);
              return;
            }
            const wrapper = WRAPPERS.has(name);
            const input = name === "input" && CLICKABLE_INPUTS.has(literal("type") ?? "");
            if (!wrapper && !input && !DIRECT.has(name)) return;
            const key = wrapper ? "uiId" : "data-ui";
            if (attributes.some((item) => item.type === "JSXAttribute" && item.name.name === key)) return;
            const base = `${file} · ${labelOf(path.node)}`;
            const count = (used.get(base) ?? 0) + 1;
            used.set(base, count);
            const id = count === 1 ? base : `${base} #${count}`;
            ids.push(id);
            // Adelante de todo: si el componente recibe el suyo con {...props}, gana ese.
            attributes.unshift(t.jsxAttribute(t.jsxIdentifier(key), t.jsxExpressionContainer(t.stringLiteral(id))));
          },
        });
        // El botón de adentro de un control propio lleva siempre el nombre de quien lo usa.
        if (!NOT_MEASURED.test(file) && file !== "ui") catalog.controls.set(file, ids);
      },
    },
  });
}

/** Publica /ui-catalog.json: todo lo que existe, para saber qué no se usó nunca. */
export function uiCatalogPlugin(catalog: UiCatalog): Plugin {
  return {
    name: "echo-ui-catalog",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "ui-catalog.json",
        source: JSON.stringify({
          pages: [...catalog.pages].sort(),
          controls: [...catalog.controls.values()].flat().sort(),
        }),
      });
    },
  };
}
