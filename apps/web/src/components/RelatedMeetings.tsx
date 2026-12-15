import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { RelatedMeetingOut } from "../api/types";
import { Card, formatDate } from "./ui";

/**
 * Reuniones anteriores sobre lo mismo, que la memoria de Echo detecta sola
 * (services/memory_svc.py). Las sugeridas se confirman o se descartan; si no
 * hay ninguna, no se muestra nada.
 */
export function RelatedMeetings({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const key = ["related", meetingId];
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => api<RelatedMeetingOut[]>(`/api/meetings/${meetingId}/related`),
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: key });
  const confirm = useMutation({
    mutationFn: (linkId: string) => api(`/api/meetings/${meetingId}/related/${linkId}/confirm`, { method: "POST" }),
    onSuccess: refresh,
  });
  const reject = useMutation({
    mutationFn: (linkId: string) => api(`/api/meetings/${meetingId}/related/${linkId}`, { method: "DELETE" }),
    onSuccess: refresh,
  });

  if (!data || data.length === 0) return null;

  return (
    <Card className="space-y-2">
      <h2 className="text-[15px] font-semibold text-ink-900">Reuniones relacionadas</h2>
      <ul className="divide-y divide-ink-100">
        {data.map((link) => (
          <li key={link.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
            <div className="min-w-0 flex-1">
              <Link to={`/meetings/${link.meeting_id}`} className="text-sm font-medium text-ink-800 hover:underline">
                {link.title}
              </Link>
              <p className="text-xs text-ink-500">
                {link.started_at ? formatDate(link.started_at) : "Sin fecha"}
                {!link.confirmed && link.suggested_reason && ` · ${link.suggested_reason}`}
              </p>
            </div>
            {!link.confirmed && (
              <div className="flex gap-2 text-xs">
                <button type="button" onClick={() => confirm.mutate(link.id)} className="font-medium text-ink-700 hover:text-ink-900">
                  Sí, es sobre lo mismo
                </button>
                <button type="button" onClick={() => reject.mutate(link.id)} className="text-ink-500 hover:text-red-600">
                  No
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
