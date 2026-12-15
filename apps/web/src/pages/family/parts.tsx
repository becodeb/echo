import { useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { FamilyMemberOut } from "../../api/types";
import { Card } from "../../components/ui";

export type Relationship = FamilyMemberOut["relationship_type"];

export const GUARDIAN_RELATIONSHIPS: { value: Relationship; label: string }[] = [
  { value: "madre", label: "Madre" },
  { value: "padre", label: "Padre" },
  { value: "tutor", label: "Tutor/a" },
  { value: "otro", label: "Otro" },
];

export const RELATIONSHIP_LABEL: Record<string, string> = {
  madre: "Madre",
  padre: "Padre",
  tutor: "Tutor/a",
  estudiante: "Hijo/a",
  otro: "Otro",
};

export const textareaClass =
  "w-full rounded-2xl border border-ink-200 bg-white px-4 py-2.5 text-base text-ink-900 placeholder:text-ink-400 sm:text-sm focus:border-accent-500 focus:outline-none focus:ring-2 focus:ring-accent-500/20";

const DAY = 24 * 60 * 60 * 1000;

export function ago(iso: string): string {
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / DAY);
  if (days <= 0) return "hoy";
  if (days === 1) return "ayer";
  if (days < 30) return `hace ${days} días`;
  return new Date(iso).toLocaleDateString("es", { day: "numeric", month: "short", year: "numeric" });
}

export function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("es", { day: "numeric", month: "short" });
}

export function memberBody(member: FamilyMemberOut, changes: Partial<FamilyMemberOut> = {}) {
  const next = { ...member, ...changes };
  return JSON.stringify({
    name: next.name,
    relationship_type: next.relationship_type,
    is_guardian: next.is_guardian,
    email: next.email,
    phone: next.phone,
    curso: next.curso ?? null,
    level: next.level ?? null,
  });
}

export function Section({
  title,
  action,
  children,
  className = "",
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Card className={`space-y-4 p-4 sm:p-6 ${className}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-ink-400">{title}</h2>
        {action}
      </div>
      {children}
    </Card>
  );
}

export function useFamilyInvalidate(familyId: string) {
  const queryClient = useQueryClient();
  return () => {
    queryClient.invalidateQueries({ queryKey: ["family", familyId] });
    queryClient.invalidateQueries({ queryKey: ["families"] });
  };
}

export function ErrorText({ error }: { error: unknown }) {
  if (!error) return null;
  return <p className="text-sm text-red-600">{error instanceof Error ? error.message : "No se pudo guardar"}</p>;
}

/** "¿Sacar a X?" con Sí/No en el lugar, sin ventana. */
export function ConfirmRemove({ label, onConfirm, busy }: { label: string; onConfirm: () => void; busy?: boolean }) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" onClick={() => setAsking(true)} className="text-xs text-ink-400 hover:text-red-600">
        Sacar
      </button>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 text-xs">
      <span className="text-ink-600">¿Sacar a {label}?</span>
      <button type="button" onClick={onConfirm} disabled={busy} className="font-medium text-red-600 hover:underline">
        Sí
      </button>
      <button type="button" onClick={() => setAsking(false)} className="text-ink-500 hover:underline">
        No
      </button>
    </span>
  );
}
