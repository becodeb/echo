"""Profesionales de la organización y su vínculo con familias."""
import uuid

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import get_db
from ...deps import OrgContext, get_org_context
from ...models import (
    FamilyProfessional,
    Professional,
)
from ...services.audit import audit
from .common import ProfessionalIn, ProfessionalOut, _get_family

router = APIRouter(tags=["families"])


# ── Profesionales ────────────────────────────────────────────────


async def _get_professional(
    professional_id: uuid.UUID, ctx: OrgContext, db: AsyncSession
) -> Professional:
    pro = await db.get(Professional, professional_id)
    if not pro or pro.organization_id != ctx.org_id or pro.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profesional no encontrado")
    return pro


@router.get("/api/professionals", response_model=list[ProfessionalOut])
async def list_professionals(
    include_inactive: bool = False,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    query = select(Professional).where(
        Professional.organization_id == ctx.org_id, Professional.deleted_at.is_(None)
    )
    if not include_inactive:
        query = query.where(Professional.is_active.is_(True))
    rows = (await db.execute(query.order_by(Professional.name))).scalars().all()
    return [ProfessionalOut.model_validate(row) for row in rows]


@router.post("/api/professionals", response_model=ProfessionalOut, status_code=201)
async def create_professional(
    data: ProfessionalIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    pro = Professional(
        organization_id=ctx.org_id,
        name=data.name.strip(),
        role_label=(data.role_label or "").strip() or None,
        affiliation=(data.affiliation or "").strip() or None,
        email=(data.email or "").strip() or None,
        phone=(data.phone or "").strip() or None,
        notes=data.notes,
        is_active=data.is_active,
    )
    db.add(pro)
    await db.flush()
    await audit(db, ctx.org_id, ctx.user.id, "professional.create", "professional", str(pro.id))
    await db.commit()
    return ProfessionalOut.model_validate(pro)


@router.patch("/api/professionals/{professional_id}", response_model=ProfessionalOut)
async def update_professional(
    professional_id: uuid.UUID,
    data: ProfessionalIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    pro = await _get_professional(professional_id, ctx, db)
    pro.name = data.name.strip()
    pro.role_label = (data.role_label or "").strip() or None
    pro.affiliation = (data.affiliation or "").strip() or None
    pro.email = (data.email or "").strip() or None
    pro.phone = (data.phone or "").strip() or None
    pro.notes = data.notes
    pro.is_active = data.is_active
    await db.commit()
    return ProfessionalOut.model_validate(pro)


@router.delete("/api/professionals/{professional_id}", status_code=204)
async def delete_professional(
    professional_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    from datetime import UTC, datetime

    ctx.require_role("admin")
    pro = await _get_professional(professional_id, ctx, db)
    # Baja lógica: las reuniones donde estuvo tienen que seguir mostrando su
    # nombre.
    pro.deleted_at = datetime.now(UTC)
    await db.commit()


@router.put("/api/families/{family_id}/professionals/{professional_id}", status_code=204)
async def link_professional(
    family_id: uuid.UUID,
    professional_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    await _get_family(family_id, ctx, db)
    await _get_professional(professional_id, ctx, db)
    existing = (
        await db.execute(
            select(FamilyProfessional).where(
                FamilyProfessional.family_id == family_id,
                FamilyProfessional.professional_id == professional_id,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        pro = await db.get(Professional, professional_id)
        db.add(FamilyProfessional(family_id=family_id, professional_id=professional_id))
        await audit(db, ctx.org_id, ctx.user.id, "family.professional_link", "family", str(family_id),
                    detail={"name": pro.name if pro else None})
        await db.commit()


@router.delete("/api/families/{family_id}/professionals/{professional_id}", status_code=204)
async def unlink_professional(
    family_id: uuid.UUID,
    professional_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    await _get_family(family_id, ctx, db)
    row = (
        await db.execute(
            select(FamilyProfessional).where(
                FamilyProfessional.family_id == family_id,
                FamilyProfessional.professional_id == professional_id,
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        pro = await db.get(Professional, professional_id)
        await audit(db, ctx.org_id, ctx.user.id, "family.professional_unlink", "family", str(family_id),
                    detail={"name": pro.name if pro else None})
        await db.delete(row)
        await db.commit()
