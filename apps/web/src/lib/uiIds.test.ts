import react from "@vitejs/plugin-react";
import { build } from "vite";
import { describe, expect, it } from "vitest";
import { emptyCatalog, uiIdsBabel } from "../../vite/uiIds";

/** Compila un componente con el plugin y devuelve los nombres que quedaron. */
async function idsOf(source: string, file = "/src/pages/Prueba.tsx"): Promise<string[]> {
  const catalog = emptyCatalog();
  await build({
    configFile: false,
    logLevel: "silent",
    plugins: [
      { name: "fuente", enforce: "pre", resolveId: (id) => (id === file ? id : null), load: (id) => (id === file ? source : null) },
      react({ babel: { plugins: [uiIdsBabel(catalog)] } }),
    ],
    build: { write: false, minify: false, rollupOptions: { input: file, external: (id) => id !== file, treeshake: false } },
  });
  return [...catalog.controls.values()].flat();
}

describe("nombres de los botones", () => {
  it("usa el texto fijo y nunca el dato", async () => {
    const ids = await idsOf(`
      export const A = ({ person, open, remove, setOpen, items }) => <>
        <button>Guardar</button>
        <button aria-label={\`Sacar a \${person.name}\`}><svg><title>x</title></svg></button>
        <button onClick={() => { setOpen(false); }}>{person.name}</button>
        <button>{open ? "Cerrar" : "Abrir"}</button>
        <Button>Guardar</Button>
        <Select ariaLabel="Sede" options={items} />
        <Link to={\`/people/\${person.id}\`}>{person.name}</Link>
        <div>No es un botón</div>
      </>;`);
    expect(ids).toEqual([
      "Prueba · Guardar",
      "Prueba · Sacar a …",
      "Prueba · setOpen",
      "Prueba · Cerrar / Abrir",
      "Prueba · Guardar #2",
      "Prueba · Sede",
      "Prueba · /people/…",
    ]);
  });

  it("respeta el nombre puesto a mano", async () => {
    expect(await idsOf(`export const A = () => <button data-ui="Prueba · Fijo">Otro</button>;`)).toEqual([]);
  });
});
