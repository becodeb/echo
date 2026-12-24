/**
 * Cambio de frecuencia de muestreo en streaming, de a bloques chicos.
 *
 * Guarda entre bloques lo que todavía no usó y la posición exacta: con bloques
 * de 128 muestras a 48 kHz (42,67 a 16 kHz), redondear en cada bloque perdía
 * el 1,5 % del audio y dejaba un salto 375 veces por segundo.
 *
 * Es un sinc con ventana de Hann: además de interpolar, saca lo que no entra en
 * la frecuencia de salida (sin eso, los agudos vuelven como ruido grave).
 */
const ZERO_CROSSINGS = 16;
const PHASES = 256;

export class StreamResampler {
  private readonly ratio: number;
  private readonly half: number;
  private readonly kernels: Float32Array[];
  private buffer: Float32Array;
  /** Centro de la próxima muestra de salida, en muestras de `buffer`. */
  private position: number;

  constructor(inputRate: number, outputRate: number) {
    this.ratio = inputRate / outputRate;
    // Corte al 90 % de la mitad de la menor de las dos frecuencias.
    const cutoff = 0.9 * Math.min(1, outputRate / inputRate);
    this.half = Math.ceil(ZERO_CROSSINGS / cutoff);
    this.kernels = Array.from({ length: PHASES + 1 }, (_, phase) => this.kernel(phase / PHASES, cutoff));
    // Silencio antes de la primera muestra, para que el filtro tenga de dónde leer.
    this.buffer = new Float32Array(this.half);
    this.position = this.half;
  }

  private kernel(fraction: number, cutoff: number): Float32Array {
    const taps = new Float32Array(this.half * 2);
    let total = 0;
    for (let index = 0; index < taps.length; index++) {
      const distance = index - this.half + 1 - fraction;
      const x = Math.PI * cutoff * distance;
      const sinc = Math.abs(x) < 1e-9 ? 1 : Math.sin(x) / x;
      const window = Math.abs(distance) >= this.half ? 0 : 0.5 + 0.5 * Math.cos((Math.PI * distance) / this.half);
      taps[index] = sinc * window;
      total += taps[index];
    }
    for (let index = 0; index < taps.length; index++) taps[index] /= total;
    return taps;
  }

  /** Las muestras de salida que ya se pueden calcular con lo recibido hasta acá. */
  process(chunk: Float32Array): Float32Array {
    const input = new Float32Array(this.buffer.length + chunk.length);
    input.set(this.buffer);
    input.set(chunk, this.buffer.length);

    const output: number[] = [];
    while (Math.floor(this.position) + this.half < input.length) {
      const base = Math.floor(this.position);
      const taps = this.kernels[Math.round((this.position - base) * PHASES)];
      const first = base - this.half + 1;
      let sum = 0;
      for (let index = 0; index < taps.length; index++) sum += input[first + index] * taps[index];
      output.push(sum);
      this.position += this.ratio;
    }

    const consumed = Math.max(0, Math.floor(this.position) - this.half + 1);
    this.buffer = input.slice(consumed);
    this.position -= consumed;
    return Float32Array.from(output);
  }
}
