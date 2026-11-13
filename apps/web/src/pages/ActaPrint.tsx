import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { LetterheadOut, MeetingOut, MinutesOut } from "../api/types";
import { InterviewSheet } from "../components/InterviewSheet";
import { MarkdownView } from "../components/MarkdownView";
import { parseActaNumber, useNextActaNumber } from "../components/ActaNumber";
import { actaFormatVars, levelLines } from "../components/actaFormat";
import { ReadingZoomControl, useReadingZoom, zoomStyle } from "../components/ReadingZoom";
import { Spinner, formatDateTime, formatDuration } from "../components/ui";
import "./acta-print.css";

/**
 * La hoja del acta tal como se imprime: membrete de la organización (líneas,
 * logo, dirección), título, datos de la reunión, el acta y las firmas. Con
 * ?print=1 abre el diálogo de impresión apenas carga. La letra, el
 * interlineado y los márgenes son los de Ajustes → Formato de acta.
 */

export default function ActaPrint() {
  const { id } = useParams<{ id: string }>();
  const [params] = useSearchParams();

  const { data: meeting } = useQuery({
    queryKey: ["meeting", id],
    queryFn: () => api<MeetingOut>(`/api/meetings/${id}`),
    enabled: !!id,
  });
  const { data: minutes } = useQuery({
    queryKey: ["minutes", id],
    queryFn: () => api<MinutesOut | null>(`/api/meetings/${id}/minutes`),
    enabled: !!id,
  });
  const { data: letterhead } = useQuery({
    queryKey: ["letterhead"],
    queryFn: () => api<LetterheadOut>("/api/org/letterhead"),
  });

  const ready = !!meeting && minutes !== undefined && !!letterhead;
  // El número asignado y el auto-imprimir quedan atados a la reunión: la
  // página no se remonta al pasar de un acta a otra, y un número de la
  // anterior no puede terminar impreso en esta.
  const [assigned, setAssigned] = useState<{ meetingId: string; number: number } | null>(null);
  const [printing, setPrinting] = useState(false);
  const [printError, setPrintError] = useState<string | null>(null);
  const [zoom, setZoom] = useReadingZoom();
  const autoPrintedFor = useRef<string | null>(null);
  const number = minutes?.number ?? (assigned && assigned.meetingId === id ? assigned.number : null);
  // Sin número, quien imprime lo pone (Echo sugiere el siguiente): hay actas
  // que se hacen fuera de Echo y el contador no las conoce.
  const suggested = useNextActaNumber(!!minutes?.version && minutes.number == null);
  const [typed, setTyped] = useState<string | null>(null);
  const chosen = parseActaNumber(typed ?? String(suggested ?? ""));

  // Imprimir = guardar el número (si el acta no tenía) y recién después abrir
  // el diálogo. Sin número no se imprime: un acta sin numerar es justo lo que
  // esto tiene que evitar.
  const printNow = async () => {
    setPrintError(null);
    if (minutes?.version && number == null) {
      if (chosen == null) {
        setPrintError("poné el número de acta");
        return;
      }
      setPrinting(true);
      try {
        const result = await api<{ number: number }>(`/api/meetings/${id}/minutes/number`, {
          method: "PUT",
          body: JSON.stringify({ number: chosen }),
        });
        // flushSync: el número tiene que estar en la hoja antes de que se abra
        // el diálogo de impresión, que congela lo que hay pintado.
        flushSync(() => setAssigned({ meetingId: id!, number: result.number }));
      } catch (error) {
        setPrintError(error instanceof Error ? error.message : "No se pudo asignar el número de acta");
        return;
      } finally {
        setPrinting(false);
      }
    }
    window.print();
  };

  useEffect(() => {
    // Sin número no se imprime solo: primero hay que ponerlo.
    if (!ready || params.get("print") !== "1" || autoPrintedFor.current === id || number == null) return;
    autoPrintedFor.current = id ?? null;
    // Un respiro para que el logo (data URL) y las fuentes estén pintados.
    const timer = window.setTimeout(() => void printNow(), 400);
    return () => window.clearTimeout(timer);
    // printNow cambia en cada render; lo que dispara esto es estar listo.
  }, [ready, params, id]);

  if (!ready) {
    return (
      <div className="flex min-h-screen items-center justify-center text-ink-300">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }

  const version = minutes?.version ?? null;
  const interview = version?.blocks?.kind === "entrevista" ? version.blocks.fields : null;
  const body = version?.body_markdown ?? "";
  // Si el modelo ya trae su propio título como encabezado, no lo repetimos.
  const bodyHasTitle = /^\s*#\s/.test(body);
  const contact = [letterhead.address, letterhead.phone, letterhead.email].filter(Boolean).join(" · ");

  return (
    <div className="acta-print" style={actaFormatVars(letterhead)}>
      <div className="acta-print-toolbar no-print">
        <Link to={`/meetings/${id}?tab=minutes`} className="acta-print-link">
          Volver a la reunión
        </Link>
        <div className="flex flex-wrap items-center justify-end gap-3">
          <ReadingZoomControl zoom={zoom} onChange={setZoom} />
          {minutes?.status !== "approved" && <span className="text-sm text-ink-500">Borrador</span>}
          {minutes?.version && number == null && (
            <label className="flex items-center gap-2 text-sm text-ink-700">
              N.º de acta
              <input
                inputMode="numeric"
                value={typed ?? String(suggested ?? "")}
                onChange={(event) => setTyped(event.target.value)}
                className="w-20 rounded-full border border-ink-200 px-3 py-1.5 text-sm"
                aria-label="Número de acta"
              />
            </label>
          )}
          <button type="button" className="acta-print-btn" onClick={() => void printNow()} disabled={printing}>
            {printing ? <Spinner /> : "Imprimir"}
          </button>
        </div>
      </div>
      {printError && (
        <p className="acta-print-error no-print" role="alert">
          No se imprimió: {printError}. Probá de nuevo.
        </p>
      )}

      <div className="acta-print-zoom lectura-zoom" style={zoomStyle(zoom)}>
      {interview ? (
        <InterviewSheet fields={interview} letterhead={letterhead} number={number} />
      ) : (
      <article className="acta-hoja-print">
        {number != null && <p className="acta-print-numero">Acta N.º {number}</p>}
        <header className="acta-print-membrete">
          <div className="acta-print-lineas">
            {levelLines(letterhead, meeting.level).map((line, index) => (
              <p key={index}>{line}</p>
            ))}
          </div>
          {letterhead.logo_data_url && (
            <img src={letterhead.logo_data_url} alt={letterhead.institution} className="acta-print-logo" />
          )}
        </header>
        <p className="acta-print-institucion">
          <strong>{letterhead.institution}</strong>
          {contact && <span> · {contact}</span>}
        </p>

        {!bodyHasTitle && <h1 className="acta-print-titulo">{letterhead.title}</h1>}

        <p className="acta-print-meta">
          {/* En papel, la fecha entera: "Hoy" no dice nada una semana después. */}
          {meeting.title} · {formatDateTime(meeting.started_at)} · {formatDuration(meeting.duration_seconds)}
          {meeting.participants.length > 0 &&
            ` · ${meeting.participants.map((participant) => participant.name).join(", ")}`}
        </p>

        {version ? (
          <MarkdownView markdown={body} />
        ) : (
          <p className="text-ink-500">Todavía no hay acta para esta reunión.</p>
        )}

        {letterhead.signatures.length > 0 && (
          <div className="acta-print-firmas">
            {letterhead.signatures.map((label, index) => (
              <span key={index}>{label}</span>
            ))}
          </div>
        )}

        <p className="acta-print-pie">
          {minutes?.status === "approved" ? "Acta aprobada" : "Borrador sujeto a revisión"}
          {version?.version ? ` · versión ${version.version}` : ""} · Generada con Echo
        </p>
      </article>
      )}
      </div>
    </div>
  );
}
