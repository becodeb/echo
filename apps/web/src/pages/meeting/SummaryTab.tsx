import { useQuery } from "@tanstack/react-query";
import type { MeetingOut } from "../../api/types";
import { Card, EmptyState, formatMs } from "../../components/ui";
import { MarkdownView } from "../../components/MarkdownView";
import { insightsQuery, summaryQuery } from "../../lib/prefetch";

// ── Resumen ──────────────────────────────────────────────────────

export function SummaryTab({ meeting, onJump }: { meeting: MeetingOut; onJump: (ms: number) => void }) {
  const { data: summaries } = useQuery(summaryQuery(meeting.id));
  const { data: insights } = useQuery(insightsQuery(meeting.id));

  const timeline = meeting.meta?.timeline ?? [];
  const nextSteps = meeting.meta?.next_steps ?? [];

  const empty = !summaries?.executive && !summaries?.by_person && !insights?.decisions.length && !timeline.length;

  return (
    <div className="space-y-6">
      {empty && (
        <Card>
          <EmptyState mood={meeting.status === "processing" ? "thinking" : "idle"} title={
            meeting.status === "processing" ? "Echo está procesando la reunión…" : "Sin análisis disponible"
          }>
            {meeting.status !== "processing" &&
              "Cuando finalices una reunión con IA configurada, acá aparecen el resumen, decisiones y tareas."}
          </EmptyState>
        </Card>
      )}

      {summaries?.executive?.content.points && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Resumen ejecutivo</h2>
          <ul className="space-y-2">
            {summaries.executive.content.points.map((point, index) => (
              <li key={index} className="flex gap-2.5 text-[15px] leading-relaxed text-ink-800">
                <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-accent-500" />
                {point}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {summaries?.by_person?.content.people && summaries.by_person.content.people.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Qué dijo cada uno</h2>
          <div className="space-y-4">
            {summaries.by_person.content.people.map((person, index) => (
              <div key={index}>
                <h3 className="text-sm font-semibold text-ink-800">{person.name}</h3>
                <ul className="mt-1 space-y-1">
                  {person.points.map((point, pointIndex) => (
                    <li key={pointIndex} className="flex gap-2.5 text-[15px] leading-relaxed text-ink-700">
                      <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-ink-300" />
                      {point}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Card>
      )}

      {insights && insights.decisions.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Decisiones</h2>
          <ul className="divide-y divide-ink-100">
            {insights.decisions.map((decision) => (
              <li key={decision.id} className="py-2.5">
                <p className="text-[15px] text-ink-800">{decision.text}</p>
                <div className="mt-1 flex items-center gap-3 text-xs text-ink-400">
                  {decision.context && <span>{decision.context}</span>}
                  {decision.evidence_start_ms != null && (
                    <button
                      onClick={() => onJump(decision.evidence_start_ms!)}
                      className="font-mono text-accent-600 hover:underline"
                    >
                      Fuente: {formatMs(decision.evidence_start_ms)}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {insights && insights.questions.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Preguntas abiertas</h2>
          <ul className="space-y-2">
            {insights.questions.map((question) => (
              <li key={question.id} className="flex items-baseline gap-2 text-[15px] text-ink-800">
                <span className="text-ink-300">?</span>
                {question.text}
                {question.evidence_start_ms != null && (
                  <button
                    onClick={() => onJump(question.evidence_start_ms!)}
                    className="font-mono text-xs text-accent-600 hover:underline"
                  >
                    {formatMs(question.evidence_start_ms)}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {timeline.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Momentos importantes</h2>
          <ol className="space-y-1.5">
            {timeline.map((moment, index) => (
              <li key={index}>
                <button
                  onClick={() => onJump(moment.at_ms)}
                  className="group flex items-baseline gap-3 text-left"
                >
                  <span className="font-mono text-xs tabular-nums text-accent-600 group-hover:underline">
                    {formatMs(moment.at_ms)}
                  </span>
                  <span className="text-[15px] text-ink-800">{moment.label}</span>
                </button>
              </li>
            ))}
          </ol>
        </Card>
      )}

      {nextSteps.length > 0 && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Próximos pasos</h2>
          <ul className="space-y-1.5">
            {nextSteps.map((step, index) => (
              <li key={index} className="flex gap-2.5 text-[15px] text-ink-800">
                <span className="text-ink-300">→</span>
                {step}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {summaries?.detailed?.content.markdown && (
        <Card>
          <h2 className="mb-3 font-semibold text-ink-900">Resumen detallado</h2>
          <MarkdownView markdown={summaries.detailed.content.markdown} />
        </Card>
      )}
    </div>
  );
}
