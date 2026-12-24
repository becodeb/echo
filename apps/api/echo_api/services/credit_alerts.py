"""Avisarle a Becode que un proveedor de IA se quedó sin crédito o sin cupo.

Echo sigue andando sin él (services/catch_up.py), y justamente por eso nadie
se enteraba: en diciembre OpenAI estuvo tres semanas sin saldo. Quien recibe
el rechazo lo anota acá con `note` y, en la próxima vuelta, `tell_becode` manda
una campanita a los superadmins y un mail, como mucho una vez por día por
proveedor mientras siga rechazando.
"""
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..models import Notification, OrganizationMember, User

log = logging.getLogger("echo.credit")

KIND = "provider_credit"
REMIND_EVERY = timedelta(days=1)

_MISSING = {
    "ElevenLabs": "Las reuniones salen sin separar quién habló; se reintenta durante 48 horas, lo que se guarda el audio.",
    "OpenAI": "La búsqueda encuentra solo por palabras; el índice por significado se completa solo cuando vuelva.",
    "Claude": "Las reuniones quedan transcriptas, sin acta, resumen ni tareas; se hacen solos cuando vuelva.",
    "Groq": "No hay transcripción en vivo; el audio se guarda y el texto se completa al volver el cupo.",
}

_noted: set[str] = set()
_told: dict[str, datetime] = {}


def _provider(source: str) -> str:
    """De la URL del pedido (o el nombre interno) al nombre que se muestra."""
    host = urlsplit(source).hostname or source
    for key, name in (("elevenlabs", "ElevenLabs"), ("openai.com", "OpenAI"), ("anthropic", "Claude"), ("groq", "Groq")):
        if key in host:
            return name
    return host


def note(source: str) -> None:
    """Un proveedor rechazó un pedido por crédito o cupo."""
    _noted.add(_provider(source))


async def tell_becode(now: datetime | None = None) -> list[str]:
    """Manda los avisos anotados. Devuelve de qué proveedores avisó."""
    from .background import spawn
    from .mailer import send_mail

    now = now or datetime.now(UTC)
    told = []
    for name in sorted(_noted):
        _noted.discard(name)
        if name in _told and now - _told[name] < REMIND_EVERY:
            continue
        title = f"{name} rechaza pedidos por falta de crédito o cupo"
        body = f"{_MISSING.get(name, 'Lo que dependa de ese servicio no sale hasta que vuelva.')} Revisá el saldo de la cuenta."
        async with SessionLocal() as db:
            recent = (
                await db.execute(
                    select(Notification.id)
                    .where(Notification.kind == KIND, Notification.title == title,
                           Notification.created_at > now - REMIND_EVERY)
                    .limit(1)
                )
            ).first()
            _told[name] = now
            if recent:
                continue  # ya se avisó antes de un reinicio
            for admin_id in (await db.execute(select(User.id).where(User.is_superadmin.is_(True)))).scalars().all():
                org_id = (
                    await db.execute(
                        select(OrganizationMember.organization_id).where(OrganizationMember.user_id == admin_id).limit(1)
                    )
                ).scalar_one_or_none()
                if org_id is not None:
                    db.add(Notification(user_id=admin_id, organization_id=org_id, kind=KIND,
                                        title=title, body=body, link="/admin"))
            await db.commit()
        log.warning("%s", title)
        spawn(send_mail(get_settings().sales_email, f"[Echo] {title}", body), name="mail:credit")
        told.append(name)
    return told
