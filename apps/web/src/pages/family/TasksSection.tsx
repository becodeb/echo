import { Link } from "react-router-dom";
import type { FamilyTaskOut } from "../../api/types";
import { Badge } from "../../components/ui";
import { Section, shortDate } from "./parts";

// ── Tareas abiertas ──────────────────────────────────────────────

const TASK_STATUS: Record<FamilyTaskOut["status"], { label: string; tone: "amber" | "gray" | "sky" }> = {
  suggested: { label: "A confirmar", tone: "amber" },
  pending: { label: "Pendiente", tone: "gray" },
  in_progress: { label: "En curso", tone: "sky" },
};

export function TasksSection({ tasks }: { tasks: FamilyTaskOut[] }) {
  return (
    <Section
      title={`Tareas abiertas${tasks.length ? ` (${tasks.length})` : ""}`}
      action={
        tasks.length > 0 && (
          <Link to="/tasks" className="text-xs font-medium text-accent-600 hover:underline">
            Ver todas las tareas
          </Link>
        )
      }
    >
      {tasks.length === 0 ? (
        <p className="text-sm text-ink-500">No quedó nada abierto en las reuniones de la familia.</p>
      ) : (
        <ul className="divide-y divide-ink-100">
          {tasks.map((task) => (
            <li key={task.id} className="py-2.5 first:pt-0 last:pb-0">
              <p className="break-words text-sm text-ink-800">{task.text}</p>
              <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-500">
                <Badge tone={TASK_STATUS[task.status].tone}>{TASK_STATUS[task.status].label}</Badge>
                {task.assignee && <span>{task.assignee}</span>}
                {(task.due_date || task.due_text) && (
                  <span className={task.overdue ? "font-medium text-red-600" : ""}>
                    {task.overdue ? "Venció " : "Vence "}
                    {task.due_date ? shortDate(`${task.due_date}T00:00:00`) : task.due_text}
                  </span>
                )}
                <Link to={`/meetings/${task.meeting_id}`} className="text-accent-600 hover:underline">
                  {task.meeting_title} · {shortDate(task.meeting_date)}
                </Link>
              </p>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}
