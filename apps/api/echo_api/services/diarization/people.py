"""Quién habló: la separación por personas con ElevenLabs y sus reintentos."""
import logging
import time
import uuid
from pathlib import Path

import numpy as np
from sqlalchemy import delete, select

from ...config import get_settings
from ...db import SessionLocal
from ...models import (
    Meeting,
    TranscriptSegment,
    UsageEvent,
)
from .. import final_chunks, plans
from ..stt.base import (
    SCRIBE_MODEL,
    SttResult,
    get_stt_provider,
    is_out_of_credit,
)
from ..stt.channels import (
    stt_language,
)
from .common import (
    MAX_PEOPLE_ATTEMPTS,
    Row,
    _decode_mp3,
    _encode_mp3,
    _live_rows,
    _names,
    _scribe,
    _update_meta,
    _vocabulary,
    notify_creator,
    people_path,
    rows_from_scribe,
)
from .naming import name_speakers
from .transcript import _replace_transcript

log = logging.getLogger("echo.diarization")



def _lock_key(user_id: uuid.UUID) -> int:
    """Clave de pg_advisory_xact_lock (bigint) para los créditos de una persona."""
    return user_id.int % (2**63 - 1)


def _after_audio(live: list[tuple[int, int, str, str | None]], total_ms: int) -> list[Row]:
    return [(None, line, start, end) for start, end, line, _ in live if start >= total_ms]


async def _release_hold(hold_id: str | uuid.UUID | None) -> None:
    """La separación no salió: los créditos reservados vuelven."""
    if not hold_id:
        return
    async with SessionLocal() as db:
        await db.execute(delete(UsageEvent).where(UsageEvent.id == uuid.UUID(str(hold_id))))
        await db.commit()


async def _people_pass(
    meeting_id: uuid.UUID,
    path: Path,
    language: str,
    vocabulary: list[str],
    decision: "plans.FinalPass",
    organization_id: uuid.UUID,
    created_by: uuid.UUID,
    total_ms: int,
    hold_id: uuid.UUID | None = None,
    steps: dict | None = None,
    began: float | None = None,
) -> tuple[list[Row], dict[str, np.ndarray] | None] | None:
    """Scribe sobre la reunión entera: los turnos y, si se unieron por la voz, la huella de cada persona.

    None = no hay personas: falló y quedó pendiente de reintento (con los
    créditos reservados), o no se pudo / no devolvió nada (créditos devueltos).
    """
    retry = {
        "keyterms": bool(vocabulary),
        "credits": decision.credits,
        "covered_by": decision.covered_by,
        "total_ms": total_ms,
        "attempts": 1,
        "hold_id": str(hold_id) if hold_id else None,
        "model": decision.model,
    }
    # Por tramos de 5 minutos (services/final_chunks/): casi todos ya se
    # transcribieron mientras se grababa, así que al finalizar falta poco.
    result = None
    prints: dict[str, np.ndarray] | None = None
    steps = steps if steps is not None else {}
    began = began if began is not None else time.monotonic()

    def mark(step: str) -> None:
        steps[step] = round(time.monotonic() - began, 1)

    try:
        engine = get_stt_provider("elevenlabs", get_settings().elevenlabs_api_key, decision.model)
        chunks, mode = await final_chunks.all_chunks(
            meeting_id, path, total_ms, "elevenlabs", engine, language, vocabulary
        )
        mark("cola")
        similar: list[tuple[str, str, float]] = []
        if mode == "voice":
            mappings, voice_prints = final_chunks.link_voices(chunks)
            similar = final_chunks.similar_voices(chunks, mappings)
            mark("unir_voces")
            if similar:
                # Dos voces parecidas: quién es quién por lo que dice cada una.
                mappings = await _check_by_content(meeting_id, organization_id, created_by, chunks, mappings, similar)
                mark("por_contenido")
            stitched = final_chunks.relabel(chunks, mappings)
        else:
            stitched, voice_prints = final_chunks.stitch_words(chunks, mode)
        people = {word.speaker for word in stitched if word.speaker}
        log.info("personas de %s: %d (%s)", meeting_id, len(people), mode)
        await _update_meta(meeting_id, people_stitch={
            "mode": mode, "people": len(people), "chunks": len(chunks), "model": decision.model,
            "similar": [[a, b, round(score, 2)] for a, b, score in similar],
        })
        if mode == "voice" and voice_prints:
            prints = voice_prints  # si no hay, "Mi voz" las saca como antes
        if stitched:
            result = SttResult(words=stitched, entities=final_chunks.entities(chunks))
    except Exception as exc:  # noqa: BLE001 - respaldo: la reunión entera de una vez
        log.warning("pasada por tramos falló en %s, va entera: %s", meeting_id, exc)
    if result is None:
        audio = people_path(meeting_id)
        try:
            await _encode_mp3([path], audio)
        except Exception as exc:  # noqa: BLE001 - sin mp3 no hay pasada con personas
            log.warning("no se pudo preparar el audio de %s para ElevenLabs: %s", meeting_id, exc)
            audio.unlink(missing_ok=True)
            await _release_hold(hold_id)
            return None
        try:
            result = await _scribe(audio, language, vocabulary, decision.model)
        except Exception as exc:  # noqa: BLE001 - respaldo: Groq ahora, personas después
            log.warning("ElevenLabs falló en %s, queda pendiente: %s", meeting_id, exc)
            await _update_meta(meeting_id, people_status="pending", people_retry=retry)
            return None
        audio.unlink(missing_ok=True)
    rows = rows_from_scribe(result, language)
    if not rows:
        # Scribe no oyó nada: no se borra el texto en vivo ni se cobra.
        log.warning("ElevenLabs devolvió una transcripción vacía en %s", meeting_id)
        await _release_hold(hold_id)
        await _update_meta(meeting_id, people_status="failed", people_retry=None)
        return None
    await _charge(meeting_id, organization_id, created_by, retry, result)
    return rows, prints


async def _check_by_content(meeting_id, organization_id, created_by, chunks, mappings, similar):
    """Revisión por contenido de dos voces parecidas (services/speaker_content.py). Nunca corta la pasada."""
    from .. import speaker_content
    from ..ai_settings import resolve_llm
    from ..llm import get_llm_provider
    from ..privacy import protect

    try:
        async with SessionLocal() as db:
            config = await resolve_llm(db, organization_id)
            if config is None:
                return mappings
            provider = get_llm_provider(config.provider, config.api_key, config.model, config.base_url)
            provider = await protect(db, organization_id, provider, meeting_id, created_by)
        return await speaker_content.check(chunks, mappings, similar, provider)
    except Exception:  # noqa: BLE001 - queda lo que dijo la voz
        log.exception("revisión por contenido de %s falló", meeting_id)
        return mappings


async def _charge(
    meeting_id: uuid.UUID, organization_id: uuid.UUID, created_by: uuid.UUID, retry: dict, result: SttResult
) -> None:
    """Anota el consumo y los créditos (solo cuando la separación salió bien).

    Los créditos ya estaban reservados al decidir: la reserva pasa a ser el consumo.
    """
    seconds = (retry["total_ms"] + int(retry.get("offset_ms") or 0)) / 1000
    # El diccionario (keyterms) se cobra solo si se mandó alguno.
    model = retry.get("model") or SCRIBE_MODEL
    cost = plans.stt_cost("elevenlabs", model, seconds, keyterms=retry.get("keyterms", True), entities=True)
    async with SessionLocal() as db:
        hold = await db.get(UsageEvent, uuid.UUID(retry["hold_id"])) if retry.get("hold_id") else None
        if hold is not None:
            hold.quantity = float(seconds)
            hold.cost_usd = cost
            hold.meta = {"covered_by": retry.get("covered_by")}
        else:
            await plans.record_usage(
                db, kind="stt_final", provider="elevenlabs", model=model, unit="audio_seconds",
                quantity=seconds, cost_usd=cost,
                organization_id=organization_id, user_id=created_by, meeting_id=meeting_id,
                credits=retry.get("credits") or 0, meta={"covered_by": retry.get("covered_by")},
            )
        meeting = await db.get(Meeting, meeting_id)
        if meeting is not None:
            meta = {**(meeting.meta or {})}
            meta.pop("people_retry", None)
            meta["people_status"] = "done"
            # Nombres y datos que Scribe detectó: se seudonimizan antes de la IA
            # (services/privacy.py), aunque no estén en ninguna nómina.
            meta["detected_entities"] = [
                {"text": entity.text, "type": entity.entity_type} for entity in result.entities
            ][:200]
            meeting.meta = meta
        await db.commit()


async def retry_pending_people() -> int:
    """Vuelve a pedir la separación de las reuniones que quedaron pendientes.

    Si alguien ya corrigió el transcript a mano (antes o mientras ElevenLabs
    procesaba), no se pisa: se da por terminado sin personas y sin cobrar.
    Si sale bien, la IA vuelve a deducir los nombres y la reunión se vuelve a
    indexar para el chat.
    """
    done = 0
    async with SessionLocal() as db:
        pending = (
            (
                await db.execute(
                    select(Meeting).where(
                        Meeting.deleted_at.is_(None),
                        Meeting.status == "completed",
                        Meeting.meta["people_status"].astext == "pending",
                    )
                    # Las más viejas primero: son las que antes pierden el audio.
                    .order_by(Meeting.created_at)
                )
            )
            .scalars()
            .all()
        )
        jobs = [(m.id, m.organization_id, m.created_by, m.language, dict((m.meta or {}).get("people_retry") or {})) for m in pending]
    for meeting_id, organization_id, created_by, language, retry in jobs:
        audio = people_path(meeting_id)
        if not audio.exists() or not retry:
            # Pasaron las 48 h que se guarda el audio (services/recording.py).
            await _give_up(meeting_id, retry)
            continue
        async with SessionLocal() as db:
            edited = (
                await db.execute(
                    select(TranscriptSegment.id).where(
                        TranscriptSegment.meeting_id == meeting_id, TranscriptSegment.edited.is_(True)
                    ).limit(1)
                )
            ).first()
            meeting = await db.get(Meeting, meeting_id)
            vocabulary = await _vocabulary(db, meeting) if meeting else []
        if edited:
            audio.unlink(missing_ok=True)
            await _release_hold(retry.get("hold_id"))
            await _update_meta(meeting_id, people_status="skipped", people_retry=None)
            continue
        language = stt_language(language)
        try:
            result = await _scribe(audio, language, vocabulary, retry.get("model") or SCRIBE_MODEL)
        except Exception as exc:  # noqa: BLE001 - se vuelve a intentar en la próxima vuelta
            if is_out_of_credit(exc):
                # Sin crédito no es un intento fallido: sigue mientras exista el audio.
                log.warning("personas de %s: sin crédito en ElevenLabs, sigue pendiente", meeting_id)
                continue
            attempts = int(retry.get("attempts") or 1) + 1
            log.warning("reintento de personas %s/%s falló en %s: %s", attempts, MAX_PEOPLE_ATTEMPTS, meeting_id, exc)
            if attempts >= MAX_PEOPLE_ATTEMPTS:
                audio.unlink(missing_ok=True)
                await _give_up(meeting_id, retry)
            else:
                await _update_meta(meeting_id, people_retry={**retry, "attempts": attempts})
            continue
        rows = rows_from_scribe(result, language)
        if not rows:
            audio.unlink(missing_ok=True)
            await _release_hold(retry.get("hold_id"))
            await _update_meta(meeting_id, people_status="failed", people_retry=None)
            continue
        # Los nombres por voz necesitan el audio: se descomprime la copia, se
        # usa y se borra junto con ella.
        pcm = audio.with_name(f"{meeting_id}.people.pcm")
        voices: dict = {}
        try:
            await _decode_mp3(audio, pcm)
            names = await _names(meeting_id, rows, pcm, voices=voices)
        except Exception as exc:  # noqa: BLE001 - sin nombres por voz, sigue igual
            log.warning("sin nombres por voz en el reintento de %s: %s", meeting_id, exc)
            names = {}
        finally:
            pcm.unlink(missing_ok=True)
            audio.unlink(missing_ok=True)
        after = _after_audio(await _live_rows(meeting_id), int(retry.get("total_ms") or 0))
        if not await _replace_transcript(meeting_id, rows + after, names, only_if_unedited=True, voices=voices):
            # Lo corrigieron a mano mientras ElevenLabs procesaba.
            await _release_hold(retry.get("hold_id"))
            await _update_meta(meeting_id, people_status="skipped", people_retry=None)
            continue
        await _charge(meeting_id, organization_id, created_by, retry, result)
        if not await _after_retry(meeting_id, organization_id, created_by):
            await notify_creator(
                meeting_id,
                "Ya está separado quién habló",
                "La transcripción ahora dice quién dijo cada cosa. Si ya tenías el acta y querés que lo tenga "
                "en cuenta, tocá «Regenerar».",
            )
        done += 1
    return done


async def _give_up(meeting_id: uuid.UUID, retry: dict) -> None:
    """No se pudo separar quién habló: vuelve lo reservado y se le avisa a quien grabó."""
    await _release_hold(retry.get("hold_id"))
    await _update_meta(meeting_id, people_status="failed", people_retry=None)
    await notify_creator(
        meeting_id,
        "No se pudo separar quién habló",
        "El servicio que separa las voces no respondió a tiempo. La reunión queda con su texto, sin nombres "
        "por persona, y no gastó créditos. El audio guardado para reintentar ya se borró.",
    )


async def _after_retry(meeting_id: uuid.UUID, organization_id: uuid.UUID, created_by: uuid.UUID) -> bool:
    """Lo que la pasada de la reunión hizo sobre el transcript viejo, de nuevo
    sobre el nuevo: nombres deducidos por la IA e índice del chat.

    True = el análisis no se había hecho todavía: se hace con este texto, y el
    aviso de que la reunión está lista lo manda él.
    """
    from ..catch_up import analyze_if_waiting

    if await analyze_if_waiting(meeting_id):
        return True
    from ..ai_settings import resolve_embeddings, resolve_llm
    from ..llm import get_llm_provider
    from ..privacy import protect
    from ..rag import embed_meeting_segments

    async with SessionLocal() as db:
        llm_config = await resolve_llm(db, organization_id)
        embeddings_config = await resolve_embeddings(db, organization_id)
        provider = None
        if llm_config:
            provider = get_llm_provider(llm_config.provider, llm_config.api_key, llm_config.model, llm_config.base_url)
            provider = await protect(db, organization_id, provider, meeting_id, created_by)
    if provider is not None:
        try:
            await name_speakers(meeting_id, provider)
        except Exception as exc:  # noqa: BLE001 - sin nombres queda "Persona 1"
            log.warning("nombres tras el reintento fallaron en %s: %s", meeting_id, exc)
    if embeddings_config:
        try:
            await embed_meeting_segments(meeting_id, embeddings_config)
        except Exception as exc:  # noqa: BLE001 - el chat queda con el índice viejo
            log.warning("índice tras el reintento falló en %s: %s", meeting_id, exc)
    return False
