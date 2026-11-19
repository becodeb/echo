"""Calidad: el pulgar de cada reunión y el medidor del panel de Becode.

El medidor (services/quality.py) dice si lo que se deploya mejora o empeora
Echo, comparando semanas y antes/después de cada cambio.
"""
import uuid

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import OrgContext, get_meeting_or_404, get_org_context, rate_limit
from ..models import MeetingRating, User
from ..services import quality
from .admin import get_superadmin

router = APIRouter(tags=["quality"])

RATINGS_PER_HOUR = 60


class RatingOut(BaseModel):
    ok: bool
    reasons: list[str]

    model_config = {"from_attributes": True}


class RatingIn(BaseModel):
    ok: bool
    reasons: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("reasons")
    @classmethod
    def known_reasons(cls, value: list[str]) -> list[str]:
        return [reason for reason in dict.fromkeys(value) if reason in quality.RATING_REASONS]


async def _mine(db: AsyncSession, meeting_id: uuid.UUID, user_id: uuid.UUID) -> MeetingRating | None:
    return (
        await db.execute(
            select(MeetingRating).where(MeetingRating.meeting_id == meeting_id, MeetingRating.user_id == user_id)
        )
    ).scalar_one_or_none()


@router.get("/api/meetings/{meeting_id}/rating", response_model=RatingOut | None)
async def my_rating(
    meeting_id: uuid.UUID, ctx: OrgContext = Depends(get_org_context), db: AsyncSession = Depends(get_db)
):
    """Lo que esta persona respondió sobre esta reunión, o nada."""
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    return await _mine(db, meeting.id, ctx.user.id)


@router.put("/api/meetings/{meeting_id}/rating", response_model=RatingOut)
async def rate(
    meeting_id: uuid.UUID,
    data: RatingIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Responde (o cambia la respuesta de) "¿Salió bien esta reunión?"."""
    rate_limit(f"rating:{ctx.user.id}", RATINGS_PER_HOUR, 3600)
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    rating = await _mine(db, meeting.id, ctx.user.id)
    if rating is None:
        rating = MeetingRating(meeting_id=meeting.id, user_id=ctx.user.id)
        db.add(rating)
    rating.ok = data.ok
    # Los motivos son de "qué salió mal": con el pulgar para arriba no van.
    rating.reasons = [] if data.ok else data.reasons
    await db.commit()
    return RatingOut(ok=rating.ok, reasons=rating.reasons)


@router.get("/api/admin/quality")
async def quality_report(
    weeks: int = Query(default=quality.DEFAULT_WEEKS, ge=1, le=quality.MAX_WEEKS),
    org_id: uuid.UUID | None = None,
    _: User = Depends(get_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Las métricas por semana, por día y entre cambios; de una sede o de todas."""
    return await quality.quality_report(db, weeks, org_id)
