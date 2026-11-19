/** Cómo se lee una métrica del medidor de calidad: formato y si mejoró o empeoró. */

export interface Metric {
  key: string;
  group: string;
  label: string;
  help: string;
  unit: "n" | "%" | "s" | "usd";
  better: "up" | "down" | null;
}

export interface Bucket {
  start: string;
  end: string;
  label: string;
  /** Índices de los cambios (deploys) que cayeron en este período. */
  changes: number[];
  values: Record<string, number | null>;
  /** Sobre cuántos casos salió cada número. */
  samples: Record<string, number>;
}

export interface Delta {
  arrow: "↑" | "↓";
  text: string;
  verdict: "better" | "worse" | "neutral";
}

const number = (value: number, digits = 2) =>
  value.toLocaleString("es-AR", { maximumFractionDigits: digits });

export function formatMetric(metric: Metric, value: number): string {
  if (metric.unit === "%") return `${number(value, 1)} %`;
  if (metric.unit === "s") return `${number(value, 1)} s`;
  if (metric.unit === "usd") return `US$ ${value.toLocaleString("es-AR", { minimumFractionDigits: 2, maximumFractionDigits: 3 })}`;
  return number(value);
}

export function betterWord(metric: Metric): string {
  return metric.better === "up" ? "↑ más es mejor" : "↓ menos es mejor";
}

/** Las que son una cuenta y no un promedio: valen aunque salgan de un solo caso. */
const COUNTS = new Set(["meetings", "audio_hours", "groq_peak", "thumbs"]);

/** Un promedio o porcentaje sobre muy pocos casos: se muestra, pero no se compara. */
export function isThin(metric: Metric, bucket: Bucket, minSample: number): boolean {
  return !COUNTS.has(metric.key) && (bucket.samples[metric.key] ?? 0) < minSample;
}

/**
 * Contra el período anterior que tenga con qué comparar: los que no tienen
 * dato, o lo sacan de muy pocos casos, se saltean (una semana de vacaciones no
 * tiene que hacer parecer que todo cambió).
 */
export function bucketDelta(metric: Metric, bucket: Bucket, previous: Bucket[], minSample: number): Delta | null {
  const value = bucket.values[metric.key];
  if (value == null) return null;
  if (isThin(metric, bucket, minSample)) return null;
  const before = [...previous]
    .reverse()
    .find((item) => item.values[metric.key] != null && !isThin(metric, item, minSample));
  if (!before) return null;
  const diff = value - (before.values[metric.key] as number);
  const size = Math.abs(diff);
  const unit = metric.unit === "%" ? " pts" : metric.unit === "s" ? " s" : "";
  const text = `${number(size, metric.unit === "usd" ? 3 : metric.unit === "n" ? 2 : 1)}${unit}`;
  if (size < 0.005) return null;
  const arrow = diff > 0 ? "↑" : "↓";
  if (!metric.better) return { arrow, text, verdict: "neutral" };
  const improved = metric.better === "up" ? diff > 0 : diff < 0;
  return { arrow, text, verdict: improved ? "better" : "worse" };
}
