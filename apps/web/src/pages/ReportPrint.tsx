import { useEffect, useRef } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ReportOut } from "../api/types";
import { Spinner } from "../components/ui";
import { useAuth } from "../state/auth";

/**
 * El reporte en una hoja para imprimir o guardar como PDF (el diálogo del
 * navegador ofrece "Guardar como PDF"). Sin el marco de la app, en tablas y
 * en blanco y negro para que salga bien en cualquier impresora. Con ?print=1
 * abre el diálogo apenas carga.
 */

const SEVERITY: [keyof ReportOut["by_severity"], string][] = [
  ["rojo", "Rojo"],
  ["amarillo", "Amarillo"],
  ["verde", "Verde"],
  ["sin_clasificar", "Sin clasificar"],
];

function Table({ head, rows }: { head: string[]; rows: (string | number)[][] }) {
  return (
    <table className="mb-6 w-full border-collapse text-[12px]">
      <thead>
        <tr>
          {head.map((cell, index) => (
            <th key={index} className={`border-b border-black py-1 font-semibold ${index ? "text-right" : "text-left"}`}>
              {cell}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, rowIndex) => (
          <tr key={rowIndex} className="break-inside-avoid">
            {row.map((cell, index) => (
              <td key={index} className={`border-b border-gray-300 py-1 ${index ? "text-right tabular-nums" : ""}`}>
                {cell}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function ReportPrint() {
  const [params] = useSearchParams();
  const { activeOrg } = useAuth();
  const from = params.get("from") ?? "";
  const { data, isError } = useQuery({
    queryKey: ["report", from],
    queryFn: () => api<ReportOut>(`/api/reports/overview${from ? `?date_from=${from}` : ""}`),
  });

  const printed = useRef(false);
  useEffect(() => {
    if (!data || printed.current || params.get("print") !== "1") return;
    printed.current = true;
    // Un respiro para que el navegador termine de pintar las tablas.
    const timer = window.setTimeout(() => window.print(), 300);
    return () => window.clearTimeout(timer);
  }, [data, params]);

  if (isError) return <p className="p-8 text-sm">No se pudo armar el reporte.</p>;
  if (!data) {
    return (
      <div className="flex h-dvh items-center justify-center text-ink-300">
        <Spinner className="h-6 w-6" />
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-3xl bg-white p-10 text-black print:p-0">
      <div className="mb-6 flex items-center justify-between gap-3 print:hidden">
        <Link to="/reports" className="text-sm text-ink-600 underline">
          Volver a Reportes
        </Link>
        <button onClick={() => window.print()} className="rounded-full bg-ink-900 px-4 py-2 text-sm text-white">
          Imprimir o guardar PDF
        </button>
      </div>

      <h1 className="text-xl font-semibold">Reporte de reuniones</h1>
      <p className="mb-6 text-sm">
        {activeOrg?.name} · del {data.range_from} al {data.range_to}
      </p>

      <Table
        head={["Totales", ""]}
        rows={[
          ["Reuniones", data.totals.meetings],
          ["Familias atendidas", data.totals.families_with_meetings],
          ["Clasificadas por completo", data.totals.classified],
          ["Les falta clasificación", data.totals.unclassified],
        ]}
      />
      <Table head={["Gravedad", "Reuniones"]} rows={SEVERITY.map(([key, label]) => [label, data.by_severity[key]])} />
      <Table head={["Motivo", "Reuniones"]} rows={data.by_reason.map((row) => [row.name, row.meetings])} />
      <Table
        head={["Familia", "Reuniones", "Verde", "Amarillo", "Rojo", "Última"]}
        rows={data.by_family.map((row) => [
          row.reference ? `${row.name} (${row.reference})` : row.name,
          row.meetings,
          row.verde,
          row.amarillo,
          row.rojo,
          row.last_meeting_at?.slice(0, 10) ?? "",
        ])}
      />
      <Table
        head={["Asistencia", "Reuniones"]}
        rows={[
          ["Vinieron todos los responsables", data.attendance.complete],
          ["Faltó algún responsable", data.attendance.incomplete],
          ["Sin registro de asistencia", data.attendance.unknown],
        ]}
      />
      {data.attendance.absentees.length > 0 && (
        <Table
          head={["Responsables que más faltaron", "Familia", "Faltas"]}
          rows={data.attendance.absentees.map((row) => [row.name, row.family ?? "", row.missed])}
        />
      )}
      <Table
        head={["Mes", "Reuniones", "Verde", "Amarillo", "Rojo"]}
        rows={data.timeline.map((row) => [row.month, row.meetings, row.verde, row.amarillo, row.rojo])}
      />
      <p className="text-[10px] text-gray-500">Generado con Echo el {new Date().toLocaleDateString("es-AR")}.</p>
    </div>
  );
}
