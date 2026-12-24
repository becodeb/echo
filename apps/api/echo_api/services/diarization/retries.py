"""Reintentos del texto (Groq) y limpieza de reservas colgadas."""
import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from ...db import SessionLocal
from ...models import (
    Meeting,
    UsageEvent,
)
from .. import voice_learning
from ..ai_settings import resolve_stt
from ..stt.base import is_out_of_credit
from ..stt.channels import (
    stt_language,
)
from .common import (
    MAX_PEOPLE_ATTEMPTS,
    RETRY_EVERY_SECONDS,
    _decode_mp3,
    _live_rows,
    _text_engine,
    _text_rows,
    _update_meta,
    _vocabulary,
    notify_creator,
    people_path,
    text_retry_path,
)
from .final_pass import _record_text_usage
from .people import _after_audio, _after_retry, retry_pending_people
from .transcript import _replace_transcript

log = logging.getLogger("echo.diarization")



async def retry_pending_text() -> int:
    """Vuelve a mandar a Groq las reuniones cuyo texto quedó pendiente.

    Como con las personas: si alguien corrigió el transcript a mano, no se pisa.
    """
    done = 0
    async with SessionLocal() as db:
        pending = (
            (
                await db.execute(
                    select(Meeting).where(
                        Meeting.deleted_at.is_(None),
                        Meeting.status == "completed",
                        Meeting.meta["text_status"].astext == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
        jobs = [
            (
                m.id, m.organization_id, m.created_by, m.language, dict((m.meta or {}).get("text_retry") or {}),
                (m.meta or {}).get("people_status") == "done",
            )
            for m in pending
        ]
    for meeting_id, organization_id, created_by, language, retry, has_people in jobs:
        audio = text_retry_path(meeting_id)
        if has_people:
            # Llegó antes la separación de ElevenLabs, que ya trae el texto.
            audio.unlink(missing_ok=True)
            await _update_meta(meeting_id, text_status="skipped", text_retry=None)
            continue
        if not audio.exists() or not retry:
            # Pasaron las 48 h que se guarda el audio (services/recording.py).
            await _give_up_text(meeting_id)
            continue
        async with SessionLocal() as db:
            meeting = await db.get(Meeting, meeting_id)
            vocabulary = await _vocabulary(db, meeting) if meeting else []
            config = await resolve_stt(db, organization_id)
        engine = _text_engine(config)
        language = stt_language(language)
        pcm = audio.with_name(f"{meeting_id}.text.pcm")
        try:
            if engine is None:
                raise RuntimeError("sin key de Groq")
            await _decode_mp3(audio, pcm)
            rows = await _text_rows(pcm, engine, language, vocabulary)
        except Exception as exc:  # noqa: BLE001 - se vuelve a intentar en la próxima vuelta
            if is_out_of_credit(exc):
                # El tope del día o la falta de crédito no son un intento
                # fallido: sigue mientras exista el audio.
                log.warning("texto de %s: sin cupo en Groq, sigue pendiente", meeting_id)
                continue
            attempts = int(retry.get("attempts") or 1) + 1
            log.warning("reintento de texto %s/%s falló en %s: %s", attempts, MAX_PEOPLE_ATTEMPTS, meeting_id, exc)
            if attempts >= MAX_PEOPLE_ATTEMPTS:
                audio.unlink(missing_ok=True)
                await _give_up_text(meeting_id)
            else:
                await _update_meta(meeting_id, text_retry={**retry, "attempts": attempts})
            continue
        finally:
            pcm.unlink(missing_ok=True)
        audio.unlink(missing_ok=True)
        total_ms = int(retry.get("total_ms") or 0)
        await _record_text_usage(engine, total_ms, organization_id, created_by, meeting_id, retry.get("reason"))
        after = _after_audio(await _live_rows(meeting_id), total_ms)
        final = [(None, line, start, end) for _, line, start, end in rows] + after
        if not rows or not await _replace_transcript(meeting_id, final, {}, only_if_unedited=True):
            await _update_meta(meeting_id, text_status="skipped", text_retry=None)
            continue
        await _update_meta(meeting_id, text_status="done", text_retry=None)
        await _after_retry(meeting_id, organization_id, created_by)
        await notify_creator(
            meeting_id, "La transcripción completa ya está", "Se reemplazó el texto en vivo por la versión completa."
        )
        done += 1
    return done


async def _give_up_text(meeting_id) -> None:
    await _update_meta(meeting_id, text_status="failed", text_retry=None)
    await notify_creator(
        meeting_id,
        "No se pudo completar la transcripción",
        "Quedó el texto que se tomó en vivo. El audio guardado para reintentar ya se borró.",
    )


# Una reserva que sigue así después de esto quedó colgada (se reinició el
# servidor a mitad de una pasada, o la reunión terminó en "failed").
STALE_HOLD_HOURS = 6


async def release_stale_holds(now: datetime | None = None) -> int:
    """Devuelve las reservas de créditos u horas que nadie cerró. Las de
    reuniones que esperan el reintento de ElevenLabs se respetan hasta que el
    reintento se rinda (o venza la copia del audio)."""
    limit = (now or datetime.now(UTC)) - timedelta(hours=STALE_HOLD_HOURS)
    released = 0
    async with SessionLocal() as db:
        holds = (
            await db.execute(
                select(UsageEvent).where(
                    UsageEvent.kind == "stt_final",
                    UsageEvent.meta["hold"].astext == "true",
                    UsageEvent.created_at < limit,
                )
            )
        ).scalars().all()
        for hold in holds:
            meeting = await db.get(Meeting, hold.meeting_id) if hold.meeting_id else None
            waiting = (
                meeting is not None
                and meeting.status == "completed"
                and (meeting.meta or {}).get("people_status") == "pending"
                and people_path(meeting.id).exists()
            )
            if waiting:
                continue
            await db.delete(hold)
            if meeting is not None and (meeting.meta or {}).get("people_status") == "pending":
                meta = {**meeting.meta, "people_status": "failed"}
                meta.pop("people_retry", None)
                meeting.meta = meta
                people_path(meeting.id).unlink(missing_ok=True)
            released += 1
        await db.commit()
    return released


async def retry_loop(interval_seconds: int = RETRY_EVERY_SECONDS) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            retried = await retry_pending_people()
            if retried:
                log.info("personas: %s reuniones separadas en un reintento", retried)
        except Exception:  # noqa: BLE001 - el reintento nunca tira abajo la API
            log.exception("personas: falló el reintento")
        try:
            released = await release_stale_holds()
            if released:
                log.info("créditos: %s reservas colgadas devueltas", released)
        except Exception:  # noqa: BLE001
            log.exception("créditos: falló la limpieza de reservas")
        try:
            dropped = await voice_learning.drop_stale()
            if dropped:
                log.info("mi voz: %s voces sin nombre borradas por viejas", dropped)
        except Exception:  # noqa: BLE001
            log.exception("mi voz: falló la limpieza de voces sin nombre")
        try:
            retried = await retry_pending_text()
            if retried:
                log.info("texto: %s reuniones transcriptas en un reintento", retried)
        except Exception:  # noqa: BLE001
            log.exception("texto: falló el reintento")
