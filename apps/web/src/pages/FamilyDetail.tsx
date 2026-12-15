import { useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { FamilyDetailOut } from "../api/types";
import { FamilyMeetings } from "../components/FamilyMeetingsPanel";
import { LevelBadge } from "../components/FamilyLevel";
import { NewMeetingModal } from "../components/NewMeetingModal";
import { Button, Card, EmptyState, Spinner } from "../components/ui";
import { type Level } from "../state/access";
import { useAuth } from "../state/auth";
import { ChildrenSection } from "./family/ChildrenSection";
import { AssigneesSection, DataSection, HistorySection, ProfessionalsSection, RemoveFamily } from "./family/DataSections";
import { FamilySummary } from "./family/FamilySummary";
import { GuardiansSection } from "./family/GuardiansSection";
import { TasksSection } from "./family/TasksSection";
import { Section } from "./family/parts";

/**
 * La página de una familia: hijos con su curso y nivel, responsables,
 * resumen de IA, tareas abiertas, todas sus reuniones, quiénes la siguen,
 * profesionales, carpeta de Drive e historial de cambios.
 *
 * Lo que sale de reuniones (resumen, tareas, reuniones) es solo lo que quien
 * mira puede ver: eso lo resuelve el servidor.
 */

// ── Página ───────────────────────────────────────────────────────

export default function FamilyDetail() {
  const { id = "" } = useParams<{ id: string }>();
  const location = useLocation();
  const { activeOrg } = useAuth();
  const [creating, setCreating] = useState(false);
  const { data: family, isLoading, isError, error } = useQuery({
    queryKey: ["family", id],
    queryFn: () => api<FamilyDetailOut>(`/api/families/${id}`),
    enabled: !!id,
  });

  // Volver a la lista con el filtro y la búsqueda con los que se entró.
  const back = `/families${(location.state as { search?: string } | null)?.search ?? ""}`;
  const role = activeOrg?.role ?? "";
  const canEdit = role !== "viewer";
  const isAdmin = role === "owner" || role === "admin";

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center py-20 text-ink-300">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }
  if (isError || !family) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-10 sm:px-6">
        <Card>
          <EmptyState title="No encontramos esta familia" mood="idle">
            <p className="mb-4">{error instanceof Error ? error.message : "Puede que la hayan dado de baja."}</p>
            <Link to="/families" className="font-medium text-accent-600 hover:underline">
              Volver a Familias
            </Link>
          </EmptyState>
        </Card>
      </div>
    );
  }

  const children = family.members.filter((member) => member.relationship_type === "estudiante");
  const levels = [...new Set(children.map((child) => child.level).filter(Boolean))] as Level[];
  const guardians = family.members.filter((member) => member.is_guardian);

  return (
    <div className="mx-auto max-w-6xl space-y-5 px-4 py-6 sm:px-6 sm:py-10">
      <header className="space-y-3">
        <Link to={back} className="inline-flex items-center gap-1 text-sm text-ink-500 hover:text-ink-900">
          <span aria-hidden>←</span> Familias
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="break-words text-2xl font-semibold tracking-tight text-ink-900">{family.name}</h1>
            <p className="mt-1 text-sm text-ink-500">
              {family.reference && <>Legajo {family.reference} · </>}
              {children.length} {children.length === 1 ? "hijo" : "hijos"} · {guardians.length}{" "}
              {guardians.length === 1 ? "responsable" : "responsables"} · {family.meetings}{" "}
              {family.meetings === 1 ? "reunión" : "reuniones"}
            </p>
            {levels.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {levels.map((level) => (
                  <LevelBadge key={level} level={level} />
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            {family.drive_url && (
              <a
                href={family.drive_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-10 items-center rounded-full bg-ink-100 px-4 text-sm font-medium text-ink-800 hover:bg-ink-200"
              >
                Carpeta de Drive ↗
              </a>
            )}
            {canEdit && <Button onClick={() => setCreating(true)}>Nueva reunión</Button>}
          </div>
        </div>
      </header>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-5">
          <FamilySummary familyId={family.id} canGenerate={canEdit} />
          <ChildrenSection family={family} />
          <GuardiansSection family={family} />
          <TasksSection tasks={family.open_tasks} />
          <Section title={`Reuniones${family.meetings ? ` (${family.meetings})` : ""}`}>
            <FamilyMeetings familyId={family.id} students={children} />
          </Section>
        </div>
        <aside className="min-w-0 space-y-5">
          <DataSection family={family} />
          <AssigneesSection family={family} />
          <ProfessionalsSection family={family} />
          <HistorySection family={family} />
          {isAdmin && <RemoveFamily family={family} />}
        </aside>
      </div>

      <NewMeetingModal open={creating} onClose={() => setCreating(false)} initialFamily={family.id} />
    </div>
  );
}
