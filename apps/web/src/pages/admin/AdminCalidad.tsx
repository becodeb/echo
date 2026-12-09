import { Fragment, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { AdminOrgOut } from "../../api/types";
import { Select } from "../../components/Select";
import { Card, EmptyState, Spinner } from "../../components/ui";
import { Chip } from "../settings/Positions";
import { betterWord, bucketDelta, formatMetric, isThin, type Bucket, type Metric } from "./quality";

/**
 * Medidor de calidad: ¿lo que deployamos mejora o empeora Echo?
 *
 * Las mismas métricas por semana, por día o entre un cambio y el siguiente.
 * Cada número se compara con el de la columna anterior: verde si mejoró, rojo
 * si empeoró (según la métrica, "mejor" es más o es menos).
 */

interface Change {
  at: string;
  title: string;
  detail: string;
}

interface Report {
  since: string;
  min_sample: number;
  groq_daily_cap: number;
  metrics: Metric[];
  changes: Change[];
  weeks: Bucket[];
  days: Bucket[];
  periods: Bucket[];
  thumbs_down_reasons: { key: string; label: string; count: number }[];
  review: ReviewItem[];
}

/** Una reunión reciente con algo para mirar (services/quality.review_list). */
interface ReviewItem {
  id: string;
  at: string;
  title: string | null;
  organization: string | null;
  minutes: number;
  problems: string[];
}

type View = "weeks" | "days" | "periods";

const VIEWS: { id: View; label: string }[] = [
  { id: "periods", label: "Entre cambios" },
  { id: "weeks", label: "Por semana" },
  { id: "days", label: "Por día" },
];

const RANGES = [
  { value: "8", label: "8 semanas" },
  { value: "12", label: "12 semanas" },
  { value: "26", label: "6 meses" },
];

const changeDate = (iso: string) =>
  new Date(iso).toLocaleString("es-AR", {
    day: "numeric",
    month: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "America/Argentina/Buenos_Aires",
  });

function ChangeMark({ index }: { index: number }) {
  return (
    <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-accent-600 px-1 text-[11px] font-semibold text-white">
      {index + 1}
    </span>
  );
}

function Cell({ metric, bucket, previous, report }: { metric: Metric; bucket: Bucket; previous: Bucket[]; report: Report }) {
  const value = bucket.values[metric.key];
  const sample = bucket.samples[metric.key] ?? 0;
  if (value == null) return <td className="px-3 py-2.5 text-right text-ink-300">—</td>;
  // Un porcentaje sobre una o dos reuniones no dice nada: se ve, pero apagado.
  const thin = isThin(metric, bucket, report.min_sample);
  const delta = bucketDelta(metric, bucket, previous, report.min_sample);
  const overCap = metric.key === "groq_peak" && value >= report.groq_daily_cap * 0.8;
  const tone = delta?.verdict === "better" ? "text-emerald-700" : delta?.verdict === "worse" ? "text-red-600" : "text-ink-400";
  return (
    <td
      className="px-3 py-2.5 text-right align-top tabular-nums"
      title={thin ? `Sale de ${sample} ${sample === 1 ? "caso" : "casos"}: muy poco para sacar conclusiones` : `Sale de ${sample} casos`}
    >
      <span className={`font-medium ${thin ? "text-ink-300" : overCap ? "text-red-600" : "text-ink-900"}`}>
        {formatMetric(metric, value)}
      </span>
      {delta && (
        <span className={`block text-[11px] leading-tight ${tone}`}>
          {delta.arrow} {delta.text}
        </span>
      )}
    </td>
  );
}

export function AdminCalidad() {
  const [org, setOrg] = useState("");
  const [weeks, setWeeks] = useState("8");
  const [view, setView] = useState<View>("periods");
  const { data: orgs } = useQuery({
    queryKey: ["admin-orgs"],
    queryFn: () => api<AdminOrgOut[]>("/api/admin/organizations", { skipOrg: true }),
  });
  const { data, isLoading, isError, error, isFetching } = useQuery({
    queryKey: ["admin-quality", org, weeks],
    queryFn: () =>
      api<Report>(`/api/admin/quality?weeks=${weeks}${org ? `&org_id=${org}` : ""}`, { skipOrg: true }),
    placeholderData: (previous) => previous,
  });

  if (isLoading) {
    return (
      <div className="flex justify-center py-16 text-ink-300">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }
  if (isError || !data) {
    return (
      <Card>
        <EmptyState title="No se pudo cargar" mood="error">
          <p>{error instanceof Error ? error.message : "Probá de nuevo en un momento."}</p>
        </EmptyState>
      </Card>
    );
  }

  const buckets = data[view];
  const groups = [...new Set(data.metrics.map((metric) => metric.group))];
  const shownChanges = data.changes
    .map((change, index) => ({ ...change, index }))
    .filter((change) => new Date(change.at) >= new Date(`${data.since}T00:00:00-03:00`));
  const sedes = [
    { value: "", label: "Todas las sedes" },
    ...(orgs ?? []).filter((item) => item.meetings > 0).map((item) => ({ value: item.id, label: item.name })),
  ];

  return (
    <div className="space-y-5">
      <p className="max-w-3xl text-sm leading-relaxed text-ink-500">
        Sale de lo que la gente ya hace en Echo: lo que corrige después de una reunión (nombres, acta, tareas) y lo que
        tarda y cuesta procesarla. Cada número se compara con la columna de al lado:{" "}
        <span className="font-medium text-emerald-700">verde si mejoró</span>,{" "}
        <span className="font-medium text-red-600">rojo si empeoró</span>. En gris claro, lo que sale de menos de{" "}
        {data.min_sample} casos.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Cómo agrupar" className="flex flex-wrap gap-1.5">
          {VIEWS.map((item) => (
            <Chip key={item.id} active={view === item.id} onClick={() => setView(item.id)}>
              {item.label}
            </Chip>
          ))}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {isFetching && <Spinner />}
          <Select value={org} onChange={setOrg} options={sedes} ariaLabel="Sede" size="sm" className="min-w-48" />
          <Select value={weeks} onChange={setWeeks} options={RANGES} ariaLabel="Cuánto para atrás" size="sm" />
        </div>
      </div>

      {shownChanges.length > 0 && (
        <section className="rounded-3xl border border-ink-100 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
          <h2 className="text-[15px] font-semibold text-ink-900">Qué cambió y cuándo</h2>
          <ol className="mt-3 space-y-2.5">
            {shownChanges.map((change) => (
              <li key={change.at} className="flex gap-3 text-sm">
                <span className="pt-0.5"><ChangeMark index={change.index} /></span>
                <span>
                  <span className="font-medium text-ink-900">{change.title}</span>
                  <span className="text-ink-400"> · {changeDate(change.at)}</span>
                  <span className="block text-xs leading-relaxed text-ink-500">{change.detail}</span>
                </span>
              </li>
            ))}
          </ol>
          <p className="mt-3 text-xs text-ink-400">
            {view === "periods"
              ? "Cada columna va de un cambio al siguiente: el número del encabezado dice qué cambio se está evaluando."
              : "El número en el encabezado de una columna marca que ese cambio salió en ese período."}
          </p>
        </section>
      )}

      <div className="overflow-x-auto rounded-3xl border border-ink-100 bg-white shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
        <table className="w-full min-w-max border-collapse text-sm">
          <thead>
            <tr className="border-b border-ink-100 text-xs text-ink-500">
              <th scope="col" className="sticky left-0 z-10 w-96 min-w-80 bg-white px-5 py-3 text-left font-medium">
                Métrica
              </th>
              {buckets.map((bucket) => (
                <th key={bucket.start} scope="col" className="px-3 py-3 text-right align-bottom font-medium whitespace-nowrap">
                  {bucket.changes.length > 0 && (
                    <span className="mb-1 flex justify-end gap-1">
                      {bucket.changes.map((index) => (
                        <span key={index} title={data.changes[index]?.title}>
                          <ChangeMark index={index} />
                        </span>
                      ))}
                    </span>
                  )}
                  {bucket.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {groups.map((group) => (
              <Fragment key={group}>
                <tr className="bg-ink-50/70">
                  <th
                    scope="colgroup"
                    colSpan={buckets.length + 1}
                    className="sticky left-0 px-5 py-2 text-left text-xs font-semibold tracking-wide text-ink-600 uppercase"
                  >
                    {group}
                  </th>
                </tr>
                {data.metrics
                  .filter((metric) => metric.group === group)
                  .map((metric) => (
                    <tr key={metric.key} className="border-t border-ink-100 align-top">
                      <th scope="row" className="sticky left-0 z-10 w-96 min-w-80 bg-white px-5 py-2.5 text-left font-normal">
                        <span className="font-medium text-ink-900">{metric.label}</span>
                        {metric.better && (
                          <span className="ml-1.5 text-[11px] whitespace-nowrap text-ink-400">{betterWord(metric)}</span>
                        )}
                        <span className="mt-0.5 block text-xs leading-snug text-ink-500">{metric.help}</span>
                      </th>
                      {buckets.map((bucket, index) => (
                        <Cell key={bucket.start} metric={metric} bucket={bucket} previous={buckets.slice(0, index)} report={data} />
                      ))}
                    </tr>
                  ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      <section className="rounded-3xl border border-ink-100 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
        <h2 className="text-[15px] font-semibold text-ink-900">Reuniones para revisar</h2>
        <p className="mt-0.5 text-xs text-ink-500">
          Las de los últimos 14 días con algo raro. Si avisan de un problema, buscala acá: dice qué se ve mal.
        </p>
        {data.review.length === 0 ? (
          <p className="mt-3 text-sm text-ink-500">Ninguna: todas salieron sin nada para mirar.</p>
        ) : (
          <ul className="mt-3 divide-y divide-ink-100">
            {data.review.map((item) => (
              <li key={item.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2.5 text-sm">
                <span className="w-28 shrink-0 tabular-nums text-ink-500">{changeDate(item.at)}</span>
                <span className="min-w-48 flex-1">
                  <span className="font-medium text-ink-900">{item.title || "Sin título"}</span>
                  <span className="ml-1.5 text-xs text-ink-400">
                    {[item.organization, `${item.minutes} min`, item.id.slice(0, 8)].filter(Boolean).join(" · ")}
                  </span>
                </span>
                <span className="flex flex-wrap gap-1.5">
                  {item.problems.map((problem) => (
                    <span key={problem} className="rounded-full bg-amber-50 px-2 py-0.5 text-xs text-amber-800">
                      {problem}
                    </span>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {data.thumbs_down_reasons.length > 0 && (
        <section className="rounded-3xl border border-ink-100 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
          <h2 className="text-[15px] font-semibold text-ink-900">Por qué dijeron que no salió bien</h2>
          <ul className="mt-2 space-y-1 text-sm text-ink-700">
            {data.thumbs_down_reasons.map((reason) => (
              <li key={reason.key} className="flex justify-between gap-4">
                <span>{reason.label}</span>
                <span className="tabular-nums text-ink-500">{reason.count}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <p className="max-w-3xl text-xs leading-relaxed text-ink-400">
        Una corrección cuenta en la reunión que corrige, no el día en que se hizo: si hoy editan un acta de la semana
        pasada, cambia la semana pasada. Por eso los números de los últimos días todavía se pueden mover. No entran las
        reuniones borradas ni las que no se terminaron.
      </p>
    </div>
  );
}
