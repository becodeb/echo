import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Button, Modal, Spinner } from "../../components/ui";
import { Select } from "../../components/Select";

const SHARE_ROLE_OPTIONS = [
  { value: "viewer", label: "Puede ver" },
  { value: "commenter", label: "Puede comentar" },
  { value: "editor", label: "Puede editar" },
  { value: "admin", label: "Administra" },
];


// ── Compartir ────────────────────────────────────────────────────

export function ShareButton({ meetingId }: { meetingId: string }) {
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
