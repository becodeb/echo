"""Banco de "Finalizar": cuánto pasa desde que se toca hasta que la transcripción con personas está lista.

Simula el flujo real con un audio local, contra una base de prueba:

1. "Graba": va agregando el audio al PCM de trabajo de a 20 s y, en cada
   vuelta, corre la pasada por tramos del en vivo (`final_chunks.prepass._prepass_once`).
   Los tramos salen del cache de Scribe (bench/scribe_cache.py) al instante;
   el que no esté se le pide a ElevenLabs una sola vez y queda guardado.
2. "Toca Finalizar" en el segundo `--finish-at` y cronometra
   `diarization.diarize_meeting` entera: lo que falta transcribir, unir a las
   personas, los nombres y guardar el transcript. Es la etapa "transcripcion"
   de `processing_state.timings` en producción.

Lo que falta transcribir al finalizar se puede pedir de verdad (`--scribe live`,
gasta créditos: ~18 por minuto de audio) o repetir del cache esperando lo que
tardó la llamada real (`--scribe recorded`, gratis).

    DATABASE_URL=postgresql+asyncpg://echo:echo_dev_pw@127.0.0.1:55471/echo_bench \
    VOICEPRINT_MODEL=.../wespeaker_en_voxceleb_resnet34.onnx \
        python bench/finish_bench.py --pcm reunion.pcm --cache cache_scribe --key-file envs.json \
            --finish-at 860 [--old] [--scribe live] [--runs 3] [--out resultado.json]

`--old`: la cola entera en un solo pedido, como hasta el 19/11 (para comparar).
`--compare a.json b.json`: en qué porcentaje del tiempo hablado dos corridas
le ponen la misma persona a lo dicho (con la mejor correspondencia entre sus
personas).
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(API_ROOT))

STEP_SECONDS = 20  # cada cuánto corre la pasada del en vivo (PREPASS_EVERY_SECONDS)


async def _ensure_database() -> None:
    """Crea la base del banco (si no está) con sus migraciones."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    url = os.environ["DATABASE_URL"]
    name = url.rsplit("/", 1)[1]
    admin = create_async_engine(url.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        exists = (await connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name})).scalar()
        if not exists:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    await admin.dispose()
    if not exists:
        from alembic import command
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", str(API_ROOT / "alembic"))
        config.set_main_option("prepend_sys_path", str(API_ROOT))
        await asyncio.to_thread(command.upgrade, config, "head")


async def _seed() -> uuid.UUID:
    from echo_api.db import SessionLocal
    from echo_api.models import Meeting, Organization, OrganizationMember, User

    async with SessionLocal() as db:
        user = User(email=f"finish-bench-{uuid.uuid4().hex[:8]}@echodemo.dev", name="Banco", password_hash="x")
        org = Organization(name="Banco", slug=f"finish-bench-{uuid.uuid4().hex[:6]}", plan="cortesia")
        db.add_all([user, org])
        await db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="owner"))
        meeting = Meeting(
            organization_id=org.id, created_by=user.id, title="Banco de Finalizar", status="live", kind="familia",
            level="primaria", started_at=datetime.now(UTC), language="es",
        )
        db.add(meeting)
        await db.commit()
        return meeting.id


class Timers:
    """Cuánto se lleva cada paso (sumado, si corre varias veces)."""

    def __init__(self) -> None:
        self.seconds: Counter = Counter()

    def wrap(self, module, name: str, label: str) -> None:
        original = getattr(module, name)
        if asyncio.iscoroutinefunction(original):
            async def timed(*args, **kwargs):
                began = time.monotonic()
                try:
                    return await original(*args, **kwargs)
                finally:
                    self.seconds[label] += time.monotonic() - began
        else:
            def timed(*args, **kwargs):
                began = time.monotonic()
                try:
                    return original(*args, **kwargs)
                finally:
                    self.seconds[label] += time.monotonic() - began
        setattr(module, name, timed)


async def run_once(args, engine, timers: Timers) -> dict:
    from sqlalchemy import select

    from echo_api.db import SessionLocal
    from echo_api.models import Meeting, Speaker, TranscriptSegment
    from echo_api.services import diarization, final_chunks
    from echo_api.services.recording import pcm_path

    meeting_id = await _seed()
    target = pcm_path(meeting_id)
    finish_bytes = int(args.finish_at * 1000) * final_chunks.BYTES_PER_MS
    engine.replay = "instant"
    engine.calls.clear()
    with open(args.pcm, "rb") as source, open(target, "ab") as work:
        written = 0
        second = STEP_SECONDS
        while True:
            upto = min(second * 1000 * final_chunks.BYTES_PER_MS, finish_bytes)
            work.write(source.read(upto - written))
            work.flush()
            written = upto
            if upto >= finish_bytes:
                break
            await final_chunks.prepass._prepass_once()
            second += STEP_SECONDS
    recorded = [call for call in engine.calls]
    engine.calls.clear()

    # "Finalizar"
    engine.replay = args.scribe
    timers.seconds.clear()
    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        meeting.status = "processing"
        await db.commit()
    began = time.monotonic()
    diarized = await diarization.diarize_meeting(meeting_id)
    total = time.monotonic() - began

    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_id)
        stitch = (meeting.meta or {}).get("people_stitch") or {}
        labels = {s.id: s.label for s in (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_id))).scalars()}
        rows = [
            (labels.get(seg.speaker_id), seg.text, seg.start_ms, seg.end_ms)
            for seg in (
                await db.execute(
                    select(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting_id).order_by(TranscriptSegment.seq)
                )
            ).scalars()
        ]
    target.unlink(missing_ok=True)
    return {
        "finish_at": args.finish_at, "old": args.old, "scribe": args.scribe, "diarized": diarized,
        "seconds": round(total, 2), "steps": {k: round(v, 2) for k, v in timers.seconds.items()},
        "during_recording": recorded, "at_finish": list(engine.calls), "people": stitch.get("people"),
        "chunks": stitch.get("chunks"), "turns": len(rows), "rows": rows,
    }


def compare(a_file: str, b_file: str, since_ms: int = 0) -> None:
    """Porcentaje del tiempo hablado (desde `since_ms`) con la misma persona en las dos corridas."""
    a = [row for row in json.loads(Path(a_file).read_text(encoding="utf-8"))["rows"] if row[0]]
    b = [row for row in json.loads(Path(b_file).read_text(encoding="utf-8"))["rows"] if row[0]]
    overlap: Counter = Counter()
    for who_a, _, start_a, end_a in a:
        for who_b, _, start_b, end_b in b:
            shared = min(end_a, end_b) - max(start_a, start_b, since_ms)
            if shared > 0:
                overlap[(who_a, who_b)] += shared
    pairs, used_a, used_b = [], set(), set()
    for (who_a, who_b), ms in overlap.most_common():
        if who_a not in used_a and who_b not in used_b:
            pairs.append((who_a, who_b, ms))
            used_a.add(who_a)
            used_b.add(who_b)
    total = sum(overlap.values())
    same = sum(ms for _, _, ms in pairs)
    print(f"personas: {len({r[0] for r in a})} y {len({r[0] for r in b})}")
    print(f"misma persona en el {100 * same / max(total, 1):.1f} % de {total / 1000:.0f} s hablados (desde {since_ms // 1000} s)")
    for who_a, who_b, ms in pairs:
        print(f"  {who_a} = {who_b}: {ms / 1000:.0f} s")
    for (who_a, who_b), ms in overlap.most_common():
        if (who_a, who_b, ms) not in pairs and ms > 1000:
            print(f"  distinto: {who_a} / {who_b}: {ms / 1000:.1f} s")


async def main(args) -> None:
    os.environ.setdefault("ECHO_ENV", "test")
    await _ensure_database()
    from bench.scribe_cache import CachedScribe, api_key
    from echo_api.config import get_settings
    from echo_api.services import diarization, final_chunks, plans
    from echo_api.services.stt import base as stt_base

    settings = get_settings()
    settings.recordings_dir = tempfile.mkdtemp(prefix="echo-finish-bench-")
    settings.elevenlabs_api_key = api_key(args.key_file)
    engine = CachedScribe(settings.elevenlabs_api_key, args.model, Path(args.cache), args.source)

    async def always_people(db, meeting, duration_seconds):
        return plans.FinalPass("elevenlabs", covered_by="organization", model=args.model)

    real_provider = stt_base.get_stt_provider

    def provider(name, key, model=None):
        return engine if name == "elevenlabs" else real_provider(name, key, model)

    plans.final_pass_for = always_people
    stt_base.get_stt_provider = provider
    # Se reemplaza donde se usa: cada módulo del paquete importó el nombre.
    diarization.common.get_stt_provider = provider
    diarization.people.get_stt_provider = provider
    if args.old:
        final_chunks.transcription.SPLIT_MAX_MS = -1  # la cola nunca va en pedazos
        final_chunks.common.EARLY_MS = 10**9  # ni hay primer tramo adelantado
        final_chunks.prepass.EARLY_MS = 10**9

    timers = Timers()
    timers.wrap(final_chunks, "all_chunks", "tramos que faltaban (Scribe + mp3 + huellas)")
    timers.wrap(final_chunks.transcription, "_mp3", "  mp3")
    timers.wrap(final_chunks.transcription, "chunk_voices", "  huellas")
    timers.wrap(final_chunks, "link_voices", "unir personas")
    timers.wrap(diarization.people, "_check_by_content", "revisión por contenido")
    for module in (diarization.final_pass, diarization.people):
        timers.wrap(module, "_names", "nombres (dicho + voz)")
        timers.wrap(module, "_replace_transcript", "guardar transcript")
    timers.wrap(diarization.people, "_charge", "anotar consumo")

    results = []
    for number in range(args.runs):
        result = await run_once(args, engine, timers)
        results.append(result)
        paid = sum(call["end"] - call["start"] for call in result["at_finish"] if call["paid"]) / 1000
        print(
            f"corrida {number + 1}: {result['seconds']:.1f} s desde Finalizar · {result['people']} personas, "
            f"{result['chunks']} tramos, {result['turns']} turnos · al finalizar {len(result['at_finish'])} pedidos "
            f"({paid:.0f} s de audio pagados)"
        )
        for call in result["at_finish"]:
            print(f"    Scribe {call['start'] / 1000:.0f}-{call['end'] / 1000:.0f} s: {call['seconds']:.1f} s")
        for label, seconds in result["steps"].items():
            print(f"    {label}: {seconds:.2f} s")
    times = [result["seconds"] for result in results]
    if len(times) > 1:
        print(f"mediana {statistics.median(times):.1f} s · mín {min(times):.1f} · máx {max(times):.1f} ({len(times)} corridas)")
    if args.out:
        Path(args.out).write_text(json.dumps(results[-1], ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--compare", nargs=2)
    parser.add_argument("--since", type=float, default=0, help="--compare: desde este segundo")
    parser.add_argument("--pcm")
    parser.add_argument("--cache")
    parser.add_argument("--key-file")
    parser.add_argument("--source", default="reunion")
    parser.add_argument("--model", default="scribe_v3")
    parser.add_argument("--finish-at", type=float, default=860)
    parser.add_argument("--scribe", choices=["recorded", "live"], default="recorded")
    parser.add_argument("--old", action="store_true")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--out")
    arguments = parser.parse_args()
    if arguments.compare:
        compare(*arguments.compare, since_ms=int(arguments.since * 1000))
    else:
        asyncio.run(main(arguments))
