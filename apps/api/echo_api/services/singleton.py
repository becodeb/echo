"""Aviso fuerte cuando hay más de un proceso de Echo vivo a la vez.

Dos piezas viven en la memoria de un único proceso: el bus de eventos en vivo
(`live_bus.py`) y el rate limit (`deps.py`). Con dos workers o dos réplicas
todo "anda" pero la transcripción en vivo deja de verse y el rate limit se
divide, sin un solo error (ver README, "Echo corre en UN SOLO proceso").

Cada proceso intenta tomar un advisory lock de Postgres y lo sostiene mientras
vive. Si no lo consigue es porque otro proceso lo tiene. Durante un deploy de
Coolify las dos instancias conviven un rato a propósito, así que no se aborta
el arranque: se reintenta durante `GRACE_SECONDS` y recién después se loguea
un ERROR (repetido cada tanto) y `/api/health` lo informa.
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import text

log = logging.getLogger("echo.singleton")

# Número fijo y arbitrario: identifica "el proceso de Echo" en pg_locks.
LOCK_KEY = 7_265_301_001
GRACE_SECONDS = 5 * 60
RETRY_SECONDS = 30
NAG_SECONDS = 10 * 60

_state = {"holder": False, "checked": False}


def status() -> dict[str, bool]:
    """Para /api/health: `single_instance` es False sólo si ya se confirmó otro."""
    return {"single_instance": _state["holder"] or not _state["checked"]}


async def hold_lock_forever() -> None:
    from ..db import engine

    waited = 0
    last_nag = -NAG_SECONDS
    while True:
        try:
            async with engine.connect() as conn:
                got = (await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})).scalar()
                if got:
                    _state.update(holder=True, checked=True)
                    log.info("proceso único de Echo confirmado")
                    # La conexión queda abierta: el lock vive lo que vive ella.
                    while True:
                        await asyncio.sleep(60)
                        await conn.execute(text("SELECT 1"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - perder la conexión no tira la API; se reintenta
            log.warning("no se pudo sostener el lock de proceso único", exc_info=True)
            _state["holder"] = False
        await asyncio.sleep(RETRY_SECONDS)
        waited += RETRY_SECONDS
        if waited >= GRACE_SECONDS:
            _state["checked"] = True
            if waited - last_nag >= NAG_SECONDS:
                last_nag = waited
                log.error(
                    "HAY OTRO PROCESO DE ECHO VIVO hace más de %s minutos. La transcripción en vivo "
                    "y el rate limit no funcionan con más de un proceso: revisá --workers y las "
                    "réplicas (README, «Echo corre en UN SOLO proceso»).",
                    waited // 60,
                )
