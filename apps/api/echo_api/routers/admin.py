"""Panel de superadmin: ver todas las organizaciones y configurarles la IA.

Esto es transversal a la instalación, no a una organización, así que no usa
get_org_context ni el header X-Organization-Id: un superadmin no es miembro de
las organizaciones que administra.

El superadmin nunca lee una API key: la carga y la ve enmascarada, igual que
en Ajustes → IA. Lo que se guarda va cifrado con la misma clave de siempre.
"""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import get_current_user
from ..models import (
    LEVELS,
    Meeting,
    OrgAISettings,
    Organization,
    OrganizationMember,
    ServerAISettings,
    User,
)
from ..security import decrypt_secret, encrypt_secret, mask_secret
from ..services import meeting_move, org_join
from ..services.ai_settings import resolve_llm
from ..services.llm import LLMError, get_llm_provider
from ..services.audit import audit

router = APIRouter(prefix="/api/admin", tags=["admin"])

LLM_PROVIDERS = ["anthropic", "gemini", "groq", "openrouter", "orcarouter", "gmi", "vercel", "deepseek", "ollama"]


async def get_superadmin(user: User = Depends(get_current_user)) -> User:
    if not user.is_superadmin:
        # 404 y no 403: para quien no es superadmin, este panel no existe.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontrado")
    return user


class AdminOrgOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    members: int
    meetings: int
    # Qué LLM va a usar esta organización ahora mismo, ya resolviendo el
    # fallback al default del servidor. Sin esto no se distingue "configurada"
    # de "viviendo del default", que es justo lo que se quiere ver acá.
    llm_provider: str | None
    llm_model: str | None
    llm_api_key_masked: str | None
    uses_own_key: bool
    # Dominios o emails que se unen solos (services/org_join.py).
    join_rules: list[str] = []
    # Plan (models/billing.py) y topes propios.
    plan: str = "base"
    is_personal: bool = False
    limits: dict = {}
    # Para ver de un vistazo qué sedes están vivas.
    last_meeting_at: datetime | None = None


class AdminOrgAIIn(BaseModel):
    llm_provider: str | None = None
    llm_model: str | None = Field(default=None, max_length=120)
    # None = no tocar, "" = borrar la key y volver al default del servidor.
    llm_api_key: str | None = Field(default=None, max_length=500)
    llm_base_url: str | None = Field(default=None, max_length=300)


@router.get("/organizations", response_model=list[AdminOrgOut])
async def list_organizations(
    _: User = Depends(get_superadmin), db: AsyncSession = Depends(get_db)
):
    orgs = (
        (
            await db.execute(
                select(Organization)
                .where(Organization.deleted_at.is_(None))
                .order_by(Organization.created_at)
            )
        )
        .scalars()
        .all()
    )

    # Conteos en dos consultas agregadas y no una por organización.
    member_counts = dict(
        (
            await db.execute(
                select(OrganizationMember.organization_id, func.count())
                .group_by(OrganizationMember.organization_id)
            )
        ).all()
    )
    meeting_counts: dict[uuid.UUID, int] = {}
    last_meetings: dict[uuid.UUID, datetime] = {}
    for org_id, count, last in (
        await db.execute(
            select(Meeting.organization_id, func.count(), func.max(Meeting.created_at))
            .where(Meeting.deleted_at.is_(None))
            .group_by(Meeting.organization_id)
        )
    ).all():
        meeting_counts[org_id] = count
        last_meetings[org_id] = last
    settings_rows = {
        row.organization_id: row
        for row in (await db.execute(select(OrgAISettings))).scalars().all()
    }

    out: list[AdminOrgOut] = []
    for org in orgs:
        row = settings_rows.get(org.id)
        own_key = bool(row and row.llm_api_key_enc)
        resolved = await resolve_llm(db, org.id)
        out.append(
            AdminOrgOut(
                id=org.id,
                name=org.name,
                slug=org.slug,
                members=member_counts.get(org.id, 0),
                meetings=meeting_counts.get(org.id, 0),
                llm_provider=resolved.provider if resolved else None,
                llm_model=resolved.model if resolved else None,
                llm_api_key_masked=(
                    mask_secret(decrypt_secret(row.llm_api_key_enc) or "") if own_key else None
                ),
                uses_own_key=own_key,
                join_rules=org.join_rules or [],
                plan=org.plan,
                is_personal=org.is_personal,
                limits=org.limits or {},
                last_meeting_at=last_meetings.get(org.id),
            )
        )
    return out


class NewOrganizationIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    join_rules: list[str] = Field(default_factory=list, max_length=100)


@router.post("/organizations", status_code=201)
async def create_campus(
    data: NewOrganizationIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Una sede nueva (ej. Northfield Nordelta), sin miembros: se suman solos
    por las reglas de alta, o por invitación. Con el mismo dominio que otra
    sede, a quien se registra se le pregunta de cuál es."""
    from ..services.default_reasons import add_default_reasons
    from .auth import _slugify

    try:
        rules = org_join.normalize_rules(data.join_rules)
    except org_join.InvalidRule as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    org = Organization(name=data.name.strip(), slug=_slugify(data.name), join_rules=rules)
    db.add(org)
    await db.flush()
    add_default_reasons(db, org.id)
    await audit(db, org.id, admin.id, "admin.org_create", "organization", str(org.id),
                detail={"by": admin.email, "rules": rules})
    await db.commit()
    return {"id": str(org.id), "name": org.name, "slug": org.slug, "join_rules": rules}


class RenameIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


@router.patch("/organizations/{org_id}")
async def rename_organization(
    org_id: uuid.UUID,
    data: RenameIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Cambia el nombre (el que se ve al elegir sede: "Northfield Puertos")."""
    org = await db.get(Organization, org_id)
    if not org or org.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organización no encontrada")
    org.name = data.name.strip()
    await audit(db, org_id, admin.id, "admin.org_rename", "organization", str(org_id),
                detail={"by": admin.email, "name": org.name})
    await db.commit()
    return {"id": str(org.id), "name": org.name}


class JoinRulesIn(BaseModel):
    rules: list[str] = Field(max_length=100)


@router.put("/organizations/{org_id}/join-rules", response_model=list[str])
async def set_join_rules(
    org_id: uuid.UUID,
    data: JoinRulesIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Quién se une sin invitación: dominios del colegio o emails puntuales."""
    org = await db.get(Organization, org_id)
    if not org or org.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organización no encontrada")
    try:
        rules = org_join.normalize_rules(data.rules)
    except org_join.InvalidRule as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    org.join_rules = rules
    await audit(
        db, org_id, admin.id, "admin.org_join_rules", "organization", str(org_id),
        detail={"by": admin.email, "rules": rules},
    )
    await db.commit()
    return rules


@router.put("/organizations/{org_id}/ai", response_model=AdminOrgOut)
async def set_organization_ai(
    org_id: uuid.UUID,
    data: AdminOrgAIIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    org = await db.get(Organization, org_id)
    if not org or org.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organización no encontrada")

    if data.llm_provider is not None and data.llm_provider not in LLM_PROVIDERS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Proveedor de IA desconocido")

    row = (
        await db.execute(select(OrgAISettings).where(OrgAISettings.organization_id == org_id))
    ).scalar_one_or_none()
    if row is None:
        row = OrgAISettings(organization_id=org_id)
        db.add(row)
        await db.flush()

    if data.llm_provider is not None:
        row.llm_provider = data.llm_provider or None
    if data.llm_model is not None:
        row.llm_model = data.llm_model or None
    if data.llm_base_url is not None:
        row.llm_base_url = data.llm_base_url or None
    if data.llm_api_key is not None:
        row.llm_api_key_enc = encrypt_secret(data.llm_api_key) if data.llm_api_key else None

    # Queda en el audit log de la organización afectada, con el nombre de quien
    # lo hizo: es una acción sobre datos de otro, tiene que ser rastreable.
    await audit(
        db,
        org_id,
        admin.id,
        "admin.org_ai_update",
        "organization",
        str(org_id),
        detail={"by": admin.email, "provider": row.llm_provider},
    )
    await db.commit()

    resolved = await resolve_llm(db, org_id)
    plain = decrypt_secret(row.llm_api_key_enc) if row.llm_api_key_enc else None
    members = (
        await db.execute(
            select(func.count()).select_from(OrganizationMember).where(
                OrganizationMember.organization_id == org_id
            )
        )
    ).scalar_one()
    meetings = (
        await db.execute(
            select(func.count()).select_from(Meeting).where(
                Meeting.organization_id == org_id, Meeting.deleted_at.is_(None)
            )
        )
    ).scalar_one()
    return AdminOrgOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        members=members,
        meetings=meetings,
        llm_provider=resolved.provider if resolved else None,
        llm_model=resolved.model if resolved else None,
        llm_api_key_masked=mask_secret(plain) if plain else None,
        uses_own_key=bool(row.llm_api_key_enc),
        join_rules=org.join_rules or [],
        plan=org.plan,
        is_personal=org.is_personal,
        limits=org.limits or {},
    )


# ── Mover una reunión de sede ────────────────────────────────────


class MoveMeetingIn(BaseModel):
    organization_id: uuid.UUID
    level: str | None = "primaria"


@router.post("/meetings/{meeting_id}/move")
async def move_meeting_to_org(
    meeting_id: uuid.UUID,
    data: MoveMeetingIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Pasa una reunión grabada en la organización equivocada a la correcta."""
    meeting = await db.get(Meeting, meeting_id)
    if not meeting or meeting.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Reunión no encontrada")
    target = await db.get(Organization, data.organization_id)
    if not target or target.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organización no encontrada")
    if data.level is not None and data.level not in LEVELS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nivel desconocido")
    if target.id == meeting.organization_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "La reunión ya está en esa organización")

    source_id = meeting.organization_id
    await meeting_move.move_meeting(db, meeting, target.id, data.level)
    # Queda en el historial de las dos: una sede perdió la reunión y otra la ganó.
    detail = {"by": admin.email, "from": str(source_id), "to": str(target.id), "title": meeting.title}
    await audit(db, source_id, admin.id, "admin.meeting_moved_out", "meeting", str(meeting.id), detail=detail)
    await audit(db, target.id, admin.id, "admin.meeting_moved_in", "meeting", str(meeting.id), detail=detail)
    await db.commit()
    return {"meeting_id": str(meeting.id), "organization_id": str(target.id), "level": meeting.level}


# ── Default de IA de toda la instalación ─────────────────────────


class ServerAIOut(BaseModel):
    llm_provider: str | None
    llm_model: str | None
    llm_api_key_masked: str | None
    llm_base_url: str | None
    # De dónde sale hoy el default: lo cargado acá, las variables de entorno,
    # o nada. Sin esto no se distingue "lo configuré" de "viene del arranque".
    source: str


class ServerAIIn(BaseModel):
    llm_provider: str | None = None
    llm_model: str | None = Field(default=None, max_length=120)
    # None = no tocar la key guardada, "" = borrarla.
    llm_api_key: str | None = Field(default=None, max_length=800)
    llm_base_url: str | None = Field(default=None, max_length=300)


class ServerAITestOut(BaseModel):
    ok: bool
    provider: str | None
    model: str | None
    # Al superadmin sí se le muestra la respuesta cruda del proveedor: es quien
    # tiene que diagnosticar, y un mensaje redondeado le esconde justo el dato
    # que necesita (saldo, modelo inexistente, key revocada).
    message: str


async def _server_row(db: AsyncSession) -> ServerAISettings | None:
    return (await db.execute(select(ServerAISettings).limit(1))).scalar_one_or_none()


def _server_out(row: ServerAISettings | None, env_provider: str | None) -> ServerAIOut:
    if row and row.llm_provider:
        plain = decrypt_secret(row.llm_api_key_enc) if row.llm_api_key_enc else None
        return ServerAIOut(
            llm_provider=row.llm_provider,
            llm_model=row.llm_model,
            llm_api_key_masked=mask_secret(plain) if plain else None,
            llm_base_url=row.llm_base_url,
            source="panel",
        )
    return ServerAIOut(
        llm_provider=env_provider,
        llm_model=None,
        llm_api_key_masked=None,
        llm_base_url=None,
        source="entorno" if env_provider else "sin_configurar",
    )


@router.get("/ai-defaults", response_model=ServerAIOut)
async def get_ai_defaults(_: User = Depends(get_superadmin), db: AsyncSession = Depends(get_db)):
    from ..config import get_settings

    return _server_out(await _server_row(db), get_settings().default_llm_provider or None)


@router.put("/ai-defaults", response_model=ServerAIOut)
async def set_ai_defaults(
    data: ServerAIIn,
    admin: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
):
    from ..config import get_settings

    if data.llm_provider and data.llm_provider not in LLM_PROVIDERS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Proveedor de IA desconocido")

    row = await _server_row(db)
    if row is None:
        row = ServerAISettings()
        db.add(row)
        await db.flush()

    if data.llm_provider is not None:
        row.llm_provider = data.llm_provider or None
    if data.llm_model is not None:
        row.llm_model = data.llm_model or None
    if data.llm_base_url is not None:
        row.llm_base_url = data.llm_base_url or None
    if data.llm_api_key is not None:
        row.llm_api_key_enc = encrypt_secret(data.llm_api_key) if data.llm_api_key else None
    row.updated_by = admin.id

    await audit(
        db, None, admin.id, "admin.server_ai_update", "server", None,
        detail={"by": admin.email, "provider": row.llm_provider},
    )
    await db.commit()
    return _server_out(row, get_settings().default_llm_provider or None)


@router.post("/ai-defaults/test", response_model=ServerAITestOut)
async def test_ai_defaults(
    _: User = Depends(get_superadmin), db: AsyncSession = Depends(get_db)
):
    """Le pega de verdad al proveedor con el default vigente.

    Es la diferencia entre "configuré una key" y "la key funciona". Una key
    válida sobre una cuenta sin saldo pasa cualquier validación de formato y
    falla recién cuando alguien intenta generar un acta.
    """
    # La organización no importa acá: se pide el default resolviendo con un
    # id que no existe, así nunca toma la configuración de una organización.
    config = await resolve_llm(db, uuid.uuid4())
    if config is None:
        return ServerAITestOut(
            ok=False, provider=None, model=None,
            message="No hay ningún modelo de IA configurado como default.",
        )

    provider = get_llm_provider(config.provider, config.api_key, config.model, config.base_url)
    try:
        reply = await provider.chat(
            "Respondé con una sola palabra.",
            [{"role": "user", "content": "Decí: ok"}],
            temperature=0,
            max_tokens=5,
        )
        return ServerAITestOut(
            ok=True, provider=config.provider, model=config.model,
            message=f"Respondió: {reply.strip()[:120]}",
        )
    except LLMError as exc:
        return ServerAITestOut(
            ok=False, provider=config.provider, model=config.model, message=str(exc)[:400]
        )
    except Exception as exc:  # noqa: BLE001 - el diagnóstico es el objetivo
        return ServerAITestOut(
            ok=False, provider=config.provider, model=config.model,
            message=f"{type(exc).__name__}: {exc}"[:400],
        )
