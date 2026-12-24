import { useEffect, useRef, useState, type ReactNode } from "react";
import { MeetingStatus, StatusIcons, StatusPill } from "../components/MeetingStatus";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { AdminOrgOut, FamilyDetailOut, MeetingOut, MinutesOut } from "../api/types";
import { Tabs } from "../components/Tabs";
import { useAuth } from "../state/auth";
import { Badge, Button, Card, Modal, Spinner, formatDate, formatDateTime, formatDuration } from "../components/ui";
import { ClassificationPanel, SEVERITIES, useClassification } from "../components/ClassificationPanel";
import { studentInitials } from "../components/StudentPicker";
import { Attachments } from "../components/Attachments";
import { RecordingCard } from "../components/RecordingCard";
import { NextMeetingSuggestion } from "../components/NextMeetingSuggestion";
import { FamilySuggestion } from "../components/FamilySuggestion";
import { Select } from "../components/Select";
import { MeetingStaff } from "../components/PeoplePicker";
import { MeetingRating } from "../components/MeetingRating";
import { ReprocessBanner } from "../components/ReprocessBanner";
import { MeetingComments } from "../components/MeetingComments";
import { RelatedMeetings } from "../components/RelatedMeetings";
import { LEVELS, LEVEL_LABEL, useMyAccess, type Level } from "../state/access";
import { meetingQuery } from "../lib/prefetch";
import { ChatTab } from "./meeting/ChatTab";
import { MinutesTab } from "./meeting/MinutesTab";
import { ShareButton } from "./meeting/ShareButton";
import { SummaryTab } from "./meeting/SummaryTab";
import { TasksTab } from "./meeting/TasksTab";
import { TranscriptTab } from "./meeting/TranscriptTab";

const TABS = [
  { id: "summary", label: "Resumen" },
  { id: "transcript", label: "Transcripción" },
  { id: "minutes", label: "Acta" },
  { id: "tasks", label: "Tareas" },
  { id: "chat", label: "Chat" },
] as const;

type TabId = (typeof TABS)[number]["id"];

const PENDING_LABEL = { minutes: "el acta", summary: "el resumen", insights: "las tareas" } as const;

/** "el acta, el resumen y las tareas", en ese orden. */
function pendingParts(parts: (keyof typeof PENDING_LABEL)[]): string {
  const labels = (["minutes", "summary", "insights"] as const).filter((part) => parts.includes(part)).map((part) => PENDING_LABEL[part]);
  return labels.length > 1 ? `${labels.slice(0, -1).join(", ")} y ${labels[labels.length - 1]}` : (labels[0] ?? "");
}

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
        {meeting.status === "completed" && meeting.meta?.analysis_pending && (
          <p className="animate-fade-up mt-3 flex items-center gap-2 rounded-3xl bg-ink-50 px-3.5 py-2.5 text-sm text-ink-600">
            <Spinner className="h-3.5 w-3.5 shrink-0 text-ink-400" />
            El análisis con IA se demora: falta {pendingParts(meeting.meta.analysis_pending.parts)}. La transcripción
            está guardada; Echo hace lo que falta solo y te avisa cuando esté.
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
