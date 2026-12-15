"""Ponerle nombre a cada persona con la IA (roles de una lista cerrada)."""
import logging
import re
import uuid

from sqlalchemy import select

from ...db import SessionLocal
from ...models import (
    Family,
    FamilyMember,
    InternalGroup,
    Meeting,
    MeetingParticipant,
    Speaker,
    TranscriptSegment,
    User,
)
from ..llm.base import reasoning
from .common import _normalize

log = logging.getLogger("echo.diarization")



# ── Nombres con la IA ────────────────────────────────────────────


def _mentioned(name: str, heard: set[str]) -> bool:
    """Alguna palabra del nombre (de 3+ letras) se dijo en la reunión."""
    return any(len(word) >= 3 and word in heard for word in _normalize(name).split())

# Los únicos roles que puede poner la IA (sin "persona del ambiente" ni
# "personal del colegio"): un rol inventado confunde más que "Persona 1".
ROLES = (
    "directora", "director", "vicedirectora", "vicedirector", "secretaria", "secretario",
    "coordinadora", "coordinador", "docente", "maestra", "maestro", "profesora", "profesor",
    "preceptora", "preceptor", "psicopedagoga", "psicopedagogo", "psicóloga", "psicólogo",
    "orientadora", "orientador", "fonoaudióloga", "acompañante terapéutica", "madre", "padre",
    "tutora", "tutor", "abuela", "abuelo", "alumna", "alumno",
)
_ROLE = re.compile(
    r"^(?:(?:" + "|".join(ROLES) + r")(?: de [a-záéíóúñ]+)?|(?:mamá|papá|madre|padre|abuela|abuelo|tutora|tutor|"
    r"hermana|hermano) de .{2,60})$",
    re.IGNORECASE,
)

NAMING_SYSTEM = f"""Identificás a las personas que hablan en la transcripción de una reunión de un colegio.
Usá solo lo que surge de la conversación y del contexto. Nunca inventes nombres: si nadie dice
cómo se llama una persona y no es inequívoco por el contexto, dejá "name" en null.
"role" tiene que ser uno de estos, o null si no es claro: {", ".join(ROLES)}; también
"<rol> de <materia o nombre>" (maestra de inglés, mamá de [ALUMNO_1]). Nunca otro rol.
Si no estás seguro, null en los dos.
Quien grabó la reunión estuvo en ella. Si te piden "recorder", decí cuál de las personas es:
casi siempre es quien la abre ("la idea de la reunión es...", "les cuento", "me pongo a
grabar"), presenta el tema, conduce y cierra. Si otra persona conduce o no se distingue,
"label" en null."""

# Quien grabó, elegido por la IA: con esto se pone el nombre (casi siempre es
# quien abre y conduce, y seguro estuvo). Si la voz ya lo sugería en esa misma
# persona, alcanza con menos; si la voz lo sugería en OTRA, no se pone.
# Ensayo del 4/12 con 30 reuniones reales: donde la voz lo sugería, la IA eligió
# a la misma persona 6 de 6; contra los que se nombraron solos ("soy..."),
# acertó 3 de 4 y el error fue con 0,6. Desde 0,7 no hubo errores a la vista.
# La IA casi nunca pasa de 0,75 en esto: con 0,8 no se nombraba a nadie.
RECORDER_SURE = 0.7
RECORDER_WITH_VOICE = 0.5


def recorder_choice(
    pick: dict | None, pending: set[str], voice_label: str | None
) -> str | None:
    """A qué persona sin nombre se le pone el nombre de quien grabó (puro).

    `pick`: lo que respondió la IA en "recorder". `voice_label`: la persona a
    la que la voz le sugirió quien grabó ("¿Puede ser X?"), si hay.
    """
    if not isinstance(pick, dict):
        return None
    label = str(pick.get("label") or "").strip()
    if label not in pending:
        return None
    try:
        confidence = float(pick.get("confidence") or 0)
    except (TypeError, ValueError):
        return None
    if voice_label is not None and voice_label != label:
        return None
    needed = RECORDER_WITH_VOICE if voice_label == label else RECORDER_SURE
    return label if confidence >= needed else None


async def name_speakers(meeting_id: uuid.UUID, provider) -> int:
    """Le pone nombre o rol a las personas sin nombre. Devuelve cuántas nombró."""
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        speakers = (
            (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_id))).scalars().all()
        )
        pending = [speaker for speaker in speakers if not speaker.display_name]
        if meeting is None or not pending:
            return 0
        segments = (
            (
                await db.execute(
                    select(TranscriptSegment)
                    .where(TranscriptSegment.meeting_id == meeting_id)
                    .order_by(TranscriptSegment.seq)
                )
            )
            .scalars()
            .all()
        )
        participants = (
            (await db.execute(select(MeetingParticipant).where(MeetingParticipant.meeting_id == meeting_id)))
            .scalars()
            .all()
        )
        creator = await db.get(User, meeting.created_by) if meeting.created_by else None
        # Quien grabó estuvo seguro (las de un Echo Device no tienen persona).
        # Si nadie lo nombró todavía, la IA dice cuál es (`recorder_choice`).
        ask_recorder = bool(creator and creator.name) and not any(
            speaker.user_id == creator.id
            or (speaker.display_name and _normalize(speaker.display_name) == _normalize(creator.name))
            for speaker in speakers
        )
        voice_label = None
        if ask_recorder:
            for speaker in pending:
                hint = speaker.identity_suggestion or {}
                if hint.get("source") == "voz" and str(hint.get("user_id") or "") == str(creator.id):
                    voice_label = speaker.label
        context = [f"Reunión: {meeting.title}"]
        if creator:
            context.append(f"La grabó: {creator.name}")
        if participants:
            context.append(
                "Participantes anotados: "
                + ", ".join(f"{p.name}{f' ({p.role_label})' if p.role_label else ''}" for p in participants)
            )
        if meeting.family_id:
            family = await db.get(Family, meeting.family_id)
            members = (
                (await db.execute(select(FamilyMember).where(FamilyMember.family_id == meeting.family_id)))
                .scalars()
                .all()
            )
            if family:
                context.append(
                    f"Familia: {family.name}. Integrantes: "
                    + (", ".join(f"{m.name} ({m.relationship_type})" for m in members) or "sin cargar")
                )
        if meeting.group_id:
            group = await db.get(InternalGroup, meeting.group_id)
            if group:
                context.append(f"Reunión interna del grupo {group.name}")
        named = [f"{s.label} ya identificada como {s.display_name}" for s in speakers if s.display_name]
        if named:
            context.append("; ".join(named))

        heard = set(_normalize(" ".join(seg.text for seg in segments)).split())

        blocks = []
        for speaker in pending:
            said = [seg.text for seg in segments if seg.speaker_id == speaker.id]
            sample = " / ".join(said[:14])[:1500]
            words = sum(len(text.split()) for text in said)
            blocks.append(f"{speaker.label} ({words} palabras en total): {sample}")

    recorder_ask = (
        f', "recorder": {{"label": "Persona N" o null, "confidence": número entre 0 y 1}} '
        f"(cuál de las personas de arriba es {creator.name}, que grabó la reunión)"
        if ask_recorder
        else ""
    )
    prompt = (
        "\n".join(context)
        + "\n\nLo que dijo cada persona (primeras frases; están numeradas en el orden en que hablaron por primera vez):\n"
        + "\n".join(blocks)
        + '\n\nRespondé con {"speakers": [{"label": "Persona 1", "name": string|null, '
        '"role": string|null, "confidence": número entre 0 y 1}]' + recorder_ask
        + "} con una entrada en speakers por cada persona de arriba."
    )
    # El acta espera este paso: sin razonar sale en un par de segundos (27/10,
    # una reunión de dos horas con 21 personas tardaba 13 s).
    with reasoning("none"):
        result = await provider.chat_json(NAMING_SYSTEM, [{"role": "user", "content": prompt}])
    entries = result.get("speakers", []) if isinstance(result, dict) else []
    recorder = (
        recorder_choice(result.get("recorder") if isinstance(result, dict) else None,
                        {speaker.label for speaker in pending}, voice_label)
        if ask_recorder
        else None
    )

    count = 0
    async with SessionLocal() as db:
        by_label = {
            speaker.label: speaker
            for speaker in (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_id))).scalars()
        }
        if recorder is not None:
            speaker = by_label.get(recorder)
            # Alguien pudo ponerle nombre a mano mientras la IA pensaba.
            if speaker is not None and not speaker.display_name:
                speaker.display_name = creator.name[:200]
                speaker.user_id = creator.id
                speaker.name_source = "ia"
                speaker.identity_suggestion = None
                count += 1
            else:
                recorder = None
        roles = [str(entry.get("role") or "").strip().lower() for entry in entries]
        for entry in entries:
            speaker = by_label.get(str(entry.get("label") or ""))
            if speaker is None or speaker.display_name:
                continue
            name = (entry.get("name") or "").strip() or None
            if name and recorder is not None and _normalize(name) == _normalize(creator.name):
                # Ya es otra persona: el mismo nombre en dos no.
                name = None
            role = (entry.get("role") or "").strip() or None
            if role and not _ROLE.match(role):
                role = None
            if role and not name and roles.count(role.lower()) > 1:
                # Dos "docente" no dicen quién es quién: mejor sin nombre.
                role = None
            try:
                confidence = float(entry.get("confidence") or 0)
            except (TypeError, ValueError):
                confidence = 0.0
            shown = f"{name} ({role})" if name and role else (name or role)
            if not shown:
                continue
            if name and not _mentioned(name, heard):
                # Nadie dijo ese nombre: la IA lo sacó de la lista de
                # participantes, y adivinar quién es quién sale cruzado (reunión
                # 89ddbc9d: puso "Bau" a la voz de Delfi). Queda como sugerencia
                # para que la persona lo confirme con un toque.
                confidence = min(confidence, 0.79)
            # La misma regla que la voz (Bauti, 6/10): 80 % o más, el nombre;
            # entre 50 y 80 %, "¿Es X?"; menos, nada: no se tira a adivinar.
            if confidence >= 0.8:
                speaker.display_name = shown[:200]
                speaker.name_source = "ia"
                count += 1
            elif confidence >= 0.5 and not speaker.identity_suggestion:
                # Una sugerencia por voz vale más que la de la IA: no se pisa.
                speaker.identity_suggestion = {"person_name": shown[:200], "confidence": round(confidence, 2), "source": "ia"}
        await db.commit()
    return count
