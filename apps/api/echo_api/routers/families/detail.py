"""La página de una familia: sus reuniones, tareas, historial y resumen de IA."""
import uuid
from datetime import date, datetime

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import get_db
from ...deps import OrgContext, get_org_context
from ...models import (
    ActionItem,
    AuditLog,
    FamilyMember,
    Meeting,
    MeetingAttendance,
    MeetingProfessionalAttendance,
    MeetingReason,
    MeetingSummary,
    Minutes,
    Professional,
    User,
)
from ...services.access import meeting_filter
from .common import FamilyOut, _families_out, _get_family

router = APIRouter(tags=["families"])


# ── Reuniones de una familia ─────────────────────────────────────


class FamilyMeetingOut(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    started_at: datetime | None
    created_at: datetime
    duration_seconds: int
    level: str | None
    reason_id: uuid.UUID | None
    reason_name: str | None
    severity: str | None
    audience: str | None
    minutes_status: str | None
    minutes_number: int | None
    # None = no se registró asistencia (no es lo mismo que "no vinieron").
    all_guardians_present: bool | None
    attended: list[str]
    professionals: list[str]
    # Los primeros puntos del resumen ejecutivo, para reconocer la reunión.
    summary: list[str]
    # De qué hijo(s) de la familia es.
    student_ids: list[uuid.UUID] = []


@router.get("/api/families/{family_id}/meetings", response_model=list[FamilyMeetingOut])
async def list_family_meetings(
    family_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Todas las reuniones de la familia que quien mira puede ver.

    Sin paginar: una familia tiene decenas de reuniones, no miles, y los
    filtros (fecha, gravedad, motivo) se aplican en la pantalla.
    """
    family = await _get_family(family_id, ctx, db)
    meetings = (
        (
            await db.execute(
                select(Meeting)
                .where(
                    Meeting.organization_id == ctx.org_id,
                    Meeting.family_id == family.id,
                    Meeting.deleted_at.is_(None),
                    meeting_filter(await ctx.scope(db)),
                )
                .order_by(func.coalesce(Meeting.started_at, Meeting.created_at).desc())
            )
        )
        .scalars()
        .all()
    )
    if not meetings:
        return []
    ids = [m.id for m in meetings]

    reason_ids = {m.reason_id for m in meetings if m.reason_id}
    reasons = {}
    if reason_ids:
        reasons = dict(
            (await db.execute(select(MeetingReason.id, MeetingReason.name).where(MeetingReason.id.in_(reason_ids)))).all()
        )

    minutes = {
        row.meeting_id: row
        for row in (await db.execute(select(Minutes).where(Minutes.meeting_id.in_(ids)))).scalars()
    }

    members = (
        (await db.execute(select(FamilyMember).where(FamilyMember.family_id == family.id).order_by(FamilyMember.name)))
        .scalars()
        .all()
    )
    guardians = [m for m in members if m.is_guardian]
    attendance: dict[uuid.UUID, dict[uuid.UUID, bool]] = {}
    for row in (await db.execute(select(MeetingAttendance).where(MeetingAttendance.meeting_id.in_(ids)))).scalars():
        attendance.setdefault(row.meeting_id, {})[row.family_member_id] = row.attended

    pros: dict[uuid.UUID, list[str]] = {}
    for meeting_id, name in (
        await db.execute(
            select(MeetingProfessionalAttendance.meeting_id, Professional.name)
            .join(Professional, Professional.id == MeetingProfessionalAttendance.professional_id)
            .where(
                MeetingProfessionalAttendance.meeting_id.in_(ids),
                MeetingProfessionalAttendance.attended.is_(True),
            )
            .order_by(Professional.name)
        )
    ).all():
        pros.setdefault(meeting_id, []).append(name)

    summaries = {
        row.meeting_id: row.content
        for row in (
            await db.execute(
                select(MeetingSummary).where(
                    MeetingSummary.meeting_id.in_(ids), MeetingSummary.kind == "executive"
                )
            )
        ).scalars()
    }

    out = []
    for m in meetings:
        rows = attendance.get(m.id, {})
        all_present = None
        # Mismo criterio que la clasificación: sin registro es "no se sabe".
        if guardians and any(g.id in rows for g in guardians):
            all_present = all(rows.get(g.id, False) for g in guardians)
        points = (summaries.get(m.id) or {}).get("points") or []
        acta = minutes.get(m.id)
        out.append(
            FamilyMeetingOut(
                id=m.id,
                title=m.title,
                status=m.status,
                started_at=m.started_at,
                created_at=m.created_at,
                duration_seconds=m.duration_seconds,
                level=m.level,
                reason_id=m.reason_id,
                reason_name=reasons.get(m.reason_id),
                severity=m.severity,
                audience=m.audience,
                minutes_status=acta.status if acta else None,
                minutes_number=acta.number if acta else None,
                all_guardians_present=all_present,
                attended=[mem.name for mem in members if rows.get(mem.id)],
                professionals=pros.get(m.id, []),
                summary=[str(p) for p in points[:3]],
                student_ids=[uuid.UUID(student_id) for student_id in m.student_ids or []],
            )
        )
    return out


# ── Página de la familia ─────────────────────────────────────────


class FamilyTaskOut(BaseModel):
    id: uuid.UUID
    text: str
    status: str
    assignee: str | None
    due_date: date | None
    due_text: str | None
    overdue: bool
    meeting_id: uuid.UUID
    meeting_title: str
    meeting_date: datetime


class FamilyHistoryOut(BaseModel):
    at: datetime
    action: str
    actor: str | None
    detail: dict | None


class FamilyDetailOut(FamilyOut):
    created_at: datetime
    # Tareas sin cerrar de las reuniones de la familia que quien mira ve.
    open_tasks: list[FamilyTaskOut] = []
    # Cambios en la ficha: integrantes, datos, asignadas, profesionales.
    history: list[FamilyHistoryOut] = []


@router.get("/api/families/{family_id}", response_model=FamilyDetailOut)
async def family_detail(
    family_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """La ficha de la familia. Las reuniones van aparte (/meetings), con sus filtros."""
    family = await _get_family(family_id, ctx, db)
    base = (await _families_out([family], ctx, db))[0]
    scope = await ctx.scope(db)

    tasks = []
    for task, title, started_at, created_at, owner in (
        await db.execute(
            select(ActionItem, Meeting.title, Meeting.started_at, Meeting.created_at, User.name)
            .join(Meeting, Meeting.id == ActionItem.meeting_id)
            .outerjoin(User, User.id == ActionItem.assignee_user_id)
            .where(
                Meeting.organization_id == ctx.org_id,
                Meeting.family_id == family.id,
                Meeting.deleted_at.is_(None),
                meeting_filter(scope),
                # "suggested" es la que detectó Echo y falta confirmar: también es un pendiente.
                ActionItem.status.in_(("suggested", "pending", "in_progress")),
            )
            .order_by(ActionItem.due_date.asc().nulls_last(), ActionItem.created_at.desc())
            .limit(100)
        )
    ).all():
        tasks.append(
            FamilyTaskOut(
                id=task.id,
                text=task.text,
                status=task.status,
                assignee=owner or task.assignee_name or task.assignee_email or task.suggested_assignee,
                due_date=task.due_date,
                due_text=task.due_text,
                overdue=bool(task.due_date and task.due_date < date.today()),
                meeting_id=task.meeting_id,
                meeting_title=title,
                meeting_date=started_at or created_at,
            )
        )

    history = [
        FamilyHistoryOut(at=row.created_at, action=row.action, actor=name, detail=row.detail)
        for row, name in (
            await db.execute(
                select(AuditLog, User.name)
                .outerjoin(User, User.id == AuditLog.actor_id)
                .where(
                    AuditLog.organization_id == ctx.org_id,
                    AuditLog.target_type == "family",
                    AuditLog.target_id == str(family.id),
                )
                .order_by(AuditLog.created_at.desc())
                .limit(40)
            )
        ).all()
    ]
    return FamilyDetailOut(**base.model_dump(), created_at=family.created_at, open_tasks=tasks, history=history)


class FamilySummaryOut(BaseModel):
    # empty: no hay reuniones con resumen o acta · none: todavía no se generó ·
    # stale: hay reuniones nuevas · outdated: cambió un acta o una tarea · fresh
    status: str
    summary: dict | None
    generated_at: datetime | None
    meetings_used: int
    meetings_available: int
    new_meetings: int
    ai_configured: bool


@router.get("/api/families/{family_id}/summary", response_model=FamilySummaryOut)
async def get_family_summary(
    family_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    from ...services.ai_settings import resolve_llm
    from ...services.family_summary import summary_state

    family = await _get_family(family_id, ctx, db)
    state = await summary_state(db, await ctx.scope(db), family)
    return FamilySummaryOut(**state, ai_configured=await resolve_llm(db, ctx.org_id) is not None)


@router.post("/api/families/{family_id}/summary", response_model=FamilySummaryOut)
async def generate_family_summary(
    family_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Arma el resumen con las reuniones que ve quien lo pide (con el modelo de la
    sede y sin mandar nombres afuera, como el resto)."""
    from ...services import family_summary
    from ...services.ai_settings import resolve_llm
    from ...services.llm import LLMError, get_llm_provider
    from ...services.privacy import protect

    ctx.require_role("member")
    family = await _get_family(family_id, ctx, db)
    llm_config = await resolve_llm(db, ctx.org_id)
    if llm_config is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No hay un modelo de IA configurado (Ajustes → IA)")
    provider = await protect(
        db,
        ctx.org_id,
        get_llm_provider(llm_config.provider, llm_config.api_key, llm_config.model, llm_config.base_url),
        None,
        ctx.user.id,
    )
    scope = await ctx.scope(db)
    try:
        await family_summary.generate(db, scope, family, provider, llm_config.model)
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"El modelo falló: {exc}") from exc
    state = await family_summary.summary_state(db, scope, family)
    return FamilySummaryOut(**state, ai_configured=True)
