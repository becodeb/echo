"""La pasada final al terminar la reunión."""
import logging
import time
import uuid
from pathlib import Path

from sqlalchemy import text as sql_text

from ...db import SessionLocal
from ...models import (
    Meeting,
    Notification,
)
from .. import final_chunks, plans
from ..ai_settings import resolve_stt
from ..recording import pcm_path
from ..stt.channels import (
    MIC_SPEAKER,
    SYSTEM_SPEAKER,
    stt_language,
)
from .common import (
    BYTES_PER_MS,
    MIN_AUDIO_MS,
    _chunked_text_rows,
    _encode_mp3,
    _live_rows,
    _names,
    _text_engine,
    _update_meta,
    _vocabulary,
    text_retry_path,
)
from .people import _after_audio, _lock_key, _people_pass, _release_hold
from .transcript import _replace_transcript

log = logging.getLogger("echo.diarization")



async def diarize_meeting(meeting_id: uuid.UUID) -> bool:
    """Pasada final. True = el transcript quedó con sus personas.

    False = no hubo separación (sigue la consolidación de siempre sobre lo que
    haya): el texto puede igual haberse reemplazado por el de Groq.
    """
    path = pcm_path(meeting_id)
    if not path.exists() or path.stat().st_size < MIN_AUDIO_MS * BYTES_PER_MS:
        return False
    total_ms = path.stat().st_size // BYTES_PER_MS
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None:
            return False
        organization_id, created_by = meeting.organization_id, meeting.created_by
        if (meeting.meta or {}).get("audio_limit"):
            # Se pasó de las horas de audio del mes: queda lo transcripto en vivo.
            return False
        # Decidir y reservar van juntos y de a una reunión por persona: si le
        # queda 1 crédito (o media hora del plan Individual) y terminan dos
        # reuniones a la vez, solo una lo gasta (la otra sale sin personas).
        if created_by is not None:  # las de un Echo Device no tienen persona
            await db.execute(sql_text("SELECT pg_advisory_xact_lock(:key)"), {"key": _lock_key(created_by)})
        decision = await plans.final_pass_for(db, meeting, total_ms / 1000)
        hold_id = None
        individual = decision.covered_by == "individual"
        if decision.provider == "elevenlabs" and (decision.credits or individual):
            hold = await plans.record_usage(
                db, kind="stt_final", provider="elevenlabs", model=decision.model, unit="audio_seconds",
                # Las horas del plan Individual se reservan enteras (cuentan
                # en el mes desde ya); los créditos, por cantidad.
                quantity=total_ms / 1000 if individual else 0, cost_usd=0,
                organization_id=organization_id, user_id=created_by,
                meeting_id=meeting_id, credits=decision.credits,
                meta={"covered_by": decision.covered_by, "hold": True},
            )
            await db.flush()
            hold_id = hold.id
        await db.commit()
    try:
        return await _run_final_pass(meeting_id, path, total_ms, decision, hold_id, organization_id, created_by)
    except Exception:
        # Lo que falle después de reservar no se lleva los créditos ni las horas.
        await _release_unless_pending(meeting_id, hold_id)
        raise
    finally:
        final_chunks.discard(meeting_id)


async def _release_unless_pending(meeting_id: uuid.UUID, hold_id: uuid.UUID | None) -> None:
    """Devuelve la reserva salvo que la pasada haya quedado pendiente de reintento."""
    if not hold_id:
        return
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is not None and (meeting.meta or {}).get("people_status") == "pending":
            return
    await _release_hold(hold_id)


async def _run_final_pass(
    meeting_id: uuid.UUID,
    path: Path,
    total_ms: int,
    decision: "plans.FinalPass",
    hold_id: uuid.UUID | None,
    organization_id: uuid.UUID,
    created_by: uuid.UUID | None,
) -> bool:
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        config = await resolve_stt(db, organization_id)
        vocabulary = await _vocabulary(db, meeting)
        language = stt_language(meeting.language)

    live = await _live_rows(meeting_id)
    # Lo dicho después del audio de trabajo (se grabó solo una parte con el
    # bridge, o se retomó otro día) no está en el audio: se conserva, sin
    # persona (sus etiquetas del en vivo no son las de la pasada final).
    after = _after_audio(live, total_ms)

    if decision.provider == "elevenlabs":
        # Cuánto tarda cada paso hasta que el acta puede arrancar (meta.final_timings,
        # segundos desde que arranca la pasada): para saber qué achicar (4/12).
        steps: dict[str, float] = {}
        began = time.monotonic()
        people = await _people_pass(
            meeting_id, path, language, vocabulary, decision, organization_id, created_by, total_ms, hold_id,
            steps=steps, began=began,
        )
        if people is not None:
            rows, prints = people
            voices: dict = {}
            names = await _names(meeting_id, rows, path, prints, voices)
            steps["nombres_voz"] = round(time.monotonic() - began, 1)
            await _replace_transcript(meeting_id, rows + after, names, voices=voices)
            steps["guardado"] = round(time.monotonic() - began, 1)
            await _update_meta(meeting_id, final_timings=steps)
            return True

    # Sin personas (o ElevenLabs falló): texto de Groq, sin etiquetar a nadie.
    if any(hint in (MIC_SPEAKER, SYSTEM_SPEAKER) for _, _, _, hint in live):
        # Llamada de Meet/Zoom: el en vivo ya separó micrófono y sistema por
        # canal, y el audio de trabajo está mezclado. Se queda el en vivo.
        return False
    engine = _text_engine(config)
    if engine is None:
        return False
    try:
        rows = await _chunked_text_rows(meeting_id, path, total_ms, engine, language, vocabulary)
    except Exception as exc:  # noqa: BLE001 - queda el transcript en vivo
        log.warning("pasada final sin personas falló en %s: %s", meeting_id, exc)
        await _keep_for_text_retry(meeting_id, path, total_ms, decision.reason)
        return False
    await _record_text_usage(engine, total_ms, organization_id, created_by, meeting_id, decision.reason)
    if rows:
        await _replace_transcript(meeting_id, [(None, line, start, end) for _, line, start, end in rows] + after, {})
    return False


async def _record_text_usage(engine, total_ms: int, organization_id, created_by, meeting_id, reason) -> None:
    name, model = engine.name, getattr(engine, "model", None)
    async with SessionLocal() as db:
        await plans.record_usage(
            db, kind="stt_final", provider=name, model=model, unit="audio_seconds",
            quantity=total_ms / 1000, cost_usd=plans.stt_cost(name, model, total_ms / 1000),
            organization_id=organization_id, user_id=created_by, meeting_id=meeting_id,
            meta={"reason": reason},
        )
        await db.commit()


async def _notify_creator(meeting_id: uuid.UUID, title: str, body: str) -> None:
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


async def _keep_for_text_retry(meeting_id: uuid.UUID, path: Path, total_ms: int, reason: str | None) -> None:
    """Groq no respondió: se guarda el audio comprimido para reintentar.

    Si ElevenLabs también quedó pendiente, su reintento ya trae el texto: no
    hace falta otra copia.
    """
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None or (meeting.meta or {}).get("people_status") == "pending":
            return
    target = text_retry_path(meeting_id)
    try:
        await _encode_mp3([path], target)
    except Exception as exc:  # noqa: BLE001 - sin copia queda el texto en vivo
        log.warning("no se pudo guardar el audio de %s para reintentar el texto: %s", meeting_id, exc)
        target.unlink(missing_ok=True)
        return
    await _update_meta(
        meeting_id, text_status="pending", text_retry={"total_ms": total_ms, "attempts": 1, "reason": reason}
    )
    await _notify_creator(
        meeting_id,
        "La transcripción completa se demora",
        "El servicio de transcripción no respondió. Por ahora queda el texto en vivo; Echo lo vuelve a "
        "intentar solo y te avisa. El audio se guarda como mucho 48 horas.",
    )
