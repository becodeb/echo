"""Grabación del audio completo de una reunión: temporal en la VM, final en Drive.

Echo no se queda con el audio. Mientras dura la reunión, el WebSocket en vivo
(routers/live.py) agrega el PCM16 mono 16 kHz que recibe a `<id>.pcm`: es el
audio de trabajo, que al finalizar sirve para separar quién habló escuchando
la reunión entera (services/diarization/). Cuando termina el procesamiento,
`finalize_recording` lo cierra:

1. Si la reunión NO se graba, lo borra y listo.
2. Si se graba (opción explícita por reunión), lo pasa a mp3 (≈14 MB por hora
   de reunión), borra el PCM y lo sube al Drive personal de quien grabó.
   Subido, se borra el mp3.
3. Si esa persona no tiene Drive conectado (o Drive falla), el mp3 queda para
   descargar `recording_ttl_hours` y después `cleanup_recordings` lo borra.

Estados de `meeting.recording["status"]`: recording, processing, uploaded,
download, expired, discarded, empty, failed.
"""
import asyncio
import logging
import shutil
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..models import Meeting
from .stt.channels import downmix, split_channels

log = logging.getLogger("echo.recording")

SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # PCM16 mono
MP3_MIME = "audio/mpeg"
# Un PCM que no se toca hace este tiempo es de una reunión que nunca se
# finalizó (se cerró la pestaña y nadie volvió): se borra igual.
ORPHAN_PCM_HOURS = 24
# El audio guardado para reintentar la separación de personas (ElevenLabs
# caído) o el texto (Groq caído) no se guarda más que esto.
PEOPLE_RETRY_HOURS = 48


def recordings_dir() -> Path:
    path = Path(get_settings().recordings_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def pcm_path(meeting_id: uuid.UUID) -> Path:
    return recordings_dir() / f"{meeting_id}.pcm"


def mp3_path(meeting_id: uuid.UUID) -> Path:
    return recordings_dir() / f"{meeting_id}.mp3"


def is_enabled(recording: dict | None) -> bool:
    return bool(recording and recording.get("enabled"))


class PcmWriter:
    """Agrega el audio que llega por el WebSocket al archivo de la reunión.

    Siempre en mono: si viene estéreo (micrófono + sistema) se mezcla, que es
    lo que se quiere escuchar después.
    """

    def __init__(self, meeting_id: uuid.UUID):
        self._file = open(pcm_path(meeting_id), "ab")  # noqa: SIM115 - vive lo que dura el WS

    def write(self, pcm16: bytes, channels: int) -> None:
        if channels == 2:
            left, right = split_channels(pcm16)
            pcm16 = downmix(left, right)
        self._file.write(pcm16)
        # Al disco en cada frame (100 ms): la transcripción final lee este
        # archivo apenas se toca "Finalizar", con el WebSocket todavía abierto,
        # y con el buffer de Python le faltaban los últimos frames.
        self.flush()

    def flush(self) -> None:
        try:
            self._file.flush()
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._file.close()
        except OSError:
            pass


async def update_state(meeting_id: uuid.UUID, **changes) -> dict | None:
    """Mezcla `changes` en meeting.recording y lo guarda. Devuelve el estado nuevo."""
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None:
            return None
        state = {**(meeting.recording or {}), **changes}
        meeting.recording = state
        await db.commit()
        return state


async def _to_mp3(source: Path, target: Path) -> None:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", str(source),
        "-codec:a", "libmp3lame", "-b:a", "32k", str(target),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError((stderr or b"").decode(errors="ignore")[-300:] or "ffmpeg falló")


def _expires_at() -> str:
    hours = get_settings().recording_ttl_hours
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


async def finalize_recording(meeting_id: uuid.UUID) -> None:
    """Cierra el audio de la reunión: se borra, o (si se graba) mp3 a Drive o descarga.

    La llama el pipeline al terminar, pase lo que pase (services/pipeline.py):
    tiene que andar aunque no haya transcript ni IA configurada.
    """
    source = pcm_path(meeting_id)
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None or not is_enabled(meeting.recording):
            # Solo era audio de trabajo: ya se usó, se borra.
            source.unlink(missing_ok=True)
            return

    if not source.exists() and (meeting.recording or {}).get("status") not in (None, "recording"):
        # Ya se había cerrado: es el análisis que se hace después (services/catch_up.py).
        return
    if not source.exists() or source.stat().st_size == 0:
        source.unlink(missing_ok=True)
        await update_state(meeting_id, status="empty")
        return

    await update_state(meeting_id, status="processing")
    target = mp3_path(meeting_id)
    try:
        await _to_mp3(source, target)
    except Exception as exc:  # noqa: BLE001 - la falla queda en el estado
        log.warning("recording: no se pudo convertir %s: %s", meeting_id, exc)
        # El PCM se conserva para reintentar; la limpieza lo borra si nadie lo hace.
        await update_state(meeting_id, status="failed", error="No se pudo preparar el audio.")
        return
    duration = int(source.stat().st_size / BYTES_PER_SECOND)
    source.unlink(missing_ok=True)
    await update_state(
        meeting_id,
        status="download",
        duration_seconds=duration,
        size_bytes=target.stat().st_size,
        expires_at=_expires_at(),
        error=None,
    )
    await upload_to_drive(meeting_id)


async def upload_to_drive(meeting_id: uuid.UUID, user_id: uuid.UUID | None = None) -> dict | None:
    """Sube el mp3 a Drive y lo borra de acá.

    Las reuniones con familias van a la carpeta de la reunión en el Drive de
    la sede, junto al acta. Las internas, o si la sede no conectó Drive, al
    Drive personal de quien grabó (o de `user_id`, que lo pide a mano).
    Sin ninguna conexión no hace nada: el archivo sigue disponible para
    descargar hasta que venza. Una falla de Drive tampoco lo borra.
    """
    from .drive import (
        DriveError,
        get_connection,
        get_user_connection,
        upload_recording,
        upload_recording_to_org,
    )

    target = mp3_path(meeting_id)
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None or not target.exists():
            return None
        connection = None
        if user_id is None and meeting.kind != "interna":
            connection = await get_connection(db, meeting.organization_id)
        upload = upload_recording_to_org
        if connection is None:
            owner = user_id or uuid.UUID((meeting.recording or {}).get("user_id") or str(meeting.created_by))
            connection = await get_user_connection(db, owner)
            upload = upload_recording
        if connection is None:
            return meeting.recording
        try:
            url = await upload(db, connection, meeting, target)
        except DriveError as exc:
            connection.last_error = str(exc)
            await db.commit()
            return await update_state(meeting_id, error=str(exc))
        except Exception:  # noqa: BLE001 - nunca perder el archivo por una falla de Drive
            log.exception("recording: falla inesperada subiendo %s", meeting_id)
            return await update_state(meeting_id, error="No se pudo subir a Drive. Descargalo desde acá.")
        connection.last_error = None
        await db.commit()
    target.unlink(missing_ok=True)
    return await update_state(
        meeting_id, status="uploaded", drive_url=url, expires_at=None, error=None
    )


async def discard_file(meeting_id: uuid.UUID) -> dict | None:
    mp3_path(meeting_id).unlink(missing_ok=True)
    pcm_path(meeting_id).unlink(missing_ok=True)
    return await update_state(meeting_id, status="discarded", expires_at=None)


async def cleanup_recordings() -> int:
    """Borra lo vencido: mp3 pasado de plazo y PCM de reuniones abandonadas."""
    removed = 0
    now = datetime.now(UTC)
    folder = recordings_dir()
    mp3s: dict[uuid.UUID, Path] = {}
    for path in folder.iterdir():
        if path.is_dir() and path.name.endswith(".chunks"):
            # Tramos de la pasada final (services/final_chunks/) de una
            # reunión que nunca se finalizó.
            if time.time() - path.stat().st_mtime > ORPHAN_PCM_HOURS * 3600:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
            continue
        if path.name.endswith((".people.mp3", ".text.mp3", ".text.pcm")):
            # Copias para reintentar la separación de personas o el texto
            # (services/diarization/): los reintentos las borran; si
            # quedaron colgadas, no pasan de las 48 h.
            if time.time() - path.stat().st_mtime > PEOPLE_RETRY_HOURS * 3600:
                path.unlink(missing_ok=True)
                removed += 1
            continue
        try:
            meeting_id = uuid.UUID(path.stem)
        except ValueError:
            continue
        if path.suffix == ".pcm":
            if time.time() - path.stat().st_mtime > ORPHAN_PCM_HOURS * 3600:
                path.unlink(missing_ok=True)
                removed += 1
        elif path.suffix == ".mp3":
            mp3s[meeting_id] = path
    if not mp3s:
        return removed

    async with SessionLocal() as db:
        rows = (await db.execute(select(Meeting).where(Meeting.id.in_(list(mp3s))))).scalars().all()
        by_id = {meeting.id: meeting for meeting in rows}
        for meeting_id, path in mp3s.items():
            meeting = by_id.get(meeting_id)
            expires = (meeting.recording or {}).get("expires_at") if meeting else None
            expired = True
            if expires:
                try:
                    expired = datetime.fromisoformat(expires) < now
                except ValueError:
                    expired = True
            elif meeting is not None:
                # Sin fecha: de una corrida vieja. Se mide por la edad del archivo.
                hours = get_settings().recording_ttl_hours
                expired = time.time() - path.stat().st_mtime > hours * 3600
            if not expired:
                continue
            path.unlink(missing_ok=True)
            removed += 1
            if meeting is not None:
                meeting.recording = {**(meeting.recording or {}), "status": "expired", "expires_at": None}
        await db.commit()
    return removed


async def cleanup_loop(interval_seconds: int = 1800) -> None:
    while True:
        try:
            removed = await cleanup_recordings()
            if removed:
                log.info("recording: %s archivos vencidos borrados", removed)
        except Exception:  # noqa: BLE001 - la limpieza nunca tira abajo la API
            log.exception("recording: falló la limpieza")
        await asyncio.sleep(interval_seconds)
