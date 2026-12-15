import { useCallback, useRef, useState } from "react";
import type { ChangeVisual } from "../changelog/entries";

type Mode = "slider" | "side" | "before" | "after";

const MODES: { id: Mode; label: string }[] = [
  { id: "slider", label: "Deslizar" },
  { id: "side", label: "Lado a lado" },
  { id: "before", label: "Antes" },
  { id: "after", label: "Después" },
];

/**
 * Antes y después de una pantalla: deslizando una sobre otra, lado a lado o
 * de a una. Sin "antes" (algo que no existía) muestra sólo la captura nueva.
 * Tocar una captura la abre en grande.
 */
export function BeforeAfter({ visual, title }: { visual: ChangeVisual; title: string }) {
  const [mode, setMode] = useState<Mode>(visual.mode ?? "slider");
  const [zoom, setZoom] = useState<string | null>(null);

  if (!visual.before) {
    return (
      <figure className="space-y-2">
        <Shot src={visual.after} alt={`${title}: cómo se ve ahora`} tag="Nuevo" tone="new" onOpen={setZoom} />
        {visual.caption && <figcaption className="text-xs text-ink-500">{visual.caption}</figcaption>}
        {zoom && <Zoom src={zoom} onClose={() => setZoom(null)} />}
      </figure>
    );
  }

  return (
    <figure className={`space-y-2 ${visual.narrow ? "mx-auto max-w-xl" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {visual.caption ? <figcaption className="text-xs text-ink-500">{visual.caption}</figcaption> : <span />}
        <div role="radiogroup" aria-label="Cómo comparar" className="inline-flex rounded-full bg-ink-100 p-0.5 text-xs">
          {MODES.map((option) => (
            <button
              key={option.id}
              type="button"
              role="radio"
              aria-checked={mode === option.id}
              onClick={() => setMode(option.id)}
              className={`rounded-full px-2.5 py-1 font-medium transition-colors ${
                mode === option.id ? "bg-white text-ink-900 shadow-sm" : "text-ink-500 hover:text-ink-800"
              }`}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>
      {mode === "slider" && <Slider before={visual.before} after={visual.after} title={title} />}
      {mode === "side" && (
        <div className="grid gap-3 md:grid-cols-2">
          <Shot src={visual.before} alt={`${title}: antes`} tag="Antes" tone="before" onOpen={setZoom} />
          <Shot src={visual.after} alt={`${title}: después`} tag="Después" tone="after" onOpen={setZoom} />
        </div>
      )}
      {mode === "before" && <Shot src={visual.before} alt={`${title}: antes`} tag="Antes" tone="before" onOpen={setZoom} />}
      {mode === "after" && <Shot src={visual.after} alt={`${title}: después`} tag="Después" tone="after" onOpen={setZoom} />}
      {zoom && <Zoom src={zoom} onClose={() => setZoom(null)} />}
    </figure>
  );
}

const TAG_TONE = {
  before: "bg-ink-900/75 text-white",
  after: "bg-accent-600 text-white",
  new: "bg-emerald-600 text-white",
};

function Shot({
  src,
  alt,
  tag,
  tone,
  onOpen,
}: {
  src: string;
  alt: string;
  tag: string;
  tone: keyof typeof TAG_TONE;
  onOpen: (src: string) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onOpen(src)}
      className="group relative block w-full cursor-zoom-in overflow-hidden rounded-2xl border border-ink-100 bg-ink-50 text-left"
    >
      <img src={src} alt={alt} loading="lazy" className="block w-full" />
      <span className={`absolute bottom-3 left-3 rounded-full px-2 py-0.5 text-[11px] font-semibold ${TAG_TONE[tone]}`}>{tag}</span>
    </button>
  );
}

/** Las dos capturas una encima de otra; la línea del medio se arrastra (o se mueve con las flechas). */
function Slider({ before, after, title }: { before: string; after: string; title: string }) {
  const [position, setPosition] = useState(50);
  const box = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);

  const moveTo = useCallback((clientX: number) => {
    const rect = box.current?.getBoundingClientRect();
    if (!rect) return;
    setPosition(Math.min(100, Math.max(0, ((clientX - rect.left) / rect.width) * 100)));
  }, []);

  return (
    <div
      ref={box}
      className="relative touch-pan-y select-none overflow-hidden rounded-2xl border border-ink-100 bg-ink-50"
      onPointerDown={(event) => {
        dragging.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
        moveTo(event.clientX);
      }}
      onPointerMove={(event) => dragging.current && moveTo(event.clientX)}
      onPointerUp={() => (dragging.current = false)}
      onPointerCancel={() => (dragging.current = false)}
    >
      <img src={after} alt={`${title}: después`} loading="lazy" draggable={false} className="block w-full" />
      <img
        src={before}
        alt={`${title}: antes`}
        loading="lazy"
        draggable={false}
        className="absolute inset-0 block h-full w-full object-cover object-left-top"
        style={{ clipPath: `inset(0 ${100 - position}% 0 0)` }}
      />
      <span className={`pointer-events-none absolute bottom-3 left-3 rounded-full px-2 py-0.5 text-[11px] font-semibold ${TAG_TONE.before}`}>
        Antes
      </span>
      <span className={`pointer-events-none absolute bottom-3 right-3 rounded-full px-2 py-0.5 text-[11px] font-semibold ${TAG_TONE.after}`}>
        Después
      </span>
      <div className="pointer-events-none absolute inset-y-0 w-0.5 -translate-x-1/2 bg-white shadow-[0_0_0_1px_rgba(16,24,40,0.15)]" style={{ left: `${position}%` }}>
        <span className="absolute left-1/2 top-1/2 flex h-9 w-9 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full bg-white text-ink-700 shadow-[0_2px_10px_rgba(16,24,40,0.25)]">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="m9 7-5 5 5 5M15 7l5 5-5 5" />
          </svg>
        </span>
      </div>
      <input
        type="range"
        min={0}
        max={100}
        value={Math.round(position)}
        onChange={(event) => setPosition(Number(event.target.value))}
        aria-label="Cuánto se ve de antes y de después"
        className="sr-only"
      />
    </div>
  );
}

function Zoom({ src, onClose }: { src: string; onClose: () => void }) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Captura en grande"
      onClick={onClose}
      onKeyDown={(event) => event.key === "Escape" && onClose()}
      tabIndex={-1}
      ref={(node) => node?.focus()}
      className="fixed inset-0 z-50 flex cursor-zoom-out items-center justify-center bg-ink-950/80 p-4 outline-none sm:p-10"
    >
      <img src={src} alt="" className="max-h-full max-w-full rounded-xl shadow-2xl" />
    </div>
  );
}
