"""Pasada final por tramos de ~5 minutos, hecha mientras la reunión sigue.

Antes la pasada final mandaba la reunión entera a ElevenLabs al tocar
"Finalizar": en una de una hora eran ~50 s de espera con la familia enfrente
(medición del 26/10, docs en la memoria del proyecto). Ahora:

- Mientras se graba, cada vez que se juntan ~5 minutos nuevos de audio de
  trabajo, ese tramo se transcribe y el resultado queda en disco
  (`<reunión>.chunks/<n>.json`). Ver `prepass_loop`.
- Al finalizar solo falta la cola: lo grabado después del último tramo, hasta
  6 minutos. Scribe tarda en proporción al audio (~1,8 s + 3,7 s por minuto:
  la cola entera eran hasta 15 s de espera con la familia enfrente), así que
  la cola se manda en pedazos de ~90 s a la vez y cada pedazo lleva adelante
  unos segundos de cada persona del tramo anterior: con eso Scribe mismo dice
  quién es quién y la cola sale con las mismas personas que ese tramo, sin
  comparar voces. Ver `split_tail`.
- Los tramos que no estén (una reunión importada, una que se paga con
  créditos, el servidor se reinició) se hacen al finalizar, de a varios a la
  vez.
- Cada tramo se corta en el momento más callado de los últimos 30 s antes de
  los 5 minutos, así no se parte ninguna palabra y no hace falta repetir audio:
  ElevenLabs cobra exactamente lo que duró la reunión.
- ElevenLabs numera a las personas de nuevo en cada tramo. Quién es quién se
  sabe por la voz: de cada persona de cada tramo se saca una huella (hasta
  15 s de sus turnos limpios, en la CPU de Echo, sin terceros) y se compara
  con todas las personas que ya aparecieron en la reunión. Ver `link_voices`.

Hasta el 28/10 las personas se unían por las palabras de 40 s repetidos entre
tramos: quien no hablaba justo ahí quedaba como persona nueva para siempre, y
una reunión de 2 horas con 4 participantes salió con 21 personas. Ese método
queda solo de respaldo, si el modelo de voz no está (`mode == "overlap"`).

Si algo de esto falla, quien llama vuelve a la pasada de siempre (la reunión
entera de una vez).
"""
import asyncio
import json
import logging
import shutil
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import numpy as np

from . import voiceprint
from .recording import pcm_path, recordings_dir
from .stt.base import SttEntity, SttResult, SttSegment, SttWord, pcm16_to_wav
from .stt.elevenlabs import group_words

log = logging.getLogger("echo.final_chunks")

CHUNK_MS = 5 * 60 * 1000
# El corte se busca en los últimos 30 s antes de los 5 minutos: el momento
# más callado (400 ms de menor energía), para no partir una palabra.
CUT_SEARCH_MS = 30 * 1000
QUIET_WINDOW_MS = 400
# Al finalizar, un resto de hasta 1 minuto más va con el último tramo en vez
# de quedar como un tramo de segundos (personas con una sola frase).
TAIL_SLACK_MS = 60 * 1000
# Solo en el modo de respaldo (sin modelo de voz): tramos fijos de 5 minutos
# con 40 s del anterior, para unir a las personas por las palabras.
OVERLAP_MS = 40 * 1000
BYTES_PER_MS = 32  # PCM16 mono 16 kHz
SAMPLE_RATE = 16000
# Tramos en paralelo al finalizar (y entre todas las reuniones en el en vivo).
MAX_PARALLEL = 4
# Palabras iguales en los dos tramos a menos de esto se consideran la misma.
MATCH_MS = 600
MIN_VOTES = 3
CACHE_VERSION = 2

# ── Unir por la voz ──────────────────────────────────────────────
# Cuánto de cada persona en cada tramo: más no mejora y cuesta CPU (~40 ms
# por segundo de audio; el servidor tiene 2 vCPU).
VOICE_MS = 15000
# El tramo que se hace al tocar "Finalizar" está en la espera: ahí, 8 s.
VOICE_MS_FINAL = 8000
# Con menos que esto no se saca huella: ni con las frases cortas alcanza.
VOICE_MIN_MS = 800
# Si los turnos limpios de 1 s o más no llegan a esto, se suman los más cortos
# ("sí, claro", "no, para nada"): quien solo contesta también tiene voz.
VOICE_ENOUGH_MS = 8000
VOICE_SHORT_TURN_MS = 400
# Una huella con menos audio que esto es "floja": sirve para decidir a cuál de
# las personas de la reunión se parece, no para decir que hay una persona más.
VOICE_SOLID_MS = 4000
# Las huellas se comparan sin lo que tienen en común las personas de la
# reunión (la sala, el micrófono): crudas, dos personas distintas de una misma
# reunión dan 0,81 de mediana y la misma 0,96. Lo común es el promedio de las
# PERSONAS (una vez cada una), no de las huellas: hasta el 19/11 era el de las
# huellas, y si alguien hablaba en más tramos que el resto (o solo), el
# promedio era casi su voz, sus huellas "centradas" quedaban en puro ruido y
# cada tramo suyo salía como una persona nueva: 14 minutos de una sola voz
# daban 4 personas (bench/stitch_sim.py, 19/11).
# Una huella firme es alguien nuevo si se parece así de poco al resto de la
# persona que le tocó. Entre −0,2 y 0 da lo mismo en el banco (30 casos: la
# reunión real del 18/11 recortada de 8 maneras y 7 con 3-4 voces) y más alto
# empieza a sobrar gente; más bajo que 0, alguien que llega cuando otro dejó
# de hablar (da cerca de −0,1) queda mezclado con él, que es peor.
NEW_CENTERED = 0.0
# Dos personas que nunca coincidieron en un tramo y se parecen así son la
# misma (entre 0,2 y 0,6 da lo mismo en el banco).
MERGE_CENTERED = 0.40
# Con una sola persona (o dos que nunca coincidieron en un tramo) no hay con
# qué comparar dentro de la reunión: ahí se resta solo lo común del modelo
# (services/voiceprint_mean.py). En la reunión real del 18/11, así una huella
# contra el resto de su persona da 0,93 de mediana (mínimo 0,81) y contra la
# otra 0,70 (hasta 0,86). Ante la duda es la misma: que sobre gente era el
# problema, y dos que nunca hablan en los mismos 5 minutos es raro.
NEW_ALONE = 0.70
MERGE_ALONE = 0.85
# Dos personas con la voz así de parecida se revisan por lo que dice cada una
# (services/speaker_content.py).
SIMILAR_CENTERED = -0.10
SIMILAR_ALONE = 0.85
ITERATIONS = 20
# El relevo: una persona deja de hablar para siempre y en menos de esto
# aparece otra que no había hablado. Medido el 4/12 con las reuniones de
# producción desde el 16/11: 10 relevos así en 45 reuniones, casi siempre en
# un corte (de tramo, de un pedazo de la cola o del tramo adelantado de 75 s),
# y leyendo lo que dicen, en 6 la nueva sigue la frase o el tema de la
# anterior: es la misma persona con otra etiqueta. Por eso el relevo solo no
# alcanza (en 2 eran dos personas distintas): además la voz de la nueva tiene
# que parecerse más a la de quien dejó de hablar que a la de cualquier otra.
HANDOFF_MS = 5000
HANDOFF_OVERLAP_MS = 500

# ── La cola, al tocar "Finalizar" ────────────────────────────────
# Cuánto tarda Scribe según el audio (scribe_v3, 19/11, bench/finish_bench.py):
# 1 min 4,0 s · 2 min 6,5 s · 5 min 12,8 s. De ahí los pedazos de 90 s.
SCRIBE_BASE_SECONDS = 1.8
SCRIBE_SECONDS_PER_MINUTE = 3.75
PIECE_MS = 90 * 1000
# El corte entre dos pedazos se busca hasta 10 s antes o después, en el silencio.
PIECE_SEARCH_MS = 10 * 1000
# Sin ningún tramo hecho, una reunión de hasta 2 minutos va de una sola vez.
SINGLE_MS = 2 * 60 * 1000
# El primer tramo se adelanta: a los 75 s (corte en el silencio de los 15 s
# anteriores) ya hay uno hecho, con las personas que la cola va a necesitar.
EARLY_MS = 75 * 1000
EARLY_SEARCH_MS = 15 * 1000
# Más que esto sin transcribir (importada, con créditos): tramos de 5 minutos
# como siempre; no es la cola de una reunión que se venía transcribiendo.
SPLIT_MAX_MS = 11 * 60 * 1000
MIN_TAIL_MS = 500
# La muestra de cada persona del tramo anterior que va delante de cada pedazo.
ANCHOR_MS = 5000
ANCHOR_MIN_MS = 1500  # una muestra de menos de 1,5 s no le alcanza a Scribe para reconocer la voz
ANCHOR_PEOPLE = 6
ANCHOR_GAP_MS = 500
# Pedazos de la cola a la vez (aparte de los tramos del en vivo: quien tocó
# "Finalizar" no espera detrás de un tramo de otra reunión). Cuatro es lo
# que se probó contra ElevenLabs sin que frene ninguno; una cola de 6 minutos
# son cuatro pedazos.
FINISH_PARALLEL = 4
# Un tramo que el en vivo ya está transcribiendo al finalizar se espera si le
# falta esto o menos; si no, se corta y ese audio va con la cola.
WAIT_IN_FLIGHT_SECONDS = 4.0

_semaphore = asyncio.Semaphore(MAX_PARALLEL)
_finish_semaphore = asyncio.Semaphore(FINISH_PARALLEL)
_voice_semaphore = asyncio.Semaphore(1)
# Reunión → (tarea, cuándo arrancó, ms de audio) del tramo que el en vivo está transcribiendo.
_in_flight: dict[uuid.UUID, tuple[asyncio.Task, float, int]] = {}


def scribe_seconds(audio_ms: int) -> float:
    """Cuánto tarda Scribe con `audio_ms` de audio (estimado)."""
    return SCRIBE_BASE_SECONDS + SCRIBE_SECONDS_PER_MINUTE * audio_ms / 60000


def chunks_dir(meeting_id: uuid.UUID) -> Path:
    return recordings_dir() / f"{meeting_id}.chunks"


# ── Dónde se corta ───────────────────────────────────────────────


def _read_pcm(path: Path, start_ms: int, end_ms: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(start_ms * BYTES_PER_MS)
        return handle.read((end_ms - start_ms) * BYTES_PER_MS)


def quiet_point(pcm: bytes, offset_ms: int) -> int:
    """El centro de los 400 ms más callados de `pcm` (que empieza en `offset_ms`)."""
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
    frame = SAMPLE_RATE // 50  # 20 ms
    frames = len(samples) // frame
    width = QUIET_WINDOW_MS // 20
    if frames <= width:
        return offset_ms + len(samples) * 1000 // SAMPLE_RATE
    energy = (samples[: frames * frame].reshape(frames, frame) ** 2).mean(axis=1)
    windows = np.convolve(energy, np.ones(width), mode="valid")
    # Entre momentos igual de callados, el más cercano a los 5 minutos.
    best = int(len(windows) - 1 - np.argmin(windows[::-1]))
    return offset_ms + (best + width // 2) * 20


def _plan_path(meeting_id: uuid.UUID) -> Path:
    return chunks_dir(meeting_id) / "plan.json"


def load_plan(meeting_id: uuid.UUID) -> dict:
    """{"mode": "voice" | "overlap", "cuts": [ms...]}: dónde termina cada tramo."""
    try:
        plan = json.loads(_plan_path(meeting_id).read_text(encoding="utf-8"))
        if plan.get("version") == CACHE_VERSION:
            return plan
    except (OSError, ValueError):
        pass
    return {"version": CACHE_VERSION, "mode": "voice" if voiceprint.available() else "overlap", "cuts": []}


def _save_plan(meeting_id: uuid.UUID, plan: dict) -> None:
    folder = chunks_dir(meeting_id)
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / "plan.json.tmp"
    temp.write_text(json.dumps(plan), encoding="utf-8")
    temp.replace(_plan_path(meeting_id))


def extend_plan(meeting_id: uuid.UUID, path: Path, recorded_ms: int, final: bool, early: bool = False) -> dict:
    """Agrega los cortes que ya se pueden decidir con `recorded_ms` de audio.

    Mientras se graba, un corte apenas hay 5 minutos nuevos. Al finalizar, el
    resto se corta igual pero el último tramo puede tener hasta 6 minutos.

    `early` (mientras se graba, con personas): el primer tramo se adelanta a
    los ~75 s, para que una reunión corta no llegue a "Finalizar" sin nada
    hecho. Es provisorio (`plan["early"]`): cuando se juntan los primeros 5
    minutos, `plan["grow_to"]` dice hasta dónde crece (`grow_first`) y los
    tramos quedan como siempre: 0-5, 5-10...
    """
    plan = load_plan(meeting_id)
    cuts: list[int] = plan["cuts"]
    changed = False
    if early and not final and not cuts and plan["mode"] == "voice" and EARLY_MS <= recorded_ms < CHUNK_MS:
        search = EARLY_MS - EARLY_SEARCH_MS
        cuts.append(quiet_point(_read_pcm(path, search, EARLY_MS), search))
        plan["early"] = True
        changed = True
    if plan.get("early"):
        # El primer tramo de verdad todavía no está: su corte se decide igual
        # que siempre, pero queda aparte hasta que el provisorio crezca.
        if not final and "grow_to" not in plan and recorded_ms >= CHUNK_MS:
            search = CHUNK_MS - CUT_SEARCH_MS
            plan["grow_to"] = quiet_point(_read_pcm(path, search, CHUNK_MS), search)
            changed = True
        if not final:
            if changed:
                _save_plan(meeting_id, plan)
            return plan
    while True:
        start = cuts[-1] if cuts else 0
        remaining = recorded_ms - start
        if remaining < CHUNK_MS or (final and remaining <= CHUNK_MS + TAIL_SLACK_MS):
            break
        target = start + CHUNK_MS
        if plan["mode"] == "overlap":
            cut = target
        else:
            search = target - CUT_SEARCH_MS
            cut = quiet_point(_read_pcm(path, search, target), search)
        cuts.append(cut)
        changed = True
    if changed:
        _save_plan(meeting_id, plan)
    return plan


def spans(plan: dict, total_ms: int) -> list[tuple[int, int]]:
    """(inicio, fin) de cada tramo. En el respaldo, con 40 s del anterior."""
    ends = [cut for cut in plan["cuts"] if cut < total_ms] + [total_ms]
    out = []
    for index, end in enumerate(ends):
        start = ends[index - 1] if index else 0
        if plan["mode"] == "overlap" and index:
            start = max(0, start - OVERLAP_MS)
        out.append((start, end))
    return out


@dataclass
class Chunk:
    index: int
    start_ms: int
    end_ms: int
    provider: str  # elevenlabs | groq
    language: str | None
    words: list[SttWord]  # elevenlabs: palabra por palabra, con persona
    segments: list[SttSegment]  # groq: frases sin persona
    entities: list[SttEntity]
    # Etiqueta de ElevenLabs en este tramo → {"vector": huella, "ms": audio usado}.
    voices: dict[str, dict] = field(default_factory=dict)


def _key(text: str) -> str:
    return "".join(char for char in text.lower() if char.isalnum())


def _load(path: Path) -> Chunk | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != CACHE_VERSION:
        return None
    return Chunk(
        index=data["index"], start_ms=data["start_ms"], end_ms=data["end_ms"], provider=data["provider"],
        language=data.get("language"),
        words=[SttWord(**word) for word in data.get("words") or []],
        segments=[SttSegment(**segment) for segment in data.get("segments") or []],
        entities=[SttEntity(**entity) for entity in data.get("entities") or []],
        voices=data.get("voices") or {},
    )


def _save(meeting_id: uuid.UUID, chunk: Chunk) -> None:
    folder = chunks_dir(meeting_id)
    folder.mkdir(parents=True, exist_ok=True)
    data = {"version": CACHE_VERSION, **asdict(chunk)}
    temp = folder / f"{chunk.index}.json.tmp"
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(folder / f"{chunk.index}.json")


def cached(
    meeting_id: uuid.UUID, index: int, start_ms: int, end_ms: int, provider: str, language: str | None
) -> Chunk | None:
    chunk = _load(chunks_dir(meeting_id) / f"{index}.json")
    if (
        chunk
        and chunk.start_ms == start_ms
        and chunk.end_ms == end_ms
        and chunk.provider == provider
        and chunk.language == language
    ):
        return chunk
    return None


def discard(meeting_id: uuid.UUID) -> None:
    shutil.rmtree(chunks_dir(meeting_id), ignore_errors=True)


async def _mp3(pcm: bytes) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
        "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate(pcm)
    if process.returncode != 0 or not out:
        raise RuntimeError((err or b"").decode(errors="ignore")[-300:] or "ffmpeg falló")
    return out


# ── La huella de cada persona del tramo ──────────────────────────


def chunk_voices(pcm: bytes, words: list[SttWord], limit_ms: int = VOICE_MS) -> dict[str, dict]:
    """Una huella por persona del tramo, con sus turnos limpios más largos.

    `words` con tiempos relativos al tramo. Turnos de al menos 1 s que no se
    pisan con otra persona; los más largos primero (menos ruido de cambios de
    turno), hasta `limit_ms`. Si con esos no hay ni 8 s, también los cortos
    (desde 0,4 s): quien en un tramo solo dice "sí", "claro" quedaba sin
    huella y pasaba a ser una persona aparte en cada tramo. Una sola huella
    por persona por tramo.
    """
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
    turns = [(segment.speaker, segment.start_ms, segment.end_ms) for segment in group_words(words)]
    clean = voiceprint.clean_turns(turns, VOICE_SHORT_TURN_MS)
    voices: dict[str, dict] = {}
    for who in dict.fromkeys(w for w, _, _ in clean):
        mine = sorted(((s, e) for w, s, e in clean if w == who), key=lambda span: span[0] - span[1])
        long = [(s, e) for s, e in mine if e - s >= voiceprint.MIN_TURN_MS]
        if sum(e - s for s, e in long) >= VOICE_ENOUGH_MS:
            mine = long
        pieces, taken = [], 0
        for start, end in mine:
            if taken >= limit_ms:
                break
            end = min(end, start + limit_ms - taken)
            piece = samples[start * SAMPLE_RATE // 1000:end * SAMPLE_RATE // 1000]
            if len(piece):
                pieces.append(piece)
                taken += end - start
        if taken < VOICE_MIN_MS:
            continue
        vector = voiceprint.embed(np.concatenate(pieces))
        if vector is not None:
            voices[who] = {"vector": [round(float(x), 5) for x in vector], "ms": taken}
    return voices


async def transcribe(
    meeting_id: uuid.UUID,
    path: Path,
    index: int,
    span: tuple[int, int],
    provider: str,
    engine,
    language: str | None,
    vocabulary: list[str],
    with_voices: bool = False,
    voice_ms: int = VOICE_MS,
    semaphore: asyncio.Semaphore | None = None,
) -> Chunk:
    """Transcribe un tramo y lo guarda. `engine`: el proveedor de STT ya armado."""
    start, end = span
    async with semaphore or _semaphore:
        pcm = _read_pcm(path, start, end)
        began = time.monotonic()
        if provider == "elevenlabs":
            result: SttResult = await engine.transcribe_file(
                await _mp3(pcm), f"tramo-{index}-{start}-{end}.mp3", language, vocabulary
            )
        else:
            result = await engine.transcribe_file(pcm16_to_wav(pcm, SAMPLE_RATE), f"tramo-{index}.wav", language, vocabulary)
        log.info("tramo %s de %s (%d-%d s): %.1f s", index, meeting_id, start // 1000, end // 1000, time.monotonic() - began)
    voices: dict[str, dict] = {}
    if with_voices and provider == "elevenlabs" and result.words:
        began = time.monotonic()
        async with _voice_semaphore:  # de a una: el extractor usa un solo hilo y el servidor tiene 2
            voices = await asyncio.to_thread(chunk_voices, pcm, result.words, voice_ms)
        log.info("huellas del tramo %s de %s: %d en %.1f s", index, meeting_id, len(voices), time.monotonic() - began)
    chunk = Chunk(
        index=index, start_ms=start, end_ms=end, provider=provider, language=language,
        words=[replace(word, start_ms=word.start_ms + start, end_ms=word.end_ms + start) for word in result.words],
        segments=[
            replace(segment, start_ms=segment.start_ms + start, end_ms=min(segment.end_ms + start, end))
            for segment in result.segments
        ] if provider != "elevenlabs" else [],
        entities=list(result.entities),
        voices=voices,
    )
    _save(meeting_id, chunk)
    return chunk


async def all_chunks(
    meeting_id: uuid.UUID, path: Path, total_ms: int, provider: str, engine, language: str | None, vocabulary: list[str]
) -> tuple[list[Chunk], str]:
    """Todos los tramos de la reunión (los guardados en el en vivo y el resto, ahora en paralelo) y el modo."""
    if provider == "elevenlabs" and load_plan(meeting_id)["mode"] == "voice":
        await _settle_in_flight(meeting_id)
        try:
            chunks = await _with_split_tail(meeting_id, path, total_ms, engine, language, vocabulary)
        except Exception as exc:  # noqa: BLE001 - respaldo: la cola entera, como antes
            log.warning("la cola en pedazos falló en %s, va entera: %s", meeting_id, exc)
            chunks = None
        if chunks is not None:
            return chunks, "voice"
    plan = extend_plan(meeting_id, path, total_ms, final=True)
    with_voices = plan["mode"] == "voice"
    chunks: dict[int, Chunk] = {}
    missing = []
    for index, span in enumerate(spans(plan, total_ms)):
        hit = cached(meeting_id, index, *span, provider, language)
        if hit and (hit.voices or not with_voices or provider != "elevenlabs" or not hit.words):
            chunks[index] = hit
        else:
            missing.append((index, span))
    log.info("pasada por tramos de %s: %d listos, %d por hacer", meeting_id, len(chunks), len(missing))
    results = await asyncio.gather(
        *(
            transcribe(meeting_id, path, index, span, provider, engine, language, vocabulary, with_voices, VOICE_MS_FINAL)
            for index, span in missing
        )
    )
    for chunk in results:
        chunks[chunk.index] = chunk
    return [chunks[index] for index in sorted(chunks)], plan["mode"]


# ── La cola en pedazos ───────────────────────────────────────────


async def _settle_in_flight(meeting_id: uuid.UUID) -> None:
    """El tramo de esta reunión que el en vivo está transcribiendo justo ahora.

    Si le falta poco se espera (queda guardado y la cola es más corta). Si
    recién arrancó, se corta: esperarlo son hasta 13 s, y ese audio va con la
    cola, en pedazos.
    """
    entry = _in_flight.get(meeting_id)
    if entry is None:
        return
    task, began, audio_ms = entry
    if task.done():
        return
    remaining = scribe_seconds(audio_ms) - (time.monotonic() - began)
    if remaining <= WAIT_IN_FLIGHT_SECONDS:
        await asyncio.wait({task}, timeout=max(remaining, 0) + 2)
    if not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=1)
        log.info("tramo en curso de %s cortado al finalizar (le faltaban %.0f s)", meeting_id, remaining)


def piece_spans(path: Path, start: int, end: int) -> list[tuple[int, int]]:
    """[start, end) en pedazos parejos de hasta ~90 s, cortados en el silencio."""
    count = max(1, -(-(end - start) // PIECE_MS))
    bounds = [start]
    for number in range(1, count):
        target = start + (end - start) * number // count
        low = max(bounds[-1] + 1000, target - PIECE_SEARCH_MS)
        high = min(end - 1000, target + PIECE_SEARCH_MS)
        if high <= low:
            continue
        bounds.append(quiet_point(_read_pcm(path, low, high), low))
    return list(zip(bounds, bounds[1:] + [end], strict=True))


def anchors(path: Path, chunk: Chunk) -> list[tuple[str, bytes]]:
    """De cada persona del tramo, unos segundos de su turno limpio más largo.

    Van delante de cada pedazo de la cola: Scribe los oye, les pone una
    etiqueta, y lo que siga con esa etiqueta es esa persona. Las que más
    hablaron primero; como mucho `ANCHOR_PEOPLE`.
    """
    turns = [(segment.speaker, segment.start_ms, segment.end_ms) for segment in group_words(chunk.words)]
    clean = voiceprint.clean_turns(turns)
    spoken: Counter = Counter()
    for who, start, end in turns:
        if who:
            spoken[who] += end - start
    out = []
    for who, _ in spoken.most_common():
        mine = [(start, end) for person, start, end in clean if person == who]
        if not mine:
            continue
        start, end = max(mine, key=lambda span: span[1] - span[0])
        if end - start < ANCHOR_MIN_MS:
            continue
        out.append((who, _read_pcm(path, max(chunk.start_ms, start - 100), min(end + 100, start + ANCHOR_MS))))
        if len(out) >= ANCHOR_PEOPLE:
            break
    return out


async def _anchored(
    path: Path, span: tuple[int, int], samples: list[tuple[str, bytes]], engine, language: str | None,
    vocabulary: list[str], waiting: bool = True,
) -> tuple[list[SttWord], list[SttEntity], dict[str, str]]:
    """Un pedazo de la cola con las muestras adelante.

    Devuelve sus palabras (con los tiempos de la reunión y la etiqueta que les
    puso Scribe), las entidades y etiqueta de Scribe → persona del tramo anterior.
    `waiting`: hay alguien esperando (se tocó "Finalizar").
    """
    start, end = span
    gap = bytes(ANCHOR_GAP_MS * BYTES_PER_MS)
    prefix = b""
    marks: list[tuple[str, int, int]] = []
    for label, audio in samples:
        begin = len(prefix) // BYTES_PER_MS
        prefix += audio + gap
        marks.append((label, begin, len(prefix) // BYTES_PER_MS - ANCHOR_GAP_MS // 2))
    prefix_ms = len(prefix) // BYTES_PER_MS
    pcm = prefix + _read_pcm(path, start, end)
    async with _finish_semaphore if waiting else _semaphore:
        began = time.monotonic()
        name = f"cola-{prefix_ms}-{start}-{end}"
        if waiting:
            # En PCM, como está: son ~3 MB por pedazo y se ahorra el mp3 (con
            # cuatro ffmpeg a la vez, ~1 s cada uno en las 2 vCPU del servidor).
            result: SttResult = await engine.transcribe_file(pcm, f"{name}.pcm", language, vocabulary)
        else:
            result = await engine.transcribe_file(await _mp3(pcm), f"{name}.mp3", language, vocabulary)
        log.info("pedazo con muestras (%d-%d s): %.1f s", start // 1000, end // 1000, time.monotonic() - began)
    # Cuánto de cada muestra quedó con cada etiqueta de Scribe.
    votes: Counter = Counter()
    words: list[SttWord] = []
    for word in result.words:
        middle = (word.start_ms + word.end_ms) // 2
        if middle >= prefix_ms - ANCHOR_GAP_MS // 2:
            words.append(replace(
                word, start_ms=max(word.start_ms - prefix_ms, 0) + start, end_ms=max(word.end_ms - prefix_ms, 0) + start
            ))
            continue
        for label, begin, finish in marks:
            if word.speaker and begin <= middle < finish:
                votes[(word.speaker, label)] += max(word.end_ms - word.start_ms, 1)
    # De a una: cada muestra a la etiqueta que más se la quedó, y ninguna
    # etiqueta para dos personas.
    known: dict[str, str] = {}
    for (raw, label), _ in votes.most_common():
        if raw not in known and label not in known.values():
            known[raw] = label
    return words, list(result.entities), known


async def split_tail(
    path: Path, previous: Chunk, span: tuple[int, int], samples: list[tuple[str, bytes]], engine,
    language: str | None, vocabulary: list[str], waiting: bool = True,
) -> Chunk:
    """El tramo anterior con la cola agregada: un solo tramo, con las mismas personas.

    Alguien que no hablaba en el tramo anterior (llegó en los últimos minutos)
    no tiene muestra: es una persona nueva del tramo, y entre pedazos se la
    reconoce por la voz.

    `waiting=False` (mientras se graba, `grow_first`): de una sola vez, que
    nadie espera y cada pedazo paga sus muestras.
    """
    pieces = piece_spans(path, *span) if waiting else [span]
    began = time.monotonic()
    results = await asyncio.gather(
        *(_anchored(path, piece, samples, engine, language, vocabulary, waiting) for piece in pieces)
    )
    log.info(
        "cola (%d-%d s) en %d pedazos con %d muestras: %.1f s",
        span[0] // 1000, span[1] // 1000, len(pieces), len(samples), time.monotonic() - began,
    )
    words = list(previous.words)
    found = list(previous.entities)
    fresh: list[dict] = []
    for piece, (piece_words, piece_entities, known) in zip(pieces, results, strict=True):
        unknown = [label for label in _order(piece_words) if label not in known]
        if unknown:
            known = {**known, **await _fresh_people(path, piece, piece_words, unknown, fresh)}
        words += [replace(word, speaker=known.get(word.speaker) if word.speaker else None) for word in piece_words]
        found += piece_entities
    # Quien en el tramo anterior dijo tan poco que no hay muestra ("claro, qué
    # bueno") y la única persona nueva de la cola: la misma. Si no, una
    # reunión corta de dos personas salía con tres.
    sampled = {label for label, _ in samples}
    orphans = {label for label in _order(previous.words) if label not in sampled}
    if orphans and len(fresh) == 1:
        words = [replace(word, speaker=fresh[0]["label"]) if word.speaker in orphans else word for word in words]
    voices = dict(previous.voices)
    for person in fresh:
        if person["vector"] is not None:
            voices[person["label"]] = {"vector": [round(float(x), 5) for x in person["vector"]], "ms": person["ms"]}
    return replace(previous, end_ms=span[1], words=words, entities=found, voices=voices)


async def _fresh_people(
    path: Path, piece: tuple[int, int], words: list[SttWord], unknown: list[str], fresh: list[dict]
) -> dict[str, str]:
    """Etiquetas de un pedazo sin muestra → persona nueva de la cola (la misma entre pedazos, por la voz)."""
    relative = [replace(word, start_ms=word.start_ms - piece[0], end_ms=word.end_ms - piece[0]) for word in words]
    async with _voice_semaphore:
        prints = await asyncio.to_thread(chunk_voices, _read_pcm(path, *piece), relative, VOICE_MS_FINAL)
    out: dict[str, str] = {}
    free = list(fresh)
    for label in unknown:
        mine = prints.get(label)
        vector = _unit(np.asarray(mine["vector"], dtype=np.float64)) if mine else None
        match = None
        if vector is not None:
            # Sin lo común del modelo: crudas, dos voces de la misma sala
            # siempre superaban el umbral y se mezclaban.
            mine_part = voiceprint.speaker_part(vector)
            scored = [
                (float(mine_part @ voiceprint.speaker_part(person["vector"])), n)
                for n, person in enumerate(free)
                if person["vector"] is not None
            ]
            if scored and max(scored)[0] >= NEW_ALONE:
                match = free.pop(max(scored)[1])
        elif len(unknown) == 1 and len(free) == 1:
            match = free.pop()  # una sola persona nueva y sin voz para comparar: la misma
        if match is None:
            match = {"label": f"cola_{len(fresh) + 1}", "vector": vector, "ms": mine["ms"] if mine else 0}
            fresh.append(match)
        out[label] = match["label"]
    return out


async def _with_split_tail(
    meeting_id: uuid.UUID, path: Path, total_ms: int, engine, language: str | None, vocabulary: list[str]
) -> list[Chunk] | None:
    """Los tramos del en vivo + la cola en pedazos. None = no aplica (va como siempre)."""
    plan = load_plan(meeting_id)
    done: list[Chunk] = []
    for index, span in enumerate(spans(plan, total_ms)[:-1]):
        hit = cached(meeting_id, index, *span, "elevenlabs", language)
        if hit is None or (hit.words and not hit.voices):
            break
        done.append(hit)
    start = done[-1].end_ms if done else 0
    if total_ms - start > SPLIT_MAX_MS:
        return None
    if not done:
        if total_ms <= SINGLE_MS:
            return None
        # Reunión corta, sin ningún tramo todavía: el primer pedazo solo, y el
        # resto a la vez con las personas de ese.
        first = piece_spans(path, 0, total_ms)[0]
        done = [await transcribe(
            meeting_id, path, 0, first, "elevenlabs", engine, language, vocabulary, True, VOICE_MS_FINAL,
            _finish_semaphore,
        )]
        start = first[1]
    log.info("pasada por tramos de %s: %d listos, cola de %d s", meeting_id, len(done), (total_ms - start) // 1000)
    if total_ms - start < MIN_TAIL_MS:
        return done
    samples = anchors(path, done[-1])
    if not samples:
        return None
    return done[:-1] + [await split_tail(path, done[-1], (start, total_ms), samples, engine, language, vocabulary)]


async def grow_first(meeting_id: uuid.UUID, path: Path, engine, language: str | None, vocabulary: list[str]) -> None:
    """El primer tramo provisorio (0-75 s) crece hasta su corte de los 5 minutos.

    Lo que sigue al provisorio va en un solo pedido con las muestras de sus
    personas adelante, así que el tramo 0 queda como siempre (0-5 min, cada
    persona con una sola etiqueta) sin pagar dos veces los primeros 75 s. Si
    el provisorio no sirve de muestra (nadie habló 2 s seguidos), el tramo se
    hace entero, como siempre (y esos 75 s se pagan dos veces).
    """
    plan = load_plan(meeting_id)
    upto = plan.get("grow_to")
    if not plan.get("early") or not upto:
        return
    early = cached(meeting_id, 0, 0, plan["cuts"][0], "elevenlabs", language)
    samples = anchors(path, early) if early is not None and early.voices else []
    # Solo si hay muestra de todos los que hablaron: alguien que en los
    # primeros 75 s dijo apenas "claro" quedaría como otra persona.
    if samples and {label for label, _ in samples} >= set(_order(early.words)):
        chunk = await split_tail(path, early, (early.end_ms, upto), samples, engine, language, vocabulary, waiting=False)
        async with _voice_semaphore:
            voices = await asyncio.to_thread(chunk_voices, _read_pcm(path, 0, upto), chunk.words, VOICE_MS)
        _save(meeting_id, replace(chunk, voices=voices))
    else:
        await transcribe(meeting_id, path, 0, (0, upto), "elevenlabs", engine, language, vocabulary, True)
    plan = load_plan(meeting_id)
    plan["cuts"] = [upto] + plan["cuts"][1:]
    plan.pop("early", None)
    plan.pop("grow_to", None)
    _save_plan(meeting_id, plan)


# ── Unir los tramos por la voz ───────────────────────────────────


def _order(words: list[SttWord]) -> list[str]:
    return list(dict.fromkeys(word.speaker for word in words if word.speaker))


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / (np.linalg.norm(vectors, axis=-1, keepdims=True) + 1e-9)


def _centroid(vectors: np.ndarray, weights: np.ndarray, members: list[int]) -> np.ndarray:
    return _unit((vectors[members] * weights[members, None]).sum(axis=0))


def _speaker_parts(raw: np.ndarray, weights: np.ndarray, groups: list[list[int]]) -> np.ndarray:
    """Las huellas sin lo que tienen en común las personas de la reunión.

    Lo común es el promedio de las personas (`groups`), cada una una vez: no
    depende de quién habló en más tramos. Con una sola persona no hay con
    quién comparar y se resta solo lo común del modelo.
    """
    people = [group for group in groups if group]
    if len(people) >= 2:
        common = np.mean([_centroid(raw, weights, group) for group in people], axis=0)
    else:
        common = voiceprint.global_mean()
    return _unit(raw - common)


def _settle(raw: np.ndarray, weights: np.ndarray, by_chunk: dict[int, list[int]], groups: list[list[int]]) -> list[list[int]]:
    """Asignar / recalcular hasta que no cambia. Cada tramo va entero, como una
    permutación (algoritmo húngaro): nunca dos personas del mismo tramo a la misma."""
    for _ in range(ITERATIONS):
        vectors = _speaker_parts(raw, weights, groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        assigned: list[list[int]] = [[] for _ in groups]
        for members in by_chunk.values():
            cost = [[-float(vectors[i] @ centroid) for centroid in centroids] for i in members]
            for i, person in zip(members, voiceprint._hungarian(cost), strict=True):
                assigned[person].append(i)
        assigned = [sorted(group) for group in assigned if group]
        if assigned == groups:
            break
        groups = assigned
    return groups


def _misfit(raw: np.ndarray, weights: np.ndarray, groups: list[list[int]]) -> int | None:
    """La huella que menos se parece al resto de la persona que le tocó, si es
    tan distinta que tiene que ser alguien más (sin contarse a sí misma)."""
    vectors = _speaker_parts(raw, weights, groups)
    below = NEW_CENTERED if len(groups) >= 2 else NEW_ALONE
    worst, lowest = None, below
    for group in groups:
        for i in group:
            others = [j for j in group if j != i]
            if others:
                score = float(vectors[i] @ _centroid(vectors, weights, others))
                if score < lowest:
                    worst, lowest = i, score
    return worst


def _merge(raw: np.ndarray, weights: np.ndarray, chunk_of: list[int], groups: list[list[int]]) -> list[list[int]]:
    """Juntar a quienes nunca coincidieron en un tramo y tienen la misma voz."""
    while len(groups) >= 2:
        # Entre dos solas, sin lo común de ellas quedan siempre opuestas: se
        # comparan sin lo común del modelo.
        alone = len(groups) == 2
        vectors = _speaker_parts(raw, weights, groups[:1] if alone else groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        seen = [{chunk_of[i] for i in group} for group in groups]
        best = None
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                if seen[a] & seen[b]:
                    continue
                score = float(centroids[a] @ centroids[b])
                if score >= (MERGE_ALONE if alone else MERGE_CENTERED) and (best is None or score > best[0]):
                    best = (score, a, b)
        if best is None:
            break
        _, a, b = best
        groups = [group for index, group in enumerate(groups) if index not in (a, b)] + [sorted(groups[a] + groups[b])]
    return groups


def _people(raw: np.ndarray, weights: np.ndarray, chunk_of: list[int], solid: list[int]) -> list[list[int]]:
    """Las personas de la reunión: qué huellas firmes son de cada una."""
    by_chunk: dict[int, list[int]] = {}
    for i in solid:
        by_chunk.setdefault(chunk_of[i], []).append(i)
    # Se arranca por el tramo donde ElevenLabs separó a más personas a la vez.
    seed = max(by_chunk.values(), key=lambda members: (len(members), weights[members].sum()))
    groups = [[i] for i in seed]
    for _ in range(len(solid)):
        groups = _settle(raw, weights, by_chunk, groups)
        worst = _misfit(raw, weights, groups)
        if worst is None:
            break
        # Quien no se parece al resto de la persona que le tocó es alguien
        # nuevo: por ejemplo, la directora que llega cuando el papá ya no
        # habla ocuparía el lugar del papá. De a una, y se vuelve a repartir.
        groups = [[i for i in group if i != worst] for group in groups] + [[worst]]
    merged = _merge(raw, weights, chunk_of, groups)
    return merged if len(merged) == len(groups) else _settle(raw, weights, by_chunk, merged)


def _join_handoffs(
    chunks: list[Chunk], mappings: list[dict[str, str]], nodes: list[tuple], raw: np.ndarray, weights: np.ndarray,
) -> list[tuple[str, str]]:
    """Junta a quien aparece justo cuando otra persona deja de hablar para siempre, si su voz es la de esa.

    Una persona con otra etiqueta a partir de un momento (Scribe la renombró en
    un tramo o en un pedazo de la cola) queda como dos que nunca hablan a la
    vez: la segunda arranca a los pocos segundos de que la primera termina y la
    primera no vuelve a hablar. Hace falta además que, entre todas las personas
    de la reunión, la voz de la nueva se parezca más a la de esa (sin lo común
    de la reunión, como en `link_voices`). Con dos personas no hay "más
    parecida" que valga: no se toca. Cambia `mappings`; devuelve (quién, con quién).
    """
    joined: list[tuple[str, str]] = []
    while True:
        span: dict[str, list[int]] = {}
        for chunk, mapping in zip(chunks, mappings, strict=True):
            for word in chunk.words:
                person = mapping.get(word.speaker) if word.speaker else None
                if person is None:
                    continue
                seen = span.setdefault(person, [word.start_ms, word.end_ms])
                seen[0] = min(seen[0], word.start_ms)
                seen[1] = max(seen[1], word.end_ms)
        members: dict[str, list[int]] = {}
        for i, (position, label, *_) in enumerate(nodes):
            person = mappings[position].get(label)
            if person in span:
                members.setdefault(person, []).append(i)
        people = list(members)
        if len(people) < 3:
            return joined
        vectors = _speaker_parts(raw, weights, [members[p] for p in people])
        centroids = {p: _centroid(vectors, weights, members[p]) for p in people}
        best = None
        for new in people:
            for old in people:
                gap = span[new][0] - span[old][1]
                if old == new or not -HANDOFF_OVERLAP_MS <= gap <= HANDOFF_MS:
                    continue
                nearest = max((p for p in people if p != new), key=lambda p: float(centroids[new] @ centroids[p]))
                if nearest == old and (best is None or gap < best[0]):
                    best = (gap, old, new)
        if best is None:
            return joined
        _, old, new = best
        for mapping in mappings:
            for label, person in mapping.items():
                if person == new:
                    mapping[label] = old
        joined.append((new, old))


def _nearest_label(words: list[SttWord], label: str, known: dict[str, str]) -> str | None:
    """La persona (ya resuelta) que habló más cerca en el tiempo de `label`."""
    mine = [word for word in words if word.speaker == label]
    best, distance = None, None
    for word in words:
        if word.speaker in known:
            gap = min(max(word.start_ms - own.end_ms, own.start_ms - word.end_ms, 0) for own in mine)
            if distance is None or gap < distance:
                best, distance = known[word.speaker], gap
    return best


def link_voices(chunks: list[Chunk]) -> tuple[list[dict[str, str]], dict[str, np.ndarray]]:
    """Etiqueta de cada tramo → persona de la reunión, y la huella de cada persona.

    ElevenLabs ya separó bien a las personas dentro de cada tramo; lo que falta
    es saber cuál es cuál entre tramos. Con las huellas firmes (4 s o más de
    voz) se arman las personas: se arranca por el tramo donde hay más a la
    vez, cada tramo se asigna entero (algoritmo húngaro: la combinación que
    más se parece en conjunto, nunca dos del mismo tramo a la misma) y se
    repite asignar / recalcular hasta que no cambia. Comparar el tramo
    completo resuelve dos voces parecidas que, de a una, se confunden (27/10:
    la docente y la mamá). Alguien que no se parece a nadie es una persona
    nueva, y al final dos personas que nunca coincidieron en un tramo y tienen
    la misma voz se juntan.

    Las huellas flojas (alguien que en ese tramo dijo dos frases) van con la
    persona a la que más se parecen, y las etiquetas sin huella (una palabra
    suelta, o un invento de ElevenLabs) con quien habló pegado a ellas: no
    crean personas. Hasta el 19/11 cada una era una persona nueva, y en
    producción había reuniones con "Persona 8" de una sola palabra.

    Al final, un relevo (alguien deja de hablar para siempre y otra etiqueta
    arranca en menos de 5 s, con la voz más parecida a la suya) es la misma
    persona: Scribe la renombró en un corte (`_join_handoffs`).
    """
    labels_of = [_order(chunk.words) for chunk in chunks]
    nodes = [
        (position, label, np.asarray(chunk.voices[label]["vector"], dtype=np.float64), float(chunk.voices[label]["ms"]))
        for position, chunk in enumerate(chunks)
        for label in labels_of[position]
        if label in chunk.voices
    ]
    mappings: list[dict[str, str]] = [{} for _ in chunks]
    groups: list[list[int]] = []
    raw = np.zeros((0, voiceprint.DIM))
    weights = np.zeros(0)
    if nodes:
        raw = _unit(np.array([vector for _, _, vector, _ in nodes]))
        weights = np.array([ms for *_, ms in nodes])
        chunk_of = [position for position, *_ in nodes]
        solid = [i for i in range(len(nodes)) if weights[i] >= VOICE_SOLID_MS]
        if not solid:
            # Una reunión de frases sueltas: con lo que hay.
            solid = list(range(len(nodes)))
        groups = _people(raw, weights, chunk_of, solid)
        for person, group in enumerate(groups):
            for i in group:
                mappings[chunk_of[i]][nodes[i][1]] = f"p{person}"
        # Las flojas: a quien más se parecen. Si esa persona ya tiene otra
        # etiqueta en el tramo (ElevenLabs las separó), a la siguiente solo si
        # también se le parece; si no, es un pedazo de alguien que ElevenLabs
        # partió en dos.
        vectors = _speaker_parts(raw, weights, groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        below = NEW_CENTERED if len(groups) >= 2 else NEW_ALONE
        loose = sorted((i for i in range(len(nodes)) if i not in set(solid)), key=lambda i: -weights[i])
        for i in loose:
            scores = [float(vectors[i] @ centroid) for centroid in centroids]
            taken = set(mappings[chunk_of[i]].values())
            person = int(np.argmax(scores))
            free = [p for p in range(len(groups)) if f"p{p}" not in taken]
            if f"p{person}" in taken and free:
                other = max(free, key=lambda p: scores[p])
                if scores[other] >= max(below, 0.0):
                    person = other
            mappings[chunk_of[i]][nodes[i][1]] = f"p{person}"
    # Sin huella (ni 0,8 s limpios en el tramo): con quien habló más cerca.
    extra = 0
    for position, labels in enumerate(labels_of):
        known = dict(mappings[position])
        for label in labels:
            if label in mappings[position]:
                continue
            person = _nearest_label(chunks[position].words, label, known) if known else None
            if person is None:
                # Un tramo donde nadie tiene huella: no se adivina.
                person = f"x{extra}"
                extra += 1
            mappings[position][label] = person
    solid_of = {f"p{person}": list(group) for person, group in enumerate(groups)}
    if nodes:
        for new, old in _join_handoffs(chunks, mappings, nodes, raw, weights):
            solid_of.setdefault(old, []).extend(solid_of.pop(new, []))
    # Numeración final en orden de aparición: speaker_0, speaker_1...
    order: dict[str, str] = {}
    for position, labels in enumerate(labels_of):
        for label in labels:
            person = mappings[position][label]
            if person not in order:
                order[person] = f"speaker_{len(order)}"
    final = [{label: order[person] for label, person in mapping.items()} for mapping in mappings]
    # La huella de cada persona para "Mi voz": cruda, como las muestras.
    prints: dict[str, np.ndarray] = {}
    for person, group in solid_of.items():
        if person in order and group:
            prints[order[person]] = _centroid(raw, weights, group).astype(np.float32)
    return final, prints


def _speaker_map(previous: list[SttWord], current: list[SttWord], start: int, end: int) -> dict[str, str]:
    """Respaldo: etiqueta del tramo nuevo → etiqueta global, por las palabras del solapamiento."""
    before: dict[str, list[SttWord]] = {}
    for word in previous:
        if start <= word.start_ms < end and word.speaker:
            before.setdefault(_key(word.text), []).append(word)
    votes: dict[str, Counter] = {}
    for word in current:
        if not (start <= word.start_ms < end) or not word.speaker:
            continue
        candidates = [w for w in before.get(_key(word.text), []) if abs(w.start_ms - word.start_ms) <= MATCH_MS]
        if not candidates or not _key(word.text):
            continue
        twin = min(candidates, key=lambda w: abs(w.start_ms - word.start_ms))
        votes.setdefault(word.speaker, Counter())[twin.speaker] += 1
    mapping = {}
    for raw, counter in votes.items():
        best, count = counter.most_common(1)[0]
        if count >= MIN_VOTES and count >= 0.6 * sum(counter.values()):
            mapping[raw] = best
    return mapping


def _overlap_mappings(chunks: list[Chunk]) -> list[dict[str, str]]:
    mappings: list[dict[str, str]] = []
    previous: list[SttWord] = []
    next_id = 0
    for position, chunk in enumerate(chunks):
        mapping: dict[str, str] = {}
        if position:
            mapping = _speaker_map(previous, chunk.words, chunk.start_ms, chunks[position - 1].end_ms)
        for word in chunk.words:
            if word.speaker and word.speaker not in mapping:
                mapping[word.speaker] = f"speaker_{next_id}"
                next_id += 1
        previous = [replace(word, speaker=mapping.get(word.speaker) if word.speaker else None) for word in chunk.words]
        mappings.append(mapping)
    return mappings


def relabel(chunks: list[Chunk], mappings: list[dict[str, str]]) -> list[SttWord]:
    """Las palabras de toda la reunión con la persona de la reunión (y sin repetir el solapamiento, si hay)."""
    words: list[SttWord] = []
    for position, (chunk, mapping) in enumerate(zip(chunks, mappings, strict=True)):
        relabeled = [replace(word, speaker=mapping.get(word.speaker) if word.speaker else None) for word in chunk.words]
        if position:
            # Del solapamiento (si hay), la primera mitad del tramo anterior y la segunda del nuevo.
            cut = (chunk.start_ms + chunks[position - 1].end_ms) // 2
            words = [w for w in words if w.start_ms < cut] + [w for w in relabeled if w.start_ms >= cut]
        else:
            words = relabeled
    return words


def stitch_words(chunks: list[Chunk], mode: str = "voice") -> tuple[list[SttWord], dict[str, np.ndarray]]:
    """Las palabras de toda la reunión, con una sola numeración de personas, y la huella de cada una.

    Las huellas (solo en el modo por voz) las usa "Mi voz" para sugerir
    nombres sin volver a calcularlas al finalizar.
    """
    if mode == "voice":
        mappings, prints = link_voices(chunks)
        return relabel(chunks, mappings), prints
    return relabel(chunks, _overlap_mappings(chunks)), {}


def similar_voices(chunks: list[Chunk], mappings: list[dict[str, str]]) -> list[tuple[str, str, float]]:
    """Pares de personas de la reunión con la voz parecida, del más parecido al menos.

    Son las que la voz puede confundir entre tramos: la docente y la mamá del
    27/10. Se comparan sin lo común de las personas de la reunión (como en
    `link_voices`); si son solo dos, sin lo común del modelo.
    """
    nodes = [
        (mappings[position][label], np.asarray(chunk.voices[label]["vector"], dtype=np.float64),
         float(chunk.voices[label]["ms"]))
        for position, chunk in enumerate(chunks)
        for label in chunk.voices
        if label in mappings[position] and chunk.voices[label]["ms"] >= VOICE_SOLID_MS
    ]
    names = sorted({person for person, _, _ in nodes})
    if len(names) < 2:
        return []
    raw = _unit(np.array([vector for _, vector, _ in nodes]))
    weights = np.array([ms for *_, ms in nodes])
    groups = [[i for i, (person, _, _) in enumerate(nodes) if person == name] for name in names]
    alone = len(names) == 2
    vectors = _speaker_parts(raw, weights, groups[:1] if alone else groups)
    centroids = [_centroid(vectors, weights, group) for group in groups]
    pairs = []
    for i, a in enumerate(names):
        for j in range(i + 1, len(names)):
            score = float(centroids[i] @ centroids[j])
            if score >= (SIMILAR_ALONE if alone else SIMILAR_CENTERED):
                pairs.append((a, names[j], score))
    return sorted(pairs, key=lambda pair: -pair[2])


def stitch_segments(chunks: list[Chunk]) -> list[SttSegment]:
    """Las frases de toda la reunión (sin personas), sin repetir el solapamiento."""
    segments: list[SttSegment] = []
    for position, chunk in enumerate(chunks):
        if position:
            cut = (chunk.start_ms + chunks[position - 1].end_ms) // 2
            segments = [s for s in segments if s.start_ms < cut] + [s for s in chunk.segments if s.start_ms >= cut]
        else:
            segments = list(chunk.segments)
    return segments


def entities(chunks: list[Chunk]) -> list[SttEntity]:
    seen, out = set(), []
    for chunk in chunks:
        for entity in chunk.entities:
            key = (entity.text, entity.entity_type)
            if key not in seen:
                seen.add(key)
                out.append(entity)
    return out


# ── Mientras se graba ────────────────────────────────────────────

PREPASS_EVERY_SECONDS = 20


async def _prepass_once() -> None:
    """Para cada reunión que se está grabando, transcribe los tramos completos que falten."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from ..config import get_settings
    from ..db import SessionLocal
    from ..models import Meeting
    from . import plans
    from .ai_settings import resolve_stt
    from .diarization import _groq_key, _vocabulary
    from .stt.base import get_stt_provider
    from .stt.channels import stt_language

    async with SessionLocal() as db:
        meetings = (
            await db.execute(
                select(Meeting).where(
                    Meeting.status.in_(("live", "paused")),
                    Meeting.deleted_at.is_(None),
                    Meeting.updated_at > datetime.now(UTC) - timedelta(hours=3),
                )
            )
        ).scalars().all()
        jobs = []
        for meeting in meetings:
            path = pcm_path(meeting.id)
            if not path.exists() or (meeting.meta or {}).get("audio_limit"):
                continue
            if (meeting.meta or {}).get("minors_pending"):
                # "Grabar ya": hasta saber si hablan alumnos, nada va a ElevenLabs.
                continue
            recorded_ms = path.stat().st_size // BYTES_PER_MS
            if recorded_ms < min(EARLY_MS, CHUNK_MS):
                continue
            decision = await plans.final_pass_for(db, meeting, recorded_ms / 1000)
            # Solo lo que ya está cubierto (plan de la sede o personal): lo que
            # se paga con créditos se decide y se reserva al finalizar.
            if decision.provider == "elevenlabs" and decision.credits:
                continue
            people = decision.provider == "elevenlabs"
            if not people and recorded_ms < CHUNK_MS:
                continue  # sin personas (Groq) no hay tramo adelantado: no hace falta
            language = stt_language(meeting.language)
            if decision.provider == "elevenlabs":
                engine = get_stt_provider("elevenlabs", get_settings().elevenlabs_api_key, decision.model)
            else:
                groq = _groq_key(await resolve_stt(db, meeting.organization_id))
                if not groq:
                    continue
                engine = get_stt_provider("groq", groq)
            plan = extend_plan(meeting.id, path, recorded_ms, final=False, early=people)
            with_voices = plan["mode"] == "voice"
            if plan.get("early") and plan.get("grow_to"):
                # Ya están los primeros 5 minutos: el tramo adelantado crece hasta ahí.
                jobs.append((
                    meeting.id, path, None, (plan["cuts"][0], plan["grow_to"]), decision.provider, engine, language,
                    await _vocabulary(db, meeting), with_voices,
                ))
                continue
            # Solo los tramos con su corte decidido (el último, el que se está grabando, no).
            for index, span in enumerate(spans(plan, recorded_ms)[: len(plan["cuts"])]):
                if not cached(meeting.id, index, *span, decision.provider, language):
                    jobs.append((
                        meeting.id, path, index, span, decision.provider, engine, language,
                        await _vocabulary(db, meeting), with_voices,
                    ))
                    break  # de a un tramo por reunión por vuelta

    async def one(meeting_id, path, index, span, provider, engine, language, vocabulary, with_voices) -> None:
        async with SessionLocal() as db:
            status = (await db.execute(select(Meeting.status).where(Meeting.id == meeting_id))).scalar()
        if status not in ("live", "paused"):
            return  # la terminaron mientras esperaba su turno: lo que falte va con la cola
        if index is None:
            job = grow_first(meeting_id, path, engine, language, vocabulary)
        else:
            job = transcribe(meeting_id, path, index, span, provider, engine, language, vocabulary, with_voices)
        task = asyncio.ensure_future(job)
        _in_flight[meeting_id] = (task, time.monotonic(), span[1] - span[0])
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not task.cancelled() or (current is not None and current.cancelling()):
                raise  # se está apagando el servidor
            # La cortó "Finalizar" (`_settle_in_flight`): ese audio va con la cola.
        except Exception as exc:  # noqa: BLE001 - se reintenta en la próxima vuelta o al finalizar
            log.warning("tramo %s de %s falló: %s", index, meeting_id, exc)
        finally:
            if _in_flight.get(meeting_id, (None,))[0] is task:
                del _in_flight[meeting_id]

    # Las reuniones a la vez (antes, una detrás de otra: con varias grabando,
    # el tramo de la última esperaba ~13 s por cada una de las anteriores).
    await asyncio.gather(*(one(*job) for job in jobs))


async def prepass_loop() -> None:
    while True:
        try:
            await _prepass_once()
        except Exception:  # noqa: BLE001 - el loop nunca se cae
            log.exception("pasada por tramos: vuelta fallida")
        await asyncio.sleep(PREPASS_EVERY_SECONDS)
