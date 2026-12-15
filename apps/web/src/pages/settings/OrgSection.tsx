import { useState, type FormEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import { Select } from "../../components/Select";
import { Badge, Button, Input, Spinner } from "../../components/ui";
import { useAuth } from "../../state/auth";
import { CreateOrJoin } from "../OnboardingOrg";
import { Block, ErrorText } from "./parts";
import { MENU_MODES } from "../../lib/menu";
import type { MenuMode } from "../../api/types";

const ROLE_LABEL: Record<string, string> = {
  owner: "Dueño",
  admin: "Administra",
  member: "Miembro",
  viewer: "Solo lectura",
};

/** Qué secciones ve la organización en el menú. Sólo esconde; no borra nada. */
function MenuModeBlock() {
  const { activeOrg, refreshSession } = useAuth();
  const current = activeOrg?.menu_mode ?? "ambas";
  const save = useMutation({
    mutationFn: (mode: MenuMode) => api("/api/org/menu-mode", { method: "PUT", body: JSON.stringify({ mode }) }),
    onSuccess: () => refreshSession(),
  });
  return (
    <Block
      id="org-menu"
      title="Qué muestra el menú"
      hint="Escondé lo que tu organización no usa. No se borra nada: se puede volver a mostrar cuando quieras."
    >
      <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Qué muestra el menú">
        {MENU_MODES.map((option) => (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={current === option.value}
            disabled={save.isPending}
            onClick={() => save.mutate(option.value)}
            className={`min-w-40 flex-1 rounded-2xl border px-3.5 py-2.5 text-left text-sm transition-colors ${
              current === option.value ? "border-ink-900 bg-ink-50" : "border-ink-100 hover:border-ink-300"
            }`}
          >
            <span className="block font-medium text-ink-800">{option.label}</span>
            <span className="block text-xs text-ink-500">{option.hint}</span>
          </button>
        ))}
      </div>
      {save.isError && <ErrorText error={save.error} fallback="No se pudo guardar" />}
    </Block>
  );
}

/** Desde la cuenta individual: sumarse al colegio con un código, o dar de alta la institución. */
function JoinOrCreate() {
  const [mode, setMode] = useState<"create" | "join">("join");
  return (
    <Block
      id="org-join"
      title="¿Tu colegio usa Echo?"
      hint="Unite con el código de invitación que te pasen, o creá la organización de tu institución. Tu cuenta individual sigue estando: cambiás entre las dos desde el menú."
    >
      <CreateOrJoin mode={mode} onMode={setMode} />
    </Block>
  );
}

export function OrgSection() {
  const { activeOrg } = useAuth();
  const navigate = useNavigate();
  const manages = activeOrg?.role === "owner" || activeOrg?.role === "admin";
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState("member");
  const [lastInviteToken, setLastInviteToken] = useState<string | null>(null);

  const { data: members } = useQuery({
    queryKey: ["members", activeOrg?.id],
    queryFn: () =>
      api<{ id: string; user_id: string; name: string; email: string; role: string }[]>("/api/org/members"),
  });

  const invite = useMutation({
    mutationFn: () =>
      api<{ token: string }>("/api/org/invites", {
        method: "POST",
        body: JSON.stringify({ email: inviteEmail, role: inviteRole }),
      }),
    onSuccess: (data) => {
      setLastInviteToken(data.token);
      setInviteEmail("");
    },
  });

  return (
    <div>
      <Block
        title={activeOrg?.name}
        hint={
          activeOrg?.is_personal
            ? "Tu cuenta individual."
            : `Tu rol: ${ROLE_LABEL[activeOrg?.role ?? ""] ?? activeOrg?.role}.`
        }
      />

      {activeOrg?.is_personal && <JoinOrCreate />}

      {manages && !activeOrg?.is_personal && <MenuModeBlock />}

      <Block
        id="org-members"
        title="Miembros"
        action={
          manages && (
            <button
              type="button"
              onClick={() => navigate("/settings/users", { replace: true })}
              className="text-sm font-medium text-ink-600 underline-offset-2 hover:text-ink-900 hover:underline"
            >
              Puestos y niveles
            </button>
          )
        }
      >
        <ul className="divide-y divide-ink-100">
          {members?.map((member) => (
            <li key={member.id} className="flex items-center justify-between gap-3 py-2.5">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-ink-800">{member.name}</p>
                <p className="truncate text-xs text-ink-400">{member.email}</p>
              </div>
              <Badge tone={member.role === "owner" ? "indigo" : "gray"}>{ROLE_LABEL[member.role] ?? member.role}</Badge>
            </li>
          ))}
        </ul>
      </Block>

      <Block
        id="org-invite"
        title="Invitar a alguien"
        hint="Le llega un código para entrar a la sede con el rol que elijas."
      >
        <form
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            invite.mutate();
          }}
          className="flex flex-wrap items-end gap-2"
        >
          <div className="min-w-52 flex-1">
            <Input
              label="Email"
              type="email"
              placeholder="persona@colegio.edu.ar"
              value={inviteEmail}
              onChange={(event) => setInviteEmail(event.target.value)}
              required
            />
          </div>
          <Select
            ariaLabel="Rol"
            value={inviteRole}
            onChange={setInviteRole}
            options={[
              { value: "member", label: "Miembro" },
              { value: "admin", label: "Administra" },
              { value: "viewer", label: "Solo lectura" },
            ]}
            className="w-32 shrink-0"
          />
          <Button type="submit" disabled={invite.isPending}>
            {invite.isPending ? <Spinner /> : "Invitar"}
          </Button>
        </form>
        {invite.isError && <ErrorText error={invite.error} fallback="Error" />}
        {lastInviteToken && (
          <div className="mt-3 rounded-xl bg-ink-50 p-3 text-sm">
            <p className="mb-1 font-medium text-ink-700">Invitación creada. Compartí este código:</p>
            <code className="break-all text-xs text-ink-600">{lastInviteToken}</code>
            <p className="mt-1 text-xs text-ink-400">
              La persona lo ingresa al registrarse en «Tengo una invitación». Expira en 7 días.
            </p>
          </div>
        )}
      </Block>
    </div>
  );
}
