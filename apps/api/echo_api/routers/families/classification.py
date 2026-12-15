"""Clasificar una reunión: familia, motivo, gravedad, audiencia y asistencia, en un solo PUT."""
import uuid
from typing import Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    status,
)
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import get_db
from ...deps import OrgContext, can_edit_meeting, get_meeting_or_404, get_org_context
from ...models import (
    AUDIENCES,
    SEVERITIES,
    Family,
    FamilyMember,
    FamilyProfessional,
    Meeting,
    MeetingAttendance,
    MeetingProfessionalAttendance,
    MeetingReason,
    Professional,
)
from ...services.audit import audit
from .common import ClassificationIn, ClassificationOut, _get_family

router = APIRouter(tags=["families"])


# ── Clasificación de una reunión ─────────────────────────────────


async def _classification_out(meeting: Meeting, db: AsyncSession) -> ClassificationOut:
    family_name = None
    family_drive_url = None
    attendance: list[dict] = []
    all_present: bool | None = None

    if meeting.family_id:
        family = await db.get(Family, meeting.family_id)
        family_name = family.name if family else None
        family_drive_url = family.drive_url if family else None

        members = (
            (
                await db.execute(
                    select(FamilyMember)
                    .where(FamilyMember.family_id == meeting.family_id)
                    .order_by(FamilyMember.name)
                )
            )
            .scalars()
            .all()
        )
        rows = {
            row.family_member_id: row.attended
            for row in (
                await db.execute(
                    select(MeetingAttendance).where(MeetingAttendance.meeting_id == meeting.id)
                )
            )
            .scalars()
            .all()
        }
        attendance = [
            {
                "member_id": str(m.id),
                "name": m.name,
                "relationship_type": m.relationship_type,
                "is_guardian": m.is_guardian,
                "attended": rows.get(m.id, False),
                "recorded": m.id in rows,
            }
            for m in members
        ]
        guardians = [m for m in members if m.is_guardian]
        # Sin ningún registro de asistencia la respuesta correcta es "no se
        # sabe", no "no vinieron": son cosas distintas en un reporte.
        if guardians and any(m.id in rows for m in guardians):
            all_present = all(rows.get(m.id, False) for m in guardians)

    reason_name = None
    if meeting.reason_id:
        reason = await db.get(MeetingReason, meeting.reason_id)
        reason_name = reason.name if reason else None

    # Profesionales: los de la familia, más cualquiera que se haya marcado
    # como presente aunque no esté vinculado (una interconsulta puntual).
    pro_rows = {
        row.professional_id: row.attended
        for row in (
            await db.execute(
                select(MeetingProfessionalAttendance).where(
                    MeetingProfessionalAttendance.meeting_id == meeting.id
                )
            )
        )
        .scalars()
        .all()
    }
    linked_ids: set[uuid.UUID] = set()
    if meeting.family_id:
        linked_ids = {
            row
            for row in (
                await db.execute(
                    select(FamilyProfessional.professional_id).where(
                        FamilyProfessional.family_id == meeting.family_id
                    )
                )
            )
            .scalars()
            .all()
        }
    wanted = linked_ids | set(pro_rows)
    professionals: list[dict] = []
    if wanted:
        for pro in (
            (
                await db.execute(
                    select(Professional)
                    .where(Professional.id.in_(wanted), Professional.deleted_at.is_(None))
                    .order_by(Professional.name)
                )
            )
            .scalars()
            .all()
        ):
            professionals.append(
                {
                    "professional_id": str(pro.id),
                    "name": pro.name,
                    "role_label": pro.role_label,
                    "attended": pro_rows.get(pro.id, False),
                    "linked": pro.id in linked_ids,
                }
            )

    return ClassificationOut(
        family_id=meeting.family_id,
        family_name=family_name,
        family_drive_url=family_drive_url,
        reason_id=meeting.reason_id,
        reason_name=reason_name,
        severity=meeting.severity,
        audience=meeting.audience,
        attendance=attendance,
        all_guardians_present=all_present,
        professionals=professionals,
        student_ids=[uuid.UUID(student_id) for student_id in meeting.student_ids or []],
    )


@router.get("/api/meetings/{meeting_id}/classification", response_model=ClassificationOut)
async def get_classification(
    meeting_id: uuid.UUID,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db)
    return await _classification_out(meeting, db)


@router.put("/api/meetings/{meeting_id}/classification", response_model=ClassificationOut)
async def set_classification(
    meeting_id: uuid.UUID,
    data: ClassificationIn,
    background: BackgroundTasks,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    meeting = await get_meeting_or_404(meeting_id, ctx, db, minimum_role="editor")
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso de edición")

    if data.severity is not None and data.severity != "" and data.severity not in SEVERITIES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Gravedad desconocida")
    if data.audience is not None and data.audience != "" and data.audience not in AUDIENCES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Tipo de reunión desconocido")

    if data.family_id is not None:
        await _get_family(data.family_id, ctx, db)
    if data.reason_id is not None:
        reason = await db.get(MeetingReason, data.reason_id)
        if not reason or reason.organization_id != ctx.org_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Motivo no encontrado")

    family_changed = data.family_id != meeting.family_id
    if data.student_ids is not None or family_changed:
        wanted_students = set(data.student_ids or [])
        valid = set()
        if wanted_students and data.family_id:
            valid = set(
                (
                    await db.execute(
                        select(FamilyMember.id).where(
                            FamilyMember.family_id == data.family_id, FamilyMember.id.in_(wanted_students)
                        )
                    )
                ).scalars()
            )
        if valid != wanted_students:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Ese alumno no es de la familia")
        meeting.student_ids = sorted(str(student_id) for student_id in valid) or None
    folder_changed = family_changed or data.reason_id != meeting.reason_id
    meeting.family_id = data.family_id
    meeting.reason_id = data.reason_id
    meeting.severity = data.severity or None
    meeting.audience = data.audience or None

    existing = {
        row.family_member_id: row
        for row in (
            await db.execute(
                select(MeetingAttendance).where(MeetingAttendance.meeting_id == meeting.id)
            )
        )
        .scalars()
        .all()
    }

    if family_changed:
        # La asistencia pertenece a la familia anterior; dejarla sería mezclar
        # integrantes de dos familias en la misma reunión.
        for row in existing.values():
            await db.delete(row)
        existing = {}

    if data.attended_member_ids is not None and meeting.family_id:
        members = (
            (
                await db.execute(
                    select(FamilyMember).where(FamilyMember.family_id == meeting.family_id)
                )
            )
            .scalars()
            .all()
        )
        attended = set(data.attended_member_ids)
        for member in members:
            row = existing.get(member.id)
            if row is None:
                db.add(
                    MeetingAttendance(
                        meeting_id=meeting.id,
                        family_member_id=member.id,
                        attended=member.id in attended,
                    )
                )
            else:
                row.attended = member.id in attended

    if data.attended_professional_ids is not None:
        current = {
            row.professional_id: row
            for row in (
                await db.execute(
                    select(MeetingProfessionalAttendance).where(
                        MeetingProfessionalAttendance.meeting_id == meeting.id
                    )
                )
            )
            .scalars()
            .all()
        }
        wanted = set(data.attended_professional_ids)
        for professional_id in wanted:
            pro = await db.get(Professional, professional_id)
            if not pro or pro.organization_id != ctx.org_id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Profesional no encontrado")
            row = current.get(professional_id)
            if row is None:
                db.add(
                    MeetingProfessionalAttendance(
                        meeting_id=meeting.id, professional_id=professional_id, attended=True
                    )
                )
            else:
                row.attended = True
        # A diferencia de la familia, acá se borra en vez de marcar ausente:
        # un profesional que no vino simplemente no participó de esta reunión,
        # no es una ausencia que haya que contar.
        for professional_id, row in current.items():
            if professional_id not in wanted:
                await db.delete(row)

    if meeting.family_id and (meeting.meta or {}).get("family_suggestion", {}).get("status") == "pending":
        # Ya eligió la familia a mano: el cartel de la sugerencia se va.
        meeting.meta = {**meeting.meta, "family_suggestion": {**meeting.meta["family_suggestion"], "status": "done"}}

    await audit(db, ctx.org_id, ctx.user.id, "meeting.classify", "meeting", str(meeting.id))
    await db.commit()
    await db.refresh(meeting)
    if folder_changed and meeting.drive_folder_id:
        # La carpeta de Drive sigue a la reunión: a la familia nueva, con el motivo nuevo.
        from ...services.drive import sync_meeting_folder

        background.add_task(sync_meeting_folder, meeting.id)
    return await _classification_out(meeting, db)


class SuggestionIn(BaseModel):
    # accept: la familia sugerida (o crearla, si la sugerencia es crearla);
    # dismiss: no es con una familia o la elige a mano.
    action: Literal["accept", "dismiss"]


@router.post("/api/meetings/{meeting_id}/family-suggestion", response_model=ClassificationOut)
async def answer_family_suggestion(
    meeting_id: uuid.UUID,
    data: SuggestionIn,
    background: BackgroundTasks,
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
):
    """La familia que Echo sugirió al terminar una reunión sin familia (services/family_suggest.py)."""
    meeting = await get_meeting_or_404(meeting_id, ctx, db, minimum_role="editor")
    if not can_edit_meeting(ctx, meeting):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sin permiso de edición")
    suggestion = dict((meeting.meta or {}).get("family_suggestion") or {})
    if suggestion.get("status") != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "La sugerencia ya se respondió")
    if data.action == "accept":
        if meeting.family_id is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "La reunión ya tiene familia")
        if suggestion.get("family_id"):
            family = await _get_family(uuid.UUID(suggestion["family_id"]), ctx, db)
        elif suggestion.get("create_name"):
            family = Family(organization_id=ctx.org_id, name=suggestion["create_name"][:200])
            db.add(family)
            await db.flush()
            await audit(db, ctx.org_id, ctx.user.id, "family.create", "family", str(family.id))
        else:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No hay familia para sugerir")
        students = [
            str(member_id)
            for member_id in (
                await db.execute(
                    select(FamilyMember.id).where(
                        FamilyMember.family_id == family.id,
                        FamilyMember.id.in_([uuid.UUID(sid) for sid in suggestion.get("student_ids") or []]),
                    )
                )
            ).scalars()
        ]
        meeting.family_id = family.id
        meeting.student_ids = sorted(students) or None
        suggestion["family_id"] = str(family.id)
    suggestion["status"] = "accepted" if data.action == "accept" else "dismissed"
    meeting.meta = {**(meeting.meta or {}), "family_suggestion": suggestion}
    await audit(db, ctx.org_id, ctx.user.id, f"meeting.family_suggestion.{data.action}", "meeting", str(meeting.id))
    await db.commit()
    await db.refresh(meeting)
    if data.action == "accept" and meeting.drive_folder_id:
        from ...services.drive import sync_meeting_folder

        background.add_task(sync_meeting_folder, meeting.id)
    return await _classification_out(meeting, db)
