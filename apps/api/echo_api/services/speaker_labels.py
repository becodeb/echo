"""Cuando una persona recibe su nombre después, lo ya escrito deja de decir "Persona 2".

El resumen, las tareas, las decisiones y los temas se escriben al terminar la
reunión con lo que se sabe en ese momento: quien todavía no tiene nombre
figura con su etiqueta ("Persona 2"). Si después alguien confirma "¿Es
Laura?", le pone el nombre a mano, la une con otra persona o la IA la
identifica en un reintento, el transcript ya lo mostraba (lee el nombre de la
persona) pero lo escrito seguía con la etiqueta (18/11: resúmenes y tareas con
"Persona 2" en 13 de las últimas 14 reuniones).

`put_name` reemplaza la etiqueta, entera, por el nombre en lo generado por la
IA. El acta no se toca: tiene versiones y puede estar aprobada o firmada.
"""
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..models import ActionItem, Decision, Meeting, MeetingSummary, MeetingTopic, Question, Risk, Speaker

# Lo que la pasada de la reunión guarda en meeting.meta con texto de la IA.
META_KEYS = ("next_steps", "timeline")


def _pattern(label: str) -> re.Pattern:
    # Entera: "Persona 2" no toca "Persona 21" ni "Personas 2".
    return re.compile(rf"(?<!\w){re.escape(label)}(?!\w)")


def _replace(value, pattern: re.Pattern, name: str):
    """`value` (texto, lista o diccionario) con la etiqueta cambiada por el nombre."""
    if isinstance(value, str):
        return pattern.sub(lambda _: name, value)
    if isinstance(value, list):
        return [_replace(item, pattern, name) for item in value]
    if isinstance(value, dict):
        return {key: _replace(item, pattern, name) for key, item in value.items()}
    return value


async def put_name(db: AsyncSession, meeting_id: uuid.UUID, label: str | None, name: str | None) -> int:
    """Cambia `label` ("Persona 2") por `name` en lo generado de la reunión.

    No hace commit: lo hace quien llama, junto con el cambio de nombre.
    Devuelve en cuántos lugares cambió algo.
    """
    label, name = (label or "").strip(), (name or "").strip()
    if not label or not name or label == name:
        return 0
    pattern = _pattern(label)
    changed = 0
    for summary in (
        await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == meeting_id))
    ).scalars():
        content = _replace(summary.content, pattern, name)
        if content != summary.content:
            summary.content = content
            changed += 1
    columns = (
        (ActionItem, ("text", "suggested_assignee")),
        (Decision, ("text", "context")),
        (MeetingTopic, ("title", "summary")),
        (Question, ("text",)),
        (Risk, ("text",)),
    )
    for model, fields in columns:
        for row in (await db.execute(select(model).where(model.meeting_id == meeting_id))).scalars():
            for field in fields:
                value = getattr(row, field)
                if value and pattern.search(value):
                    # Los campos cortos (a quién se sugiere, el título) no se pasan de su largo.
                    limit = getattr(getattr(model, field).type, "length", None)
                    setattr(row, field, pattern.sub(lambda _: name, value)[:limit])
                    changed += 1
    meeting = await db.get(Meeting, meeting_id)
    if meeting is not None and meeting.meta:
        meta = {key: _replace(value, pattern, name) if key in META_KEYS else value for key, value in meeting.meta.items()}
        if meta != meeting.meta:
            meeting.meta = meta
            changed += 1
    return changed


async def put_known_names(meeting_id: uuid.UUID) -> int:
    """Lo mismo para todas las personas de la reunión que ya tienen nombre.

    Para cuando los nombres llegan después de lo escrito: la IA tardó más que
    el acta (services/pipeline.py) o los dedujo en un reintento de la
    separación (services/diarization.py).
    """
    changed = 0
    async with SessionLocal() as db:
        speakers = (
            await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_id, Speaker.display_name.is_not(None)))
        ).scalars().all()
        for speaker in speakers:
            changed += await put_name(db, meeting_id, speaker.label, speaker.display_name)
        if changed:
            await db.commit()
    return changed
