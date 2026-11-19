import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";

/**
 * "¿Salió bien esta reunión?": un pulgar al pie del detalle. Es la única
 * opinión directa del medidor de calidad (Panel de Becode → Calidad), así que
 * no interrumpe: una línea chica, sin popup, y se puede cambiar.
 */

interface Rating {
  ok: boolean;
  reasons: string[];
}

// Las mismas claves que services/quality.RATING_REASONS.
const REASONS: { key: string; label: string }[] = [
  { key: "personas", label: "Confundió quién habló" },
  { key: "texto", label: "Transcribió mal" },
  { key: "acta", label: "El acta no refleja la reunión" },
  { key: "tareas", label: "Las tareas no sirven" },
  { key: "lento", label: "Tardó mucho" },
];

function Thumb({ down }: { down?: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden className={down ? "rotate-180" : ""}>
      <path
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        d="M7 10v10H4a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1h3Zm0 0 4-7a2.2 2.2 0 0 1 2.2 2.6L12.6 9H18a2.5 2.5 0 0 1 2.4 3l-1.3 6a2.5 2.5 0 0 1-2.4 2H7"
      />
    </svg>
  );
}

export function MeetingRating({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const key = ["meeting-rating", meetingId];
  const { data: rating, isSuccess } = useQuery({
    queryKey: key,
    queryFn: () => api<Rating | null>(`/api/meetings/${meetingId}/rating`),
  });
  const save = useMutation({
    mutationFn: (body: Rating) =>
      api<Rating>(`/api/meetings/${meetingId}/rating`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: (saved) => queryClient.setQueryData(key, saved),
  });
  if (!isSuccess) return null;

  const toggle = (reason: string) => {
    const reasons = rating?.reasons ?? [];
    save.mutate({ ok: false, reasons: reasons.includes(reason) ? reasons.filter((item) => item !== reason) : [...reasons, reason] });
  };
  const button = (ok: boolean) => {
    const active = rating?.ok === ok;
    return (
      <button
        type="button"
        aria-pressed={active}
        aria-label={ok ? "Sí, salió bien" : "No, salió mal"}
        title={ok ? "Sí, salió bien" : "No, salió mal"}
        disabled={save.isPending}
        onClick={() => save.mutate({ ok, reasons: ok ? [] : rating?.reasons ?? [] })}
        className={`inline-flex h-8 w-8 items-center justify-center rounded-full border transition-colors ${
          active
            ? ok
              ? "border-emerald-600 bg-emerald-50 text-emerald-700"
              : "border-red-500 bg-red-50 text-red-600"
            : "border-ink-200 bg-white text-ink-500 hover:border-ink-300 hover:text-ink-900"
        }`}
      >
        <Thumb down={!ok} />
      </button>
    );
  };

  return (
    <div className="mt-8 flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-ink-100 pt-4 text-sm text-ink-500">
      <span>¿Salió bien esta reunión en Echo?</span>
      <span className="flex gap-1.5">
        {button(true)}
        {button(false)}
      </span>
      {rating?.ok === true && <span className="text-xs text-ink-400">¡Gracias!</span>}
      {rating?.ok === false && (
        <span className="flex basis-full flex-wrap items-center gap-1.5 text-xs">
          <span className="text-ink-400">¿Qué falló? (opcional)</span>
          {REASONS.map((reason) => {
            const on = rating.reasons.includes(reason.key);
            return (
              <button
                key={reason.key}
                type="button"
                aria-pressed={on}
                disabled={save.isPending}
                onClick={() => toggle(reason.key)}
                className={`rounded-full border px-2.5 py-1 transition-colors ${
                  on ? "border-ink-900 bg-ink-900 text-white" : "border-ink-200 bg-white text-ink-600 hover:border-ink-300"
                }`}
              >
                {reason.label}
              </button>
            );
          })}
        </span>
      )}
    </div>
  );
}
