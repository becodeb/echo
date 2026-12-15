"""Familias e integrantes: alta, edición, baja lógica, asignadas e import."""
import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import get_db
from ...deps import OrgContext, get_org_context
from ...models import (
    LEVELS,
    RELATIONSHIPS,
    Family,
    FamilyAssignment,
    FamilyMember,
    Notification,
    OrganizationMember,
    User,
)
from ...services.access import RANK_DIRECTIVO, scope_rank
from ...services.audit import audit
from .common import (
    FamilyAssigneeOut,
    FamilyAssigneesIn,
    FamilyIn,
    FamilyMemberIn,
    FamilyMemberOut,
    FamilyOut,
    _families_out,
    _get_family,
)

router = APIRouter(tags=["families"])


@router.get("/api/families", response_model=list[FamilyOut])
async def list_families(
    level: str | None = Query(default=None, description="inicial|primaria|secundaria|sin"),
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Todas las familias de la sede. Con `level`, las que tienen algún hijo de ese
    nivel ("sin": algún hijo sin nivel cargado)."""
    query = select(Family).where(Family.organization_id == ctx.org_id, Family.deleted_at.is_(None))
    if level:
        if level != "sin" and level not in LEVELS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nivel desconocido")
        child = select(FamilyMember.id).where(
            FamilyMember.family_id == Family.id,
            FamilyMember.relationship_type == "estudiante",
            FamilyMember.level.is_(None) if level == "sin" else FamilyMember.level == level,
        )
        query = query.where(child.exists())
    families = (await db.execute(query.order_by(Family.name))).scalars().all()
    return await _families_out(list(families), ctx, db)


@router.put("/api/families/{family_id}/assignees", response_model=list[FamilyAssigneeOut])
async def set_family_assignees(
    family_id: uuid.UUID,
    data: FamilyAssigneesIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Quiénes siguen a la familia. Asignar da acceso a todas sus reuniones: lo
    deciden los directivos (o quien administra la sede), y queda en auditoría."""
    if scope_rank(await ctx.scope(db)) < RANK_DIRECTIVO:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Asignan familias los directivos de la sede")
    family = await _get_family(family_id, ctx, db)
    wanted = set(data.user_ids)
    members = {
        user.id: user
        for user in (
            await db.execute(
                select(User)
                .join(OrganizationMember, OrganizationMember.user_id == User.id)
                .where(OrganizationMember.organization_id == ctx.org_id, User.id.in_(wanted))
            )
        ).scalars()
    }
    if set(members) != wanted:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Hay personas que no son de la sede")
    current = {
        row.user_id: row
        for row in (await db.execute(select(FamilyAssignment).where(FamilyAssignment.family_id == family.id))).scalars()
    }
    for user_id, row in current.items():
        if user_id not in wanted:
            await db.delete(row)
    for user_id in wanted - set(current):
        db.add(FamilyAssignment(family_id=family.id, organization_id=ctx.org_id, user_id=user_id))
        if user_id != ctx.user.id:
            db.add(
                Notification(
                    user_id=user_id,
                    organization_id=ctx.org_id,
                    kind="family_assigned",
                    title=f"{ctx.user.name} te asignó la familia {family.name}",
                    body="Desde ahora ves todas sus reuniones.",
                    link=f"/families/{family.id}",
                )
            )
    await audit(db, ctx.org_id, ctx.user.id, "family.assignees", "family", str(family.id),
                detail={"user_ids": sorted(str(user_id) for user_id in wanted)})
    await db.commit()
    return sorted(
        (FamilyAssigneeOut(user_id=user.id, name=user.name) for user in members.values()), key=lambda item: item.name
    )


# Una planilla de toda la escuela entra holgada; más que esto no es una nómina.
IMPORT_MAX_BYTES = 5 * 1024 * 1024


@router.post("/api/families/import")
async def import_families(
    file: UploadFile = File(...),
    preview: bool = Query(default=True),
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Familias y alumnos desde el CSV del colegio (services/family_import.py).

    Primero se llama con preview=true (no guarda: muestra qué va a crear) y
    después con preview=false. Lo hacen los directivos o quien administra.
    """
    from ...services.family_import import apply_import, parse_csv
    from ...services.privacy import forget_org_cache

    if scope_rank(await ctx.scope(db)) < RANK_DIRECTIVO:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Importan familias los directivos de la sede")
    data = await file.read(IMPORT_MAX_BYTES + 1)
    if len(data) > IMPORT_MAX_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "El archivo es demasiado grande (máximo 5 MB)")
    try:
        parsed = parse_csv(data)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    counts = await apply_import(db, ctx.org_id, parsed, write=not preview)
    out = {
        **counts,
        "skipped_rows": parsed.skipped,
        "columns": parsed.columns,
        "sample": [
            {
                "name": family.name,
                "students": [f"{s['name']}{' · ' + s['curso'] if s['curso'] else ''}" for s in family.students],
                "guardians": [g["name"] for g in family.guardians],
            }
            for family in parsed.families[:5]
        ],
    }
    if not preview:
        await audit(db, ctx.org_id, ctx.user.id, "family.import", "organization", str(ctx.org_id),
                    detail={**counts, "file": (file.filename or "")[:120]})
        await db.commit()
        forget_org_cache(ctx.org_id)  # los nombres nuevos se protegen desde ya
    return out


@router.post("/api/families", response_model=FamilyOut, status_code=201)
async def create_family(
    data: FamilyIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    family = Family(
        organization_id=ctx.org_id,
        name=data.name.strip(),
        reference=(data.reference or "").strip() or None,
        notes=data.notes,
        drive_url=(data.drive_url or "").strip() or None,
    )
    db.add(family)
    await db.flush()
    await audit(db, ctx.org_id, ctx.user.id, "family.create", "family", str(family.id))
    await db.commit()
    return FamilyOut(
        id=family.id,
        name=family.name,
        reference=family.reference,
        notes=family.notes,
        drive_url=family.drive_url,
    )


@router.patch("/api/families/{family_id}", response_model=FamilyOut)
async def update_family(
    family_id: uuid.UUID,
    data: FamilyIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    from ...services.privacy import forget_org_cache

    family = await _get_family(family_id, ctx, db)
    before = {"name": family.name, "reference": family.reference, "notes": family.notes, "drive_url": family.drive_url}
    family.name = data.name.strip()
    family.reference = (data.reference or "").strip() or None
    family.notes = (data.notes or "").strip() or None
    family.drive_url = (data.drive_url or "").strip() or None
    after = {"name": family.name, "reference": family.reference, "notes": family.notes, "drive_url": family.drive_url}
    changed = sorted(key for key in after if after[key] != before[key])
    if changed:
        await audit(db, ctx.org_id, ctx.user.id, "family.update", "family", str(family.id), detail={"fields": changed})
    await db.commit()
    if "name" in changed:
        forget_org_cache(ctx.org_id)  # el apellido nuevo se protege desde ya
    return (await _families_out([family], ctx, db))[0]


@router.delete("/api/families/{family_id}", status_code=204)
async def delete_family(
    family_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    from datetime import UTC, datetime

    ctx.require_role("admin")
    family = await _get_family(family_id, ctx, db)
    # Baja lógica: las reuniones ya hechas siguen apuntando acá y el histórico
    # de reportes no se puede quedar sin el nombre de la familia.
    family.deleted_at = datetime.now(UTC)
    await audit(db, ctx.org_id, ctx.user.id, "family.delete", "family", str(family.id))
    await db.commit()


@router.post("/api/families/{family_id}/members", response_model=FamilyMemberOut, status_code=201)
async def add_member(
    family_id: uuid.UUID,
    data: FamilyMemberIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    from ...services.privacy import forget_org_cache

    ctx.require_role("member")
    family = await _get_family(family_id, ctx, db)
    member = FamilyMember(family_id=family.id)
    _fill_member(member, data)
    db.add(member)
    await db.flush()
    await audit(db, ctx.org_id, ctx.user.id, "family.member_add", "family", str(family.id),
                detail={"name": member.name, "relationship_type": member.relationship_type})
    await db.commit()
    forget_org_cache(ctx.org_id)  # el nombre nuevo se protege desde ya
    return FamilyMemberOut.model_validate(member)


def _fill_member(member: FamilyMember, data: FamilyMemberIn) -> None:
    """Carga los datos validados. Un hijo nunca es responsable, y el curso y el
    nivel son solo de los hijos."""
    if data.relationship_type not in RELATIONSHIPS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Vínculo desconocido")
    if data.level and data.level not in LEVELS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nivel desconocido")
    student = data.relationship_type == "estudiante"
    member.name = data.name.strip()
    member.relationship_type = data.relationship_type
    member.is_guardian = data.is_guardian and not student
    member.email = (data.email or "").strip() or None
    member.phone = (data.phone or "").strip() or None
    member.curso = ((data.curso or "").strip() or None) if student else None
    member.level = (data.level or None) if student else None


@router.patch("/api/families/members/{member_id}", response_model=FamilyMemberOut)
async def update_member(
    member_id: uuid.UUID,
    data: FamilyMemberIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    member = await db.get(FamilyMember, member_id)
    if not member:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Integrante no encontrado")
    from ...services.privacy import forget_org_cache

    await _get_family(member.family_id, ctx, db)  # valida que sea de esta organización
    before = FamilyMemberOut.model_validate(member).model_dump()
    _fill_member(member, data)
    after = FamilyMemberOut.model_validate(member).model_dump()
    changed = sorted(key for key in after if after[key] != before[key])
    if changed:
        await audit(db, ctx.org_id, ctx.user.id, "family.member_update", "family", str(member.family_id),
                    detail={"name": member.name, "fields": changed, **({"level": member.level} if "level" in changed else {})})
    await db.commit()
    if "name" in changed:
        forget_org_cache(ctx.org_id)
    return FamilyMemberOut.model_validate(member)


@router.delete("/api/families/members/{member_id}", status_code=204)
async def delete_member(
    member_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    member = await db.get(FamilyMember, member_id)
    if not member:
        return
    await _get_family(member.family_id, ctx, db)
    await audit(db, ctx.org_id, ctx.user.id, "family.member_remove", "family", str(member.family_id),
                detail={"name": member.name, "relationship_type": member.relationship_type})
    await db.delete(member)
    await db.commit()
