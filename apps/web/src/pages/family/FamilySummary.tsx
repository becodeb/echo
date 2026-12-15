import { useEffect, useRef, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { FamilySummaryOut } from "../../api/types";
import { Button, Spinner } from "../../components/ui";
import { ErrorText, Section, ago } from "./parts";

// ── Resumen de IA ────────────────────────────────────────────────

function SummaryList({ title, items, tone = "text-ink-300" }: { title: string; items: string[]; tone?: string }) {
  if (items.length === 0) return null;
  return (
    <div className="space-y-1.5">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-500">{title}</h3>
      <ul className="space-y-1 text-sm text-ink-700">
        {items.map((item, index) => (
          <li key={index} className="flex gap-2">
            <span aria-hidden className={tone}>
              •
            </span>
            <span className="min-w-0 break-words">{item}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function FamilySummary({ familyId, canGenerate }: { familyId: string; canGenerate: boolean }) {
  const queryClient = useQueryClient();
  const { data: state, isLoading } = useQuery({
    queryKey: ["family-summary", familyId],
    queryFn: () => api<FamilySummaryOut>(`/api/families/${familyId}/summary`),
  });
  const generate = useMutation({
    mutationFn: () => api<FamilySummaryOut>(`/api/families/${familyId}/summary`, { method: "POST" }),
    onSuccess: (next) => queryClient.setQueryData(["family-summary", familyId], next),
  });

  // Sin resumen, o con reuniones nuevas: se arma solo, una vez por visita.
  const tried = useRef<string | null>(null);
  useEffect(() => {
    if (!state || !canGenerate || !state.ai_configured) return;
    if (state.status !== "none" && state.status !== "stale") return;
    const key = `${familyId}:${state.meetings_available}`;
    if (tried.current === key) return;
    tried.current = key;
    generate.mutate();
  }, [state, canGenerate, familyId, generate]);

  const summary = state?.summary;
  const busy = generate.isPending;

  let note: ReactNode = null;
  if (state && summary) {
    note = (
      <>
        Con {state.meetings_used} {state.meetings_used === 1 ? "reunión" : "reuniones"}
        {state.generated_at && ` · ${ago(state.generated_at)}`}
        {state.status === "stale" &&
          ` · hay ${state.new_meetings} ${state.new_meetings === 1 ? "reunión nueva" : "reuniones nuevas"}`}
        {state.status === "outdated" && " · cambió un acta o una tarea desde entonces"}
      </>
    );
  }

  return (
    <Section
      title="Resumen de Echo"
      action={
        state && state.status !== "empty" && state.ai_configured && canGenerate ? (
          <Button variant="soft" className="min-h-8 px-3 py-1 text-xs" onClick={() => generate.mutate()} disabled={busy}>
            {busy ? <Spinner /> : summary ? "Actualizar" : "Generar"}
          </Button>
        ) : null
      }
    >
      {isLoading ? (
        <div className="flex justify-center py-6 text-ink-300">
          <Spinner className="h-5 w-5" />
        </div>
      ) : !state || state.status === "empty" ? (
        <p className="text-sm text-ink-500">
          Cuando haya reuniones de la familia con resumen o acta, Echo arma acá qué se viene trabajando, los
          acuerdos y lo que quedó pendiente.
        </p>
      ) : !summary ? (
        busy ? (
          <p className="flex items-center gap-2 text-sm text-ink-500">
            <Spinner /> Leyendo {state.meetings_available}{" "}
            {state.meetings_available === 1 ? "reunión" : "reuniones"} para armar el resumen…
          </p>
        ) : !state.ai_configured ? (
          <p className="text-sm text-ink-500">Para el resumen hace falta un modelo de IA (Ajustes → IA).</p>
        ) : (
          <p className="text-sm text-ink-500">
            Todavía no hay resumen de esta familia.
            {!canGenerate && " Lo puede generar cualquiera del equipo con permiso de edición."}
          </p>
        )
      ) : (
        <div className={`space-y-4 transition-opacity ${busy ? "opacity-60" : ""}`}>
          {summary.overview && <p className="text-[15px] leading-relaxed text-ink-800">{summary.overview}</p>}
          <div className="grid gap-4 md:grid-cols-2">
            <SummaryList title="Qué se viene trabajando" items={summary.working_on} />
            <SummaryList title="Acuerdos" items={summary.agreements} tone="text-emerald-500" />
            <SummaryList title="Pendientes" items={summary.pending} tone="text-amber-500" />
            <SummaryList title="Para tener en cuenta" items={summary.alerts} tone="text-red-500" />
          </div>
          <p className="text-xs text-ink-400">
            {busy ? "Actualizando…" : note} · Armado con las reuniones que ves vos.
          </p>
        </div>
      )}
      <ErrorText error={generate.error} />
    </Section>
  );
}
