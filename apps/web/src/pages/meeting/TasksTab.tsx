import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { InsightsOut } from "../../api/types";
import { Button, Card, EmptyState } from "../../components/ui";
import { Select } from "../../components/Select";
import { TaskAssignee } from "../../components/TaskAssignee";

const TASK_STATUS_OPTIONS = [
  { value: "pending", label: "Pendiente" },
  { value: "in_progress", label: "En progreso" },
  { value: "done", label: "Completada" },
  { value: "cancelled", label: "Cancelada" },
];


// ── Tareas ───────────────────────────────────────────────────────

export function TasksTab({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const { data: insights } = useQuery({
    queryKey: ["insights", meetingId],
    queryFn: () => api<InsightsOut>(`/api/meetings/${meetingId}/insights`),
  });

  const update = useMutation({
    mutationFn: ({ taskId, status }: { taskId: string; status: string }) =>
      api(`/api/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify({ status }) }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["insights", meetingId] }),
  });

  const all = insights?.action_items ?? [];
  // Las que detectó Echo no cuentan hasta que una persona las confirma.
  const suggested = all.filter((task) => task.status === "suggested");
  const tasks = all.filter((task) => task.status !== "suggested" && task.status !== "dismissed");
  if (tasks.length === 0 && suggested.length === 0) {
    return (
      <Card>
        <EmptyState title="Sin tareas detectadas" mood="idle" />
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      {suggested.length > 0 && (
        <Card className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-[15px] font-semibold text-ink-900">Echo sugiere estas tareas</h3>
              <p className="text-sm text-ink-500">
                Confirmá las que se acordaron de verdad. Hasta entonces no se asignan ni aparecen en Mi trabajo.
              </p>
            </div>
            {suggested.length > 1 && (
              <Button
                variant="soft"
                disabled={update.isPending}
                onClick={() => suggested.forEach((task) => update.mutate({ taskId: task.id, status: "pending" }))}
              >
                Confirmar todas
              </Button>
            )}
          </div>
          <ul className="divide-y divide-ink-100">
            {suggested.map((task) => (
              <li key={task.id} className="flex flex-wrap items-center gap-2 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-ink-800">{task.text}</p>
                  <p className="text-xs text-ink-400">
                    {task.suggested_assignee && <>En la reunión: {task.suggested_assignee} · </>}
                    {task.due_date ?? task.due_text ?? "Sin fecha"}
                  </p>
                </div>
                <Button
                  variant="soft"
                  className="min-h-9 px-3"
                  disabled={update.isPending}
                  onClick={() => update.mutate({ taskId: task.id, status: "pending" })}
                >
                  Confirmar
                </Button>
                <Button
                  variant="ghost"
                  className="min-h-9 px-3"
                  disabled={update.isPending}
                  onClick={() => update.mutate({ taskId: task.id, status: "dismissed" })}
                >
                  Descartar
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {tasks.length > 0 && (
    <Card className="overflow-x-auto p-0">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-ink-100 text-left text-xs uppercase tracking-wide text-ink-400">
            <th className="px-5 py-3 font-medium">Tarea</th>
            <th className="px-3 py-3 font-medium">Responsable</th>
            <th className="px-3 py-3 font-medium">Fecha</th>
            <th className="px-3 py-3 font-medium">Estado</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-ink-100">
          {tasks.map((task) => (
            <tr key={task.id}>
              <td className="px-5 py-3 text-ink-800">{task.text}</td>
              <td className="px-3 py-3 text-ink-600">
                <TaskAssignee
                  task={task}
                  onAssigned={() => queryClient.invalidateQueries({ queryKey: ["insights", meetingId] })}
                  inMeeting
                  className="w-44"
                />
              </td>
              <td className="px-3 py-3 text-ink-600">
                {task.due_date ?? task.due_text ?? "—"}
              </td>
              <td className="px-3 py-3">
                <Select
                  size="sm"
                  ariaLabel="Estado"
                  value={task.status}
                  onChange={(status) => update.mutate({ taskId: task.id, status })}
                  options={TASK_STATUS_OPTIONS}
                  className="w-32"
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
      )}
    </div>
  );
}
