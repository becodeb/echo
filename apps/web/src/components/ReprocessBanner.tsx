import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { MeetingOut } from "../api/types";
import { Button } from "./ui";

/**
 * Una reunión que falló al procesarse (o que cortó un reinicio del servidor)
 * se puede volver a procesar: el transcript está guardado. Antes no había
 * forma de recuperarla desde la interfaz.
 */
export function ReprocessBanner({ meeting }: { meeting: MeetingOut }) {
  const queryClient = useQueryClient();
  const reprocess = useMutation({
    mutationFn: () => api<MeetingOut>(`/api/meetings/${meeting.id}/reprocess`, { method: "POST" }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["meeting", meeting.id], updated);
    },
  });
  if (meeting.status !== "failed") return null;
  const error = meeting.processing_state?.error as string | undefined;
  return (
    <div className="animate-fade-up mt-3 flex flex-wrap items-center gap-3 rounded-3xl bg-red-50 px-3.5 py-2.5 text-sm text-red-800">
      <p className="min-w-0 flex-1">{error || "No se pudo terminar de procesar la reunión. La transcripción está guardada."}</p>
      <Button variant="soft" disabled={reprocess.isPending} onClick={() => reprocess.mutate()}>
        {reprocess.isPending ? "Procesando…" : "Volver a procesar"}
      </Button>
      {reprocess.isError && <p className="w-full text-xs">{(reprocess.error as Error).message}</p>}
    </div>
  );
}
