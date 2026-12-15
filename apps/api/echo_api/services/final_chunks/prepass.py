"""La pasada previa: transcribir tramos mientras la reunión sigue."""
import asyncio
import logging
import time

from ..recording import pcm_path
from .cache import cached
from .common import BYTES_PER_MS, CHUNK_MS, EARLY_MS, _in_flight, extend_plan, spans
from .transcription import grow_first, transcribe

log = logging.getLogger("echo.final_chunks")



# ── Mientras se graba ────────────────────────────────────────────

PREPASS_EVERY_SECONDS = 20


async def _prepass_once() -> None:
    """Para cada reunión que se está grabando, transcribe los tramos completos que falten."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from ...config import get_settings
    from ...db import SessionLocal
    from ...models import Meeting
    from .. import plans
    from ..ai_settings import resolve_stt
    from ..diarization.common import _groq_key, _vocabulary
    from ..stt.base import get_stt_provider
    from ..stt.channels import stt_language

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
