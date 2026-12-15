import { useEffect, useMemo, useRef, useState } from "react";
import { keepPreviousData, useInfiniteQuery, useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { MeetingOut, SegmentOut } from "../../api/types";
import { Badge, Button, EmptyState, Modal, Spinner, formatMs } from "../../components/ui";
import { ExportMenu } from "../../components/ExportMenu";
import { Select } from "../../components/Select";
import { transcriptQuery, type TranscriptPage } from "../../lib/prefetch";
import { useDebounced } from "../../lib/useDebounced";

// ── Transcript ───────────────────────────────────────────────────

export function TranscriptTab({
  meeting,
  jumpMs,
  onRefetch,
}: {
  meeting: MeetingOut;
  jumpMs: number | null;
  onRefetch: () => void;
}) {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  // Buscar espera a que se deje de tipear: antes salía un pedido por tecla.
  const term = useDebounced(search.trim(), 250);
  // En caché: volver a la reunión (o abrirla después de pasarle el mouse en
  // la lista) muestra el transcript al instante y lo revalida de fondo.
  const transcript = useInfiniteQuery({ ...transcriptQuery(meeting.id, term), placeholderData: keepPreviousData });
  const pages = useMemo(() => transcript.data?.pages.flatMap((page) => page.segments) ?? [], [transcript.data]);
  const [editing, setEditing] = useState<SegmentOut | null>(null);
  const [editText, setEditText] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const lowConfidence = pages.filter((segment) => segment.confidence != null && segment.confidence < 0.5).length;

  const speakerById = useMemo(() => {
    const map = new Map<string, { name: string; color: string }>();
    for (const speaker of meeting.speakers) {
      map.set(speaker.id, { name: speaker.display_name || speaker.label, color: speaker.color });
    }
    return map;
  }, [meeting.speakers]);

  // Cuando termina de procesarse, el transcript final reemplaza al de en vivo.
  // Solo ante un cambio: al abrir la reunión vale lo que ya estaba en caché.
  const progress = [meeting.status, meeting.processing_state?.stage, meeting.meta?.text_status, meeting.meta?.people_status].join("|");
  const lastProgress = useRef(progress);
  useEffect(() => {
    if (lastProgress.current === progress) return;
    lastProgress.current = progress;
    queryClient.invalidateQueries({ queryKey: ["transcript", meeting.id] });
  }, [queryClient, meeting.id, progress]);

  useEffect(() => {
    if (jumpMs == null || pages.length === 0) return;
    const target = pages.find((segment) => segment.start_ms >= jumpMs - 500);
    if (target) {
      document.getElementById(`seg-${target.id}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [jumpMs, pages]);

  const saveEdit = useMutation({
    mutationFn: () =>
      api<SegmentOut>(`/api/meetings/${meeting.id}/transcript/${editing!.id}`, {
        method: "PATCH",
        body: JSON.stringify({ text: editText }),
      }),
    onSuccess: (updated) => {
      queryClient.setQueriesData<InfiniteData<TranscriptPage>>({ queryKey: ["transcript", meeting.id] }, (data) =>
        data && {
          ...data,
          pages: data.pages.map((page) => ({
            ...page,
            segments: page.segments.map((segment) => (segment.id === updated.id ? updated : segment)),
          })),
        },
      );
      setEditing(null);
    },
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <input
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Buscar en la transcripción…"
          className="w-64 rounded-xl border border-ink-200 px-3 py-1.5 text-sm focus:border-accent-500 focus:outline-none"
        />
        {lowConfidence > 0 && (
          <Badge tone="amber">{lowConfidence} fragmentos podrían necesitar revisión</Badge>
        )}
        <div className="ml-auto flex items-center gap-2">
          <ExportMenu meetingId={meeting.id} kind="transcript" title={meeting.title} />
        </div>
      </div>

      <SpeakerEditor meeting={meeting} onChanged={onRefetch} />

      <div ref={containerRef} className="space-y-4">
        {pages.map((segment) => {
          const speaker = segment.speaker_id ? speakerById.get(segment.speaker_id) : null;
          const highlighted = jumpMs != null && Math.abs(segment.start_ms - jumpMs) < 1500;
          return (
            <div
              key={segment.id}
              id={`seg-${segment.id}`}
              className={`transcript-row group rounded-xl px-3 py-2 transition-colors ${highlighted ? "bg-accent-500/10" : "hover:bg-ink-50"}`}
            >
              <div className="mb-0.5 flex items-baseline gap-2 text-xs">
                <span className="font-mono tabular-nums text-ink-400">{formatMs(segment.start_ms)}</span>
                {speaker && (
                  <span className="font-semibold" style={{ color: speaker.color }}>
                    {speaker.name}
                  </span>
                )}
                {segment.edited && <span className="text-ink-300">(editado)</span>}
                {segment.confidence != null && segment.confidence < 0.5 && (
                  <span className="text-amber-500" title="Baja confianza">~</span>
                )}
                <button
                  onClick={() => {
                    setEditing(segment);
                    setEditText(segment.text);
                  }}
                  className="invisible ml-auto text-ink-400 hover:text-ink-700 group-hover:visible"
                >
                  Editar
                </button>
              </div>
              <p className="text-[15px] leading-relaxed text-ink-900">{segment.text}</p>
            </div>
          );
        })}
        {transcript.isPending && (
          <div className="flex justify-center py-10 text-ink-300">
            <Spinner className="h-6 w-6" />
          </div>
        )}
        {!transcript.isPending && pages.length === 0 && (
          <EmptyState title={term ? "Sin coincidencias" : "Sin transcripción"} mood="idle" />
        )}
        {transcript.hasNextPage && pages.length > 0 && (
          <div className="flex justify-center py-2">
            <Button variant="soft" onClick={() => transcript.fetchNextPage()} disabled={transcript.isFetchingNextPage}>
              {transcript.isFetchingNextPage ? <Spinner /> : "Cargar más"}
            </Button>
          </div>
        )}
      </div>

      <Modal open={!!editing} onClose={() => setEditing(null)} title="Editar fragmento" wide>
        <div className="space-y-4">
          <textarea
            value={editText}
            onChange={(event) => setEditText(event.target.value)}
            rows={4}
            className="w-full rounded-xl border border-ink-200 px-3 py-2 text-sm focus:border-accent-500 focus:outline-none"
          />
          <p className="text-xs text-ink-400">
            La versión original se conserva en el historial del fragmento.
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setEditing(null)}>Cancelar</Button>
            <Button onClick={() => saveEdit.mutate()} disabled={saveEdit.isPending}>
              {saveEdit.isPending ? <Spinner /> : "Guardar"}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

function SpeakerEditor({ meeting, onChanged }: { meeting: MeetingOut; onChanged: () => void }) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [name, setName] = useState("");
  // Unir: la misma persona quedó partida en dos (27/10: 4 participantes y 21
  // personas en una reunión de 2 horas, antes de unir los tramos por la voz).
  const [merging, setMerging] = useState(false);
  const [mergeFrom, setMergeFrom] = useState("");
  const [mergeInto, setMergeInto] = useState("");
  const [mergeError, setMergeError] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const merge = useMutation({
    mutationFn: () =>
      api(`/api/meetings/${meeting.id}/speakers/${mergeFrom}/merge`, {
        method: "POST",
        body: JSON.stringify({ into_speaker_id: mergeInto }),
      }),
    onSuccess: () => {
      setMerging(false);
      setMergeFrom("");
      setMergeInto("");
      // Los renglones de la persona unida ahora son de la otra.
      queryClient.invalidateQueries({ queryKey: ["transcript", meeting.id] });
      onChanged();
    },
    onError: (err) => setMergeError(err instanceof Error ? err.message : "No se pudo unir"),
  });

  if (meeting.speakers.length === 0) return null;

  const rename = async (speakerId: string, displayName = name, userId: string | null = null) => {
    await api(`/api/meetings/${meeting.id}/speakers/${speakerId}`, {
      method: "PATCH",
      body: JSON.stringify({ display_name: displayName, user_id: userId }),
    });
    setRenaming(null);
    onChanged();
  };
  const reject = async (speakerId: string) => {
    await api(`/api/meetings/${meeting.id}/speakers/${speakerId}/reject-suggestion`, { method: "POST" });
    onChanged();
  };
  const byVoice = meeting.speakers.some((speaker) => speaker.name_source === "voz");
  const speakerOptions = meeting.speakers.map((speaker) => ({
    value: speaker.id,
    label: speaker.display_name || speaker.label,
  }));

  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs font-medium text-ink-400">Quién habló (tocá para corregir):</span>
      {meeting.speakers.map((speaker) => (
        <span key={speaker.id}>
          {renaming === speaker.id ? (
            <form
              className="inline-flex items-center gap-1"
              onSubmit={(event) => {
                event.preventDefault();
                rename(speaker.id);
              }}
            >
              <input
                value={name}
                onChange={(event) => setName(event.target.value)}
                autoFocus
                className="w-44 max-w-full rounded border border-ink-200 px-2 py-0.5 text-base sm:text-xs"
              />
              <button type="submit" className="text-xs text-accent-600">OK</button>
            </form>
          ) : (
            <button
              onClick={() => {
                setRenaming(speaker.id);
                // Con una sugerencia de la IA, aceptarla es tocar y confirmar.
                setName(speaker.display_name || speaker.identity_suggestion?.person_name || "");
              }}
              className="inline-flex items-center gap-1.5 rounded-full border border-ink-200 px-2.5 py-1 text-xs font-medium text-ink-700 hover:border-ink-300"
              title="Ponerle nombre"
            >
              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: speaker.color }} />
              {speaker.display_name || speaker.label}
              {speaker.name_source === "voz" && <VoiceMark title="Reconocida por su voz (Mi voz)" />}
              {speaker.name_source === "dijo" && <span className="text-ink-400" title="Lo dijo al empezar">· lo dijo</span>}
            </button>
          )}
          {renaming !== speaker.id && !speaker.display_name && speaker.identity_suggestion?.person_name && (
            <span className="ml-1 inline-flex min-h-8 items-center gap-1 rounded-full bg-accent-50 py-1 pl-2.5 pr-1 text-xs font-medium text-accent-700">
              {/* Por la voz, sin porcentaje: el parecido no dice qué tan seguro es (27/10). */}
              {speaker.identity_suggestion.source === "voz" ? "¿Puede ser" : "¿Es"} {speaker.identity_suggestion.person_name}?
              {speaker.identity_suggestion.source !== "voz" && speaker.identity_suggestion.confidence != null && (
                <span className="font-normal text-accent-600/80">
                  {Math.round(speaker.identity_suggestion.confidence * 100)} %
                </span>
              )}
              <button
                onClick={() =>
                  rename(
                    speaker.id,
                    speaker.identity_suggestion?.person_name ?? "",
                    speaker.identity_suggestion?.user_id ?? null,
                  )
                }
                className="rounded-full px-2 py-0.5 hover:bg-accent-100"
                title="Confirmar"
              >
                Sí
              </button>
              <button
                onClick={() => reject(speaker.id)}
                className="rounded-full px-2 py-0.5 text-ink-500 hover:bg-accent-100"
                title="No es esta persona"
              >
                No
              </button>
            </span>
          )}
          {speaker.identity_suggestion?.voice_says && (
            <span className="ml-1 text-xs text-amber-700">(la voz parece de {speaker.identity_suggestion.voice_says})</span>
          )}
        </span>
      ))}
      {meeting.speakers.length > 1 && (
        <button
          onClick={() => {
            setMergeError(null);
            setMerging(true);
          }}
          className="rounded-full px-2.5 py-1 text-xs font-medium text-accent-600 hover:bg-accent-50"
        >
          Unir personas
        </button>
      )}
      {byVoice && (
        <span className="basis-full text-xs text-ink-400">
          <VoiceMark /> = reconocida por su voz. Si algo está mal, tocá el nombre y corregilo.
        </span>
      )}
      <Modal open={merging} onClose={() => setMerging(false)} title="Unir personas">
        <div className="space-y-4">
          <p className="text-sm text-ink-600">
            Si Echo separó a una misma persona en dos, elegí las dos: todo lo que dijo la primera pasa a la
            segunda.
          </p>
          <Select
            label="Esta persona"
            value={mergeFrom}
            onChange={setMergeFrom}
            options={speakerOptions.filter((option) => option.value !== mergeInto)}
            placeholder="Elegí a quién"
          />
          <Select
            label="es la misma que"
            value={mergeInto}
            onChange={setMergeInto}
            options={speakerOptions.filter((option) => option.value !== mergeFrom)}
            placeholder="Elegí con quién"
          />
          {mergeError && <p className="text-sm text-red-600">{mergeError}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setMerging(false)}>Cancelar</Button>
            <Button onClick={() => merge.mutate()} disabled={!mergeFrom || !mergeInto || merge.isPending}>
              {merge.isPending ? <Spinner /> : "Unir"}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

function VoiceMark({ title }: { title?: string }) {
  return (
    <svg viewBox="0 0 16 16" className="inline h-3.5 w-3.5 text-accent-600" aria-label={title ?? "por su voz"} role="img">
      {title && <title>{title}</title>}
      <path
        d="M2 8h1.5M5 5v6M8 3v10M11 5.5v5M14 8h-1.5"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        fill="none"
      />
    </svg>
  );
}
