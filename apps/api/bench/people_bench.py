"""El mismo audio por varios motores que dicen quién habló, para leerlos lado a lado.

    python bench/people_bench.py --audio reunion.m4a --out /tmp/comparacion \
        [--vocab "Northfield,Bauti"] [--reference referencia.txt] [--only assemblyai]
        [--spans local=spans.json]

Keys por variable de entorno: ASSEMBLYAI_API_KEY, DEEPINFRA_API_KEY, GROQ_API_KEY,
ELEVENLABS_API_KEY (la de PRUEBA) y OPENROUTER_API_KEY, que con una sola cuenta
cubre los modelos de OPENROUTER_MODELS. Un método sin su key se saltea y se avisa.
OpenRouter corta a los 60 s y varios motores separan voces solo en audios cortos:
pasarle tramos de hasta 10 minutos, como hace Echo.
`--spans nombre=archivo` suma un separador que corrió aparte (uno local):
[{"speaker": "a", "start": 0.0, "end": 1.2}, ...] en segundos, con el texto de Groq.

Los métodos corren a la vez. Deja <out>/<método>.md, resumen.md y respuestas.json.
El audio y la salida tienen lo que se dijo en la reunión: no van al repo.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import metrics  # noqa: E402
from people_merge import Span, assign_people, groq_words, openrouter_words  # noqa: E402

from echo_api.services.stt.base import SttWord  # noqa: E402
from echo_api.services.stt.elevenlabs import ElevenLabsProvider, group_words, parse  # noqa: E402

GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
NEMOTRON = "https://api.deepinfra.com/v1/inference/nvidia/Nemotron-3-Diarization"
ASSEMBLY = "https://api.assemblyai.com/v2"
SCRIBE = "https://api.elevenlabs.io/v1/speech-to-text"
OPENROUTER = "https://openrouter.ai/api/v1/audio/transcriptions"
PART_SECONDS = 600  # Groq: hasta 25 MB por pedido

# Los que dicen quién habló y tienen un servidor que no guarda el audio (31/12/2026).
OPENROUTER_MODELS = {
    "microsoft": "microsoft/mai-transcribe-2.5",
    "nvidia": "nvidia/nemotron-3.5-transcribe",
    "scribe-openrouter": "elevenlabs/scribe-v3",
}

# US$ por hora de audio, precios de lista del 24/12/2026.
COST = {"scribe": 0.20, "assemblyai": 0.23, "groq": 0.04, "nemotron": 0.036}
KEYTERMS_COST = 0.05  # el diccionario: lo mismo en Scribe y en AssemblyAI


@dataclass
class Audio:
    mp3: bytes
    parts: list[bytes]
    seconds: float


def load(path: str) -> Audio:
    """mp3 64 kbps mono 16 kHz (lo que Echo manda hoy), entero y en partes de 10 minutos."""
    def run(*extra: str) -> bytes:
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", *extra, "-i", path, "-ac", "1", "-ar", "16000",
               "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "-"]
        return subprocess.run(cmd, check=True, capture_output=True).stdout

    seconds = float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout)
    whole = run()
    if seconds <= PART_SECONDS:
        return Audio(whole, [whole], seconds)
    starts = range(0, int(seconds) + 1, PART_SECONDS)
    return Audio(whole, [run("-ss", str(start), "-t", str(PART_SECONDS)) for start in starts if start < seconds], seconds)


async def groq(client: httpx.AsyncClient, audio: Audio, vocabulary: list[str]) -> tuple[list[SttWord], list[dict]]:
    form: dict = {
        "model": "whisper-large-v3-turbo", "response_format": "verbose_json", "temperature": "0", "language": "es",
        "timestamp_granularities[]": ["word", "segment"],
    }
    if vocabulary:
        form["prompt"] = ", ".join(vocabulary[:80]) + "."

    async def one(part: bytes) -> dict:
        for wait in (15, 60, None):
            response = await client.post(
                GROQ, headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}, data=form,
                files={"file": ("parte.mp3", part, "audio/mpeg")},
            )
            if response.status_code != 429 or wait is None:
                break
            await asyncio.sleep(wait)
        response.raise_for_status()
        return response.json()

    bodies = await asyncio.gather(*(one(part) for part in audio.parts))
    words = [word for index, body in enumerate(bodies) for word in groq_words(body, index * PART_SECONDS * 1000)]
    return words, list(bodies)


async def nemotron(client: httpx.AsyncClient, audio: Audio) -> tuple[list[Span], dict]:
    response = await client.post(
        NEMOTRON, headers={"Authorization": f"bearer {os.environ['DEEPINFRA_API_KEY']}"},
        files={"audio": ("reunion.mp3", audio.mp3, "audio/mpeg")},
    )
    response.raise_for_status()
    body = response.json()
    spans = [
        Span(str(item["speaker"]), int(item["start"] * 1000), int(item["end"] * 1000))
        for item in body.get("speaker_segments") or []
    ]
    if not spans:
        raise RuntimeError("Nemotron no devolvió personas")
    return spans, body


async def assemblyai(client: httpx.AsyncClient, audio: Audio, vocabulary: list[str]) -> tuple[list[SttWord], dict]:
    headers = {"authorization": os.environ["ASSEMBLYAI_API_KEY"]}
    upload = await client.post(f"{ASSEMBLY}/upload", headers=headers, content=audio.mp3)
    upload.raise_for_status()
    request: dict = {
        "audio_url": upload.json()["upload_url"], "speech_models": ["assemblyai-stt-3-7"],
        "language_code": "es", "speaker_labels": True,
    }
    if vocabulary:
        request["keyterms_prompt"] = vocabulary
    created = await client.post(f"{ASSEMBLY}/transcript", headers=headers, json=request)
    if created.status_code >= 400:
        raise RuntimeError(created.text[:300])
    url = f"{ASSEMBLY}/transcript/{created.json()['id']}"
    try:
        while True:
            body = (await client.get(url, headers=headers)).raise_for_status().json()
            if body["status"] == "completed":
                break
            if body["status"] == "error":
                raise RuntimeError(body.get("error"))
            await asyncio.sleep(3)
    finally:
        await client.delete(url, headers=headers)  # no dejar la reunión guardada allá
    return [SttWord(w["text"], w["start"], w["end"], w.get("speaker")) for w in body.get("words") or []], body


async def scribe(client: httpx.AsyncClient, audio: Audio, vocabulary: list[str]) -> tuple[list[SttWord], dict]:
    form = ElevenLabsProvider("", detect_entities=False).form("es", vocabulary)
    response = await client.post(
        SCRIBE, headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]}, data=form,
        files={"file": ("reunion.mp3", audio.mp3, "audio/mpeg")},
    )
    if response.status_code >= 400:
        raise RuntimeError(f"{response.status_code}: {response.text[:300]}")
    body = response.json()
    return parse(body).words, body


async def openrouter(
    client: httpx.AsyncClient, audio: Audio, vocabulary: list[str], model: str
) -> tuple[list[SttWord], dict]:
    if audio.seconds > PART_SECONDS:
        raise RuntimeError("OpenRouter: pasar un tramo de hasta 10 minutos")
    request: dict = {
        "model": model, "language": "es", "response_format": "verbose_json", "diarize": True,
        "timestamp_granularities": ["word", "segment"],
        "input_audio": {"data": base64.b64encode(audio.mp3).decode(), "format": "mp3"},
        # Solo servidores que no guardan el audio ni entrenan con él.
        "provider": {"zdr": True, "data_collection": "deny"},
    }
    if vocabulary:
        request["keyterms"] = vocabulary
    response = await client.post(
        OPENROUTER, headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"}, json=request,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"{response.status_code}: {response.text[:300]}")
    body = response.json()
    words = openrouter_words(body)
    if not any(word.speaker for word in words):
        raise RuntimeError("no devolvió personas")
    return words, body


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--vocab", default="")
    parser.add_argument("--reference")
    parser.add_argument("--only", help="scribe, assemblyai, groq+nemotron, microsoft, nvidia, scribe-openrouter; separados por coma")
    parser.add_argument("--spans", action="append", default=[], metavar="NOMBRE=ARCHIVO")
    args = parser.parse_args()

    vocabulary = [term.strip() for term in args.vocab.split(",") if term.strip()]
    reference = metrics.parse_transcript(Path(args.reference).read_text(encoding="utf-8")) if args.reference else None
    audio = load(args.audio)
    hours = audio.seconds / 3600
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results: dict[str, tuple[list[SttWord], float, float]] = {}
    errors: dict[str, str] = {}
    raw: dict[str, object] = {}

    async with httpx.AsyncClient(timeout=1200) as client:
        async def timed(name: str, job) -> tuple | None:
            began = time.monotonic()
            try:
                value, raw[name] = await job
            except Exception as exc:  # noqa: BLE001 - un método caído no frena a los demás
                errors[name] = f"{type(exc).__name__}: {exc}"[:300]
                return None
            return value, time.monotonic() - began

        jobs = {}
        wanted = set(args.only.split(",")) if args.only else {"scribe", "assemblyai", "groq+nemotron", *OPENROUTER_MODELS}
        plan = {
            "scribe": ("ELEVENLABS_API_KEY", lambda: scribe(client, audio, vocabulary), "scribe"),
            "assemblyai": ("ASSEMBLYAI_API_KEY", lambda: assemblyai(client, audio, vocabulary), "assemblyai"),
            "nemotron": ("DEEPINFRA_API_KEY", lambda: nemotron(client, audio), "groq+nemotron"),
            "groq": ("GROQ_API_KEY", lambda: groq(client, audio, vocabulary), "groq+nemotron"),
        }
        for name, model in OPENROUTER_MODELS.items():
            plan[name] = ("OPENROUTER_API_KEY", lambda model=model: openrouter(client, audio, vocabulary, model), name)
        for name, (key, make, method) in plan.items():
            if method not in wanted and not (name == "groq" and args.spans):
                continue
            if os.environ.get(key):
                jobs[name] = timed(name, make())
            else:
                errors[name] = f"falta {key}"
        done = dict(zip(jobs, await asyncio.gather(*jobs.values()), strict=True))

    extra = KEYTERMS_COST if vocabulary else 0
    for name in ("scribe", "assemblyai"):
        if done.get(name):
            words, took = done[name]
            results[name] = (words, took, (COST[name] + extra) * hours)
    for name in OPENROUTER_MODELS:
        if done.get(name):
            words, took = done[name]
            results[name] = (words, took, float((raw[name].get("usage") or {}).get("cost") or 0))
    text = done.get("groq")
    if text and done.get("nemotron"):
        spans, took = done["nemotron"]
        results["groq+nemotron"] = (
            assign_people(text[0], spans), max(took, text[1]), (COST["groq"] + COST["nemotron"]) * hours,
        )
    for item in args.spans:
        name, _, file = item.partition("=")
        if not text:
            break
        spans = [Span(str(s["speaker"]), int(s["start"] * 1000), int(s["end"] * 1000)) for s in json.loads(Path(file).read_text())]
        results[f"groq+{name}"] = (assign_people(text[0], spans), text[1], COST["groq"] * hours)

    table = [
        f"Audio: {audio.seconds / 60:.1f} min", "",
        "| método | personas | palabras | turnos | tardó | US$ | texto mal (WER) | persona correcta (palabras) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, (words, took, cost) in results.items():
        turns = [metrics.Turn(s.speaker, s.start_ms, s.text, s.end_ms) for s in group_words(words)]
        lines = [f"[{t.start_ms // 60000:02d}:{t.start_ms // 1000 % 60:02d}] {t.speaker or 'Hablante'}: {t.text}" for t in turns]
        (out / f"{name}.md").write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        people = len({t.speaker for t in turns if t.speaker})
        wer = f"{metrics.wer(reference, turns)['wer']:.0%}" if reference else "—"
        right = f"{metrics.speakers(reference, turns)['word_speaker_acc']:.0%}" if reference else "—"
        table.append(f"| {name} | {people} | {len(words)} | {len(turns)} | {took:.0f} s | {cost:.4f} | {wer} | {right} |")
    table += [""] + [f"- {name}: NO corrió ({reason})" for name, reason in errors.items()]
    (out / "resumen.md").write_text("\n".join(table) + "\n", encoding="utf-8")
    (out / "respuestas.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    print("\n".join(table))


if __name__ == "__main__":
    asyncio.run(main())
