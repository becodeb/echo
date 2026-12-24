import { describe, expect, it } from "vitest";
import { StreamResampler } from "./resample";

/** Un tono de `seconds`, de a 128 muestras como lo entrega el AudioWorklet. */
function resampleTone(inputRate: number, frequency: number, seconds = 2): Float32Array {
  const resampler = new StreamResampler(inputRate, 16000);
  const out: number[] = [];
  const total = inputRate * seconds;
  for (let start = 0; start < total; start += 128) {
    const chunk = Float32Array.from({ length: Math.min(128, total - start) }, (_, index) =>
      Math.sin((2 * Math.PI * frequency * (start + index)) / inputRate),
    );
    out.push(...resampler.process(chunk));
  }
  return Float32Array.from(out);
}

const rms = (samples: Float32Array) => Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);

describe.each([48000, 44100, 16000])("StreamResampler desde %i Hz", (rate) => {
  it("no pierde audio entre bloques", () => {
    expect(Math.abs(resampleTone(rate, 440).length - 32000)).toBeLessThan(32);
  });

  it("deja la voz igual, sin saltos entre bloques", () => {
    const out = resampleTone(rate, 440).slice(200);
    const error = out.map((value, index) => value - Math.sin((2 * Math.PI * 440 * (index + 200)) / 16000));
    expect(rms(error)).toBeLessThan(0.01);
  });
});

it("saca los agudos que no entran en 16 kHz en vez de volverlos ruido", () => {
  expect(rms(resampleTone(48000, 10000).slice(200))).toBeLessThan(0.01);
});
