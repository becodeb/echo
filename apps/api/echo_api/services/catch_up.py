"""Ponerse al día cuando vuelve el crédito de la IA.

Quedarse sin saldo en un proveedor no pierde nada: lo que faltó queda anotado
y se hace después, solo.

- **Análisis** (Claude): el acta, el resumen y las tareas que no salieron
  quedan en `meeting.meta["analysis_pending"]["parts"]` (services/pipeline.py).
  Antes de relanzar se prueba el proveedor con un pedido mínimo, así una
  reunión no pasa a "procesando" cada 15 minutos para nada. Se hace solo lo
  que faltó: el acta que alguien ya generó a mano no se pisa.
- **Índice de búsqueda** (OpenAI): los tramos sin vector de reuniones
  terminadas. Mientras tanto se busca por palabras (services/rag.py).

El audio que espera a ElevenLabs o a Groq se reintenta aparte
(services/diarization/), porque tiene fecha de vencimiento.
"""
import asyncio
import logging
import uuid

from sqlalchemy import exists, select, update

from ..db import SessionLocal
from ..models import Meeting, TranscriptSegment
from . import credit_alerts
from .ai_settings import LLMConfig, resolve_embeddings, resolve_llm
from .embeddings import EmbeddingsCreditError
from .llm import get_llm_provider
from .llm.base import reasoning
from .rag import embed_meeting_segments

log = logging.getLogger("echo.catch_up")

EVERY_SECONDS = 15 * 60
INDEX_PER_ROUND = 50
# Una reunión que no se puede indexar por otro motivo no frena a las demás.
INDEX_MAX_FAILURES = 3
_index_failures: dict[uuid.UUID, int] = {}


async def _answers(config: LLMConfig) -> bool:
    """El proveedor contesta (un pedido mínimo, sin datos de nadie)."""
    try:
        provider = get_llm_provider(config.provider, config.api_key, config.model, config.base_url)
        with reasoning("none"):
            await provider.chat("Respondé solo: ok", [{"role": "user", "content": "ok"}], max_tokens=500)
    except Exception as exc:  # noqa: BLE001 - se prueba de nuevo en la próxima vuelta
        log.info("la IA todavía no responde: %s", exc)
        return False
    return True


async def _analyze(meeting_id: uuid.UUID) -> bool:
    """Corre el análisis pendiente. False = otro proceso ya la tomó (o se borró)."""
    from .pipeline import run_finalize_pipeline

    async with SessionLocal() as db:
        taken = await db.execute(
            update(Meeting)
            .where(Meeting.id == meeting_id, Meeting.status == "completed", Meeting.deleted_at.is_(None))
            .values(status="processing", processing_state={"stage": "queued", "progress": 0})
        )
        await db.commit()
    if not taken.rowcount:
        return False
    await run_finalize_pipeline(str(meeting_id))
    return True


async def analyze_pending() -> int:
    """Hace el análisis que quedó pendiente por falta de crédito."""
    done = 0
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(Meeting.id, Meeting.organization_id)
                .where(
                    Meeting.status == "completed",
                    Meeting.deleted_at.is_(None),
                    Meeting.meta["analysis_pending"].astext.is_not(None),
                )
                .order_by(Meeting.created_at)
            )
        ).all()
        jobs = [(meeting_id, await resolve_llm(db, org_id)) for meeting_id, org_id in rows]
    answers: dict[tuple, bool] = {}
    for meeting_id, config in jobs:
        if config is None:
            continue
        key = (config.provider, config.model, config.api_key, config.base_url)
        if key not in answers:
            answers[key] = await _answers(config)
        if answers[key] and await _analyze(meeting_id):
            done += 1
    return done


async def analyze_if_waiting(meeting_id: uuid.UUID) -> bool:
    """Llegó el texto de una reunión que había terminado sin nada que analizar
    (sin crédito ni para el en vivo): recién ahora se hace el acta y lo demás."""
    from .pipeline import ANALYSIS_PARTS

    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is not None and (meeting.meta or {}).get("analysis_pending"):
            return True  # espera el crédito: `analyze_pending` lo hace con este texto
        if meeting is None or "sin_transcript" not in ((meeting.processing_state or {}).get("skipped") or []):
            return False
        meeting.meta = {**(meeting.meta or {}), "analysis_pending": {"parts": list(ANALYSIS_PARTS)}}
        await db.commit()
    return await _analyze(meeting_id)


async def index_pending() -> int:
    """Completa el índice de búsqueda de las reuniones que quedaron sin él."""
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(Meeting.id, Meeting.organization_id)
                .where(
                    Meeting.status == "completed",
                    Meeting.deleted_at.is_(None),
                    Meeting.id.not_in([key for key, count in _index_failures.items() if count >= INDEX_MAX_FAILURES]),
                    exists().where(
                        TranscriptSegment.meeting_id == Meeting.id,
                        TranscriptSegment.is_final.is_(True),
                        TranscriptSegment.embedding.is_(None),
                    ),
                )
                .order_by(Meeting.created_at.desc())
                .limit(INDEX_PER_ROUND)
            )
        ).all()
        jobs = [(meeting_id, await resolve_embeddings(db, org_id)) for meeting_id, org_id in rows]
    done = 0
    for meeting_id, config in jobs:
        if config is None:
            continue
        try:
            await embed_meeting_segments(meeting_id, config)
        except EmbeddingsCreditError:
            log.info("índice: todavía sin crédito, quedan pendientes")
            break
        except Exception as exc:  # noqa: BLE001 - las demás siguen
            _index_failures[meeting_id] = _index_failures.get(meeting_id, 0) + 1
            log.warning("índice pendiente falló en %s: %s", meeting_id, exc)
            continue
        _index_failures.pop(meeting_id, None)
        done += 1
    return done


async def catch_up_loop() -> None:
    while True:
        await asyncio.sleep(EVERY_SECONDS)
        for what, step in (("análisis", analyze_pending), ("índice", index_pending), ("avisos", credit_alerts.tell_becode)):
            try:
                done = await step()
                if done:
                    log.info("al día: %s %s", what, done)
            except Exception:  # noqa: BLE001 - el loop nunca se cae
                log.exception("al día: falló %s", what)
