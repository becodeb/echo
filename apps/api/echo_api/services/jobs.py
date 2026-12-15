"""Trabajos largos que tienen que sobrevivir a un reinicio de la API.

El pipeline post-reunión y la generación del acta corren como tareas en la
memoria del proceso. Si la API se reinicia en el medio (un deploy, una caída),
la tarea desaparece y la fila queda para siempre en "processing" o
"generating": nadie más la toca, la UI hace polling sin fin y `finish_meeting`
rechaza la reunión con 409.

Acá hay tres piezas:

- `heartbeat(...)`: mientras un trabajo corre, toca `updated_at` de su fila
  cada `HEARTBEAT_SECONDS`. Un trabajo vivo nunca envejece, aunque una sola
  llamada al LLM tarde diez minutos.
- `sweep_once()`: busca filas en curso cuyo latido se cortó hace más de
  `STALE_MINUTES`. Son de un proceso que murió. Las reuniones se vuelven a
  procesar solas una vez (`MAX_AUTO_RETRIES`); si vuelve a pasar, quedan en
  "failed" con un mensaje claro y el botón "Volver a procesar". Las actas en
  "generating" quedan en "failed" (la UI ofrece "Regenerar"); las que estaban
  en "verifying" ya tienen versión publicada y pasan a "ok".
- `sweep_loop()`: corre `sweep_once()` al arrancar y cada `SWEEP_SECONDS`.

Por qué alcanza con el latido aunque haya dos instancias vivas a la vez (un
deploy de Coolify levanta la nueva antes de bajar la vieja): la vieja sigue
latiendo mientras trabaja, así que la nueva no le roba nada.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from ..db import SessionLocal
from ..models import Meeting, Minutes

log = logging.getLogger("echo.jobs")

HEARTBEAT_SECONDS = 60
# Quince latidos perdidos: holgado para un event loop muy cargado, y mucho
# menos que las 3 horas que hacía falta esperar antes.
STALE_MINUTES = 15
SWEEP_SECONDS = 5 * 60
MAX_AUTO_RETRIES = 1

STALE_MINUTES_MESSAGE = (
    "La generación quedó interrumpida (probablemente el servidor se reinició en el medio). "
    "No se perdió nada del contenido de la reunión: tocá «Regenerar» para volver a intentarlo."
)
STALE_MEETING_MESSAGE = (
    "El procesamiento quedó interrumpido (probablemente el servidor se reinició en el medio). "
    "La transcripción está guardada: tocá «Volver a procesar» para intentarlo de nuevo."
)


async def _touch_meeting(meeting_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        await db.execute(
            update(Meeting)
            .where(Meeting.id == meeting_id, Meeting.status == "processing")
            .values(updated_at=func.now())
        )
        await db.commit()


async def _touch_minutes(meeting_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        await db.execute(
            update(Minutes)
            .where(
                Minutes.meeting_id == meeting_id,
                Minutes.generation_status.in_(("generating", "verifying")),
            )
            .values(updated_at=func.now())
        )
        await db.commit()


@contextlib.asynccontextmanager
async def heartbeat(meeting_id: uuid.UUID, kind: str) -> AsyncIterator[None]:
    """Mantiene viva la fila del trabajo mientras dura el bloque.

    `kind` es "meeting" (pipeline post-reunión) o "minutes" (acta). Un latido
    que falla se loguea y no corta el trabajo: lo peor que puede pasar es que
    el barrido lo dé por muerto, que es lo que pasaba siempre.
    """
    touch = _touch_meeting if kind == "meeting" else _touch_minutes

    async def beat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                await touch(meeting_id)
            except Exception:  # noqa: BLE001 - el latido nunca tira abajo el trabajo
                log.warning("latido fallido %s %s", kind, meeting_id, exc_info=True)

    task = asyncio.create_task(beat(), name=f"heartbeat:{kind}:{meeting_id}")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def sweep_once(*, relaunch: bool = True) -> dict[str, int]:
    """Cierra (o relanza) los trabajos cuyo latido se cortó.

    Devuelve cuántas filas tocó de cada tipo. `relaunch=False` sirve en tests
    para ver la decisión sin correr el pipeline.
    """
    cutoff = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES)
    retried: list[uuid.UUID] = []
    failed = 0
    async with SessionLocal() as db:
        stale_meetings = (
            await db.execute(
                select(Meeting)
                .where(Meeting.status == "processing", Meeting.updated_at < cutoff)
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
        for meeting in stale_meetings:
            state = dict(meeting.processing_state or {})
            retries = int(state.get("auto_retries", 0))
            if retries < MAX_AUTO_RETRIES:
                # Se toca updated_at para que otra instancia no lo relance
                # también mientras ésta arranca.
                meeting.processing_state = {"stage": "queued", "progress": 0, "auto_retries": retries + 1}
                meeting.updated_at = datetime.now(UTC)
                retried.append(meeting.id)
            else:
                meeting.status = "failed"
                meeting.processing_state = {
                    **state,
                    "stage": "failed",
                    "error": STALE_MEETING_MESSAGE,
                }
                failed += 1

        minutes_failed = (
            await db.execute(
                update(Minutes)
                .where(Minutes.generation_status == "generating", Minutes.updated_at < cutoff)
                .values(generation_status="failed", generation_error=STALE_MINUTES_MESSAGE)
            )
        ).rowcount
        # En "verifying" el acta ya está publicada: sólo se perdió la
        # verificación, que no vale una pantalla de error.
        minutes_ok = (
            await db.execute(
                update(Minutes)
                .where(Minutes.generation_status == "verifying", Minutes.updated_at < cutoff)
                .values(generation_status="ok")
            )
        ).rowcount
        await db.commit()

    if relaunch and retried:
        from .background import spawn
        from .pipeline import run_finalize_pipeline

        for meeting_id in retried:
            spawn(run_finalize_pipeline(str(meeting_id)), name=f"finalize-retry:{meeting_id}")

    result = {
        "meetings_retried": len(retried),
        "meetings_failed": failed,
        "minutes_failed": minutes_failed or 0,
        "minutes_ok": minutes_ok or 0,
    }
    if any(result.values()):
        log.warning("trabajos colgados: %s", result)
    return result


async def sweep_loop() -> None:
    while True:
        try:
            await sweep_once()
        except Exception:  # noqa: BLE001 - el barrido sigue aunque una vuelta falle
            log.exception("falló el barrido de trabajos colgados")
        await asyncio.sleep(SWEEP_SECONDS)
