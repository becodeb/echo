import { useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { FamilyDetailOut, FamilyMemberOut } from "../../api/types";
import { Select } from "../../components/Select";
import { Badge, Button, Input, Spinner } from "../../components/ui";
import { ConfirmRemove, ErrorText, GUARDIAN_RELATIONSHIPS, RELATIONSHIP_LABEL, type Relationship, Section, memberBody, useFamilyInvalidate } from "./parts";

// ── Responsables ─────────────────────────────────────────────────

interface GuardianForm {
  name: string;
  relationship_type: Relationship;
  email: string;
  phone: string;
  is_guardian: boolean;
}

const EMPTY_GUARDIAN: GuardianForm = { name: "", relationship_type: "madre", email: "", phone: "", is_guardian: true };

function GuardianFields({ form, onChange }: { form: GuardianForm; onChange: (next: GuardianForm) => void }) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-[180px] flex-1">
          <Input
            label="Nombre y apellido"
            value={form.name}
            onChange={(event) => onChange({ ...form, name: event.target.value })}
          />
        </div>
        <Select
          label="Vínculo"
          value={form.relationship_type}
          onChange={(next) => onChange({ ...form, relationship_type: next as Relationship })}
          options={GUARDIAN_RELATIONSHIPS}
          className="w-36"
        />
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <Input
          label="Email"
          type="email"
          value={form.email}
          onChange={(event) => onChange({ ...form, email: event.target.value })}
        />
        <Input
          label="Teléfono"
          type="tel"
          value={form.phone}
          onChange={(event) => onChange({ ...form, phone: event.target.value })}
        />
      </div>
      <label className="flex items-start gap-2 text-sm text-ink-700">
        <input
          type="checkbox"
          checked={form.is_guardian}
          onChange={(event) => onChange({ ...form, is_guardian: event.target.checked })}
          className="mt-0.5 h-4 w-4 rounded border-ink-300"
        />
        <span>
          Es responsable
          <span className="block text-xs text-ink-400">Cuenta para «¿vinieron todos los responsables?»</span>
        </span>
      </label>
    </div>
  );
}

function GuardianRow({ familyId, member }: { familyId: string; member: FamilyMemberOut }) {
  const invalidate = useFamilyInvalidate(familyId);
  const [form, setForm] = useState<GuardianForm | null>(null);
  const save = useMutation({
    mutationFn: (next: GuardianForm) =>
      api(`/api/families/members/${member.id}`, {
        method: "PATCH",
        body: memberBody(member, { ...next, email: next.email || null, phone: next.phone || null }),
      }),
    onSuccess: () => {
      setForm(null);
      invalidate();
    },
  });
  const remove = useMutation({
    mutationFn: () => api(`/api/families/members/${member.id}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });

  if (form) {
    return (
      <li className="rounded-2xl border border-ink-100 p-3">
        <form
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (form.name.trim()) save.mutate(form);
          }}
          className="space-y-3"
        >
          <GuardianFields form={form} onChange={setForm} />
          <ErrorText error={save.error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setForm(null)}>
              Cancelar
            </Button>
            <Button type="submit" variant="soft" disabled={save.isPending}>
              {save.isPending ? <Spinner /> : "Guardar"}
            </Button>
          </div>
        </form>
      </li>
    );
  }

  return (
    <li className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-2xl border border-ink-100 p-3">
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="break-words text-[15px] font-medium text-ink-900">{member.name}</span>
          <Badge tone={member.is_guardian ? "indigo" : "gray"}>
            {RELATIONSHIP_LABEL[member.relationship_type] ?? member.relationship_type}
          </Badge>
          {!member.is_guardian && <span className="text-xs text-ink-400">no cuenta para la asistencia</span>}
        </div>
        {(member.email || member.phone) && (
          <p className="flex flex-wrap gap-x-3 text-sm">
            {member.email && (
              <a href={`mailto:${member.email}`} className="break-all text-accent-600 hover:underline">
                {member.email}
              </a>
            )}
            {member.phone && (
              <a href={`tel:${member.phone.replace(/[^\d+]/g, "")}`} className="text-accent-600 hover:underline">
                {member.phone}
              </a>
            )}
          </p>
        )}
      </div>
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={() =>
            setForm({
              name: member.name,
              relationship_type: member.relationship_type,
              email: member.email ?? "",
              phone: member.phone ?? "",
              is_guardian: member.is_guardian,
            })
          }
          className="text-xs text-ink-500 hover:text-ink-900"
        >
          Editar
        </button>
        <ConfirmRemove label={member.name.split(" ")[0]} onConfirm={() => remove.mutate()} busy={remove.isPending} />
      </div>
    </li>
  );
}

export function GuardiansSection({ family }: { family: FamilyDetailOut }) {
  const invalidate = useFamilyInvalidate(family.id);
  const adults = family.members.filter((member) => member.relationship_type !== "estudiante");
  const [form, setForm] = useState<GuardianForm | null>(null);
  const add = useMutation({
    mutationFn: (next: GuardianForm) =>
      api(`/api/families/${family.id}/members`, {
        method: "POST",
        body: JSON.stringify({ ...next, name: next.name.trim(), email: next.email || null, phone: next.phone || null }),
      }),
    onSuccess: () => {
      setForm(null);
      invalidate();
    },
  });

  return (
    <Section
      title="Responsables"
      action={
        !form && (
          <Button variant="soft" className="min-h-8 px-3 py-1 text-xs" onClick={() => setForm(EMPTY_GUARDIAN)}>
            Agregar
          </Button>
        )
      }
    >
      {adults.length === 0 && !form && (
        <p className="text-sm text-ink-500">
          Cargá al menos a los responsables: son contra quienes se mide si vinieron todos.
        </p>
      )}
      {adults.length > 0 && (
        <ul className="space-y-2">
          {adults.map((member) => (
            <GuardianRow key={member.id} familyId={family.id} member={member} />
          ))}
        </ul>
      )}
      {form && (
        <form
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (form.name.trim()) add.mutate(form);
          }}
          className="space-y-3 rounded-2xl bg-ink-50/70 p-3"
        >
          <GuardianFields form={form} onChange={setForm} />
          <ErrorText error={add.error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setForm(null)}>
              Cancelar
            </Button>
            <Button type="submit" disabled={add.isPending || !form.name.trim()}>
              {add.isPending ? <Spinner /> : "Agregar"}
            </Button>
          </div>
        </form>
      )}
    </Section>
  );
}
