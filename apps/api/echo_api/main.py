"""Echo API — aplicación FastAPI.

"The meeting ends. Echo remembers."
"""
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
)
log = logging.getLogger("echo")

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Arranque de la API: corre cada hook de `_STARTUP` en orden.

    Reemplaza a `@app.on_event("startup")`, que FastAPI deprecó. Los hooks
    son funciones de este módulo; ninguno puede impedir que la API levante.
    """
    for hook in _STARTUP:
        await hook()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Echo API",
    version="0.1.0",
    docs_url="/api/docs" if not settings.is_production else None,
    openapi_url="/api/openapi.json" if not settings.is_production else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if settings.is_production:
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


@app.get("/api/health")
async def health():
    from .services.singleton import status as singleton_status

    return {"status": "ok", "service": "echo-api", **singleton_status()}


# Routers
from .routers import auth  # noqa: E402

app.include_router(auth.router)


# Todos los routers, importados de forma explícita. Antes se montaban en un
# loop con `except ModuleNotFoundError: continue`, que se tragaba en silencio
# un router inexistente (`insights`) y también una dependencia faltante
# *dentro* de un router: un pedazo entero de la API podía desaparecer sin un
# solo log. Ahora un import roto hace fallar el arranque y el CI.
from .routers import (  # noqa: E402
    admin,
    admin_billing,
    admin_moves,
    admin_users,
    agenda,
    attachments,
    auth_google,
    billing,
    chat,
    comments,
    contact,
    device_stream,
    devices,
    drive,
    exports,
    external,
    families,
    feedback,
    imports,
    internal_groups,
    levels,
    live,
    meetings,
    memory,
    minutes,
    my_drive,
    my_voice,
    notifications,
    orgs,
    password_reset,
    people,
    projects,
    quality,
    recordings,
    reports,
    search,
    settings_ai,
    sharing,
    tasks,
    transcript,
    ui_usage,
)

ROUTERS = (
    auth_google,
    admin,
    admin_billing,
    billing,
    families,
    attachments,
    drive,
    reports,
    orgs,
    levels,
    meetings,
    live,
    transcript,
    minutes,
    chat,
    projects,
    tasks,
    people,
    search,
    devices,
    device_stream,
    settings_ai,
    sharing,
    comments,
    notifications,
    imports,
    exports,
    memory,
    internal_groups,
    my_drive,
    recordings,
    my_voice,
    contact,
    password_reset,
    external,
    agenda,
    admin_users,
    admin_moves,
    feedback,
    quality,
    ui_usage,
)
for _module in ROUTERS:
    app.include_router(_module.router)


async def _start_recordings_cleanup() -> None:
    """Borra cada media hora las grabaciones vencidas (services/recording.py).

    Las grabaciones están de paso: se suben al Drive de quien grabó o quedan
    para descargar un rato. Sin esta limpieza el disco de la VM se llenaría.
    """
    from .services.background import spawn
    from .services.recording import cleanup_loop

    if settings.echo_env != "test":
        spawn(cleanup_loop(), name="recordings-cleanup")


async def _start_drafts_cleanup() -> None:
    """Borra cada hora los borradores que nunca arrancaron (services/drafts.py)."""
    from .services.background import spawn
    from .services.drafts import cleanup_loop

    if settings.echo_env != "test":
        spawn(cleanup_loop(), name="drafts-cleanup")


async def _start_people_retry() -> None:
    """Reintenta cada 15 min la separación de personas que quedó pendiente
    porque ElevenLabs falló (services/diarization/)."""
    from .services.background import spawn
    from .services.diarization import retry_loop

    if settings.echo_env != "test":
        spawn(retry_loop(), name="people-retry")


async def _start_catch_up() -> None:
    """Hace cada 15 min lo que quedó pendiente por falta de crédito en la IA y
    le avisa a Becode (services/catch_up.py, services/credit_alerts.py)."""
    from .services.background import spawn
    from .services.catch_up import catch_up_loop

    if settings.echo_env != "test":
        spawn(catch_up_loop(), name="catch-up")


async def _start_final_prepass() -> None:
    """Transcribe de a 5 minutos las reuniones que se están grabando, para que
    al finalizar falte poco (services/final_chunks/)."""
    from .services.background import spawn
    from .services.final_chunks import prepass_loop

    if settings.echo_env != "test":
        spawn(prepass_loop(), name="final-prepass")


async def _warm_up_voiceprint() -> None:
    """Carga el modelo de huellas de voz al arrancar (services/voiceprint.py)."""
    import asyncio

    from .services.background import spawn
    from .services.voiceprint import warm_up

    if settings.echo_env != "test":
        spawn(asyncio.to_thread(warm_up), name="voiceprint-warm-up")


async def _start_voice_reminder() -> None:
    """Recuerda en la campanita, cada 3 días, grabar "Mi voz" a quien no la
    tiene (services/voice_reminder.py)."""
    from .services.background import spawn
    from .services.voice_reminder import reminder_loop

    if settings.echo_env != "test":
        spawn(reminder_loop(), name="voice-reminder")


async def _sync_superadmins() -> None:
    """Aplica SUPERADMIN_EMAILS sobre los usuarios existentes.

    Va acá y no en la app para que nadie se ascienda solo: se cambia la
    variable de entorno y se reinicia. Si el usuario todavía no se registró,
    queda marcado en el próximo arranque.

    Nunca puede impedir que la API levante: si esto falla, se loguea y sigue.
    """
    emails = settings.superadmin_email_list
    if not emails:
        return
    try:
        from sqlalchemy import select, update

        from .db import SessionLocal
        from .models import User

        async with SessionLocal() as db:
            await db.execute(update(User).where(User.email.in_(emails)).values(is_superadmin=True))
            # Quien deja de estar en la lista pierde el privilegio.
            await db.execute(
                update(User)
                .where(User.is_superadmin.is_(True), User.email.notin_(emails))
                .values(is_superadmin=False)
            )
            await db.commit()
            found = (
                (await db.execute(select(User.email).where(User.email.in_(emails)))).scalars().all()
            )
        log.info("superadmins activos: %s", ", ".join(sorted(found)) or "ninguno")
        faltan = sorted(set(emails) - set(found))
        if faltan:
            log.info("superadmins declarados sin cuenta todavía: %s", ", ".join(faltan))
    except Exception:
        log.exception("no se pudo sincronizar la lista de superadmins")


async def _start_jobs_sweep() -> None:
    """Rescata los trabajos que cortó un reinicio (services/jobs.py).

    Corre al arrancar y cada 5 minutos: una reunión que quedó en "processing"
    sin latido se vuelve a procesar sola una vez, y un acta en "generating"
    pasa a "failed" con "Regenerar". En tests se llama a mano.
    """
    from .services.background import spawn
    from .services.jobs import sweep_loop

    if settings.echo_env != "test":
        spawn(sweep_loop(), name="jobs-sweep")


async def _start_ui_events_cleanup() -> None:
    """Borra una vez por día las mediciones de uso viejas (services/ui_usage.py)."""
    from .services.background import spawn
    from .services.ui_usage import cleanup_loop

    if settings.echo_env != "test":
        spawn(cleanup_loop(), name="ui-events-cleanup")


async def _start_singleton_check() -> None:
    """Avisa si hay más de un proceso de Echo vivo (services/singleton.py)."""
    from .services.background import spawn
    from .services.singleton import hold_lock_forever

    if settings.echo_env != "test":
        spawn(hold_lock_forever(), name="singleton-lock")


_STARTUP = (
    _sync_superadmins,
    _start_singleton_check,
    _start_jobs_sweep,
    _start_recordings_cleanup,
    _start_drafts_cleanup,
    _start_ui_events_cleanup,
    _start_people_retry,
    _start_catch_up,
    _start_final_prepass,
    _warm_up_voiceprint,
    _start_voice_reminder,
)
