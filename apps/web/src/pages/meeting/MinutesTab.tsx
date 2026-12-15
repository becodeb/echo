import { useEffect, useRef, useState } from "react";
import { StatusIcons, StatusPill } from "../../components/MeetingStatus";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { MinutesOut } from "../../api/types";
import { Badge, Button, Card, EmptyState, Spinner, formatMs } from "../../components/ui";
import { ExportMenu } from "../../components/ExportMenu";
import { MarkdownView } from "../../components/MarkdownView";
import { InterviewReview } from "../../components/InterviewReview";
import { ActaFormatted } from "../../components/actaFormat";
import { ActaNumberCard, GenerateActaModal } from "../../components/ActaNumber";

// ── Acta ─────────────────────────────────────────────────────────

// Muestra el texto de a poco, alcanzando lo que llegó en ~0,6 s: el borrador
// llega por pedazos y así se ve escribirse en vez de saltar de a bloques.
function useTypewriter(target: string): string {
  const [shown, setShown] = useState(target);
  const shownRef = useRef(target);
  useEffect(() => {
    // Temporizador y no requestAnimationFrame: ese se frena con la pestaña
    // atrás y el acta se quedaba en las primeras líneas.
    const timer = window.setInterval(() => {
      const current = shownRef.current;
      // Si la IA empezó de nuevo (otro modelo), se arranca desde lo que coincide.
      let common = 0;
      while (common < current.length && common < target.length && current[common] === target[common]) common++;
      const remaining = target.length - common;
      if (remaining <= 0 && common === current.length) {
        window.clearInterval(timer);
        return;
      }
      const next = target.slice(0, common + Math.max(1, Math.ceil(remaining / 20)));
      shownRef.current = next;
      setShown(next);
    }, 30);
    return () => window.clearInterval(timer);
  }, [target]);
  return shown;
}

function DraftView({ markdown }: { markdown: string }) {
  const shown = useTypewriter(markdown);
  return (
    <ActaFormatted>
      <MarkdownView markdown={shown} />
      <span className="ml-0.5 inline-block h-4 w-0.5 animate-pulse bg-ink-400 align-middle" aria-hidden />
    </ActaFormatted>
  );
}

export function MinutesTab({ meetingId, minutesTitle }: { meetingId: string; minutesTitle: string }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  // "Hacer el acta" / "Regenerar" pasan por una ventana que pide el número
  // (y, si se quiere, qué tiene que estar y qué no).
  const [asking, setAsking] = useState(false);
  const [editingNumber, setEditingNumber] = useState(false);

  const { data: minutes, isLoading } = useQuery({
    queryKey: ["minutes", meetingId],
    queryFn: () => api<MinutesOut | null>(`/api/meetings/${meetingId}/minutes`),
    // Generar el acta es una tarea de fondo: sin esto la pantalla se queda en
    // "generando" hasta que la persona recarga a mano.
    // Mientras se escribe se pide seguido: el borrador aparece casi en vivo.
    refetchInterval: (query) =>
      query.state.data?.generation_status === "generating"
        ? 700
        : query.state.data?.generation_status === "verifying"
          ? 3000
          : false,
  });

  const regenerate = useMutation({
    mutationFn: () => api(`/api/meetings/${meetingId}/minutes/generate`, { method: "POST" }),
    // Sin esto el estado en cache sigue siendo el viejo y el refetchInterval
    // nunca se enciende: al reintentar después de un fallo quedaba clavado.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["minutes", meetingId] }),
  });

  const saveEdit = useMutation({
    mutationFn: () =>
      api(`/api/meetings/${meetingId}/minutes/versions`, {
        method: "POST",
        body: JSON.stringify({ body_markdown: draft }),
      }),
    onSuccess: () => {
      setEditing(false);
      queryClient.invalidateQueries({ queryKey: ["minutes", meetingId] });
    },
  });

  const changeStatus = useMutation({
    mutationFn: (status: string) =>
      api(`/api/meetings/${meetingId}/minutes/status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["minutes", meetingId] }),
  });

  if (isLoading) {
    return <div className="flex justify-center py-16 text-ink-300"><Spinner className="h-6 w-6" /></div>;
  }

  const generating =
    minutes?.generation_status === "generating" || regenerate.isPending || regenerate.isSuccess;
  const generationFailed = minutes?.generation_status === "failed";
  const verifying = minutes?.generation_status === "verifying";
  // Un acta normal sale en 1 a 3 minutos. Si "genera" hace más de 10, lo más
  // probable es que el proceso haya muerto en un reinicio: se ofrece reintentar.
  const stuck =
    minutes?.generation_status === "generating" &&
    !!minutes.generation_started_at &&
    Date.now() - new Date(minutes.generation_started_at).getTime() > 10 * 60_000 &&
    !regenerate.isPending;
  const retryStuck = stuck && (
    <div className="mt-3 flex flex-wrap items-center justify-center gap-2 text-sm">
      <span className="text-ink-500">Está tardando más de lo normal.</span>
      <Button variant="soft" onClick={() => regenerate.mutate()}>Reintentar</Button>
    </div>
  );

  const liveDraft = minutes?.generation_status === "generating" ? minutes.draft_markdown : null;

  if (!minutes || !minutes.version) {
    if (generating && !generationFailed && liveDraft) {
      return (
        <div className="space-y-4">
          <div className="flex items-center gap-2 rounded-xl bg-ink-50 px-4 py-3 text-sm text-ink-600">
            <Spinner /> Echo está escribiendo el acta…
          </div>
          <Card>
            <DraftView markdown={liveDraft} />
          </Card>
        </div>
      );
    }
    if (generating && !generationFailed) {
      return (
        <Card>
          <EmptyState title="Echo está redactando el acta…" mood="thinking">
            <p>Lee la transcripción y arma el acta con el formato de tu organización. Suele estar en menos de un minuto.</p>
            {retryStuck}
          </EmptyState>
        </Card>
      );
    }
    return (
      <Card>
        <EmptyState
          title={generationFailed ? "No se pudo generar el acta" : "Todavía no hay acta"}
          mood={generationFailed ? "error" : "idle"}
        >
          <p className="mb-4">
            {generationFailed
              ? minutes?.generation_error
              : "Echo arma el acta al finalizar la reunión (requiere IA configurada). Si no está, hacela desde acá."}
          </p>
          <Button
            onClick={() => (generationFailed ? regenerate.mutate() : setAsking(true))}
            disabled={regenerate.isPending}
          >
            {regenerate.isPending ? <Spinner /> : generationFailed ? "Reintentar" : "Hacer el acta"}
          </Button>
          {asking && (
            <GenerateActaModal
              meetingId={meetingId}
              currentNumber={minutes?.number ?? null}
              regenerating={false}
              onClose={() => setAsking(false)}
            />
          )}
          {regenerate.isError && (
            <p className="mt-2 text-sm text-red-600">
              {regenerate.error instanceof Error ? regenerate.error.message : "No se pudo iniciar la generación"}
            </p>
          )}
        </EmptyState>
      </Card>
    );
  }

  const statusBadge = {
    draft: <StatusPill tone="muted" icon={StatusIcons.pencil}>Borrador</StatusPill>,
    in_review: <StatusPill tone="warn">En revisión</StatusPill>,
    approved: <StatusPill tone="done" icon={StatusIcons.check}>Aprobada</StatusPill>,
  }[minutes.status];

  const verification = minutes.version.verification ?? [];
  const weak = verification.filter((claim) => claim.status !== "verified");
  const interview = minutes.version.blocks?.kind === "entrevista" ? minutes.version.blocks.fields : null;

  const numberCard = (minutes.number == null || editingNumber) && !editing && (
    <ActaNumberCard
      meetingId={meetingId}
      current={minutes.number}
      onDone={minutes.number != null ? () => setEditingNumber(false) : undefined}
    />
  );
  const askModal = asking && (
    <GenerateActaModal
      meetingId={meetingId}
      currentNumber={minutes.number}
      regenerating
      onClose={() => setAsking(false)}
    />
  );

  // Acta de entrevista (formulario del colegio): se revisa campo por campo y
  // la confirma quien grabó; recién ahí se imprime.
  if (interview) {
    return (
      <div className="space-y-4">
        {generating && !generationFailed && (
          <div className="flex items-center gap-2 rounded-xl bg-ink-50 px-4 py-3 text-sm text-ink-600">
            <Spinner /> Echo está redactando una versión nueva…
          </div>
        )}
        {numberCard}
        {askModal}
        <InterviewReview
          key={minutes.version.version}
          meetingId={meetingId}
          minutes={minutes}
          fields={interview}
        />
        {minutes.status !== "approved" && weak.length > 0 && (
          <Card className="border-amber-200 bg-amber-50/50">
            <h3 className="mb-2 text-sm font-semibold text-amber-800">
              Antes de confirmar, revisá {weak.length === 1 ? "esta afirmación" : "estas afirmaciones"}: Echo no
              {weak.length === 1 ? " la encontró clara" : " las encontró claras"} en la grabación
            </h3>
            <ul className="space-y-1.5 text-sm text-amber-800">
              {weak.map((claim, index) => (
                <li key={index}>
                  ⚠ {claim.claim}
                  {claim.evidence_ms != null && <span className="ml-2 font-mono text-xs">{formatMs(claim.evidence_ms)}</span>}
                </li>
              ))}
            </ul>
          </Card>
        )}
        <div className="flex justify-end">
          {minutes.number != null && !editingNumber && (
            <Button variant="ghost" onClick={() => setEditingNumber(true)}>
              Cambiar el N.º de acta
            </Button>
          )}
          <Button variant="ghost" onClick={() => setAsking(true)} disabled={regenerate.isPending}>
            Volver a generar con IA
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {generationFailed && (
        <div className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
          <span className="font-medium">No se pudo regenerar el acta.</span>{" "}
          {minutes.generation_error} Abajo seguís viendo la última versión que sí se generó.
        </div>
      )}
      {generating && !generationFailed && (
        <div className="flex items-center gap-2 rounded-xl bg-ink-50 px-4 py-3 text-sm text-ink-600">
          <Spinner /> Echo está redactando una versión nueva…
        </div>
      )}
      {verifying && !generating && (
        <div className="flex items-center gap-2 rounded-xl bg-ink-50 px-4 py-3 text-sm text-ink-600">
          <Spinner /> El acta ya está lista. Echo sigue verificando cada afirmación contra el transcript…
        </div>
      )}
      {numberCard}
      {askModal}
      <div className="flex flex-wrap items-center gap-2">
        {minutes.number != null && (
          <button type="button" onClick={() => setEditingNumber(true)} title="Cambiar el número">
            <Badge tone="indigo">Acta N.º {minutes.number}</Badge>
          </button>
        )}
        {statusBadge}
        <span className="text-xs text-ink-400">
          v{minutes.version.version} · {minutes.version.note}
          {minutes.version.model_used && ` · ${minutes.version.model_used}`}
        </span>
        <div className="ml-auto flex flex-wrap gap-2">
          {!editing && (
            <>
              <Link to={`/meetings/${meetingId}/acta?print=1`} target="_blank" rel="noopener">
                <Button>Imprimir</Button>
              </Link>
              <Button variant="soft" onClick={() => { setDraft(minutes.version!.body_markdown); setEditing(true); }}>
                Editar
              </Button>
              {minutes.status !== "approved" && (
                <Button variant="soft" onClick={() => changeStatus.mutate(minutes.status === "draft" ? "in_review" : "approved")}>
                  {minutes.status === "draft" ? "Enviar a revisión" : "Aprobar"}
                </Button>
              )}
              <Button variant="soft" onClick={() => setAsking(true)} disabled={regenerate.isPending}>
                Regenerar
              </Button>
              <ExportMenu meetingId={meetingId} kind="minutes" title={minutesTitle} />
            </>
          )}
        </div>
      </div>

      {weak.length > 0 && !editing && (
        <Card className="border-amber-200 bg-amber-50/50">
          <h3 className="mb-2 text-sm font-semibold text-amber-800">
            Verificación: {weak.length} {weak.length === 1 ? "afirmación necesita" : "afirmaciones necesitan"} revisión
          </h3>
          <ul className="space-y-1.5 text-sm">
            {verification.map((claim, index) => (
              <li key={index} className="flex items-start gap-2">
                <span>{claim.status === "verified" ? "✓" : claim.status === "weak" ? "⚠" : "✗"}</span>
                <span className={claim.status === "verified" ? "text-emerald-800" : "text-amber-800"}>
                  {claim.claim}
                  {claim.evidence_ms != null && (
                    <span className="ml-2 font-mono text-xs">{formatMs(claim.evidence_ms)}</span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {editing ? (
        <Card>
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            rows={24}
            className="w-full rounded-xl border border-ink-200 p-4 font-mono text-sm leading-relaxed focus:border-accent-500 focus:outline-none"
          />
          <div className="mt-3 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setEditing(false)}>Cancelar</Button>
            <Button onClick={() => saveEdit.mutate()} disabled={saveEdit.isPending}>
              {saveEdit.isPending ? <Spinner /> : "Guardar nueva versión"}
            </Button>
          </div>
        </Card>
      ) : liveDraft ? (
        <Card>
          <DraftView markdown={liveDraft} />
        </Card>
      ) : (
        <Card>
          {/* Con la letra e interlineado que la sede eligió para sus actas. */}
          <ActaFormatted>
            <MarkdownView markdown={minutes.version.body_markdown} />
          </ActaFormatted>
        </Card>
      )}

      {minutes.versions.length > 1 && (
        <details className="text-sm text-ink-500">
          <summary className="cursor-pointer font-medium">Historial de versiones</summary>
          <ul className="mt-2 space-y-1">
            {minutes.versions.map((version) => (
              <li key={version.version}>
                v{version.version} — {version.note} —{" "}
                {new Date(version.created_at).toLocaleString("es")}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
