import { useState } from "react";
import { Link } from "react-router-dom";
import { BeforeAfter } from "../components/BeforeAfter";
import { AREA_LABEL, type ChangeArea, type ChangeItem, formatReleaseDate, RELEASES } from "../changelog/entries";

const AREA_TONE: Record<ChangeArea, string> = {
  producto: "bg-accent-50 text-accent-700",
  confiabilidad: "bg-emerald-50 text-emerald-700",
  "por-dentro": "bg-ink-100 text-ink-600",
};

type Filter = ChangeArea | "todo";

/** Qué cambió en Echo, con capturas de antes y después. Los datos están en changelog/entries.ts. */
export default function Changelog() {
  const [filter, setFilter] = useState<Filter>("todo");
  const filters: { id: Filter; label: string }[] = [
    { id: "todo", label: "Todo" },
    ...(Object.keys(AREA_LABEL) as ChangeArea[]).map((id) => ({ id, label: AREA_LABEL[id] })),
  ];

  return (
    <div className="mx-auto max-w-5xl px-4 py-8 sm:px-8 sm:py-10">
      <header className="space-y-2">
        <p className="text-sm font-medium text-accent-600">Novedades</p>
        <h1 className="text-3xl font-semibold tracking-tight text-ink-900">Qué cambió en Echo</h1>
        <p className="max-w-2xl text-[15px] text-ink-600">
          Cada cambio con una captura de cómo era y cómo es ahora. Arrastrá la línea del medio para comparar, o tocá una captura
          para verla en grande.
        </p>
      </header>

      <div role="radiogroup" aria-label="Filtrar por tipo de cambio" className="mt-6 flex flex-wrap gap-2">
        {filters.map((option) => (
          <button
            key={option.id}
            type="button"
            role="radio"
            aria-checked={filter === option.id}
            onClick={() => setFilter(option.id)}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium transition-colors ${
              filter === option.id ? "bg-ink-900 text-white" : "bg-ink-100 text-ink-700 hover:bg-ink-200"
            }`}
          >
            {option.label}
          </button>
        ))}
      </div>

      <div className="mt-8 space-y-14">
        {RELEASES.map((release) => {
          const items = release.items.filter((item) => filter === "todo" || item.area === filter);
          if (items.length === 0) return null;
          // Puede haber varias tandas el mismo día: la fecha sola se repetía.
          const id = `release-${release.date}-${release.items[0].id}`;
          return (
            <section key={id} aria-labelledby={id} className="space-y-6">
              <div className="space-y-2 border-b border-ink-100 pb-5">
                <p className="text-sm text-ink-500">
                  <time dateTime={release.date}>{formatReleaseDate(release.date)}</time>
                  {release.pr && (
                    <>
                      {" · "}
                      <a href={release.pr.url} target="_blank" rel="noreferrer" className="hover:text-ink-800 hover:underline">
                        PR {release.pr.number}
                      </a>
                    </>
                  )}
                </p>
                <h2 id={id} className="text-xl font-semibold tracking-tight text-ink-900">
                  {release.title}
                </h2>
                <p className="max-w-3xl text-[15px] text-ink-600">{release.summary}</p>
                <nav aria-label="Cambios de esta tanda" className="flex flex-wrap gap-x-4 gap-y-1 pt-1 text-sm">
                  {items.map((item) => (
                    <a key={item.id} href={`#${item.id}`} className="text-ink-500 hover:text-ink-900 hover:underline">
                      {item.title}
                    </a>
                  ))}
                </nav>
              </div>
              {items.map((item) => (
                <ChangeCard key={item.id} item={item} />
              ))}
            </section>
          );
        })}
      </div>
    </div>
  );
}

function ChangeCard({ item }: { item: ChangeItem }) {
  return (
    <article
      id={item.id}
      className="scroll-mt-20 rounded-3xl border border-ink-100/80 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)] sm:p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1 space-y-1.5">
          <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${AREA_TONE[item.area]}`}>
            {AREA_LABEL[item.area]}
          </span>
          <h3 className="text-lg font-semibold tracking-tight text-ink-900">{item.title}</h3>
        </div>
        {item.link && (
          <Link to={item.link.to} className="shrink-0 rounded-full bg-ink-100 px-3.5 py-1.5 text-sm font-medium text-ink-800 hover:bg-ink-200">
            {item.link.label}
          </Link>
        )}
      </div>
      <p className="mt-2 max-w-3xl text-[15px] leading-relaxed text-ink-700">{item.summary}</p>
      {item.details && (
        <ul className="mt-3 max-w-3xl list-disc space-y-1 pl-5 text-sm text-ink-600 marker:text-ink-300">
          {item.details.map((detail) => (
            <li key={detail}>{detail}</li>
          ))}
        </ul>
      )}
      {item.visuals && (
        <div className="mt-5 space-y-6">
          {item.visuals.map((visual) => (
            <BeforeAfter key={visual.after} visual={visual} title={item.title} />
          ))}
        </div>
      )}
    </article>
  );
}
