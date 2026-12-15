"""Modelos de entrada y salida y helpers compartidos de familias."""
import uuid

from fastapi import (
    HTTPException,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...deps import OrgContext
from ...models import (
    Family,
    FamilyAssignment,
    FamilyMember,
    FamilyProfessional,
    Meeting,
    Professional,
    User,
)
from ...services.access import meeting_filter

# ── Salidas ──────────────────────────────────────────────────────


class FamilyMemberOut(BaseModel):
    id: uuid.UUID
    name: str
    relationship_type: str
    is_guardian: bool
    email: str | None
    phone: str | None
    curso: str | None = None
    level: str | None = None

    class Config:
        from_attributes = True


class ProfessionalOut(BaseModel):
    id: uuid.UUID
    name: str
    role_label: str | None
    affiliation: str | None
    email: str | None
    phone: str | None
    is_active: bool

    class Config:
        from_attributes = True


class FamilyAssigneeOut(BaseModel):
    user_id: uuid.UUID
    name: str


class FamilyOut(BaseModel):
    id: uuid.UUID
    name: str
    reference: str | None
    notes: str | None
    drive_url: str | None = None
    members: list[FamilyMemberOut] = []
    professionals: list[ProfessionalOut] = []
    meetings: int = 0
    # Personas de la sede asignadas: ven todas las reuniones de la familia.
    assignees: list[FamilyAssigneeOut] = []


class FamilyAssigneesIn(BaseModel):
    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class ReasonOut(BaseModel):
    id: uuid.UUID
    name: str
    is_active: bool
    position: int

    class Config:
        from_attributes = True


# ── Entradas ─────────────────────────────────────────────────────


class FamilyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    reference: str | None = Field(default=None, max_length=80)
    notes: str | None = None
    # Carpeta de Drive de la familia. Echo solo guarda el enlace.
    drive_url: str | None = Field(default=None, max_length=600)


class ProfessionalIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role_label: str | None = Field(default=None, max_length=120)
    affiliation: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    notes: str | None = None
    is_active: bool = True


class FamilyMemberIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    relationship_type: str = "tutor"
    is_guardian: bool = True
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    # Estudiantes: curso y nivel.
    curso: str | None = Field(default=None, max_length=60)
    level: str | None = Field(default=None, max_length=20)


class ReasonIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    is_active: bool = True
    position: int = 0


class ClassificationIn(BaseModel):
    family_id: uuid.UUID | None = None
    reason_id: uuid.UUID | None = None
    severity: str | None = None
    # Con quién fue: familia|profesionales|mixta|docentes|interna
    audience: str | None = None
    # Ids de los profesionales que asistieron.
    attended_professional_ids: list[uuid.UUID] | None = None
    # Ids de los integrantes que asistieron. Mandar la lista completa: lo que
    # no viene se marca como ausente.
    attended_member_ids: list[uuid.UUID] | None = None
    # De qué hijo(s) es la reunión (integrantes "estudiante" de la familia).
    student_ids: list[uuid.UUID] | None = None


class ClassificationOut(BaseModel):
    family_id: uuid.UUID | None
    family_name: str | None
    family_drive_url: str | None = None
    reason_id: uuid.UUID | None
    reason_name: str | None
    severity: str | None
    audience: str | None
    attendance: list[dict]
    all_guardians_present: bool | None
    professionals: list[dict] = []
    # De qué hijo(s) de la familia es la reunión.
    student_ids: list[uuid.UUID] = []


# ── Familias ─────────────────────────────────────────────────────


async def _get_family(family_id: uuid.UUID, ctx: OrgContext, db: AsyncSession) -> Family:
    family = await db.get(Family, family_id)
    if not family or family.organization_id != ctx.org_id or family.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Familia no encontrada")
    return family


async def _families_out(families: list[Family], ctx: OrgContext, db: AsyncSession) -> list[FamilyOut]:
    """Las familias con sus integrantes, profesionales, asignadas y cuántas reuniones ve quien mira."""
    if not families:
        return []

    ids = [f.id for f in families]
    members = (
        (
            await db.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id.in_(ids))
                .order_by(FamilyMember.name)
            )
        )
        .scalars()
        .all()
    )
    by_family: dict[uuid.UUID, list[FamilyMember]] = {}
    for member in members:
        by_family.setdefault(member.family_id, []).append(member)

    counts = dict(
        (
            await db.execute(
                select(Meeting.family_id, func.count())
                .where(
                    Meeting.family_id.in_(ids),
                    Meeting.deleted_at.is_(None),
                    # Cuenta solo las reuniones que quien mira puede ver.
                    meeting_filter(await ctx.scope(db)),
                )
                .group_by(Meeting.family_id)
            )
        ).all()
    )

    assignees_by_family: dict[uuid.UUID, list[FamilyAssigneeOut]] = {}
    for family_id, user_id, name in (
        await db.execute(
            select(FamilyAssignment.family_id, User.id, User.name)
            .join(User, User.id == FamilyAssignment.user_id)
            .where(FamilyAssignment.family_id.in_(ids))
            .order_by(User.name)
        )
    ).all():
        assignees_by_family.setdefault(family_id, []).append(FamilyAssigneeOut(user_id=user_id, name=name))

    pros_by_family: dict[uuid.UUID, list[Professional]] = {}
    for family_id, professional in (
        await db.execute(
            select(FamilyProfessional.family_id, Professional)
            .join(Professional, Professional.id == FamilyProfessional.professional_id)
            .where(FamilyProfessional.family_id.in_(ids), Professional.deleted_at.is_(None))
            .order_by(Professional.name)
        )
    ).all():
        pros_by_family.setdefault(family_id, []).append(professional)

    return [
        FamilyOut(
            id=f.id,
            name=f.name,
            reference=f.reference,
            notes=f.notes,
            drive_url=f.drive_url,
            members=[FamilyMemberOut.model_validate(m) for m in by_family.get(f.id, [])],
            professionals=[
                ProfessionalOut.model_validate(pro) for pro in pros_by_family.get(f.id, [])
            ],
            meetings=counts.get(f.id, 0),
            assignees=assignees_by_family.get(f.id, []),
        )
        for f in families
    ]
