"""Motivos de reunión: lista cerrada de cada organización (se desactivan, no se borran)."""
import uuid

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import get_db
from ...deps import OrgContext, get_org_context
from ...models import (
    MeetingReason,
)
from .common import ReasonIn, ReasonOut

router = APIRouter(tags=["families"])


# ── Motivos ──────────────────────────────────────────────────────


@router.get("/api/org/meeting-reasons", response_model=list[ReasonOut])
async def list_reasons(
    include_inactive: bool = False,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    query = select(MeetingReason).where(MeetingReason.organization_id == ctx.org_id)
    if not include_inactive:
        query = query.where(MeetingReason.is_active.is_(True))
    rows = (
        (await db.execute(query.order_by(MeetingReason.position, MeetingReason.name)))
        .scalars()
        .all()
    )
    return [ReasonOut.model_validate(r) for r in rows]


@router.post("/api/org/meeting-reasons", response_model=ReasonOut, status_code=201)
async def create_reason(
    data: ReasonIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("admin")
    reason = MeetingReason(
        organization_id=ctx.org_id,
        name=data.name.strip(),
        is_active=data.is_active,
        position=data.position,
    )
    db.add(reason)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe un motivo con ese nombre") from None
    await db.refresh(reason)
    return ReasonOut.model_validate(reason)


@router.patch("/api/org/meeting-reasons/{reason_id}", response_model=ReasonOut)
async def update_reason(
    reason_id: uuid.UUID,
    data: ReasonIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("admin")
    reason = await db.get(MeetingReason, reason_id)
    if not reason or reason.organization_id != ctx.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Motivo no encontrado")
    reason.name = data.name.strip()
    reason.is_active = data.is_active
    reason.position = data.position
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe un motivo con ese nombre") from None
    return ReasonOut.model_validate(reason)
