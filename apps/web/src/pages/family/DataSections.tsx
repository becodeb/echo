import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { FamilyDetailOut, ProfessionalOut } from "../../api/types";
import { PeoplePicker } from "../../components/PeoplePicker";
import { Select } from "../../components/Select";
import { Button, Input, Spinner } from "../../components/ui";
import { LEVEL_LABEL, useMyAccess } from "../../state/access";
import { ErrorText, Section, ago, textareaClass, useFamilyInvalidate } from "./parts";

// ── Datos, asignadas, profesionales, historial ───────────────────

export function DataSection({ family }: { family: FamilyDetailOut }) {
  const invalidate = useFamilyInvalidate(family.id);
  const [form, setForm] = useState<{ name: string; reference: string; notes: string; drive_url: string } | null>(null);
  const save = useMutation({
    mutationFn: (next: NonNullable<typeof form>) =>
      api(`/api/families/${family.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: next.name.trim(),
          reference: next.reference.trim() || null,
          notes: next.notes.trim() || null,
          drive_url: next.drive_url.trim() || null,
        }),
      }),
    onSuccess: () => {
      setForm(null);
      invalidate();
    },
  });

  if (form) {
    return (
      <Section title="Datos de la familia">
        <form
          className="space-y-3"
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (form.name.trim()) save.mutate(form);
          }}
        >
          <Input label="Nombre" required value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} />
          <Input
            label="Legajo o matrícula"
            value={form.reference}
            onChange={(event) => setForm({ ...form, reference: event.target.value })}
          />
          <label className="block">
            <span className="mb-1.5 block text-sm font-medium text-ink-700">Notas</span>
            <textarea
              rows={4}
              value={form.notes}
              onChange={(event) => setForm({ ...form, notes: event.target.value })}
              placeholder="Hermanos en otras sedes, acuerdos de comunicación, lo que conviene saber antes de una reunión…"
              className={textareaClass}
            />
          </label>
          <Input
            label="Carpeta de Drive"
            placeholder="https://drive.google.com/drive/folders/…"
            value={form.drive_url}
            onChange={(event) => setForm({ ...form, drive_url: event.target.value })}
          />
          <p className="text-xs text-ink-400">
            Echo guarda el enlace, no el contenido: los informes siguen viviendo en tu Drive. El enlace aparece en
            cada reunión de esta familia.
          </p>
          <ErrorText error={save.error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setForm(null)}>
              Cancelar
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? <Spinner /> : "Guardar"}
            </Button>
          </div>
        </form>
      </Section>
    );
  }

  return (
    <Section
      title="Datos de la familia"
      action={
        <button
          type="button"
          onClick={() =>
            setForm({
              name: family.name,
              reference: family.reference ?? "",
              notes: family.notes ?? "",
              drive_url: family.drive_url ?? "",
            })
          }
          className="text-xs font-medium text-accent-600 hover:underline"
        >
          Editar
        </button>
      }
    >
      <dl className="space-y-3 text-sm">
        <div>
          <dt className="text-xs text-ink-400">Legajo</dt>
          <dd className="text-ink-800">{family.reference || "—"}</dd>
        </div>
        <div>
          <dt className="text-xs text-ink-400">Carpeta de Drive</dt>
          <dd>
            {family.drive_url ? (
              <a
                href={family.drive_url}
                target="_blank"
                rel="noopener noreferrer"
                className="font-medium text-accent-600 hover:underline"
              >
                Abrir carpeta ↗
              </a>
            ) : (
              <span className="text-ink-500">Sin carpeta</span>
            )}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-ink-400">Notas</dt>
          <dd className="whitespace-pre-wrap break-words text-ink-800">{family.notes || "—"}</dd>
        </div>
      </dl>
    </Section>
  );
}

/**
 * Personas de la sede asignadas a la familia: ven todas sus reuniones (menos
 * las privadas). Las asignan los directivos; el resto solo ve quiénes son.
 */
export function AssigneesSection({ family }: { family: FamilyDetailOut }) {
  const invalidate = useFamilyInvalidate(family.id);
  const { data: access } = useMyAccess();
  const canAssign = (access?.rank ?? 1) >= 2;
  const save = useMutation({
    mutationFn: (ids: string[]) =>
      api(`/api/families/${family.id}/assignees`, { method: "PUT", body: JSON.stringify({ user_ids: ids }) }),
    onSuccess: invalidate,
  });

  return (
    <Section title="La siguen">
      {canAssign ? (
        <div>
          <PeoplePicker
            label="Asignadas a la familia"
            hint="Ven todas las reuniones de la familia, aunque no hayan estado (menos las privadas)."
            value={family.assignees.map((assignee) => assignee.user_id)}
            onChange={(next) => save.mutate(next)}
          />
          {save.isPending && <p className="mt-1 text-xs text-ink-400">Guardando…</p>}
          <ErrorText error={save.error} />
        </div>
      ) : (
        <p className="text-sm text-ink-600">
          {family.assignees.length
            ? family.assignees.map((assignee) => assignee.name).join(", ")
            : "Nadie todavía. Las asigna un directivo."}
        </p>
      )}
    </Section>
  );
}

export function ProfessionalsSection({ family }: { family: FamilyDetailOut }) {
  const invalidate = useFamilyInvalidate(family.id);
  const [linking, setLinking] = useState("");
  const { data: professionals } = useQuery({
    queryKey: ["professionals"],
    queryFn: () => api<ProfessionalOut[]>("/api/professionals"),
  });
  const link = useMutation({
    mutationFn: (professionalId: string) =>
      api(`/api/families/${family.id}/professionals/${professionalId}`, { method: "PUT" }),
    onSuccess: () => {
      setLinking("");
      invalidate();
    },
  });
  const unlink = useMutation({
    mutationFn: (professionalId: string) =>
      api(`/api/families/${family.id}/professionals/${professionalId}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });
  const linked = new Set(family.professionals.map((pro) => pro.id));
  const available = (professionals ?? []).filter((pro) => !linked.has(pro.id));

  return (
    <Section title="Profesionales">
      {family.professionals.length === 0 ? (
        <p className="text-sm text-ink-500">Ninguno asociado todavía.</p>
      ) : (
        <ul className="space-y-2">
          {family.professionals.map((pro) => (
            <li key={pro.id} className="text-sm">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="break-words font-medium text-ink-900">{pro.name}</p>
                  <p className="text-xs text-ink-500">
                    {[pro.role_label, pro.affiliation].filter(Boolean).join(" · ") || "Sin rol cargado"}
                  </p>
                  {(pro.email || pro.phone) && (
                    <p className="flex flex-wrap gap-x-2 text-xs">
                      {pro.email && (
                        <a href={`mailto:${pro.email}`} className="break-all text-accent-600 hover:underline">
                          {pro.email}
                        </a>
                      )}
                      {pro.phone && <span className="text-ink-500">{pro.phone}</span>}
                    </p>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => unlink.mutate(pro.id)}
                  className="shrink-0 text-xs text-ink-400 hover:text-red-600"
                >
                  Desasociar
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {available.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Select
            ariaLabel="Profesional"
            size="sm"
            value={linking}
            onChange={setLinking}
            options={available.map((pro) => ({ value: pro.id, label: pro.name, hint: pro.role_label ?? undefined }))}
            placeholder="Asociar profesional…"
            searchPlaceholder="Buscar profesional…"
            className="min-w-0 flex-1"
          />
          <Button
            variant="soft"
            className="min-h-8 px-3 py-1 text-xs"
            onClick={() => linking && link.mutate(linking)}
            disabled={!linking || link.isPending}
          >
            Asociar
          </Button>
        </div>
      )}
      <p className="text-xs text-ink-400">
        Los profesionales se cargan en <Link to="/families?tab=profesionales" className="text-accent-600 hover:underline">Familias → Profesionales</Link>.
      </p>
    </Section>
  );
}

const FIELD_LABEL: Record<string, string> = {
  name: "nombre",
  reference: "legajo",
  notes: "notas",
  drive_url: "carpeta de Drive",
  relationship_type: "vínculo",
  is_guardian: "responsable",
  email: "email",
  phone: "teléfono",
  curso: "curso",
  level: "nivel",
};

function historyText(entry: FamilyDetailOut["history"][number]): string {
  const detail = (entry.detail ?? {}) as { name?: string; fields?: string[]; level?: string | null };
  const fields = (detail.fields ?? []).map((field) => FIELD_LABEL[field] ?? field).join(", ");
  switch (entry.action) {
    case "family.create":
      return "Creó la familia";
    case "family.update":
      return fields ? `Editó ${fields}` : "Editó los datos";
    case "family.member_add":
      return `Agregó a ${detail.name ?? "un integrante"}`;
    case "family.member_update":
      if (detail.fields?.length === 1 && detail.fields[0] === "level") {
        return detail.level
          ? `Pasó a ${detail.name} a ${LEVEL_LABEL[detail.level] ?? detail.level}`
          : `Sacó el nivel de ${detail.name}`;
      }
      return `Editó a ${detail.name ?? "un integrante"}${fields ? ` (${fields})` : ""}`;
    case "family.member_remove":
      return `Sacó a ${detail.name ?? "un integrante"}`;
    case "family.assignees":
      return "Cambió quiénes la siguen";
    case "family.professional_link":
      return `Asoció a ${detail.name ?? "un profesional"}`;
    case "family.professional_unlink":
      return `Desasoció a ${detail.name ?? "un profesional"}`;
    default:
      return entry.action;
  }
}

export function HistorySection({ family }: { family: FamilyDetailOut }) {
  const [all, setAll] = useState(false);
  const shown = all ? family.history : family.history.slice(0, 6);
  return (
    <Section title="Historial">
      {family.history.length === 0 ? (
        <p className="text-sm text-ink-500">Sin cambios registrados.</p>
      ) : (
        <ol className="space-y-2.5">
          {shown.map((entry, index) => (
            <li key={index} className="flex gap-2.5 text-sm">
              <span aria-hidden className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-ink-300" />
              <div className="min-w-0">
                <p className="break-words text-ink-800">{historyText(entry)}</p>
                <p className="text-xs text-ink-400">
                  {entry.actor ?? "Echo"} · {ago(entry.at)}
                </p>
              </div>
            </li>
          ))}
        </ol>
      )}
      {family.history.length > 6 && (
        <button type="button" onClick={() => setAll(!all)} className="text-xs font-medium text-accent-600 hover:underline">
          {all ? "Ver menos" : `Ver los ${family.history.length} cambios`}
        </button>
      )}
    </Section>
  );
}

export function RemoveFamily({ family }: { family: FamilyDetailOut }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [asking, setAsking] = useState(false);
  const remove = useMutation({
    mutationFn: () => api(`/api/families/${family.id}`, { method: "DELETE" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["families"] });
      navigate("/families", { replace: true });
    },
  });
  return (
    <div className="px-1 text-xs text-ink-400">
      {asking ? (
        <span className="flex flex-wrap items-center gap-2">
          ¿Dar de baja a {family.name}? Sus reuniones quedan como están.
          <button type="button" onClick={() => remove.mutate()} className="font-medium text-red-600 hover:underline">
            Dar de baja
          </button>
          <button type="button" onClick={() => setAsking(false)} className="hover:underline">
            Cancelar
          </button>
        </span>
      ) : (
        <button type="button" onClick={() => setAsking(true)} className="hover:text-red-600">
          Dar de baja la familia
        </button>
      )}
      <ErrorText error={remove.error} />
    </div>
  );
}
