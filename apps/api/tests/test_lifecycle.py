"""Regresiones del ciclo de vida de recursos.

Tres fallas que no rompían ningún test porque ninguna deja excepción: el
import leía el archivo entero a RAM antes de validarlo (muere el proceso, no
la request), las tareas de fondo se podían perder por el garbage collector, y
los estados "generating"/"processing" no tenían quién los cerrara si la API se
reiniciaba en el medio.

Cada test de acá está escrito para fallar si se revierte el arreglo, no para
confirmar que el código actual hace lo que hace.
"""
import asyncio
import gc
import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from conftest import EchoTestUser


# ── Bloqueante 4: el import no puede materializar el archivo entero ──


class _FakeUpload:
    """UploadFile de mentira que mide cuánto se leyó DE VERDAD.

    El punto del test no es el código de estado: es que el servidor nunca
    llegue a tener el archivo completo. Por eso este fake cuenta los bytes
    servidos y el tamaño de la lectura más grande que le pidieron.
    """

    def __init__(self, total_bytes: int, filename: str = "grande.mp3"):
        self.filename = filename
        self._left = total_bytes
        self.served = 0
        self.biggest_read = 0

    async def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            # Así se comportaba el código viejo: pedir todo de una. Si alguien
            # lo reintroduce, el contador de abajo lo delata.
            size = self._left
        self.biggest_read = max(self.biggest_read, size)
        take = min(size, self._left)
        self._left -= take
        self.served += take
        return b"\0" * take


def test_import_rechaza_el_sobredimensionado_sin_leerlo_entero():
    from fastapi import HTTPException

    from echo_api.routers.imports import UPLOAD_CHUNK_BYTES, _spool_upload

    max_bytes = 3 * UPLOAD_CHUNK_BYTES
    upload = _FakeUpload(total_bytes=64 * UPLOAD_CHUNK_BYTES)  # 64 MiB "subidos"
    antes = set(os.listdir(tempfile.gettempdir()))

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(_spool_upload(upload, ".mp3", max_bytes))

    assert excinfo.value.status_code == 413
    # Nunca pidió más de un chunk de una sentada.
    assert upload.biggest_read <= UPLOAD_CHUNK_BYTES
    # Y cortó apenas pasó el límite, en vez de consumir los 64 MiB.
    assert upload.served <= max_bytes + UPLOAD_CHUNK_BYTES
    # PRIVACY: el upload rechazado no deja restos en disco.
    nuevos = set(os.listdir(tempfile.gettempdir())) - antes
    assert not [n for n in nuevos if n.endswith(".mp3")]


def test_import_acepta_el_que_entra_y_deja_la_ruta_no_los_bytes():
    """Contraprueba: dentro del límite el archivo se vuelca completo a disco."""
    from echo_api.routers.imports import UPLOAD_CHUNK_BYTES, _remove, _spool_upload

    tamanio = UPLOAD_CHUNK_BYTES * 2 + 123
    upload = _FakeUpload(total_bytes=tamanio)
    path, total = asyncio.run(_spool_upload(upload, ".mp3", max_bytes=10 * UPLOAD_CHUNK_BYTES))
    try:
        assert total == tamanio
        assert os.path.getsize(path) == tamanio
    finally:
        _remove(path)
    assert not os.path.exists(path)


def test_import_corta_por_content_length_antes_de_leer(client, monkeypatch):
    """El atajo del header: 413 sin tocar el cuerpo.

    Es un atajo y no la defensa: el header lo escribe el cliente. La defensa
    real la cubre el test de _spool_upload de arriba.
    """
    from echo_api.config import get_settings
    import echo_api.routers.imports as imports_module
    from echo_api.services.ai_settings import SttConfig

    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)

    async def fake_resolve_stt(db, org_id):
        return SttConfig(provider="fake", model=None, api_key="x")

    monkeypatch.setattr(imports_module, "resolve_stt", fake_resolve_stt)

    user = EchoTestUser(client, name="Importa", org_name="Org Import")
    user.make_paid()
    meeting_id = client.post(
        "/api/meetings", json={"title": "Audio grande"}, headers=user.headers
    ).json()["id"]

    response = client.post(
        f"/api/meetings/{meeting_id}/import",
        files={"file": ("grande.mp3", b"\0" * (2 * 1024 * 1024), "audio/mpeg")},
        headers=user.headers,
    )
    assert response.status_code == 413
    assert "1 MB" in response.json()["detail"]
    # La reunión no puede haber quedado marcada como en proceso por un upload
    # que se rechazó.
    meeting = client.get(f"/api/meetings/{meeting_id}", headers=user.headers).json()
    assert meeting["status"] == "draft"


# ── Bloqueante 5: las tareas de fondo tienen que sobrevivir al GC ──


def test_spawn_retiene_la_tarea_y_loguea_su_error(caplog):
    from echo_api.services import background

    async def escenario():
        arranco = asyncio.Event()

        async def falla():
            arranco.set()
            await asyncio.sleep(0)
            raise RuntimeError("se cayó el proveedor")

        task = background.spawn(falla(), name="tarea-de-prueba")
        assert background.pending_count() == 1

        # Lo que rompía antes: el llamador suelta la única referencia fuerte.
        # Acá el set del módulo la sostiene igual.
        del task
        gc.collect()
        assert background.pending_count() == 1

        await arranco.wait()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if background.pending_count() == 0:
                break
        # Terminada, se descarta sola: el set no crece para siempre.
        assert background.pending_count() == 0

    with caplog.at_level(logging.ERROR, logger="echo.background"):
        asyncio.run(escenario())

    # Y la falla dejó rastro: antes moría en absoluto silencio.
    assert "tarea-de-prueba" in caplog.text
    assert "se cayó el proveedor" in caplog.text


def test_spawn_no_ensucia_el_log_cuando_la_tarea_sale_bien(caplog):
    """Contraprueba: sin error no hay log de error."""
    from echo_api.services import background

    async def escenario():
        async def ok():
            return 42

        task = background.spawn(ok(), name="tarea-sana")
        assert await task == 42
        await asyncio.sleep(0)
        assert background.pending_count() == 0

    with caplog.at_level(logging.ERROR, logger="echo.background"):
        asyncio.run(escenario())
    assert "tarea-sana" not in caplog.text


# ── Bloqueante 6: el watchdog cierra lo vencido y sólo lo vencido ──


def _sql(statements: list[tuple[str, dict]]) -> None:
    async def go():
        from echo_api.db import SessionLocal

        async with SessionLocal() as db:
            for statement, params in statements:
                await db.execute(text(statement), params)
            await db.commit()

    asyncio.run(go())


def _fetch(statement: str, params: dict) -> dict:
    async def go():
        from echo_api.db import SessionLocal

        async with SessionLocal() as db:
            row = (await db.execute(text(statement), params)).mappings().first()
            return dict(row) if row else {}

    return asyncio.run(go())


def _preparar_trabajo(client, user, titulo: str, edad: timedelta) -> tuple[str, str]:
    """Crea una reunión en 'processing' y su acta en 'generating', envejecidas."""
    meeting_id = client.post(
        "/api/meetings", json={"title": titulo}, headers=user.headers
    ).json()["id"]
    minutes_id = str(uuid.uuid4())
    momento = datetime.now(UTC) - edad
    _sql(
        [
            (
                "UPDATE meetings SET status = 'processing', processing_state = '{}'::jsonb, "
                "updated_at = :momento WHERE id = :mid",
                {"momento": momento, "mid": meeting_id},
            ),
            (
                "INSERT INTO minutes (id, meeting_id, organization_id, status, current_version, "
                "generation_status, generation_started_at, created_at, updated_at) "
                "VALUES (:id, :mid, :org, 'draft', 0, 'generating', :momento, now(), now())",
                {
                    "id": minutes_id,
                    "mid": meeting_id,
                    "org": user.org_id,
                    "momento": momento,
                },
            ),
        ]
    )
    return meeting_id, minutes_id


def _preparar_vencido(client, user, titulo: str, edad: timedelta, retries: int = 0) -> tuple[str, str]:
    meeting_id, minutes_id = _preparar_trabajo(client, user, titulo, edad)
    momento = datetime.now(UTC) - edad
    _sql(
        [
            (
                "UPDATE meetings SET processing_state = CAST(:state AS jsonb) WHERE id = :mid",
                {"state": f'{{"auto_retries": {retries}}}', "mid": meeting_id},
            ),
            ("UPDATE minutes SET updated_at = :momento WHERE id = :id", {"momento": momento, "id": minutes_id}),
        ]
    )
    return meeting_id, minutes_id


def test_barrido_relanza_una_vez_y_despues_falla(client):
    from echo_api.services.jobs import STALE_MINUTES, sweep_once

    user = EchoTestUser(client, name="Watchdog", org_name="Org Watchdog")
    vieja = timedelta(minutes=STALE_MINUTES + 5)
    primera, acta_vencida = _preparar_vencido(client, user, "Primera vez", vieja)
    segunda, _ = _preparar_vencido(client, user, "Ya reintentada", vieja, retries=1)
    # Contraprueba: lo que sigue latiendo no se toca.
    fresca, acta_fresca = _preparar_trabajo(client, user, "En curso", timedelta(minutes=2))

    result = asyncio.run(sweep_once(relaunch=False))
    assert result["meetings_retried"] >= 1
    assert result["meetings_failed"] >= 1

    reintento = _fetch("SELECT status, processing_state FROM meetings WHERE id = :id", {"id": primera})
    assert reintento["status"] == "processing"
    assert reintento["processing_state"]["auto_retries"] == 1

    rendida = _fetch("SELECT status, processing_state FROM meetings WHERE id = :id", {"id": segunda})
    assert rendida["status"] == "failed"
    # El mensaje es para una persona: dice qué tocar.
    assert "Volver a procesar" in rendida["processing_state"]["error"]

    acta = _fetch("SELECT generation_status, generation_error FROM minutes WHERE id = :id", {"id": acta_vencida})
    assert acta["generation_status"] == "failed"
    assert "Regenerar" in acta["generation_error"]

    assert _fetch("SELECT status FROM meetings WHERE id = :id", {"id": fresca})["status"] == "processing"
    acta_ok = _fetch("SELECT generation_status FROM minutes WHERE id = :id", {"id": acta_fresca})
    assert acta_ok["generation_status"] == "generating"


def test_barrido_deja_leer_un_acta_cortada_en_la_verificacion(client):
    from echo_api.services.jobs import STALE_MINUTES, sweep_once

    user = EchoTestUser(client, name="Verif", org_name="Org Verif")
    _, minutes_id = _preparar_vencido(client, user, "Verificando", timedelta(minutes=STALE_MINUTES + 5))
    _sql([("UPDATE minutes SET generation_status = 'verifying' WHERE id = :id", {"id": minutes_id})])
    asyncio.run(sweep_once(relaunch=False))
    acta = _fetch("SELECT generation_status FROM minutes WHERE id = :id", {"id": minutes_id})
    assert acta["generation_status"] == "ok"


def test_el_latido_mantiene_viva_la_reunion(client, monkeypatch):
    from echo_api.services import jobs

    user = EchoTestUser(client, name="Latido", org_name="Org Latido")
    meeting_id, _ = _preparar_trabajo(client, user, "Latiendo", timedelta(hours=1))
    monkeypatch.setattr(jobs, "HEARTBEAT_SECONDS", 0.05)

    async def escenario():
        async with jobs.heartbeat(uuid.UUID(meeting_id), "meeting"):
            await asyncio.sleep(0.3)

    asyncio.run(escenario())
    row = _fetch("SELECT updated_at FROM meetings WHERE id = :id", {"id": meeting_id})
    assert row["updated_at"] > datetime.now(UTC) - timedelta(minutes=1)


def test_volver_a_procesar_una_reunion_fallida(client, monkeypatch):
    from echo_api.routers import meetings as meetings_router

    corridas: list[str] = []

    async def fake_pipeline(meeting_id: str) -> None:
        corridas.append(meeting_id)

    monkeypatch.setattr(meetings_router, "run_finalize_pipeline", fake_pipeline)
    user = EchoTestUser(client, name="Repro", org_name="Org Repro")
    meeting_id = client.post("/api/meetings", json={"title": "Falló"}, headers=user.headers).json()["id"]

    # Una reunión que no falló no se reprocesa.
    assert client.post(f"/api/meetings/{meeting_id}/reprocess", headers=user.headers).status_code == 409

    _sql([("UPDATE meetings SET status = 'failed' WHERE id = :id", {"id": meeting_id})])
    response = client.post(f"/api/meetings/{meeting_id}/reprocess", headers=user.headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "processing"
    assert corridas == [meeting_id]
