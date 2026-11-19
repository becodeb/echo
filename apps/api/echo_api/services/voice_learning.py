"""Mi voz aprende de las reuniones (docs/plan-correcciones.md §7.4).

La muestra de "Mi voz" son 12 s leídos frente a la pantalla; en las reuniones
la persona habla distinto, más lejos y con otro micrófono. Cada vez que se
sabe **con seguridad** que una persona de una reunión es alguien que grabó su
voz, su perfil (`UserVoiceSample.embedding`, lo que se compara) se acerca un
poco a cómo suena en las reuniones.

Cuándo aprende (un error envenena el perfil, así que solo con esto):
- **Alguien la nombró a mano**: confirmó "¿Puede ser Laura?" o le escribió el
  nombre de una sola persona del colegio que pudo haber estado. Y la voz no
  lo contradice (`MANUAL_FLOOR`): si el parecido con su perfil da bien negativo, lo
  más probable es que le hayan puesto el nombre a la otra persona.
- **O la voz coincide muy por encima de lo que alcanza para sugerir**
  (`LEARN_SCORE` y `LEARN_MARGIN`), o la persona dijo "soy Laura" y además la
  voz coincide. La voz sola sigue sin poner el nombre: solo suma al perfil.
Nunca de reuniones con menores, ni si la persona apagó "Mejorar el
reconocimiento con mis reuniones", ni de alguien que habló menos de
`MIN_LEARN_MS`, ni de reuniones donde habló una sola persona (sin otra voz
no se puede separar la voz de la sala), ni dos veces de la misma reunión.

Cómo aprende: el perfil es un promedio de la muestra, que siempre pesa
`SAMPLE_WEIGHT` reuniones, y de las últimas `MAX_MEETINGS` reuniones. Así una
reunión rara mueve poco, y la muestra nunca pesa menos de un cuarto.
Se aprende la voz de la persona **sin lo común de la reunión** (lo mismo que
`voiceprint.match_scores` compara contra las muestras): `embedding` se guarda
de forma que `voiceprint.speaker_part(embedding)` sea ese promedio.

Qué se guarda (son datos biométricos; nunca audio):
- `voice_learnings`: un vector por reunión aprendida, de quien grabó su voz y
  tiene la opción prendida. Hasta `MAX_MEETINGS` por persona. Se borran al
  apagar la opción, al grabar o borrar la muestra y al borrar la cuenta. Al
  sacar uno, el perfil se rearma sin esa reunión.
- `speakers.voice_print`: la voz de una persona de la reunión que todavía
  nadie nombró, **solo si puede ser** alguien que grabó su voz y tiene la
  opción prendida (el audio se borra al terminar: sin esto no habría de qué
  aprender cuando la nombran después). Se borra apenas alguien le pone
  nombre —sea quien sea—, al borrar la reunión y, si nadie la nombra, a los
  `PENDING_DAYS` días. De quien no se parece a ninguna muestra no queda nada.

Medido el 19/11 (bench/voice_learning_bench.py y las muestras de producción):
ver los números al lado de cada constante.
"""
from __future__ import annotations

import functools
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..models import (
    FamilyMember,
    Meeting,
    MeetingParticipant,
    OrganizationMember,
    Speaker,
    User,
    UserVoiceSample,
    VoiceLearning,
)
from . import voiceprint
from .privacy import fold

log = logging.getLogger("echo.voice_learning")

# La muestra pesa como esta cantidad de reuniones, siempre: la primera reunión
# es un cuarto del perfil, y con las 9 la muestra sigue siendo un cuarto. Con
# peso 2 una sola reunión equivocada daba vuelta el perfil (la persona bajaba
# a −0,30 y la otra subía a 0,60); con 3 queda en −0,14 / 0,50 y se arregla
# sola con tres reuniones buenas (0,37-0,63 contra 0,43).
SAMPLE_WEIGHT = 3.0
# Reuniones que entran en el perfil (las últimas); las anteriores se borran.
MAX_MEETINGS = 9
# Menos que esto hablando sin pisarse y la huella de la reunión se mueve: con
# 6-10 s se parecía 0,81-0,83 (en el peor caso) a la de 30 s de la misma
# persona; con 20 s, 0,97.
MIN_LEARN_MS = 20000
# Por la voz sola, sin que nadie confirme: mucho más que para sugerir
# (voiceprint.SUGGEST 0,45 y MARGIN 0,12). Las personas de 8 reuniones de
# prueba contra las 19 muestras de producción (312 comparaciones con muestras
# ajenas): percentil 95 en 0,26 y una en 0,60 (0,65 contra un perfil que ya
# aprendió); las propias, entre −0,07 y 0,62 con la muestra sola y 0,65-0,86
# cuando el perfil ya aprendió. Así que la voz sola casi nunca alcanza para
# empezar: arranca cuando alguien confirma, y esto lo mantiene al día.
LEARN_SCORE = 0.75
LEARN_MARGIN = 0.25
# A mano: alcanza con que la voz no diga claramente lo contrario. En una
# reunión de dos, lo que una persona se parece a un perfil es lo que la otra
# se "desparece": si a quien nombraron le da −0,3, la que es, es la otra. Hay
# voces que contra su propia muestra dan casi cero (una de producción:
# −0,07 a 0,17 en seis tramos): con el piso en 0 no aprenderían nunca.
MANUAL_FLOOR = -0.10
# Cuánto se guarda la voz de alguien sin nombre. En producción el 95 % de los
# nombres a mano se pone en las primeras 3 horas, y el más tardío a los 3 días.
PENDING_DAYS = 7
# Lo que respondió quien grabó al finalizar: "keep" o "forget" (en meta).
VOICES_KEY = "voices"


@dataclass
class VoiceNote:
    """La voz de una persona de la reunión, y qué hacer con ella."""

    part: np.ndarray  # sin lo común de la reunión, normalizada
    ms: int
    # Aprender ya (la voz coincide de sobra): de quién, y con qué parecido.
    learn: uuid.UUID | None = None
    score: float = 0.0


def clean_ms(rows: list[tuple[str | None, str, int, int]]) -> dict[str, int]:
    """Cuánto habló cada persona sin pisarse con otra."""
    out: dict[str, int] = {}
    for who, start, end in voiceprint.clean_turns([(label, start, end) for label, _, start, end in rows]):
        out[who] = out.get(who, 0) + end - start
    return out


def notes(rows, candidates, prints: dict[str, np.ndarray], names: dict, minors: bool) -> dict[str, VoiceNote]:
    """De qué personas de la reunión se puede aprender, ahora o si las nombran (puro).

    `candidates` y `names`: los de services/speaker_names.py. Solo cuentan los
    candidatos con muestra y con la opción prendida (`learn`).
    """
    learners = [c for c in candidates if c.voice is not None and c.learn and c.user_id]
    if minors or not learners or len(prints) < 2:
        return {}
    labels = list(prints)
    parts = voiceprint.people_parts([prints[label] for label in labels])
    scores = parts @ voiceprint.speaker_part(np.array([c.voice for c in learners], dtype=np.float64)).T
    by_user = {c.user_id: index for index, c in enumerate(learners)}
    spoken = clean_ms(rows)
    # Si dos personas de la reunión apuntan al mismo usuario (una lo dijo y la
    # voz es la de otra), no se sabe cuál es: de ninguna se aprende sola.
    claims = [naming.user_id for naming in names.values() if naming.user_id]
    out: dict[str, VoiceNote] = {}
    for i, label in enumerate(labels):
        ms = spoken.get(label, 0)
        if ms < MIN_LEARN_MS:
            continue
        note = VoiceNote(parts[i], ms)
        naming = names.get(label)
        column = by_user.get(naming.user_id) if naming is not None and naming.user_id else None
        if column is not None and claims.count(naming.user_id) == 1:
            sure = (
                naming.score >= LEARN_SCORE and naming.margin >= LEARN_MARGIN
                if naming.source == "voz"
                else naming.accepted and naming.voice_agrees
            )
            if sure:
                note.learn, note.score = naming.user_id, float(scores[i, column])
        if note.learn is None and float(scores[i].max()) < MANUAL_FLOOR:
            # No se parece a nadie que pueda aprender: no se guarda nada.
            continue
        out[label] = note
    return out


def profile(sample: np.ndarray, learned: list[np.ndarray]) -> np.ndarray:
    """El perfil: la muestra y las reuniones, como una huella más.

    Devuelve un vector de norma 1 cuyo `voiceprint.speaker_part` es el
    promedio (la muestra con peso `SAMPLE_WEIGHT`, cada reunión con 1), para
    que `match_scores` lo compare igual que a una muestra.
    """
    sample = np.asarray(sample, dtype=np.float64)
    if not learned:
        return sample
    voice = SAMPLE_WEIGHT * voiceprint.speaker_part(sample)
    for vector in learned:
        vector = np.asarray(vector, dtype=np.float64)
        voice = voice + vector / (np.linalg.norm(vector) + 1e-9)
    voice = voice / (np.linalg.norm(voice) + 1e-9)
    common = voiceprint.global_mean()
    along = float(common @ voice)
    scale = -along + float(np.sqrt(along * along + max(1.0 - float(common @ common), 0.0)))
    return common + (scale or 1.0) * voice


def similarity(part, embedding) -> float:
    """Parecido de la voz de una persona de la reunión con un perfil."""
    return float(np.asarray(part, dtype=np.float64) @ voiceprint.speaker_part(np.asarray(embedding, dtype=np.float64)))


def _minors(meeting: Meeting) -> bool:
    meta = meeting.meta or {}
    return bool(meta.get("minors") or meta.get("minors_pending") or meta.get(VOICES_KEY) == "forget")


async def forget_meeting(db: AsyncSession, meeting_id: uuid.UUID) -> None:
    """Dijeron que no: ni voces sin nombre guardadas ni nada aprendido de esta reunión."""
    await forget_pending(db, meeting_id)
    for row in (
        await db.execute(select(VoiceLearning).where(VoiceLearning.meeting_id == meeting_id))
    ).scalars().all():
        await _unlearn(db, row)


# ── Base ─────────────────────────────────────────────────────────


async def _rebuild(db: AsyncSession, sample: UserVoiceSample) -> None:
    await db.flush()
    rows = (
        await db.execute(
            select(VoiceLearning)
            .where(VoiceLearning.sample_id == sample.id)
            .order_by(VoiceLearning.created_at.desc(), VoiceLearning.id)
        )
    ).scalars().all()
    for old in rows[MAX_MEETINGS:]:
        await db.delete(old)
    if sample.sample_embedding is None:
        return
    learned = [np.asarray(row.vector, dtype=np.float64) for row in rows[:MAX_MEETINGS]]
    sample.embedding = voiceprint.to_list(profile(np.asarray(sample.sample_embedding, dtype=np.float64), learned))


async def _usable_sample(db: AsyncSession, user_id: uuid.UUID) -> UserVoiceSample | None:
    """La muestra de esa persona, si puede aprender. Queda bloqueada hasta el
    commit: dos reuniones que terminan a la vez no pisan el perfil."""
    sample = (
        await db.execute(
            select(UserVoiceSample).where(UserVoiceSample.user_id == user_id).with_for_update()
        )
    ).scalar_one_or_none()
    if (
        sample is None
        or not sample.learn_from_meetings
        or sample.embedding is None
        or sample.sample_embedding is None
        or sample.embedding_model != voiceprint.MODEL_NAME
        or sample.duration_ms < voiceprint.MIN_SAMPLE_MS
    ):
        return None
    return sample


async def _learn(
    db: AsyncSession, sample: UserVoiceSample, meeting_id: uuid.UUID, speaker_id: uuid.UUID | None,
    vector, source: str, score: float,
) -> bool:
    row = (
        await db.execute(
            select(VoiceLearning).where(
                VoiceLearning.sample_id == sample.id, VoiceLearning.meeting_id == meeting_id
            )
        )
    ).scalar_one_or_none()
    if row is not None and row.speaker_id not in (None, speaker_id):
        # Ya aprendió de otra persona de esta reunión (la separación la partió
        # en dos, o le pusieron el mismo nombre a dos): no suma dos veces.
        return False
    values = voiceprint.to_list(np.asarray(vector, dtype=np.float32))
    if row is None:
        db.add(VoiceLearning(
            sample_id=sample.id, meeting_id=meeting_id, speaker_id=speaker_id,
            vector=values, source=source, score=round(score, 3),
        ))
        sample.learned_count = (sample.learned_count or 0) + 1
    else:
        row.speaker_id, row.vector, row.source, row.score = speaker_id, values, source, round(score, 3)
    await _rebuild(db, sample)
    log.info("mi voz: %s aprendió de %s (%s, %.2f)", sample.user_id, meeting_id, source, score)
    return True


async def _unlearn(db: AsyncSession, row: VoiceLearning) -> None:
    sample = (
        await db.execute(select(UserVoiceSample).where(UserVoiceSample.id == row.sample_id).with_for_update())
    ).scalar_one_or_none()
    await db.delete(row)
    if sample is not None:
        sample.learned_count = max((sample.learned_count or 0) - 1, 0)
        await _rebuild(db, sample)
        log.info("mi voz: %s deja de contar la reunión %s", sample.user_id, row.meeting_id)


async def forget_sample(db: AsyncSession, sample: UserVoiceSample) -> None:
    """El perfil vuelve a ser solo la muestra (apagó la opción o grabó de nuevo)."""
    for row in (
        await db.execute(select(VoiceLearning).where(VoiceLearning.sample_id == sample.id))
    ).scalars().all():
        await db.delete(row)
    sample.embedding = sample.sample_embedding
    sample.learned_count = 0


async def forget_pending(db: AsyncSession, meeting_id: uuid.UUID) -> None:
    """Saca las voces sin nombre guardadas de una reunión (se borró)."""
    await db.execute(
        update(Speaker)
        .where(Speaker.meeting_id == meeting_id, Speaker.voice_print.is_not(None))
        .values(voice_print=None, voice_ms=None)
    )


async def after_final_pass(meeting_id: uuid.UUID, sure: list[tuple[uuid.UUID, VoiceNote]]) -> None:
    """Después de reemplazar el transcript: lo aprendido de la versión anterior
    de la reunión se deshace (sus personas ya no existen) y se aprende de las
    que la voz reconoció de sobra. Nunca corta la pasada final."""
    try:
        async with SessionLocal() as db:
            previous = (
                await db.execute(select(VoiceLearning).where(VoiceLearning.meeting_id == meeting_id))
            ).scalars().all()
            for row in previous:
                await _unlearn(db, row)
            meeting = await db.get(Meeting, meeting_id)
            if meeting is not None and not _minors(meeting):
                for speaker_id, note in sure:
                    sample = await _usable_sample(db, note.learn) if note.learn else None
                    if sample is not None:
                        await _learn(db, sample, meeting_id, speaker_id, note.part, "voz", note.score)
            await db.commit()
    except Exception:  # noqa: BLE001 - sin aprender, la reunión sale igual
        log.exception("mi voz: no se pudo aprender de %s", meeting_id)


def _never_blocks(function):
    """Nombrar, descartar o unir personas anda igual aunque aprender falle:
    lo que hizo esta parte se deshace sola (savepoint) y queda en el log."""

    @functools.wraps(function)
    async def wrapper(db: AsyncSession, *args) -> None:
        try:
            async with db.begin_nested():
                await function(db, *args)
        except Exception:  # noqa: BLE001
            log.exception("mi voz: falló %s", function.__name__)

    return wrapper


async def _typed_member(db: AsyncSession, meeting: Meeting, name: str) -> uuid.UUID | None:
    """El nombre escrito a mano, ¿es el de una sola persona del colegio que
    pudo haber estado? Si en la reunión hay otra persona (de la familia, un
    invitado) a la que también le cabe ese nombre, no se sabe: nadie."""
    from .speaker_names import _names, could_have_been

    words = fold(name).split()
    if not words:
        return None
    members = (
        await db.execute(
            select(User.id, User.name)
            .join(OrganizationMember, OrganizationMember.user_id == User.id)
            .where(OrganizationMember.organization_id == meeting.organization_id)
        )
    ).all()
    participants = (
        await db.execute(
            select(MeetingParticipant.name, MeetingParticipant.user_id).where(MeetingParticipant.meeting_id == meeting.id)
        )
    ).all()
    present = could_have_been(meeting.created_by, members, participants)
    hits = {user_id for user_id, member_name in members if user_id in present and _names(member_name or "", words)}
    if len(hits) != 1:
        return None
    [hit] = hits
    hit_name = fold(next(member_name or "" for user_id, member_name in members if user_id == hit))
    others = [fold(p_name) for p_name, p_user in participants if p_name and p_user is None]
    if meeting.family_id:
        others += [
            fold(family_name)
            for (family_name,) in (
                await db.execute(select(FamilyMember.name).where(FamilyMember.family_id == meeting.family_id))
            ).all()
            if family_name
        ]
    for other in others:
        # El participante cargado a mano con el nombre de pila del miembro es
        # el miembro (así lo toma could_have_been); cualquier otro es otra persona.
        same_person = _names(hit_name, other.split())
        if not same_person and _names(other, words):
            return None
    return hit


@_never_blocks
async def on_named(db: AsyncSession, meeting: Meeting, speaker: Speaker) -> None:
    """Alguien le puso nombre a mano a una persona de la reunión (antes del commit).

    Si de esa persona ya se había aprendido para otro, se deshace. Si ahora es
    alguien que grabó su voz, se aprende. En cualquier caso su voz deja de
    estar guardada en la reunión.
    """
    user_id = speaker.user_id or await _typed_member(db, meeting, speaker.display_name or "")
    vector = speaker.voice_print
    speaker.voice_print, speaker.voice_ms = None, None
    kept = False
    for row in (
        await db.execute(
            select(VoiceLearning).where(VoiceLearning.meeting_id == meeting.id, VoiceLearning.speaker_id == speaker.id)
        )
    ).scalars().all():
        owner = (
            await db.execute(select(UserVoiceSample.user_id).where(UserVoiceSample.id == row.sample_id))
        ).scalar_one_or_none()
        if user_id is not None and owner == user_id:
            row.source, kept = "manual", True
            continue
        if vector is None:
            vector = row.vector
        await _unlearn(db, row)
    if kept or vector is None or user_id is None or _minors(meeting):
        return
    sample = await _usable_sample(db, user_id)
    if sample is None:
        return
    score = similarity(vector, sample.embedding)
    if score < MANUAL_FLOOR:
        log.info("mi voz: %s nombrada a mano en %s pero la voz no coincide (%.2f): no se aprende",
                 user_id, meeting.id, score)
        return
    await _learn(db, sample, meeting.id, speaker.id, vector, "manual", score)


@_never_blocks
async def on_rejected(db: AsyncSession, meeting: Meeting, speaker: Speaker, user_id: str | None) -> None:
    """"No es Laura": si la voz ya había sumado esa reunión al perfil de Laura, se deshace.

    La voz de la persona vuelve a quedar guardada en la reunión, por si
    después la nombran como otra."""
    for row in (
        await db.execute(
            select(VoiceLearning).where(VoiceLearning.meeting_id == meeting.id, VoiceLearning.speaker_id == speaker.id)
        )
    ).scalars().all():
        owner = (
            await db.execute(select(UserVoiceSample.user_id).where(UserVoiceSample.id == row.sample_id))
        ).scalar_one_or_none()
        if user_id is None or str(owner) == str(user_id):
            if speaker.voice_print is None:
                speaker.voice_print = row.vector
            await _unlearn(db, row)


@_never_blocks
async def on_merged(db: AsyncSession, source: Speaker, target: Speaker) -> None:
    """Dos personas de la reunión eran la misma: lo aprendido de la que
    desaparece se deshace (su voz era la de un pedazo, o de otra persona)."""
    for row in (
        await db.execute(select(VoiceLearning).where(VoiceLearning.speaker_id == source.id))
    ).scalars().all():
        await _unlearn(db, row)


_last_sweep: datetime | None = None


async def drop_stale(now: datetime | None = None, every: timedelta = timedelta(hours=1)) -> int:
    """Borra las voces sin nombre que llevan más de `PENDING_DAYS` guardadas."""
    global _last_sweep
    now = now or datetime.now(UTC)
    if _last_sweep is not None and now - _last_sweep < every:
        return 0
    _last_sweep = now
    async with SessionLocal() as db:
        result = await db.execute(
            update(Speaker)
            .where(Speaker.voice_print.is_not(None), Speaker.created_at < now - timedelta(days=PENDING_DAYS))
            .values(voice_print=None, voice_ms=None)
        )
        await db.commit()
    return result.rowcount or 0
