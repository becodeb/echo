import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { ChatOut } from "../../api/types";
import { Button, Card, EmptyState, formatMs } from "../../components/ui";
import { EchoFace } from "../../components/EchoFace";
import { AnswerText } from "../../components/AnswerText";

// ── Chat ─────────────────────────────────────────────────────────

export function ChatTab({ meetingId, onJump }: { meetingId: string; onJump: (ms: number) => void }) {
  const [messages, setMessages] = useState<{ role: "user" | "assistant"; content: string; sources?: ChatOut["sources"] }[]>([]);
  const [input, setInput] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);

  const ask = useMutation({
    mutationFn: (question: string) =>
      api<ChatOut>(`/api/meetings/${meetingId}/chat`, {
        method: "POST",
        body: JSON.stringify({
          question,
          history: messages.slice(-6).map(({ role, content }) => ({ role, content })),
        }),
      }),
    onSuccess: (response) => {
      setMessages((current) => [...current, { role: "assistant", content: response.answer, sources: response.sources }]);
    },
    onError: (error) => {
      setMessages((current) => [
        ...current,
        { role: "assistant", content: error instanceof Error ? error.message : "Error" },
      ]);
    },
  });

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight });
  }, [messages, ask.isPending]);

  const send = () => {
    const question = input.trim();
    if (!question || ask.isPending) return;
    setMessages((current) => [...current, { role: "user", content: question }]);
    setInput("");
    ask.mutate(question);
  };

  return (
    <Card className="flex h-[60vh] flex-col p-0">
      <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto p-5">
        {messages.length === 0 && (
          <EmptyState title="Preguntale a esta reunión" mood="idle">
            «¿Qué decidió Ana sobre el presupuesto?» · «¿Quién llama al proveedor?» · «¿Qué quedó pendiente?»
          </EmptyState>
        )}
        {messages.map((message, index) => (
          <div key={index} className={message.role === "user" ? "flex justify-end" : "flex justify-start"}>
            <div
              className={`max-w-[85%] rounded-3xl px-4 py-2.5 text-[15px] leading-relaxed ${
                message.role === "user" ? "bg-ink-900 text-white" : "bg-ink-50 text-ink-900"
              }`}
            >
              {message.role === "assistant" ? (
                <AnswerText text={message.content} />
              ) : (
                <p className="whitespace-pre-wrap">{message.content}</p>
              )}
              {message.sources && message.sources.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5 border-t border-ink-200/60 pt-2">
                  {message.sources.map((source, sourceIndex) => (
                    <button
                      key={sourceIndex}
                      onClick={() => onJump(source.start_ms)}
                      className="rounded-full bg-white px-2 py-0.5 font-mono text-[11px] text-accent-600 shadow-sm hover:underline"
                      title={source.text}
                    >
                      {formatMs(source.start_ms)}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
        {ask.isPending && (
          <div className="flex items-center gap-2 text-ink-400">
            <EchoFace mood="thinking" size={26} />
            <span className="text-sm">Echo está buscando en la reunión…</span>
          </div>
        )}
      </div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          send();
        }}
        className="flex gap-2 border-t border-ink-100 p-3"
      >
        <input
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder="Preguntá algo sobre esta reunión…"
          className="flex-1 rounded-2xl border border-ink-200 px-4 py-2.5 text-sm focus:border-accent-500 focus:outline-none"
        />
        <Button type="submit" disabled={ask.isPending || !input.trim()}>Enviar</Button>
      </form>
    </Card>
  );
}
