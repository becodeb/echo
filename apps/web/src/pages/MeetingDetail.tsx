import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { MeetingStatus, StatusIcons, StatusPill } from "../components/MeetingStatus";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { api } from "../api/client";
import type { AdminOrgOut, ChatOut, FamilyDetailOut, InsightsOut, MeetingOut, MinutesOut, SegmentOut } from "../api/types";
import { Tabs } from "../components/Tabs";
import { useAuth } from "../state/auth";
import { Badge, Button, Card, EmptyState, Input, Modal, Spinner, formatDate, formatDateTime, formatDuration, formatMs } from "../components/ui";
import { EchoFace } from "../components/EchoFace";
import { ClassificationPanel, SEVERITIES, useClassification } from "../components/ClassificationPanel";
import { studentInitials } from "../components/StudentPicker";
import { Attachments } from "../components/Attachments";
import { RecordingCard } from "../components/RecordingCard";
import { ExportMenu } from "../components/ExportMenu";
import { AnswerText } from "../components/AnswerText";
import { MarkdownView } from "../components/MarkdownView";
import { NextMeetingSuggestion } from "../components/NextMeetingSuggestion";
import { FamilySuggestion } from "../components/FamilySuggestion";
import { InterviewReview } from "../components/InterviewReview";
import { ActaFormatted } from "../components/actaFormat";
import { Select } from "../components/Select";
import { TaskAssignee } from "../components/TaskAssignee";
import { MeetingStaff } from "../components/PeoplePicker";
import { MeetingRating } from "../components/MeetingRating";
import { ReprocessBanner } from "../components/ReprocessBanner";
import { MeetingComments } from "../components/MeetingComments";
import { RelatedMeetings } from "../components/RelatedMeetings";
import { ActaNumberCard, GenerateActaModal } from "../components/ActaNumber";
import { LEVELS, LEVEL_LABEL, useMyAccess, type Level } from "../state/access";
import { insightsQuery, meetingQuery, summaryQuery, transcriptQuery, type TranscriptPage } from "../lib/prefetch";
import { useDebounced } from "../lib/useDebounced";

const TASK_STATUS_OPTIONS = [
  { value: "pending", label: "Pendiente" },
  { value: "in_progress", label: "En progreso" },
  { value: "done", label: "Completada" },
  { value: "cancelled", label: "Cancelada" },
];

const SHARE_ROLE_OPTIONS = [
  { value: "viewer", label: "Puede ver" },
  { value: "commenter", label: "Puede comentar" },
  { value: "editor", label: "Puede editar" },
  { value: "admin", label: "Administra" },
];

const TABS = [
  { id: "summary", label: "Resumen" },
  { id: "transcript", label: "Transcripción" },
  { id: "minutes", label: "Acta" },
  { id: "tasks", label: "Tareas" },
  { id: "chat", label: "Chat" },
] as const;

type TabId = (typeof TABS)[number]["id"];

export default function MeetingDetail() {
  const { id } = useParams<{ id: string }>();
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<TabId>((params.get("tab") as TabId) || "summary");
  const jumpMs = params.get("t");

  const { data: meeting, refetch, dataUpdatedAt } = useQuery({
    ...meetingQuery(id ?? ""),
    enabled: !!id,
    refetchInterval: (query) =>
      query.state.data?.status === "processing" || query.state.data?.recording?.status === "processing"
        ? 3000
        : false,
  });

  // Mientras se procesa, el acta, el resumen y las tareas se muestran apenas
  // salen, sin recargar: el acta está mucho antes de que termine todo, y antes
  // la pestaña abierta seguía diciendo "procesando" hasta recargar.
  const queryClient = useQueryClient();
  const wasProcessing = useRef(false);
  useEffect(() => {
    const processing = meeting?.status === "processing";
    if (!id || (!processing && !wasProcessing.current)) return;
    wasProcessing.current = processing;
    for (const key of ["summary", "insights", "minutes"]) {
      queryClient.invalidateQueries({ queryKey: [key, id] });
    }
  }, [queryClient, id, meeting?.status, dataUpdatedAt]);

  useEffect(() => {
    if (jumpMs != null) setTab("transcript");
  }, [jumpMs]);

  const [classifying, setClassifying] = useState(false);
  const selectTab = (next: TabId) => {
    setTab(next);
    params.set("tab", next);
    setParams(params, { replace: true });
  };

  if (!meeting) {
    return (
      <div className="flex h-full items-center justify-center text-ink-300">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }

  const internal = meeting.kind === "interna";
  // Las internas no tienen acta: resumen, transcript, tareas y chat.
  const tabs = internal ? TABS.filter((item) => item.id !== "minutes") : TABS;
  const activeTab: TabId = internal && tab === "minutes" ? "summary" : tab;
  const skipped = (meeting.processing_state?.skipped as string[] | undefined) ?? [];
  const aiSkipped = skipped.some((entry) => entry.includes("llm_no_configurado"));

  return (
    <div className="mx-auto max-w-4xl px-6 py-8">
      <header className="mb-6">
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            <h1 className="break-words text-2xl font-semibold tracking-tight text-ink-900">{meeting.title}</h1>
            {(meeting.status === "processing" || meeting.status === "failed") && (
              <div className="mt-1.5">
                <MeetingStatus status={meeting.status} />
              </div>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <ShareButton meetingId={meeting.id} />
            <MeetingMenu meeting={meeting} />
          </div>
        </div>
        {internal ? (
          <div className="mt-2 flex flex-wrap gap-1.5">
            <Badge tone="indigo">Reunión interna</Badge>
            {meeting.group_name && <Badge tone="gray">{meeting.group_name}</Badge>}
          </div>
        ) : (
          <ClassificationLine meetingId={meeting.id} onEdit={() => setClassifying(true)} />
        )}
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-sm text-ink-500">
          <span title={formatDateTime(meeting.started_at)}>
            {formatDate(meeting.started_at)} · {formatDuration(meeting.duration_seconds)}
            {meeting.participants.some((participant) => !participant.user_id) &&
              ` · ${meeting.participants
                .filter((participant) => !participant.user_id)
                .map((participant) => participant.name)
                .join(", ")}`}
          </span>
          {!internal && <LevelControl meeting={meeting} />}
          {!internal && meeting.meta?.intersede && <Badge tone="sky">Intersede</Badge>}
          {!internal && <ActaChip meetingId={meeting.id} onOpen={() => selectTab("minutes")} />}
        </div>
        <ReprocessBanner meeting={meeting} />
        {!internal && <MeetingStaff meeting={meeting} />}
        {!internal && !classifying && <FamilySuggestion meeting={meeting} onPick={() => setClassifying(true)} />}
        {!internal && <ClassificationPanel meetingId={meeting.id} editing={classifying} onClose={() => setClassifying(false)} />}
        {meeting.meta?.people_status === "pending" && (
          <p className="animate-fade-up mt-3 flex items-center gap-2 rounded-3xl bg-ink-50 px-3.5 py-2.5 text-sm text-ink-600">
            <Spinner className="h-3.5 w-3.5 shrink-0 text-ink-400" />
            Todavía estamos separando quién habló. El transcript se actualiza solo cuando termine; no gasta créditos
            hasta entonces.
          </p>
        )}
        {meeting.meta?.text_status === "pending" && (
          <p className="animate-fade-up mt-3 flex items-center gap-2 rounded-3xl bg-ink-50 px-3.5 py-2.5 text-sm text-ink-600">
            <Spinner className="h-3.5 w-3.5 shrink-0 text-ink-400" />
            La transcripción completa se demora: por ahora ves el texto tomado en vivo. Echo lo reintenta solo y te
            avisa cuando esté.
          </p>
        )}
        {meeting.meta?.minors && (
          <p className="mt-3 text-xs text-ink-400">Hablan menores de 18: esta reunión se transcribió sin separar quién habló.</p>
        )}
        {aiSkipped && (
          <p className="mt-3 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-700">
            El análisis con IA se salteó porque el servicio de IA no estaba disponible en ese momento.
          </p>
        )}
      </header>

      <div className="mb-6">
        <Tabs
          items={tabs}
          value={activeTab}
          onChange={selectTab}
          label="Secciones de la reunión"
          idPrefix="reunion"
        />
      </div>

      <div role="tabpanel" id={`reunion-panel-${activeTab}`} aria-labelledby={`reunion-tab-${activeTab}`}>
      {activeTab === "summary" && (
        <div className="space-y-4">
          <RecordingCard meeting={meeting} />
          <SummaryTab meeting={meeting} onJump={(ms) => { params.set("t", String(ms)); setParams(params); }} />
          <RelatedMeetings meetingId={meeting.id} />
          <Card><Attachments meetingId={meeting.id} /></Card>
        </div>
      )}
      {activeTab === "transcript" && <TranscriptTab meeting={meeting} jumpMs={jumpMs ? Number(jumpMs) : null} onRefetch={refetch} />}
      {activeTab === "minutes" && (
        <div className="space-y-4">
          <MinutesTab meetingId={meeting.id} minutesTitle={meeting.title} />
          <MeetingComments meetingId={meeting.id} />
          <NextMeetingSuggestion meeting={meeting} />
        </div>
      )}
      {activeTab === "tasks" && <TasksTab meetingId={meeting.id} />}
      {activeTab === "chat" && <ChatTab meetingId={meeting.id} onJump={(ms) => { params.set("t", String(ms)); setParams(params); setTab("transcript"); }} />}
      </div>
      {meeting.status === "completed" && <MeetingRating meetingId={meeting.id} />}
    </div>
  );
}

// ── Cabecera ─────────────────────────────────────────────────────

/** Los puntos de «…»: lo que se usa poco (cambiar de sede, borrar) no va suelto al lado del título. */
function MeetingMenu({ meeting }: { meeting: MeetingOut }) {
  const { user } = useAuth();
  const canSede = useCanChangeSede(meeting);
  const canMove = !!user?.is_superadmin;
  const canDelete = useCanDelete(meeting);
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState<"sede" | "move" | "delete" | null>(null);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent | TouchEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("touchstart", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("touchstart", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!canSede && !canMove && !canDelete) return null;
  const choose = (next: "sede" | "move" | "delete") => {
    setOpen(false);
    setDialog(next);
  };
  const item =
    "flex min-h-11 w-full items-center rounded-2xl px-3 text-left text-sm text-ink-700 transition-colors hover:bg-ink-50 hover:text-ink-900";

  return (
    <div ref={box} className="relative">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Más acciones"
        title="Más acciones"
        className="flex h-10 w-10 items-center justify-center rounded-full text-ink-600 transition-colors hover:bg-ink-100 hover:text-ink-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500"
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
          <circle cx="5" cy="12" r="1.8" />
          <circle cx="12" cy="12" r="1.8" />
          <circle cx="19" cy="12" r="1.8" />
        </svg>
      </button>
      {open && (
        <div
          role="menu"
          className="animate-fade-up absolute right-0 top-11 z-30 w-52 rounded-3xl border border-ink-100 bg-white p-1.5 shadow-[0_16px_48px_-12px_rgba(20,24,36,0.25)]"
        >
          {canSede && (
            <button type="button" role="menuitem" onClick={() => choose("sede")} className={item}>
              Cambiar de sede
            </button>
          )}
          {canMove && (
            <button type="button" role="menuitem" onClick={() => choose("move")} className={item}>
              Mover de sede
            </button>
          )}
          {canDelete && (
            <button
              type="button"
              role="menuitem"
              onClick={() => choose("delete")}
              className={`${item} ${canSede || canMove ? "mt-1 border-t border-ink-100 " : ""}text-red-600 hover:bg-red-50 hover:text-red-700`}
            >
              Borrar
            </button>
          )}
        </div>
      )}
      {canSede && <ChangeSedeDialog meeting={meeting} open={dialog === "sede"} onClose={() => setDialog(null)} />}
      {canMove && <MoveMeetingDialog meeting={meeting} open={dialog === "move"} onClose={() => setDialog(null)} />}
      {canDelete && <DeleteMeetingDialog meeting={meeting} open={dialog === "delete"} onClose={() => setDialog(null)} />}
    </div>
  );
}

const joinDot = (parts: ReactNode[]) =>
  parts.flatMap((part, index) => (index === 0 ? [part] : [<span key={`dot-${index}`} className="text-ink-300">·</span>, part]));

/**
 * Lo que hay que saber de la reunión de un vistazo: familia, alumno (solo
 * iniciales y curso: el colegio no quiere el nombre completo a la vista) y
 * motivo. Sin clasificar queda un solo enlace para hacerlo, no una tarjeta.
 */
function ClassificationLine({ meetingId, onEdit }: { meetingId: string; onEdit: () => void }) {
  const { data: classification } = useClassification(meetingId);
  const familyId = classification?.family_id;
  const { data: family } = useQuery({
    queryKey: ["family", familyId],
    queryFn: () => api<FamilyDetailOut>(`/api/families/${familyId}`),
    enabled: !!familyId,
  });
  if (!classification) return null;

  if (!classification.family_id && !classification.reason_name && !classification.severity) {
    return (
      <p className="mt-2">
        <button type="button" onClick={onEdit} className="text-sm font-medium text-accent-600 underline-offset-2 hover:underline">
          + Clasificar
        </button>
      </p>
    );
  }

  // Con un solo hijo en la familia es ese, aunque no se haya marcado.
  const kids = (family?.members ?? []).filter((member) => member.relationship_type === "estudiante");
  const students = classification.student_ids.length
    ? kids.filter((kid) => classification.student_ids.includes(kid.id))
    : kids.length === 1
      ? kids
      : [];
  const severity = SEVERITIES.find((item) => item.value === classification.severity);

  const parts: ReactNode[] = [];
  if (classification.family_id && classification.family_name) {
    parts.push(
      <Link key="family" to={`/families/${classification.family_id}`} title="Ver la familia" className="font-semibold text-ink-900 hover:underline">
        {classification.family_name}
      </Link>,
    );
  }
  if (students.length) {
    parts.push(
      <span key="students">
        {students.map((kid) => `${studentInitials(kid.name)}${kid.curso ? ` (${kid.curso})` : ""}`).join(", ")}
      </span>,
    );
  }
  if (classification.reason_name) parts.push(<span key="reason">{classification.reason_name}</span>);

  return (
    <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[15px] text-ink-700">
      {joinDot(parts)}
      {severity && (
        <span
          className={`h-2.5 w-2.5 rounded-full ${severity.dot}`}
          title={`Gravedad: ${severity.label.toLowerCase()}`}
          role="img"
          aria-label={`Gravedad: ${severity.label.toLowerCase()}`}
        />
      )}
      {classification.family_drive_url && (
        <a href={classification.family_drive_url} target="_blank" rel="noopener noreferrer" className="text-sm text-accent-600 hover:underline">
          Carpeta ↗
        </a>
      )}
      <button type="button" onClick={onEdit} className="py-1 text-sm text-ink-400 hover:text-ink-700">
        Editar
      </button>
    </p>
  );
}

/** El estado del acta junto a la fecha; al tocarlo se abre la pestaña del acta. */
function ActaChip({ meetingId, onOpen }: { meetingId: string; onOpen: () => void }) {
  const { data: minutes } = useQuery({
    queryKey: ["minutes", meetingId],
    queryFn: () => api<MinutesOut | null>(`/api/meetings/${meetingId}/minutes`),
  });
  if (!minutes) return null;
  const number = minutes.number != null ? ` N.º ${minutes.number}` : "";
  let pill;
  if (minutes.generation_status === "generating") {
    pill = <StatusPill tone="busy" icon={StatusIcons.busy}>Redactando el acta…</StatusPill>;
  } else if (minutes.generation_status === "failed" && !minutes.version) {
    pill = <StatusPill tone="error" icon={StatusIcons.alert}>No se pudo hacer el acta</StatusPill>;
  } else if (!minutes.version) {
    return null;
  } else if (minutes.status === "approved") {
    pill = <StatusPill tone="done" icon={StatusIcons.check}>Acta{number} · confirmada</StatusPill>;
  } else {
    pill = <StatusPill tone="warn">Acta{number} · por confirmar</StatusPill>;
  }
  return (
    <button type="button" onClick={onOpen} title="Ver el acta" className="rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500">
      {pill}
    </button>
  );
}

// ── Mover de sede (superadmin) ───────────────────────────────────

/**
 * Para reuniones grabadas en la organización equivocada. Se mueve todo lo de
 * la reunión; el acta se regenera después en la sede nueva para que salga
 * con su formato (services/meeting_move.py).
 */
/**
 * Borrar una reunión ya grabada. La borra quien la creó o un admin de la sede
 * (el mismo permiso que DELETE /api/meetings/{id}); es baja lógica y queda en
 * auditoría. Pregunta antes, con el título a la vista.
 */
function useCanDelete(meeting: MeetingOut): boolean {
  const { user, activeOrg } = useAuth();
  return (
    meeting.created_by === user?.id ||
    !!user?.is_superadmin ||
    activeOrg?.role === "admin" ||
    activeOrg?.role === "owner"
  );
}

function DeleteMeetingDialog({ meeting, open, onClose }: { meeting: MeetingOut; open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const remove = useMutation({
    mutationFn: () => api(`/api/meetings/${meeting.id}`, { method: "DELETE" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["meetings"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      navigate("/meetings", { replace: true });
    },
  });

  return (
    <>
      <Modal open={open} onClose={onClose} title="Borrar la reunión">
        <div className="space-y-4">
          <p className="text-sm text-ink-600">
            Se borra «{meeting.title}» con su transcripción, acta y tareas, y deja de verse para todos. Lo que ya se
            guardó en Drive no se toca.
          </p>
          {remove.isError && (
            <p className="text-sm text-red-600">
              {remove.error instanceof Error ? remove.error.message : "No se pudo borrar"}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>Cancelar</Button>
            <Button variant="danger" onClick={() => remove.mutate()} disabled={remove.isPending}>
              {remove.isPending ? <Spinner /> : "Borrar"}
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
}

/**
 * Cambiar la reunión de sede, para quien trabaja en las dos (Nordelta y
 * Puertos) y grabó en la que no era. La ve quien la grabó o quien administra
 * la sede; el servidor revisa que también sea parte de la otra
 * (routers/meetings.py, move_to_other_sede). Después rehace el acta con el
 * formato de la sede nueva.
 */
function useCanChangeSede(meeting: MeetingOut): boolean {
  const { user, activeOrg, organizations } = useAuth();
  const others = organizations.filter((org) => !org.is_personal && org.id !== activeOrg?.id);
  return (
    others.length > 0 &&
    meeting.kind !== "interna" &&
    !["live", "paused", "processing"].includes(meeting.status) &&
    (meeting.created_by === user?.id || activeOrg?.role === "admin" || activeOrg?.role === "owner")
  );
}

function ChangeSedeDialog({ meeting, open, onClose }: { meeting: MeetingOut; open: boolean; onClose: () => void }) {
  const { activeOrg, organizations, switchOrg } = useAuth();
  const others = organizations.filter((org) => !org.is_personal && org.id !== activeOrg?.id);
  // Con una sola otra sede (Nordelta ↔ Puertos) ya viene elegida.
  const [target, setTarget] = useState(others.length === 1 ? others[0].id : "");
  const [redo, setRedo] = useState(true);

  const move = useMutation({
    mutationFn: async () => {
      await api(`/api/meetings/${meeting.id}/sede`, {
        method: "POST",
        body: JSON.stringify({ organization_id: target }),
      });
      // La reunión ahora vive en la otra sede: se sigue ahí.
      switchOrg(target);
      if (redo) {
        await api(`/api/meetings/${meeting.id}/minutes/generate`, { method: "POST", body: "{}" }).catch(() => undefined);
      }
    },
    onSuccess: () => {
      window.location.href = `/meetings/${meeting.id}?tab=minutes`;
    },
  });

  return (
    <>
      <Modal open={open} onClose={onClose} title="Cambiar de sede">
        <div className="space-y-4">
          <p className="text-sm text-ink-600">
            Pasa «{meeting.title}» con su transcripción, acta y tareas a otra sede tuya. La familia, el motivo y los
            proyectos son de esta sede: se sueltan y los cargás de nuevo allá. Queda en el mismo nivel si allá podés
            crear reuniones en él; si no, en el tuyo.
          </p>
          <Select
            label="Sede"
            value={target}
            onChange={setTarget}
            options={others.map((org) => ({ value: org.id, label: org.name }))}
            placeholder="Elegir sede…"
          />
          <label className="flex items-center gap-2 text-sm text-ink-700">
            <input
              type="checkbox"
              checked={redo}
              onChange={(event) => setRedo(event.target.checked)}
              className="h-4 w-4 rounded border-ink-300"
            />
            Rehacer el acta con el formato de la sede nueva
          </label>
          {move.isError && (
            <p className="text-sm text-red-600">
              {move.error instanceof Error ? move.error.message : "No se pudo cambiar de sede"}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>Cancelar</Button>
            <Button onClick={() => move.mutate()} disabled={!target || move.isPending}>
              {move.isPending ? <Spinner /> : "Cambiar de sede"}
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
}

function MoveMeetingDialog({ meeting, open, onClose }: { meeting: MeetingOut; open: boolean; onClose: () => void }) {
  const { activeOrg, switchOrg } = useAuth();
  const [target, setTarget] = useState("");
  const [level, setLevel] = useState<Level>("primaria");

  const { data: orgs } = useQuery({
    queryKey: ["admin-orgs"],
    queryFn: () => api<AdminOrgOut[]>("/api/admin/organizations", { skipOrg: true }),
    enabled: open,
  });

  const move = useMutation({
    mutationFn: () =>
      api(`/api/admin/meetings/${meeting.id}/move`, {
        method: "POST",
        skipOrg: true,
        body: JSON.stringify({ organization_id: target, level }),
      }),
    onSuccess: () => {
      // La reunión ahora vive en la otra sede: se entra ahí, al acta.
      switchOrg(target);
      window.location.href = `/meetings/${meeting.id}?tab=minutes`;
    },
  });

  const options = (orgs ?? [])
    .filter((org) => org.id !== activeOrg?.id)
    .map((org) => ({ value: org.id, label: org.name }));

  return (
    <>
      <Modal open={open} onClose={onClose} title="Mover a otra sede">
        <div className="space-y-4">
          <p className="text-sm text-ink-600">
            Pasa «{meeting.title}» con su transcripción, acta y tareas a otra organización. Se sueltan la
            familia, el motivo y los proyectos, que son de la sede actual. Después regenerá el acta para que
            salga con el formato de la sede nueva.
          </p>
          <Select
            label="Sede"
            value={target}
            onChange={setTarget}
            options={options}
            placeholder={orgs ? "Elegir sede…" : "Cargando…"}
            searchPlaceholder="Buscar sede…"
          />
          <Select
            label="Nivel"
            value={level}
            onChange={(next) => setLevel(next as Level)}
            options={LEVELS.map((item) => ({ value: item.value, label: item.label }))}
          />
          {move.isError && (
            <p className="text-sm text-red-600">
              {move.error instanceof Error ? move.error.message : "No se pudo mover"}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>Cancelar</Button>
            <Button onClick={() => move.mutate()} disabled={!target || move.isPending}>
              {move.isPending ? <Spinner /> : "Mover"}
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
}

// ── Nivel ────────────────────────────────────────────────────────

/**
 * Nivel de la reunión. Moverla de nivel cambia quién la ve, así que solo lo
 * puede hacer quien dirige el nivel de antes y el nuevo (o un admin); el
 * resto solo lo ve.
 */
function LevelControl({ meeting }: { meeting: MeetingOut }) {
  const queryClient = useQueryClient();
  const { data: myAccess } = useMyAccess();
  const managed = myAccess?.managed_levels ?? [];
  const canMove = !!myAccess && (meeting.level === null || managed.includes(meeting.level as Level)) && managed.length > 1;

  const move = useMutation({
    mutationFn: (level: string) =>
      api<MeetingOut>(`/api/meetings/${meeting.id}`, { method: "PATCH", body: JSON.stringify({ level }) }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["meeting", meeting.id], updated);
      queryClient.invalidateQueries({ queryKey: ["meetings"] });
    },
  });

  if (!canMove) {
    return meeting.level ? (
      <Badge tone="indigo">{LEVEL_LABEL[meeting.level] ?? meeting.level}</Badge>
    ) : null;
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select
        size="sm"
        ariaLabel="Nivel"
        value={meeting.level ?? ""}
        onChange={(level) => level && level !== meeting.level && move.mutate(level)}
        options={managed.map((level) => ({ value: level, label: LEVEL_LABEL[level] }))}
        placeholder="Sin nivel"
        className="w-36"
      />
      {move.isPending && <Spinner className="h-3.5 w-3.5 text-ink-400" />}
      {move.isError && (
        <span className="text-xs text-red-600">
          {move.error instanceof Error ? move.error.message : "No se pudo mover"}
        </span>
      )}
    </div>
  );
}

// ── Resumen ──────────────────────────────────────────────────────

function SummaryTab({ meeting, onJump }: { meeting: MeetingOut; onJump: (ms: number) => void }) {
  const { data: summaries } = useQuery(summaryQuery(meeting.id));
  const { data: insights } = useQuery(insightsQuery(meeting.id));

  const timeline = meeting.meta?.timeline ?? [];
  const nextSteps = meeting.meta?.next_steps ?? [];

  const empty = !summaries?.executive && !summaries?.by_person && !insights?.decisions.length && !timeline.length;

  return (
    <div className="space-y-6">
      {empty && (
        <Card>
          <EmptyState mood={meeting.status === "processing" ? "thinking" : "idle"} title={
            meeting.status === "processing" ? "Echo está procesando la reunión…" : "Sin análisis disponible"
          }>
            {meeting.status !== "processing" &&
              "Cuando finalices una reunión con IA configurada, acá aparecen el resumen, decisiones y tareas."}
          </EmptyState>
        </Card>
      )}

      {summaries?.executive?.content.points && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Resumen ejecutivo</h2>
          <ul className="space-y-2">
            {summaries.executive.content.points.map((point, index) => (
              <li key={index} className="flex gap-2.5 text-[15px] leading-relaxed text-ink-800">
                <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-accent-500" />
                {point}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {summaries?.by_person?.content.people && summaries.by_person.content.people.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Qué dijo cada uno</h2>
          <div className="space-y-4">
            {summaries.by_person.content.people.map((person, index) => (
              <div key={index}>
                <h3 className="text-sm font-semibold text-ink-800">{person.name}</h3>
                <ul className="mt-1 space-y-1">
                  {person.points.map((point, pointIndex) => (
                    <li key={pointIndex} className="flex gap-2.5 text-[15px] leading-relaxed text-ink-700">
                      <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-ink-300" />
                      {point}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Card>
      )}

      {insights && insights.decisions.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Decisiones</h2>
          <ul className="divide-y divide-ink-100">
            {insights.decisions.map((decision) => (
              <li key={decision.id} className="py-2.5">
                <p className="text-[15px] text-ink-800">{decision.text}</p>
                <div className="mt-1 flex items-center gap-3 text-xs text-ink-400">
                  {decision.context && <span>{decision.context}</span>}
                  {decision.evidence_start_ms != null && (
                    <button
                      onClick={() => onJump(decision.evidence_start_ms!)}
                      className="font-mono text-accent-600 hover:underline"
                    >
                      Fuente: {formatMs(decision.evidence_start_ms)}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {insights && insights.questions.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Preguntas abiertas</h2>
          <ul className="space-y-2">
            {insights.questions.map((question) => (
              <li key={question.id} className="flex items-baseline gap-2 text-[15px] text-ink-800">
                <span className="text-ink-300">?</span>
                {question.text}
                {question.evidence_start_ms != null && (
                  <button
                    onClick={() => onJump(question.evidence_start_ms!)}
                    className="font-mono text-xs text-accent-600 hover:underline"
                  >
                    {formatMs(question.evidence_start_ms)}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {timeline.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Momentos importantes</h2>
          <ol className="space-y-1.5">
            {timeline.map((moment, index) => (
              <li key={index}>
                <button
                  onClick={() => onJump(moment.at_ms)}
                  className="group flex items-baseline gap-3 text-left"
                >
                  <span className="font-mono text-xs tabular-nums text-accent-600 group-hover:underline">
                    {formatMs(moment.at_ms)}
                  </span>
                  <span className="text-[15px] text-ink-800">{moment.label}</span>
                </button>
              </li>
            ))}
          </ol>
        </Card>
      )}

      {nextSteps.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Próximos pasos</h2>
          <ul className="space-y-1.5">
            {nextSteps.map((step, index) => (
              <li key={index} className="flex gap-2.5 text-[15px] text-ink-800">
                <span className="text-ink-300">→</span>
                {step}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {summaries?.detailed?.content.markdown && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Resumen detallado</h2>
          <MarkdownView markdown={summaries.detailed.content.markdown} />
        </Card>
      )}
    </div>
  );
}

// ── Transcript ───────────────────────────────────────────────────

function TranscriptTab({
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

function MinutesTab({ meetingId, minutesTitle }: { meetingId: string; minutesTitle: string }) {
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

// ── Tareas ───────────────────────────────────────────────────────

function TasksTab({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const { data: insights } = useQuery({
    queryKey: ["insights", meetingId],
    queryFn: () => api<InsightsOut>(`/api/meetings/${meetingId}/insights`),
  });

  const update = useMutation({
    mutationFn: ({ taskId, status }: { taskId: string; status: string }) =>
      api(`/api/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify({ status }) }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["insights", meetingId] }),
  });

  const all = insights?.action_items ?? [];
  // Las que detectó Echo no cuentan hasta que una persona las confirma.
  const suggested = all.filter((task) => task.status === "suggested");
  const tasks = all.filter((task) => task.status !== "suggested" && task.status !== "dismissed");
  if (tasks.length === 0 && suggested.length === 0) {
    return (
      <Card>
        <EmptyState title="Sin tareas detectadas" mood="idle" />
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      {suggested.length > 0 && (
        <Card className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-[15px] font-semibold text-ink-900">Echo sugiere estas tareas</h3>
              <p className="text-sm text-ink-500">
                Confirmá las que se acordaron de verdad. Hasta entonces no se asignan ni aparecen en Mi trabajo.
              </p>
            </div>
            {suggested.length > 1 && (
              <Button
                variant="soft"
                disabled={update.isPending}
                onClick={() => suggested.forEach((task) => update.mutate({ taskId: task.id, status: "pending" }))}
              >
                Confirmar todas
              </Button>
            )}
          </div>
          <ul className="divide-y divide-ink-100">
            {suggested.map((task) => (
              <li key={task.id} className="flex flex-wrap items-center gap-2 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-ink-800">{task.text}</p>
                  <p className="text-xs text-ink-400">
                    {task.suggested_assignee && <>En la reunión: {task.suggested_assignee} · </>}
                    {task.due_date ?? task.due_text ?? "Sin fecha"}
                  </p>
                </div>
                <Button
                  variant="soft"
                  className="min-h-9 px-3"
                  disabled={update.isPending}
                  onClick={() => update.mutate({ taskId: task.id, status: "pending" })}
                >
                  Confirmar
                </Button>
                <Button
                  variant="ghost"
                  className="min-h-9 px-3"
                  disabled={update.isPending}
                  onClick={() => update.mutate({ taskId: task.id, status: "dismissed" })}
                >
                  Descartar
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {tasks.length > 0 && (
    <Card className="overflow-x-auto p-0">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-ink-100 text-left text-xs uppercase tracking-wide text-ink-400">
            <th className="px-5 py-3 font-medium">Tarea</th>
            <th className="px-3 py-3 font-medium">Responsable</th>
            <th className="px-3 py-3 font-medium">Fecha</th>
            <th className="px-3 py-3 font-medium">Estado</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-ink-100">
          {tasks.map((task) => (
            <tr key={task.id}>
              <td className="px-5 py-3 text-ink-800">{task.text}</td>
              <td className="px-3 py-3 text-ink-600">
                <TaskAssignee
                  task={task}
                  onAssigned={() => queryClient.invalidateQueries({ queryKey: ["insights", meetingId] })}
                  inMeeting
                  className="w-44"
                />
              </td>
              <td className="px-3 py-3 text-ink-600">
                {task.due_date ?? task.due_text ?? "—"}
              </td>
              <td className="px-3 py-3">
                <Select
                  size="sm"
                  ariaLabel="Estado"
                  value={task.status}
                  onChange={(status) => update.mutate({ taskId: task.id, status })}
                  options={TASK_STATUS_OPTIONS}
                  className="w-32"
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
      )}
    </div>
  );
}

// ── Chat ─────────────────────────────────────────────────────────

function ChatTab({ meetingId, onJump }: { meetingId: string; onJump: (ms: number) => void }) {
  const [messages, setMessages] = useState<{ role: "user" | "assistant"; content: string; sources?: ChatOut["sources"] }[]>([]);
  const [input, setInput] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);

  const ask = useMutation({
    mutationFn: (question: string) =>
      api<ChatOut>(`/api/meetings/${meetingId}/chat`, {
        method: "POST",
        body: JSON.stringify({
          question,
          history: messages.slice(-6).map(({ role, content }) => ({ role, content })),
        }),
      }),
    onSuccess: (response) => {
      setMessages((current) => [...current, { role: "assistant", content: response.answer, sources: response.sources }]);
    },
    onError: (error) => {
      setMessages((current) => [
        ...current,
        { role: "assistant", content: error instanceof Error ? error.message : "Error" },
      ]);
    },
  });

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight });
  }, [messages, ask.isPending]);

  const send = () => {
    const question = input.trim();
    if (!question || ask.isPending) return;
    setMessages((current) => [...current, { role: "user", content: question }]);
    setInput("");
    ask.mutate(question);
  };

  return (
    <Card className="flex h-[60vh] flex-col p-0">
      <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto p-5">
        {messages.length === 0 && (
          <EmptyState title="Preguntale a esta reunión" mood="idle">
            «¿Qué decidió Ana sobre el presupuesto?» · «¿Quién llama al proveedor?» · «¿Qué quedó pendiente?»
          </EmptyState>
        )}
        {messages.map((message, index) => (
          <div key={index} className={message.role === "user" ? "flex justify-end" : "flex justify-start"}>
            <div
              className={`max-w-[85%] rounded-3xl px-4 py-2.5 text-[15px] leading-relaxed ${
                message.role === "user" ? "bg-ink-900 text-white" : "bg-ink-50 text-ink-900"
              }`}
            >
              {message.role === "assistant" ? (
                <AnswerText text={message.content} />
              ) : (
                <p className="whitespace-pre-wrap">{message.content}</p>
              )}
              {message.sources && message.sources.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5 border-t border-ink-200/60 pt-2">
                  {message.sources.map((source, sourceIndex) => (
                    <button
                      key={sourceIndex}
                      onClick={() => onJump(source.start_ms)}
                      className="rounded-full bg-white px-2 py-0.5 font-mono text-[11px] text-accent-600 shadow-sm hover:underline"
                      title={source.text}
                    >
                      {formatMs(source.start_ms)}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
        {ask.isPending && (
          <div className="flex items-center gap-2 text-ink-400">
            <EchoFace mood="thinking" size={26} />
            <span className="text-sm">Echo está buscando en la reunión…</span>
          </div>
        )}
      </div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          send();
        }}
        className="flex gap-2 border-t border-ink-100 p-3"
      >
        <input
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder="Preguntá algo sobre esta reunión…"
          className="flex-1 rounded-2xl border border-ink-200 px-4 py-2.5 text-sm focus:border-accent-500 focus:outline-none"
        />
        <Button type="submit" disabled={ask.isPending || !input.trim()}>Enviar</Button>
      </form>
    </Card>
  );
}

// ── Compartir ────────────────────────────────────────────────────

function ShareButton({ meetingId }: { meetingId: string }) {
  const [open, setOpen] = useState(false);
  const queryClient = useQueryClient();
  const { data: shares } = useQuery({
    queryKey: ["shares", meetingId],
    queryFn: () =>
      api<{
        visibility: string;
        users: { id: string; user_id: string; name: string; role: string }[];
        links: { id: string; token: string; role: string; expires_at: string | null }[];
      }>(`/api/meetings/${meetingId}/shares`),
    enabled: open,
  });
  const { data: members } = useQuery({
    queryKey: ["members"],
    queryFn: () => api<{ user_id: string; name: string }[]>("/api/org/members"),
    enabled: open,
  });
  const [selectedUser, setSelectedUser] = useState("");
  const [selectedRole, setSelectedRole] = useState("viewer");
  const [copied, setCopied] = useState<string | null>(null);

  const shareUser = useMutation({
    mutationFn: () =>
      api(`/api/meetings/${meetingId}/shares`, {
        method: "POST",
        body: JSON.stringify({ user_id: selectedUser, role: selectedRole }),
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["shares", meetingId] }),
  });

  const createLink = useMutation({
    mutationFn: () =>
      api<{ token: string }>(`/api/meetings/${meetingId}/share-links`, {
        method: "POST",
        body: JSON.stringify({ role: "viewer", expires_days: 30 }),
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["shares", meetingId] }),
  });

  const revokeLink = useMutation({
    mutationFn: (linkId: string) =>
      api(`/api/meetings/${meetingId}/share-links/${linkId}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["shares", meetingId] }),
  });

  return (
    <>
      <Button variant="soft" onClick={() => setOpen(true)}>Compartir</Button>
      <Modal open={open} onClose={() => setOpen(false)} title="Compartir reunión">
        <div className="space-y-5">
          <div>
            <h3 className="mb-2 text-sm font-medium text-ink-700">Personas específicas</h3>
            <div className="flex gap-2">
              <Select
                ariaLabel="Persona"
                value={selectedUser}
                onChange={setSelectedUser}
                options={(members ?? []).map((member) => ({ value: member.user_id, label: member.name }))}
                placeholder="Elegir persona…"
                searchPlaceholder="Buscar persona…"
                className="flex-1"
              />
              <Select
                ariaLabel="Permiso"
                value={selectedRole}
                onChange={setSelectedRole}
                options={SHARE_ROLE_OPTIONS}
                className="w-32 shrink-0"
              />
              <Button onClick={() => shareUser.mutate()} disabled={!selectedUser || shareUser.isPending}>
                Agregar
              </Button>
            </div>
            {shares && shares.users.length > 0 && (
              <ul className="mt-2 space-y-1 text-sm text-ink-600">
                {shares.users.map((share) => (
                  <li key={share.id}>{share.name} — {share.role}</li>
                ))}
              </ul>
            )}
          </div>

          <div>
            <h3 className="mb-2 text-sm font-medium text-ink-700">Link para compartir</h3>
            {shares?.links.map((link) => {
              const url = `${location.origin}/s/${link.token}`;
              return (
                <div key={link.id} className="mb-2 flex items-center gap-2">
                  <input readOnly value={url} className="min-w-0 flex-1 rounded-xl border border-ink-200 bg-ink-50 px-3 py-1.5 text-xs text-ink-600" />
                  <Button
                    variant="soft"
                    onClick={() => {
                      navigator.clipboard.writeText(url);
                      setCopied(link.id);
                      setTimeout(() => setCopied(null), 1500);
                    }}
                  >
                    {copied === link.id ? "Copiado" : "Copiar"}
                  </Button>
                  <Button variant="ghost" onClick={() => revokeLink.mutate(link.id)}>Revocar</Button>
                </div>
              );
            })}
            <Button variant="soft" onClick={() => createLink.mutate()} disabled={createLink.isPending}>
              {createLink.isPending ? <Spinner /> : "Crear link (expira en 30 días)"}
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
}
