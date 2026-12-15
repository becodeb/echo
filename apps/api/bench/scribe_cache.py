"""Scribe con cache en disco, para no pagar dos veces el mismo audio en los bancos.

Cada respuesta cruda de ElevenLabs queda en `<carpeta>/<archivo>_<inicio_ms>_<fin_ms>_<modelo>.json`
y cuánto tardó, en `<carpeta>/latencias.jsonl`. `CachedScribe` es el
`ElevenLabsProvider` de Echo con `_request` envuelto: si el tramo ya está, no
llama (y, si se le pide, espera lo mismo que tardó la llamada real, para medir
tiempos sin gastar créditos).

El tramo sale del nombre del archivo que arma `final_chunks`:
`tramo-<n>-<inicio_ms>-<fin_ms>.mp3`, o `cola-<ms de muestras>-<inicio_ms>-<fin_ms>.mp3`
para un pedazo de la cola con las muestras de las personas adelante (ese
queda aparte, con `_ancla<ms>` en el nombre: no es el mismo audio).

Sirve también suelto, para medir cuánto tarda Scribe según la duración:

    python bench/scribe_cache.py --pcm reunion.pcm --cache cache_scribe --key-file envs.json \
        --model scribe_v3 600000-660000 0-300000
"""
import argparse
import asyncio
import json
import re
import time
from pathlib import Path

from echo_api.services.stt.elevenlabs import ElevenLabsProvider, parse

_SPAN = re.compile(r"^(tramo|cola)-(\d+)-(\d+)-(\d+)\.(?:mp3|pcm)$")


def api_key(envs_file: str) -> str:
    """La key de ElevenLabs de un volcado de envs (lista de {"key", "value"})."""
    envs = json.loads(Path(envs_file).read_text(encoding="utf-8"))
    return next(env["value"] for env in envs if env["key"] == "ELEVENLABS_API_KEY")


class CachedScribe(ElevenLabsProvider):
    """`replay`: qué hacer cuando el tramo ya está en el cache.

    - "instant": devolverlo ya (lo que pasó "mientras se grababa").
    - "recorded": esperar lo que tardó la llamada real y devolverlo.
    - "live": llamar igual a ElevenLabs (gasta créditos) y medir de nuevo.
    """

    def __init__(self, key: str, model: str, cache: Path, source: str = "reunion", replay: str = "instant"):
        super().__init__(api_key=key, model=model)
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.source = source
        self.replay = replay
        self.calls: list[dict] = []  # lo que se pidió en esta corrida

    def _file(self, start: int, end: int, anchor_ms: int = 0) -> Path:
        suffix = f"_ancla{anchor_ms}" if anchor_ms else ""
        return self.cache / f"{self.source}_{start}_{end}_{self.model}{suffix}.json"

    def latency(self, start: int, end: int, anchor_ms: int = 0) -> float | None:
        """La última latencia real medida de ese tramo con este modelo."""
        found = None
        try:
            for line in (self.cache / "latencias.jsonl").read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                key = (row["file"], row["start"], row["end"], row["model"], row.get("anchor_ms", 0))
                if key == (self.source, start, end, self.model, anchor_ms):
                    found = float(row["seconds"])
        except OSError:
            pass
        return found

    async def _request(self, data: bytes, filename: str, form: dict) -> dict:
        match = _SPAN.search(filename)
        if not match:
            raise RuntimeError(f"sin tramo en el nombre: {filename}")
        start, end = int(match.group(3)), int(match.group(4))
        anchor_ms = int(match.group(2)) if match.group(1) == "cola" else 0
        file = self._file(start, end, anchor_ms)
        if file.exists() and self.replay != "live":
            seconds = (self.latency(start, end, anchor_ms) or 0.0) if self.replay == "recorded" else 0.0
            await asyncio.sleep(seconds)
            self.calls.append({"start": start, "end": end, "seconds": seconds, "paid": False})
            return json.loads(file.read_text(encoding="utf-8"))
        began = time.monotonic()
        payload = await super()._request(data, filename, form)
        seconds = round(time.monotonic() - began, 2)
        file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with open(self.cache / "latencias.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "file": self.source, "start": start, "end": end, "model": self.model, "seconds": seconds,
                "anchor_ms": anchor_ms, "mp3_bytes": len(data), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }) + "\n")
        self.calls.append({"start": start, "end": end, "seconds": seconds, "paid": True})
        return payload


async def _main() -> None:
    from echo_api.services import final_chunks

    parser = argparse.ArgumentParser()
    parser.add_argument("--pcm", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", default="scribe_v3")
    parser.add_argument("--source", default="reunion")
    parser.add_argument("--live", action="store_true", help="llamar aunque esté en el cache")
    parser.add_argument("--parallel", action="store_true", help="todos los tramos a la vez")
    parser.add_argument("spans", nargs="+", help="inicio_ms-fin_ms")
    args = parser.parse_args()
    engine = CachedScribe(api_key(args.key_file), args.model, Path(args.cache), args.source, "live" if args.live else "instant")

    async def one(span: str) -> None:
        start, end = (int(x) for x in span.split("-"))
        pcm = final_chunks.common._read_pcm(Path(args.pcm), start, end)
        began = time.monotonic()
        mp3 = await final_chunks.transcription._mp3(pcm)
        encoded = time.monotonic() - began
        payload = await engine._request(mp3, f"tramo-0-{start}-{end}.mp3", engine.form("es", ["Vanina", "Dario", "Echo", "Becode"]))
        result = parse(payload)
        call = engine.calls[-1]
        print(f"{(end - start) / 1000:6.1f} s de audio: mp3 {encoded:.2f} s, scribe {call['seconds']:.2f} s "
              f"({'pagado' if call['paid'] else 'cache'}), {len(result.words)} palabras, "
              f"personas {sorted({w.speaker for w in result.words if w.speaker})}")

    if args.parallel:
        began = time.monotonic()
        await asyncio.gather(*(one(span) for span in args.spans))
        print(f"todos a la vez: {time.monotonic() - began:.2f} s")
    else:
        for span in args.spans:
            await one(span)


if __name__ == "__main__":
    asyncio.run(_main())
