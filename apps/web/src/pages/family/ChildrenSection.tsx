import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { FamilyDetailOut, FamilyMemberOut } from "../../api/types";
import { LevelPicker } from "../../components/FamilyLevel";
import { Button, Input, Spinner } from "../../components/ui";
import { type Level } from "../../state/access";
import { ConfirmRemove, ErrorText, Section, memberBody, useFamilyInvalidate } from "./parts";

// ── Hijos ────────────────────────────────────────────────────────

function ChildRow({ familyId, child }: { familyId: string; child: FamilyMemberOut }) {
  const invalidate = useFamilyInvalidate(familyId);
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(child.name);
  const [curso, setCurso] = useState(child.curso ?? "");

  const save = useMutation({
    mutationFn: (changes: Partial<FamilyMemberOut>) =>
      api<FamilyMemberOut>(`/api/families/members/${child.id}`, { method: "PATCH", body: memberBody(child, changes) }),
    onMutate: (changes) => {
      // El nivel cambia al toque; si falla, vuelve.
      queryClient.setQueryData<FamilyDetailOut>(["family", familyId], (current) =>
        current && {
          ...current,
          members: current.members.map((member) => (member.id === child.id ? { ...member, ...changes } : member)),
        },
      );
    },
    onSuccess: () => setEditing(false),
    onSettled: invalidate,
  });
  const remove = useMutation({
    mutationFn: () => api(`/api/families/members/${child.id}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });

  if (editing) {
    return (
      <li className="rounded-2xl border border-ink-100 p-3">
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (name.trim()) save.mutate({ name: name.trim(), curso: curso.trim() || null });
          }}
        >
          <div className="min-w-[180px] flex-1">
            <Input label="Nombre y apellido" value={name} onChange={(event) => setName(event.target.value)} />
          </div>
          <div className="w-28">
            <Input label="Curso" placeholder="3N EP" value={curso} onChange={(event) => setCurso(event.target.value)} />
          </div>
          <Button type="submit" variant="soft" disabled={save.isPending}>
            {save.isPending ? <Spinner /> : "Guardar"}
          </Button>
          <Button type="button" variant="ghost" onClick={() => setEditing(false)}>
            Cancelar
          </Button>
        </form>
        <ErrorText error={save.error} />
      </li>
    );
  }

  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl border border-ink-100 p-3">
      <div className="min-w-[11rem] flex-1">
        <p className="break-words text-[15px] font-medium text-ink-900">{child.name}</p>
        <p className="text-xs text-ink-500">{child.curso ? `Curso ${child.curso}` : "Sin curso"}</p>
      </div>
      <LevelPicker
        label={`Nivel de ${child.name}`}
        value={child.level}
        onChange={(level) => save.mutate({ level })}
        disabled={save.isPending}
      />
      <div className="ml-auto flex items-center gap-3">
        <button
          type="button"
          onClick={() => {
            setName(child.name);
            setCurso(child.curso ?? "");
            setEditing(true);
          }}
          className="text-xs text-ink-500 hover:text-ink-900"
        >
          Editar
        </button>
        <ConfirmRemove label={child.name.split(" ")[0]} onConfirm={() => remove.mutate()} busy={remove.isPending} />
      </div>
      {save.isError && (
        <div className="w-full">
          <ErrorText error={save.error} />
        </div>
      )}
    </li>
  );
}

export function ChildrenSection({ family }: { family: FamilyDetailOut }) {
  const invalidate = useFamilyInvalidate(family.id);
  const children = family.members.filter((member) => member.relationship_type === "estudiante");
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [curso, setCurso] = useState("");
  const [level, setLevel] = useState<Level | null>(null);

  const add = useMutation({
    mutationFn: () =>
      api<FamilyMemberOut>(`/api/families/${family.id}/members`, {
        method: "POST",
        body: JSON.stringify({
          name: name.trim(),
          relationship_type: "estudiante",
          is_guardian: false,
          curso: curso.trim() || null,
          level,
        }),
      }),
    onSuccess: () => {
      setName("");
      setCurso("");
      setAdding(false);
      invalidate();
    },
  });

  return (
    <Section
      title={`Hijos${children.length ? ` (${children.length})` : ""}`}
      action={
        !adding && (
          <Button variant="soft" className="min-h-8 px-3 py-1 text-xs" onClick={() => setAdding(true)}>
            Agregar hijo
          </Button>
        )
      }
    >
      {children.length === 0 && !adding && (
        <p className="text-sm text-ink-500">
          Sin hijos cargados. Agregalos con su curso y nivel: cada reunión dice de qué hijo es, y eso va al acta.
        </p>
      )}
      {children.length > 0 && (
        <ul className="space-y-2">
          {children.map((child) => (
            <ChildRow key={child.id} familyId={family.id} child={child} />
          ))}
        </ul>
      )}
      {adding && (
        <form
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (name.trim()) add.mutate();
          }}
          className="space-y-3 rounded-2xl bg-ink-50/70 p-3"
        >
          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-[180px] flex-1">
              <Input
                label="Nombre y apellido"
                autoFocus
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            <div className="w-28">
              <Input label="Curso" placeholder="3N EP" value={curso} onChange={(event) => setCurso(event.target.value)} />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-ink-700">Nivel</span>
            <LevelPicker value={level} onChange={setLevel} />
          </div>
          <ErrorText error={add.error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setAdding(false)}>
              Cancelar
            </Button>
            <Button type="submit" disabled={add.isPending || !name.trim()}>
              {add.isPending ? <Spinner /> : "Agregar"}
            </Button>
          </div>
        </form>
      )}
    </Section>
  );
}
