"""Reemplazar el texto en vivo por el de la pasada final."""
import logging
import uuid

from sqlalchemy import delete, select

from ...db import SessionLocal
from ...models import (
    Meeting,
    Speaker,
    TranscriptSegment,
)
from .. import voice_learning, voiceprint
from ..speaker_names import Naming
from .common import SPEAKER_COLORS, Row

log = logging.getLogger("echo.diarization")



async def _replace_transcript(
    meeting_id: uuid.UUID, final: list[Row], names: dict[str, Naming], only_if_unedited: bool = False,
    voices: dict[str, "voice_learning.VoiceNote"] | None = None,
) -> bool:
    """Reemplaza el transcript en vivo por el final, con sus personas.

    `voices`: las voces de las que "Mi voz" puede aprender
    (services/voice_learning.py). Las que la voz reconoció de sobra se suman
    ya al perfil; las demás quedan unos días en la persona, por si la nombran.

    only_if_unedited: no reemplaza (y devuelve False) si alguien corrigió algún
    tramo. Los tramos quedan bloqueados mientras tanto, así una corrección que
    llega justo ahora espera y no se pierde en silencio.
    """
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        if meeting is None:
            return False
        if only_if_unedited:
            edited = (
                await db.execute(
                    select(TranscriptSegment.edited)
                    .where(TranscriptSegment.meeting_id == meeting_id)
                    .with_for_update()
                )
            ).scalars().all()
            if any(edited):
                return False
        await db.execute(delete(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting_id))
        await db.execute(delete(Speaker).where(Speaker.meeting_id == meeting_id))

        speakers: dict[str, Speaker] = {}
        unnamed = 0
        for label, *_ in final:
            if label is None or label in speakers:
                continue
            naming = names.get(label)
            unnamed += 1
            accepted = naming is not None and naming.accepted
            speakers[label] = Speaker(
                meeting_id=meeting_id,
                label=f"Persona {unnamed}",
                display_name=naming.name[:200] if accepted else None,
                user_id=naming.user_id if accepted else None,
                name_source=naming.source if accepted else None,
                identity_suggestion=(
                    naming.suggestion() if naming is not None and (not accepted or naming.extra) else None
                ),
                color=SPEAKER_COLORS[len(speakers) % len(SPEAKER_COLORS)],
            )
            note = (voices or {}).get(label)
            if note is not None and note.learn is None:
                speakers[label].voice_print = voiceprint.to_list(note.part)
                speakers[label].voice_ms = note.ms
            db.add(speakers[label])
        await db.flush()
        sure = [(speakers[label].id, note) for label, note in (voices or {}).items() if label in speakers and note.learn]

        for seq, (label, text, start, end) in enumerate(sorted(final, key=lambda row: row[2]), start=1):
            db.add(
                TranscriptSegment(
                    meeting_id=meeting_id,
                    organization_id=meeting.organization_id,
                    seq=seq,
                    start_ms=start,
                    end_ms=end,
                    text=text,
                    is_final=True,
                    speaker_hint=label,
                    speaker_id=speakers[label].id if label is not None else None,
                )
            )
        await db.commit()
        log.info("transcripción final: %s → %s tramos, %s personas", meeting_id, len(final), len(speakers))
    await voice_learning.after_final_pass(meeting_id, sure)
    return True
