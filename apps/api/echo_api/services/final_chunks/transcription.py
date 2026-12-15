"""Transcribir tramos y la cola al finalizar (con las personas del tramo anterior)."""
import asyncio
import logging
import time
import uuid
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np

from .. import voiceprint
from ..stt.base import SttEntity, SttResult, SttWord, pcm16_to_wav
from ..stt.elevenlabs import group_words
from .cache import Chunk, _save, cached
from .common import (
    ANCHOR_GAP_MS,
    ANCHOR_MIN_MS,
    ANCHOR_MS,
    ANCHOR_PEOPLE,
    BYTES_PER_MS,
    MIN_TAIL_MS,
    NEW_ALONE,
    PIECE_MS,
    PIECE_SEARCH_MS,
    SAMPLE_RATE,
    SINGLE_MS,
    SPLIT_MAX_MS,
    VOICE_ENOUGH_MS,
    VOICE_MIN_MS,
    VOICE_MS,
    VOICE_MS_FINAL,
    VOICE_SHORT_TURN_MS,
    WAIT_IN_FLIGHT_SECONDS,
    _finish_semaphore,
    _in_flight,
    _read_pcm,
    _save_plan,
    _semaphore,
    _voice_semaphore,
    extend_plan,
    load_plan,
    quiet_point,
    scribe_seconds,
    spans,
)
from .voices import _order, _unit

log = logging.getLogger("echo.final_chunks")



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
