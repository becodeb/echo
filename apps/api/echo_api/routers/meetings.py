"""CRUD de reuniones + ciclo de vida (start / pause / resume / finish)."""
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import OrgContext, can_edit_meeting, get_meeting_or_404, get_org_context
from ..models import (
    LEVELS,
    MEETING_KINDS,
    ActionItem,
    Family,
    FamilyMember,
    InternalGroup,
    MeetingReason,
    Minutes,
    Notification,
    OrganizationMember,
    User,
    Bookmark,
    Decision,
    Meeting,
    MeetingParticipant,
    Project,
    ProjectMeeting,
    Question,
    Speaker,
    TranscriptSegment,
)
from ..services import plans, voice_learning
from ..services.acta_entrevista import initials
from ..services.access import meeting_filter
from ..services.audit import audit
from ..services.pipeline import run_finalize_pipeline
from ..services.live_bus import live_bus

router = APIRouter(prefix="/api/meetings", tags=["meetings"])

SPEAKER_COLORS = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6"]


class ParticipantIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str | None = None
    role_label: str | None = None


class StaffIn(BaseModel):
    """Quiénes de la sede estuvieron: con eso la ven (services/access.py)."""

    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class MeetingCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    language: str = Field(default="es", max_length=10)
    audio_source: str = Field(default="browser")
    stt_engine: str | None = None
    project_id: uuid.UUID | None = None
    participants: list[ParticipantIn] = []
    # Personas de la sede que están en la reunión (además de quien la crea).
    staff_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    visibility: str = Field(default="org")  # org|private
    # inicial|primaria|secundaria. Sin él se usa el primer nivel en el que
    # puede crear quien la crea (services/access.py).
    level: str | None = None
    # familia (la de siempre) o interna (de un grupo: directivos, coordinadores...).
    kind: str = "familia"
    group_id: uuid.UUID | None = None
    # Grabar también el audio completo (services/recording.py).
    record_audio: bool = False
    # Solo internas: si además de resumen se quiere el acta. Por defecto no: un
    # equipo puede no querer un acta formal de cada reunión.
    minutes: bool = False
    # Separar quién habló al finalizar (plan Base: gasta créditos; con plan
    # pago va siempre). Ver services/plans.py.
    people: bool = False
    # Hablan alumnos menores de 18: la reunión nunca va a ElevenLabs.
    minors: bool = False
    # Entre las dos sedes: el acta sale sin el formulario de ninguna.
    intersede: bool = False
    # Empezada desde la Agenda: la reunión agendada queda enlazada a esta.
    scheduled_id: uuid.UUID | None = None
    # "Grabar ya" (users.quick_record): se crea con un toque, sin nivel ni
    # formulario, y empieza a grabar. Si hablan alumnos se pregunta grabando o
    # al finalizar; hasta saberlo no se manda nada a ElevenLabs.
    quick: bool = False


class ParticipantOut(BaseModel):
    id: uuid.UUID
    name: str
    email: str | None
    role_label: str | None
    user_id: uuid.UUID | None = None

    class Config:
        from_attributes = True


class SpeakerOut(BaseModel):
    id: uuid.UUID
    label: str
    display_name: str | None
    color: str
    identity_suggestion: dict | None
    user_id: uuid.UUID | None = None
    # Cómo se supo el nombre: voz | dijo | ia | manual.
    name_source: str | None = None

    class Config:
        from_attributes = True


class MeetingOut(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    language: str
    audio_source: str
    stt_engine: str | None
    started_at: datetime | None
    ended_at: datetime | None
    duration_seconds: int
    created_at: datetime
    created_by: uuid.UUID
    processing_state: dict
    meta: dict
    level: str | None = None
    kind: str = "familia"
    group_id: uuid.UUID | None = None
    group_name: str | None = None
    recording: dict | None = None
    participants: list[ParticipantOut] = []
    speakers: list[SpeakerOut] = []


class MeetingListItem(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    started_at: datetime | None
    duration_seconds: int
    created_at: datetime
    participant_count: int
    project_name: str | None = None
    level: str | None = None
    kind: str = "familia"
    group_id: uuid.UUID | None = None
    group_name: str | None = None
    recorded: bool = False
    # Lo que cada fila dice de una reunión de familia. Del alumno solo las
    # iniciales: el colegio no quiere el nombre completo a la vista.
    family_id: uuid.UUID | None = None
    family_name: str | None = None
    student_initials: list[str] = []
    reason_name: str | None = None
    # draft|in_review|approved; None = todavía no hay acta.
    minutes_status: str | None = None
    minutes_number: int | None = None
    # idle|generating|ok|failed
    minutes_generation: str | None = None


RECORDING_FIELDS = ("enabled", "status", "user_id", "drive_url", "expires_at", "size_bytes", "duration_seconds", "error")


def public_recording(recording: dict | None) -> dict | None:
    """El estado de la grabación que ve la pantalla."""
    if not recording:
        return None
    return {key: recording.get(key) for key in RECORDING_FIELDS}


def _meeting_out(m: Meeting, participants: list, speakers: list, group_name: str | None = None) -> MeetingOut:
    return MeetingOut(
        id=m.id,
        title=m.title,
        status=m.status,
        language=m.language,
        audio_source=m.audio_source,
        stt_engine=m.stt_engine,
        started_at=m.started_at,
        ended_at=m.ended_at,
        duration_seconds=m.duration_seconds,
        created_at=m.created_at,
        created_by=m.created_by,
        processing_state=m.processing_state or {},
        meta=m.meta or {},
        level=m.level,
        kind=m.kind,
        group_id=m.group_id,
        group_name=group_name,
        recording=public_recording(m.recording),
        participants=[ParticipantOut.model_validate(p) for p in participants],
        speakers=[SpeakerOut.model_validate(s) for s in speakers],
    )


async def _set_staff(
    db: AsyncSession,
    ctx: OrgContext,
    meeting: Meeting,
    user_ids: list[uuid.UUID],
    participants: list[MeetingParticipant],
) -> list[MeetingParticipant]:
    """Deja como presentes de la sede exactamente a `user_ids` (quien la creó no hace falta).

    Un participante escrito a mano con el mismo nombre se vincula en vez de
    duplicarse. A quien se suma le llega un aviso: desde ahora la ve.
    """
    wanted = {user_id for user_id in user_ids if user_id != meeting.created_by}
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
    linked = {p.user_id for p in participants if p.user_id}
    kept = []
    for participant in participants:
        if participant.user_id and participant.user_id not in wanted:
            await db.delete(participant)
            continue
        if participant.user_id is None:
            match = next(
                (user for user in members.values()
                 if user.id not in linked and user.name.strip().lower() == participant.name.strip().lower()),
                None,
            )
            if match:
                participant.user_id = match.id
                linked.add(match.id)
        kept.append(participant)
    await db.flush()
    for user_id in wanted - linked:
        user = members[user_id]
        participant = MeetingParticipant(meeting_id=meeting.id, user_id=user.id, name=user.name, email=user.email)
        db.add(participant)
        kept.append(participant)
        if user.id != ctx.user.id:
            db.add(
                Notification(
                    user_id=user.id,
                    organization_id=ctx.org_id,
                    kind="meeting_added",
                    title=f"{ctx.user.name} te sumó a «{meeting.title}»",
                    body="Figurás entre quienes estuvieron, así que ahora la ves.",
                    link=f"/meetings/{meeting.id}",
                )
            )
    await db.flush()
    return kept


async def _within_limits(check) -> None:
    try:
        await check
    except plans.LimitReached as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc


@router.post("", response_model=MeetingOut, status_code=201)
async def create_meeting(
    data: MeetingCreateIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    ctx.require_role("member")
    await _within_limits(plans.check_meetings_today(db, ctx.org, ctx.user))
    scope = await ctx.scope(db)
    if data.kind not in MEETING_KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tipo de reunión desconocido")
    group: InternalGroup | None = None
    if data.kind == "interna":
        # Una interna es de un grupo y solo la crea alguien del grupo.
        if data.group_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Elegí de qué grupo es la reunión")
        group = await db.get(InternalGroup, data.group_id)
        if group is None or group.organization_id != ctx.org_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Grupo no encontrado")
        if group.id not in scope.groups:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "No sos parte de ese grupo")
    creatable = scope.creatable_levels
    if data.quick:
        if not ctx.user.quick_record:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Grabar ya no está habilitado para tu usuario")
        if data.kind != "familia" or data.group_id is not None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Grabar ya crea una reunión simple")
    if data.quick:
        # Sin nivel: el acta sale con el formulario general de la sede (con
        # nivel inicial salía como de Kinder) y la ven quien la creó y admins.
        level = None
    elif data.kind == "interna":
        # Las internas no son de un nivel: quién las ve lo decide el grupo.
        level = None
    elif data.level is not None:
        if data.level not in LEVELS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nivel desconocido")
        if data.level not in creatable:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "No tenés acceso a ese nivel")
        level = data.level
    elif scope.sees_everything:
        level = None
    elif creatable:
        level = creatable[0]
    else:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Todavía no tenés un nivel asignado: elegilo antes de crear reuniones"
        )
    meeting = Meeting(
        organization_id=ctx.org_id,
        created_by=ctx.user.id,
        title=data.title.strip(),
        language=data.language,
        audio_source=data.audio_source,
        stt_engine=data.stt_engine,
        status="draft",
        meta={
            "visibility": data.visibility if data.visibility in ("org", "private") else "org",
            **({"minutes": data.minutes} if data.kind == "interna" else {}),
            **({"people": True} if data.people else {}),
            **({"minors": True} if data.minors else {}),
            **({"intersede": True} if data.intersede else {}),
            **({"quick": True, "minors_pending": True} if data.quick else {}),
        },
        level=level,
        kind=data.kind,
        group_id=group.id if group else None,
        audience="interna" if data.kind == "interna" else None,
        recording=(
            {"enabled": True, "status": "pending", "user_id": str(ctx.user.id)} if data.record_audio else None
        ),
    )
    db.add(meeting)
    await db.flush()

    participants = []
    for p in data.participants:
        mp = MeetingParticipant(
            meeting_id=meeting.id, name=p.name.strip(), email=p.email, role_label=p.role_label
        )
        db.add(mp)
        participants.append(mp)
    if data.staff_ids:
        participants = await _set_staff(db, ctx, meeting, data.staff_ids, participants)

    if data.project_id:
        project = (
            await db.execute(
                select(Project).where(
                    Project.id == data.project_id, Project.organization_id == ctx.org_id
                )
            )
        ).scalar_one_or_none()
        if not project:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Proyecto no encontrado")
        db.add(ProjectMeeting(project_id=project.id, meeting_id=meeting.id))

    if data.scheduled_id:
        from .agenda import link_meeting

        await link_meeting(db, ctx, data.scheduled_id, meeting)

    await audit(db, ctx.org_id, ctx.user.id, "meeting.create", "meeting", str(meeting.id))
    await db.commit()
    await db.refresh(meeting)
    return _meeting_out(meeting, participants, [], group.name if group else None)


@router.get("", response_model=list[MeetingListItem])
async def list_meetings(
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=30, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: str | None = Query(default=None, alias="status"),
    project_id: uuid.UUID | None = None,
    level: str | None = None,
    kind: str | None = None,
    group_id: uuid.UUID | None = None,
    family_id: uuid.UUID | None = None,
    # approved | pending (borrador o en revisión) | none (todavía sin acta)
    minutes: str | None = Query(default=None, pattern="^(approved|pending|none)$"),
):
    # La visibilidad va en el WHERE y no filtrando después: filtrar después
    # del LIMIT devolvía páginas cortas y se salteaba lo compartido.
    when = func.coalesce(Meeting.started_at, Meeting.created_at)
    q = (
        select(
            Meeting,
            func.count(MeetingParticipant.id).label("pcount"),
        )
        .outerjoin(MeetingParticipant, MeetingParticipant.meeting_id == Meeting.id)
        .where(
            Meeting.organization_id == ctx.org_id,
            Meeting.deleted_at.is_(None),
            meeting_filter(await ctx.scope(db)),
            # Los borradores (reuniones que nunca arrancaron) solo los ve quien
            # los creó: a quien ve toda la sede le llenaban la lista.
            or_(Meeting.status != "draft", Meeting.created_by == ctx.user.id),
        )
        .group_by(Meeting.id)
        # Por cuándo fue (no cuándo se creó): la lista se agrupa por esa fecha.
        .order_by(when.desc(), Meeting.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if status_filter:
        q = q.where(Meeting.status == status_filter)
    if family_id:
        q = q.where(Meeting.family_id == family_id)
    if minutes:
        has_minutes = select(Minutes.id).where(Minutes.meeting_id == Meeting.id)
        if minutes == "none":
            q = q.where(~has_minutes.exists())
        else:
            wanted = ("approved",) if minutes == "approved" else ("draft", "in_review")
            q = q.where(has_minutes.where(Minutes.status.in_(wanted)).exists())
    if level:
        q = q.where(Meeting.level == level)
    if kind:
        q = q.where(Meeting.kind == kind)
    if group_id:
        q = q.where(Meeting.group_id == group_id)
    if project_id:
        q = q.join(ProjectMeeting, ProjectMeeting.meeting_id == Meeting.id).where(
            ProjectMeeting.project_id == project_id
        )
    rows = (await db.execute(q)).all()

    # nombre de proyecto (si tiene)
    meeting_ids = [m.id for m, _ in rows]
    project_names: dict[uuid.UUID, str] = {}
    if meeting_ids:
        prows = (
            await db.execute(
                select(ProjectMeeting.meeting_id, Project.name)
                .join(Project, Project.id == ProjectMeeting.project_id)
                .where(ProjectMeeting.meeting_id.in_(meeting_ids))
            )
        ).all()
        project_names = {mid: name for mid, name in prows}
    group_ids = {m.group_id for m, _ in rows if m.group_id}
    group_names: dict[uuid.UUID, str] = {}
    if group_ids:
        group_names = dict(
            (await db.execute(select(InternalGroup.id, InternalGroup.name).where(InternalGroup.id.in_(group_ids)))).all()
        )

    # Familia, alumno, motivo y acta: una consulta por lote, no una por fila.
    family_names: dict[uuid.UUID, str] = {}
    family_ids = {m.family_id for m, _ in rows if m.family_id}
    if family_ids:
        family_names = dict((await db.execute(select(Family.id, Family.name).where(Family.id.in_(family_ids)))).all())
    reason_names: dict[uuid.UUID, str] = {}
    reason_ids = {m.reason_id for m, _ in rows if m.reason_id}
    if reason_ids:
        reason_names = dict(
            (await db.execute(select(MeetingReason.id, MeetingReason.name).where(MeetingReason.id.in_(reason_ids)))).all()
        )
    student_ids = {uuid.UUID(str(s)) for m, _ in rows for s in m.student_ids or []}
    student_initials: dict[uuid.UUID, str] = {}
    if student_ids:
        student_initials = {
            sid: initials(name)
            for sid, name in (
                await db.execute(select(FamilyMember.id, FamilyMember.name).where(FamilyMember.id.in_(student_ids)))
            ).all()
        }
    actas: dict[uuid.UUID, Minutes] = {}
    if meeting_ids:
        actas = {
            a.meeting_id: a
            for a in (await db.execute(select(Minutes).where(Minutes.meeting_id.in_(meeting_ids)))).scalars()
        }

    return [
        MeetingListItem(
            id=m.id,
            title=m.title,
            status=m.status,
            started_at=m.started_at,
            duration_seconds=m.duration_seconds,
            created_at=m.created_at,
            participant_count=pcount,
            project_name=project_names.get(m.id),
            level=m.level,
            kind=m.kind,
            group_id=m.group_id,
            group_name=group_names.get(m.group_id) if m.group_id else None,
            recorded=bool(m.recording and m.recording.get("enabled")),
            family_id=m.family_id,
            family_name=family_names.get(m.family_id) if m.family_id else None,
            student_initials=[
                student_initials[sid]
                for sid in (uuid.UUID(str(s)) for s in m.student_ids or [])
                if student_initials.get(sid)
            ],
            reason_name=reason_names.get(m.reason_id) if m.reason_id else None,
            minutes_status=actas[m.id].status if m.id in actas else None,
            minutes_number=actas[m.id].number if m.id in actas else None,
            minutes_generation=actas[m.id].generation_status if m.id in actas else None,
        )
        for m, pcount in rows
    ]


@router.get("/{meeting_id}", response_model=MeetingOut)
async def get_meeting(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    participants = (
        (
            await db.execute(
                select(MeetingParticipant).where(MeetingParticipant.meeting_id == meeting.id)
            )
        )
        .scalars()
        .all()
    )
    speakers = (
        (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting.id).order_by(Speaker.label)))
        .scalars()
        .all()
    )
    group = await db.get(InternalGroup, meeting.group_id) if meeting.group_id else None
    return _meeting_out(meeting, participants, speakers, group.name if group else None)


class MeetingUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    language: str | None = None
    visibility: str | None = None
    level: str | None = None
    # Si hablan alumnos menores (la respuesta de "Grabar ya"). "Sí" se puede
    # marcar siempre antes de procesarla; "no", solo mientras estaba pendiente.
    minors: bool | None = None


@router.patch("/{meeting_id}", response_model=MeetingOut)
async def update_meeting(
    meeting_id: uuid.UUID,
    data: MeetingUpdateIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db, minimum_role="editor")
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso de edición")
    if data.title:
        meeting.title = data.title.strip()
    if data.language:
        meeting.language = data.language
    if data.visibility in ("org", "private"):
        meeting.meta = {**(meeting.meta or {}), "visibility": data.visibility}
    if data.minors is not None:
        meta = dict(meeting.meta or {})
        if meeting.status not in ("draft", "live", "paused"):
            raise HTTPException(status.HTTP_409_CONFLICT, "La reunión ya se procesó")
        if not data.minors and meta.get("minors") and not meta.get("minors_pending"):
            raise HTTPException(status.HTTP_409_CONFLICT, "Ya se marcó que hablan alumnos")
        meta.pop("minors_pending", None)
        if data.minors:
            meta["minors"] = True
        else:
            meta.pop("minors", None)
        meeting.meta = meta
        await audit(db, ctx.org_id, ctx.user.id, "meeting.minors", "meeting", str(meeting.id),
                    detail={"minors": data.minors})
    if data.level is not None and data.level != meeting.level:
        if meeting.kind == "interna":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Las reuniones internas no tienen nivel")
        if data.level not in LEVELS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nivel desconocido")
        # Cambiar de nivel cambia quién la ve: lo decide quien dirige los dos
        # niveles (el de antes y el nuevo) o un admin de la sede.
        managed = (await ctx.scope(db)).managed_levels
        if data.level not in managed or (meeting.level is not None and meeting.level not in managed):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo dirección de los dos niveles puede moverla")
        await audit(db, ctx.org_id, ctx.user.id, "meeting.level", "meeting", str(meeting.id),
                    detail={"from": meeting.level, "to": data.level})
        meeting.level = data.level
    await db.commit()
    return await get_meeting(meeting_id, ctx, db)


@router.put("/{meeting_id}/staff", response_model=MeetingOut)
async def set_meeting_staff(
    meeting_id: uuid.UUID,
    data: StaffIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Quiénes de la sede estuvieron. Sumar a alguien es darle acceso: queda en auditoría."""
    meeting = await get_meeting_or_404(meeting_id, ctx, db, minimum_role="editor")
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso de edición")
    participants = list(
        (await db.execute(select(MeetingParticipant).where(MeetingParticipant.meeting_id == meeting.id)))
        .scalars()
        .all()
    )
    await _set_staff(db, ctx, meeting, data.user_ids, participants)
    await audit(db, ctx.org_id, ctx.user.id, "meeting.staff", "meeting", str(meeting.id),
                detail={"user_ids": [str(user_id) for user_id in data.user_ids]})
    await db.commit()
    return await get_meeting(meeting_id, ctx, db)


class MoveSedeIn(BaseModel):
    organization_id: uuid.UUID
    # Nivel en la sede nueva. Sin él, el mismo de ahora si allá puede crear en
    # ese nivel; si no, el primero en el que puede.
    level: str | None = None


@router.post("/{meeting_id}/sede")
async def move_to_other_sede(
    meeting_id: uuid.UUID,
    data: MoveSedeIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Pasar la reunión a otra sede de quien la grabó (pedido de Bauti, 27/10).

    Para quien trabaja en las dos sedes y grabó en la que no era. La pasa
    quien la grabó o quien administra la sede donde está, y solo a una sede de
    la que esa persona también es parte, en un nivel donde puede crear
    reuniones. Se mueve todo lo de la reunión y se suelta lo que es de la sede
    vieja (familia, motivo, proyectos, número de acta y carpeta de Drive):
    services/meeting_move.py. Queda en la auditoría de las dos sedes.
    """
    from ..models import Minutes, Organization
    from ..services import meeting_move
    from ..services.access import load_scope

    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if meeting.created_by != ctx.user.id and ctx.role not in ("admin", "owner"):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "La cambia de sede quien la grabó o quien administra la sede"
        )
    if meeting.status in ("live", "paused", "processing"):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Se puede cambiar de sede cuando termina de grabarse y procesarse"
        )
    if meeting.kind == "interna":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Las reuniones internas son de un grupo de la sede: no se cambian"
        )
    if data.organization_id == meeting.organization_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "La reunión ya está en esa sede")
    target = await db.get(Organization, data.organization_id)
    membership = (
        await db.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == data.organization_id,
                OrganizationMember.user_id == ctx.user.id,
            )
        )
    ).scalar_one_or_none()
    if target is None or target.deleted_at is not None or target.is_personal or membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No sos parte de esa sede")
    creatable = (await load_scope(db, target.id, ctx.user.id, membership.role)).creatable_levels
    if data.level is not None and data.level not in creatable:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "En esa sede no podés crear reuniones en ese nivel")
    level = data.level or (meeting.level if meeting.level in creatable else (creatable[0] if creatable else None))
    if level is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "En esa sede todavía no tenés un nivel asignado")

    source_id = meeting.organization_id
    await meeting_move.move_meeting(db, meeting, target.id, level)
    # La carpeta de Drive y el archivo del acta eran del Drive de la sede vieja.
    meeting.drive_folder_id = None
    meeting.student_ids = None
    minutes = (await db.execute(select(Minutes).where(Minutes.meeting_id == meeting.id))).scalar_one_or_none()
    if minutes is not None:
        minutes.drive_file_id = None
        minutes.drive_file_url = None
        minutes.drive_synced_version = None
    detail = {"by": ctx.user.email, "from": str(source_id), "to": str(target.id), "title": meeting.title}
    await audit(db, source_id, ctx.user.id, "meeting.moved_out", "meeting", str(meeting.id), detail=detail)
    await audit(db, target.id, ctx.user.id, "meeting.moved_in", "meeting", str(meeting.id), detail=detail)
    await db.commit()
    return {"meeting_id": str(meeting.id), "organization_id": str(target.id), "level": meeting.level}


@router.delete("/{meeting_id}", status_code=204)
async def delete_meeting(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if meeting.created_by != ctx.user.id:
        ctx.require_role("admin")
    meeting.deleted_at = datetime.now(UTC)
    # Las voces sin nombre que quedaban guardadas por si alguien las nombraba.
    await voice_learning.forget_pending(db, meeting.id)
    await audit(db, ctx.org_id, ctx.user.id, "meeting.delete", "meeting", str(meeting.id))
    await db.commit()


# ── Ciclo de vida ────────────────────────────────────────────────


@router.post("/{meeting_id}/start", response_model=MeetingOut)
async def start_meeting(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso")
    # "live" es idempotente: si el navegador se cerró o se recargó la página, la
    # reunión sigue live en el servidor y reconectar no debe fallar.
    if meeting.status not in ("draft", "paused", "live"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"No se puede iniciar desde estado {meeting.status}")
    if meeting.status != "live":
        # Reconectar una reunión que ya está en vivo nunca se corta a la mitad.
        await _within_limits(plans.check_audio_month(db, ctx.org, ctx.user))
    if meeting.status == "draft":
        meeting.started_at = datetime.now(UTC)
    meeting.status = "live"
    await audit(db, ctx.org_id, ctx.user.id, "meeting.start", "meeting", str(meeting.id))
    await db.commit()
    await live_bus.publish(str(meeting.id), {"type": "status", "status": "live"})
    return await get_meeting(meeting_id, ctx, db)


@router.post("/{meeting_id}/pause", response_model=MeetingOut)
async def pause_meeting(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if meeting.status != "live":
        raise HTTPException(status.HTTP_409_CONFLICT, "La reunión no está en vivo")
    meeting.status = "paused"
    await db.commit()
    await live_bus.publish(str(meeting.id), {"type": "status", "status": "paused"})
    return await get_meeting(meeting_id, ctx, db)


@router.post("/{meeting_id}/finish", response_model=MeetingOut)
async def finish_meeting(
    meeting_id: uuid.UUID,
    background: BackgroundTasks,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso")
    if meeting.status not in ("live", "paused"):
        raise HTTPException(status.HTTP_409_CONFLICT, "La reunión no está activa")

    meeting.status = "processing"
    meeting.ended_at = datetime.now(UTC)
    if meeting.started_at:
        meeting.duration_seconds = int((meeting.ended_at - meeting.started_at).total_seconds())
    # el último timestamp del transcript es más preciso que el reloj
    last_ms = (
        await db.execute(
            select(func.max(TranscriptSegment.end_ms)).where(
                TranscriptSegment.meeting_id == meeting.id
            )
        )
    ).scalar()
    if last_ms:
        meeting.duration_seconds = max(meeting.duration_seconds, int(last_ms / 1000))
    meeting.processing_state = {"stage": "queued", "progress": 0}
    await audit(db, ctx.org_id, ctx.user.id, "meeting.finish", "meeting", str(meeting.id))
    await db.commit()

    await live_bus.publish(str(meeting.id), {"type": "status", "status": "processing"})
    # El pipeline también cierra el audio de trabajo (y la grabación, si hay).
    background.add_task(run_finalize_pipeline, str(meeting.id))
    return await get_meeting(meeting_id, ctx, db)


@router.post("/{meeting_id}/reprocess", response_model=MeetingOut)
async def reprocess_meeting(
    meeting_id: uuid.UUID,
    background: BackgroundTasks,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """Vuelve a correr el pipeline de una reunión que quedó en "failed".

    Sin esto, una reunión que falló (o que cortó un reinicio) no tenía arreglo
    desde la interfaz: `finish` sólo acepta reuniones activas. El transcript
    está guardado, así que se puede procesar de nuevo sin perder nada.
    """
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso")
    if meeting.status != "failed":
        raise HTTPException(status.HTTP_409_CONFLICT, "Sólo se puede volver a procesar una reunión que falló")
    meeting.status = "processing"
    meeting.processing_state = {"stage": "queued", "progress": 0}
    await audit(db, ctx.org_id, ctx.user.id, "meeting.reprocess", "meeting", str(meeting.id))
    await db.commit()
    await live_bus.publish(str(meeting.id), {"type": "status", "status": "processing"})
    background.add_task(run_finalize_pipeline, str(meeting.id))
    return await get_meeting(meeting_id, ctx, db)


# ── Marcadores durante la reunión ────────────────────────────────


class BookmarkIn(BaseModel):
    kind: str = Field(pattern="^(important|note|decision|task|moment)$")
    at_ms: int = Field(ge=0)
    note: str | None = Field(default=None, max_length=2000)


class BookmarkOut(BookmarkIn):
    id: uuid.UUID
    created_by: uuid.UUID

    class Config:
        from_attributes = True


@router.post("/{meeting_id}/bookmarks", response_model=BookmarkOut, status_code=201)
async def add_bookmark(
    meeting_id: uuid.UUID,
    data: BookmarkIn,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    bookmark = Bookmark(
        meeting_id=meeting.id, created_by=ctx.user.id, kind=data.kind, at_ms=data.at_ms, note=data.note
    )
    db.add(bookmark)
    await db.commit()
    await db.refresh(bookmark)
    return bookmark


@router.get("/{meeting_id}/bookmarks", response_model=list[BookmarkOut])
async def list_bookmarks(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    rows = (
        (
            await db.execute(
                select(Bookmark).where(Bookmark.meeting_id == meeting.id).order_by(Bookmark.at_ms)
            )
        )
        .scalars()
        .all()
    )
    return rows


# ── Insights de una reunión (lectura) ────────────────────────────


class InsightsOut(BaseModel):
    decisions: list[dict]
    action_items: list[dict]
    questions: list[dict]


@router.get("/{meeting_id}/insights", response_model=InsightsOut)
async def get_insights(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)

    def _ser(rows, fields):
        return [
            {f: (str(getattr(r, f)) if f == "id" else getattr(r, f)) for f in fields} for r in rows
        ]

    decisions = (
        (await db.execute(select(Decision).where(Decision.meeting_id == meeting.id).order_by(Decision.created_at)))
        .scalars()
        .all()
    )
    actions = (
        (await db.execute(select(ActionItem).where(ActionItem.meeting_id == meeting.id).order_by(ActionItem.created_at)))
        .scalars()
        .all()
    )
    questions = (
        (await db.execute(select(Question).where(Question.meeting_id == meeting.id).order_by(Question.created_at)))
        .scalars()
        .all()
    )
    return InsightsOut(
        decisions=_ser(decisions, ["id", "text", "context", "evidence_start_ms", "evidence_end_ms", "status", "source"]),
        action_items=[
            {
                "id": str(a.id),
                "text": a.text,
                "assignee_name": a.assignee_name,
                "assignee_user_id": str(a.assignee_user_id) if a.assignee_user_id else None,
                "assignee_email": a.assignee_email,
                "suggested_assignee": a.suggested_assignee,
                "due_text": a.due_text,
                "due_date": a.due_date.isoformat() if a.due_date else None,
                "status": a.status,
                "evidence_start_ms": a.evidence_start_ms,
                "evidence_end_ms": a.evidence_end_ms,
                "source": a.source,
            }
            for a in actions
        ],
        questions=_ser(questions, ["id", "text", "resolved", "evidence_start_ms", "evidence_end_ms"]),
    )
