import { describe, expect, it } from "vitest";
import { bucketDelta, formatMetric, type Bucket, type Metric } from "./quality";

const metric = (over: Partial<Metric>): Metric => ({
  key: "extra_people", group: "Quién habló", label: "", help: "", unit: "n", better: "down", ...over,
});

const bucket = (value: number | null, sample = 10, key = "extra_people"): Bucket => ({
  start: "", end: "", label: "", changes: [], values: { [key]: value }, samples: { [key]: sample },
});

describe("medidor de calidad", () => {
  it("menos personas de más es mejorar; más, empeorar", () => {
    const less = bucketDelta(metric({}), bucket(0.5), [bucket(2)], 3);
    const more = bucketDelta(metric({}), bucket(3), [bucket(2)], 3);
    expect([less?.verdict, less?.arrow, more?.verdict, more?.arrow]).toEqual(["better", "↓", "worse", "↑"]);
  });

  it("en las que más es mejor, subir es mejorar", () => {
    const up = metric({ key: "auto_named", unit: "%", better: "up" });
    const delta = bucketDelta(up, bucket(60, 10, "auto_named"), [bucket(40, 10, "auto_named")], 3);
    expect(delta).toEqual({ arrow: "↑", text: "20 pts", verdict: "better" });
  });

  it("compara contra el último período con datos suficientes, no contra uno vacío o de un solo caso", () => {
    const delta = bucketDelta(metric({}), bucket(1), [bucket(2), bucket(null), bucket(9, 1)], 3);
    expect(delta?.text).toBe("1");
    expect(bucketDelta(metric({}), bucket(1), [bucket(null)], 3)).toBeNull();
  });

  it("escribe cada unidad como se lee", () => {
    expect(formatMetric(metric({ unit: "%" }), 57.1)).toBe("57,1 %");
    expect(formatMetric(metric({ unit: "s" }), 24)).toBe("24 s");
    expect(formatMetric(metric({ unit: "usd" }), 0.2)).toBe("US$ 0,20");
  });
});
