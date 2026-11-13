import { useEffect, useState, type CSSProperties } from "react";

/**
 * Letra más grande para leer y corregir el acta en pantalla.
 *
 * Es solo para la pantalla: lo impreso sigue con la letra de Ajustes → Formato
 * de acta. Se recuerda en este navegador (pedido del jardín de Puertos, 12/11:
 * no podía hacer zoom en la hoja antes de imprimir).
 */
const STEPS = [1, 1.15, 1.3, 1.5] as const;
const KEY = "echo.actaLectura";

function read(): number {
  try {
    const value = Number(localStorage.getItem(KEY));
    return STEPS.includes(value as (typeof STEPS)[number]) ? value : 1;
  } catch {
    return 1;
  }
}

export function useReadingZoom() {
  const [zoom, setZoom] = useState(read);
  useEffect(() => {
    try {
      localStorage.setItem(KEY, String(zoom));
    } catch {
      // Sin almacenamiento, vale para esta visita.
    }
  }, [zoom]);
  return [zoom, setZoom] as const;
}

/** El estilo que agranda lo que envuelve (con la clase `lectura-zoom`). */
export function zoomStyle(zoom: number): CSSProperties {
  return { "--lectura": zoom } as CSSProperties;
}

export function ReadingZoomControl({ zoom, onChange }: { zoom: number; onChange: (zoom: number) => void }) {
  const index = STEPS.indexOf(zoom as (typeof STEPS)[number]);
  const button =
    "flex h-9 w-9 items-center justify-center rounded-full text-ink-700 transition hover:bg-ink-100 disabled:opacity-35 disabled:hover:bg-transparent max-sm:h-11 max-sm:w-11";
  return (
    <div className="no-print inline-flex items-center rounded-full border border-ink-200 bg-white" role="group" aria-label="Tamaño de letra en pantalla">
      <button
        type="button"
        className={button}
        onClick={() => onChange(STEPS[Math.max(0, index - 1)])}
        disabled={index <= 0}
        aria-label="Letra más chica"
        title="Letra más chica"
      >
        <span className="text-xs font-semibold">A</span>
      </button>
      <span className="min-w-[3.25rem] text-center text-xs tabular-nums text-ink-500" aria-live="polite">
        {Math.round(zoom * 100)} %
      </span>
      <button
        type="button"
        className={button}
        onClick={() => onChange(STEPS[Math.min(STEPS.length - 1, index + 1)])}
        disabled={index >= STEPS.length - 1}
        aria-label="Letra más grande"
        title="Letra más grande"
      >
        <span className="text-lg font-semibold leading-none">A</span>
      </button>
    </div>
  );
}
