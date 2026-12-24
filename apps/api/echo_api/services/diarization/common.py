"""Constantes y piezas compartidas de la pasada final: rutas, audio, Groq y Scribe."""
import asyncio
import logging
import re
import uuid
from pathlib import Path

import numpy as np
from sqlalchemy import select

from ...config import get_settings
from ...db import SessionLocal
from ...models import (
    Family,
    FamilyMember,
    Meeting,
    MeetingParticipant,
    Notification,
    TranscriptSegment,
    User,
)
from .. import final_chunks, speaker_names
from ..ai_settings import get_vocabulary
from ..recording import recordings_dir
from ..speaker_names import Naming
from ..stt.base import (
    SCRIBE_MODEL,
    SttResult,
    SttSegment,
    get_stt_provider,
    pcm16_to_wav,
)
from ..stt.channels import (
    is_noise_transcript,
    is_unreliable,
    strip_hallucinations,
)
from ..stt.elevenlabs import group_words

log = logging.getLogger("echo.diarization")



SAMPLE_RATE = 16000
BYTES_PER_MS = 32  # PCM16 mono 16 kHz
PART_MS = 10 * 60 * 1000  # 10 min de WAV ≈ 19 MB, bajo el límite de 25 MB de Groq
MIN_AUDIO_MS = 5000
MIN_PART_MS = 3000
# Reintentos de la separación cuando ElevenLabs falló.
MAX_PEOPLE_ATTEMPTS = 6
RETRY_EVERY_SECONDS = 15 * 60
SPEAKER_COLORS = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6"]

Row = tuple[str | None, str, int, int]  # (persona, texto, inicio, fin)


def _normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\wáéíóúüñ ]", " ", (text or "").lower()).split())


def text_retry_path(meeting_id: uuid.UUID) -> Path:
    """Copia del audio para reintentar el texto cuando Groq no respondió."""
    return recordings_dir() / f"{meeting_id}.text.mp3"


def people_path(meeting_id: uuid.UUID) -> Path:
    """Copia comprimida del audio para reintentar la separación de personas."""
    return recordings_dir() / f"{meeting_id}.people.mp3"


# ── Turnos (puro, sin base ni red) ───────────────────────────────


def _clean_rows(segments: list[SttSegment], language: str | None, whisper: bool = True) -> list[Row]:
    """Los mismos filtros que el en vivo, sobre cada turno.

    `whisper=False` (Scribe): sin los filtros de alucinaciones de Whisper,
    que con Scribe borraban turnos reales ("Amén.", "no, no, no").
    """
    rows: list[Row] = []
    for seg in segments:
        if not whisper:
            text = " ".join((seg.text or "").split())
            if text:
                rows.append((seg.speaker, text, seg.start_ms, max(seg.end_ms, seg.start_ms + 1)))
            continue
        text = strip_hallucinations(seg.text)
        if not text or is_unreliable(seg) or is_noise_transcript(text, language):
            continue
        rows.append((seg.speaker, text, seg.start_ms, max(seg.end_ms, seg.start_ms + 1)))
    return rows


def rows_from_scribe(result: SttResult, language: str | None) -> list[Row]:
    """Turnos con persona a partir de las palabras de Scribe."""
    return _clean_rows(group_words(result.words), language, whisper=False)


def _pcm_array(path: Path) -> np.ndarray | None:
    """El audio de trabajo como int16 sin cargarlo entero en memoria."""
    try:
        return np.memmap(path, dtype=np.int16, mode="r") if path.stat().st_size >= 2 else None
    except (OSError, ValueError):
        return None


async def _names(
    meeting_id: uuid.UUID, rows: list[Row], pcm_file: Path, prints: dict[str, np.ndarray] | None = None,
    voices: dict | None = None,
) -> dict[str, Naming]:
    return await speaker_names.resolve(meeting_id, rows, _pcm_array(pcm_file), prints, voices)


# ── Llamadas a los proveedores ───────────────────────────────────


async def _encode_mp3(sources: list[Path], target: Path) -> None:
    """PCM16 mono 16 kHz (uno o varios archivos, en fila) → mp3 64 kbps."""
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1",
        "-i", "concat:" + "|".join(str(source) for source in sources),
        "-codec:a", "libmp3lame", "-b:a", "64k", str(target),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError((stderr or b"").decode(errors="ignore")[-300:] or "ffmpeg falló")


async def _scribe(audio: Path, language: str | None, vocabulary: list[str], model: str = SCRIBE_MODEL) -> SttResult:
    provider = get_stt_provider("elevenlabs", get_settings().elevenlabs_api_key, model)
    return await provider.transcribe_file(audio.read_bytes(), audio.name, language, vocabulary)


def _part_ranges(handle, size: int) -> list[tuple[int, int]]:
    """Partes de ~10 min cortadas en el momento más callado cerca del límite."""
    ranges = []
    start = 0
    part_bytes = PART_MS * BYTES_PER_MS
    search = 8000 * BYTES_PER_MS
    while start < size:
        end = min(size, start + part_bytes)
        if size - end < MIN_PART_MS * BYTES_PER_MS:
            end = size
        elif end < size:
            handle.seek(end - search)
            window = handle.read(search)
            samples = np.frombuffer(window[: len(window) // 2 * 2], dtype=np.int16).astype(np.float32)
            frames = len(samples) // 1600
            if frames:
                rms = np.sqrt((samples[: frames * 1600].reshape(frames, 1600) ** 2).mean(axis=1))
                end = end - search + int(np.argmin(rms)) * 1600 * 2
        if end - start >= MIN_PART_MS * BYTES_PER_MS:
            ranges.append((start, end))
        start = end
    return ranges


def _text_engine(config):
    """El motor de la pasada sin personas: Groq, sin respaldo en otro proveedor."""
    groq = _groq_key(config)
    return get_stt_provider("groq", groq) if groq else None


async def _text_rows(path: Path, provider, language: str | None, vocabulary: list[str]) -> list[Row]:
    """Texto sin personas de la reunión entera, parte por parte."""
    rows: list[Row] = []
    with open(path, "rb") as handle:
        for start, end in _part_ranges(handle, path.stat().st_size):
            handle.seek(start)
            # La lectura va a un hilo: son megas y bloqueaban el event loop
            # (la transcripción en vivo de otras reuniones) mientras tanto.
            wav = pcm16_to_wav(await asyncio.to_thread(handle.read, end - start), SAMPLE_RATE)
            result = await provider.transcribe_file(wav, "reunion.wav", language, vocabulary)
            offset = start // BYTES_PER_MS
            for speaker, text, begin, finish in _clean_rows(result.segments, language):
                rows.append((speaker, text, begin + offset, min(finish + offset, end // BYTES_PER_MS)))
    return rows


async def _chunked_text_rows(
    meeting_id: uuid.UUID, path: Path, total_ms: int, engine, language: str | None, vocabulary: list[str]
) -> list[Row]:
    """Texto sin personas por tramos (los del en vivo + el resto en paralelo); si falla, como siempre."""
    try:
        chunks, _ = await final_chunks.all_chunks(meeting_id, path, total_ms, "groq", engine, language, vocabulary)
        return _clean_rows(final_chunks.stitch_segments(chunks), language)
    except Exception as exc:  # noqa: BLE001 - respaldo: partes de 10 minutos, una detrás de otra
        log.warning("texto por tramos falló en %s, va como siempre: %s", meeting_id, exc)
        return await _text_rows(path, engine, language, vocabulary)


def _groq_key(config) -> str:
    if config is not None and config.provider == "groq":
        return config.api_key
    return get_settings().groq_api_key


async def _vocabulary(db, meeting: Meeting) -> list[str]:
    """Diccionario de la sede + nombres de quienes están en la reunión."""
    terms = list(await get_vocabulary(db, meeting.organization_id))
    participants = (
        (await db.execute(select(MeetingParticipant.name).where(MeetingParticipant.meeting_id == meeting.id)))
        .scalars()
        .all()
    )
    terms += [name for name in participants if name]
    creator = await db.get(User, meeting.created_by)
    if creator and creator.name:
        terms.append(creator.name)
    if meeting.family_id:
        family = await db.get(Family, meeting.family_id)
        if family:
            terms.append(family.name)
        terms += (
            (await db.execute(select(FamilyMember.name).where(FamilyMember.family_id == meeting.family_id)))
            .scalars()
            .all()
        )
    return list(dict.fromkeys(term.strip() for term in terms if term and term.strip()))


# ── Orquestación ─────────────────────────────────────────────────


async def _live_rows(meeting_id: uuid.UUID) -> list[tuple[int, int, str, str | None]]:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(
                    TranscriptSegment.start_ms,
                    TranscriptSegment.end_ms,
                    TranscriptSegment.text,
                    TranscriptSegment.speaker_hint,
                )
                .where(TranscriptSegment.meeting_id == meeting_id)
                .order_by(TranscriptSegment.seq)
            )
        ).all()
    return [(start, end, text, hint) for start, end, text, hint in rows if (text or "").strip()]


async def _update_meta(meeting_id: uuid.UUID, **changes) -> None:
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None:
            return
        meta = {**(meeting.meta or {})}
        for key, value in changes.items():
            if value is None:
                meta.pop(key, None)
            else:
                meta[key] = value
        meeting.meta = meta
        await db.commit()


async def notify_creator(meeting_id: uuid.UUID, title: str, body: str) -> None:
    """Aviso en la campanita de quien grabó (las de un Echo Device no tienen persona)."""
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None or meeting.created_by is None:
            return
        db.add(
            Notification(
                user_id=meeting.created_by, organization_id=meeting.organization_id, kind="transcript_status",
                title=title[:300], body=body, link=f"/meetings/{meeting_id}",
            )
        )
        await db.commit()


async def _decode_mp3(source: Path, target: Path) -> None:
    """mp3 → PCM16 mono 16 kHz, lo que lee `_text_rows`."""
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(source),
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", str(target),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError((stderr or b"").decode(errors="ignore")[-300:] or "ffmpeg falló")

