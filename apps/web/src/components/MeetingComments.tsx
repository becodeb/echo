import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { CommentOut } from "../api/types";
import { useAuth } from "../state/auth";
import { Button, Card, Spinner, formatDateTime } from "./ui";

/**
 * Comentarios del equipo sobre la reunión: para revisar el acta entre varios
 * antes de aprobarla. Mencionar con @Nombre le avisa a esa persona en la
 * campanita (routers/comments.py).
 */
export function MeetingComments({ meetingId }: { meetingId: string }) {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const key = ["comments", meetingId];
  const [text, setText] = useState("");
  const [showResolved, setShowResolved] = useState(false);

  const { data: comments } = useQuery({
    queryKey: key,
    queryFn: () => api<CommentOut[]>(`/api/comments?meeting_id=${meetingId}`),
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: key });

  const add = useMutation({
    mutationFn: () =>
      api<CommentOut>("/api/comments", {
        method: "POST",
        body: JSON.stringify({ meeting_id: meetingId, target_type: "meeting", target_id: meetingId, text: text.trim() }),
      }),
    onSuccess: () => {
      setText("");
      refresh();
    },
  });
  const resolve = useMutation({
    mutationFn: (id: string) => api(`/api/comments/${id}/resolve`, { method: "POST" }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (id: string) => api(`/api/comments/${id}`, { method: "DELETE" }),
    onSuccess: refresh,
  });

  const open = comments?.filter((comment) => !comment.resolved_at) ?? [];
  const resolved = comments?.filter((comment) => comment.resolved_at) ?? [];
  const visible = showResolved ? [...open, ...resolved] : open;

  return (
    <Card className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-[15px] font-semibold text-ink-900">Comentarios del equipo</h2>
        {resolved.length > 0 && (
          <button
            type="button"
            onClick={() => setShowResolved((value) => !value)}
            className="text-xs text-ink-500 underline-offset-2 hover:underline"
          >
            {showResolved ? "Ocultar resueltos" : `Ver resueltos (${resolved.length})`}
          </button>
        )}
      </div>

      {!comments ? (
        <Spinner className="h-4 w-4 text-ink-300" />
      ) : visible.length === 0 ? (
        <p className="text-sm text-ink-500">Todavía no hay comentarios. Sirven para revisar el acta entre varios antes de aprobarla.</p>
      ) : (
        <ul className="space-y-3">
          {visible.map((comment) => (
            <li key={comment.id} className={`flex gap-2.5 ${comment.resolved_at ? "opacity-60" : ""}`}>
              <span
                className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold text-white"
                style={{ background: comment.author_color }}
                aria-hidden
              >
                {comment.author_name.slice(0, 1).toUpperCase()}
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-xs text-ink-500">
                  <span className="font-medium text-ink-800">{comment.author_name}</span> · {formatDateTime(comment.created_at)}
                  {comment.resolved_at && " · resuelto"}
                </p>
                <p className="whitespace-pre-wrap break-words text-sm text-ink-800">{comment.text}</p>
                <div className="mt-1 flex gap-3 text-xs">
                  {!comment.resolved_at && (
                    <button type="button" onClick={() => resolve.mutate(comment.id)} className="text-ink-500 hover:text-ink-900">
                      Marcar resuelto
                    </button>
                  )}
                  {comment.author_id === user?.id && (
                    <button type="button" onClick={() => remove.mutate(comment.id)} className="text-ink-500 hover:text-red-600">
                      Borrar
                    </button>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}

      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          if (text.trim()) add.mutate();
        }}
        className="space-y-2"
      >
        <textarea
          value={text}
          onChange={(event) => setText(event.target.value)}
          rows={2}
          maxLength={4000}
          placeholder="Escribí un comentario. Con @Nombre le avisás a esa persona."
          aria-label="Nuevo comentario"
          className="w-full resize-y rounded-2xl border border-ink-200 px-3.5 py-2.5 text-sm outline-none focus:border-ink-400"
        />
        <div className="flex items-center justify-between gap-2">
          {add.isError ? <p className="text-xs text-red-600">{(add.error as Error).message}</p> : <span />}
          <Button type="submit" variant="soft" disabled={add.isPending || !text.trim()}>
            {add.isPending ? <Spinner /> : "Comentar"}
          </Button>
        </div>
      </form>
    </Card>
  );
}
