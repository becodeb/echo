"""Banco de la IA de texto (Claude) con una reunión real: nombres, acta, resumen y tareas.

Corre el MISMO código que producción (services/pipeline.py, minutes_gen.py,
diarization.name_speakers) contra una base local, con el transcript de una
reunión volcado a JSON, y anota cada llamada a la IA: qué se mandó (ya sin
nombres), cuánto tardó, cuándo llegó la primera letra, tokens y costo.

    # 1) una base de prueba (pgvector) y la key
    docker run -d --rm --name echo-bench -e POSTGRES_USER=echo -e POSTGRES_PASSWORD=echo_dev_pw \
        -e POSTGRES_DB=echo -p 127.0.0.1:55437:5432 pgvector/pgvector:pg17
    export DATABASE_URL=postgresql+asyncpg://echo:echo_dev_pw@127.0.0.1:55437/echo
    export ANTHROPIC_API_KEY=...

    # 2) el pipeline entero con el modelo de producción
    python bench/claude_bench.py run reunion.json salida/ --model claude-haiku-5-5

    # 3) las mismas llamadas, repetidas con otras variantes (pensar o no, esfuerzo, otro modelo)
    python bench/claude_bench.py replay salida/calls.json salida/ \
        --variant haiku-off-low=claude-haiku-5-5:off:low --variant haiku-on-low=claude-haiku-5-5:on:low

`reunion.json`: {"meeting": [{title, duration_seconds, started_at}], "participants": [{name, role_label}],
"speakers": [{id, label}], "lines": [{seq, start_ms, end_ms, text, speaker_id}], "minutes": [{tpl}]}
(un volcado de solo lectura de la base; no se guarda en el repo: es de una reunión real).

Medido el 19/11/2026 con una reunión de 28 minutos (27.000 caracteres): ver
los números en el comentario de `CLAUDE_EFFORT` (services/llm/base.py).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import date
from contextvars import ContextVar
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(API_ROOT))

_step: ContextVar[str] = ContextVar("bench_step", default="?")


def _bench_database() -> None:
    base = os.environ.get("DATABASE_URL", "postgresql+asyncpg://echo:echo_dev_pw@127.0.0.1:55437/echo")
    os.environ["DATABASE_URL"] = base.rsplit("/", 1)[0] + "/echo_bench"
    os.environ.setdefault("ECHO_ENV", "test")


async def _recreate_database() -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    url = os.environ["DATABASE_URL"]
    admin = create_async_engine(url.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text('DROP DATABASE IF EXISTS "echo_bench" WITH (FORCE)'))
        await connection.execute(text('CREATE DATABASE "echo_bench"'))
    await admin.dispose()


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(API_ROOT / "alembic"))
    config.set_main_option("prepend_sys_path", str(API_ROOT))
    command.upgrade(config, "head")


class Capture:
    """Envuelve al proveedor de verdad y anota cada llamada."""

    def __init__(self, inner, calls: list[dict]):
        self.inner = inner
        self.name = inner.name
        self.model = getattr(inner, "model", inner.name)
        self.calls = calls

    async def chat(self, system, messages, temperature=0.2, max_tokens=4096) -> str:
        from echo_api.services.llm import base

        outer = base._on_text.get()
        first: list[float] = []
        started = time.monotonic()

        def on_text(text: str) -> None:
            if not first:
                first.append(time.monotonic() - started)
            if outer is not None:
                outer(text)

        collector = base._usage.get()
        before = len(collector) if collector is not None else 0
        call = {
            "step": _step.get(), "system": system, "messages": messages, "max_tokens": max_tokens,
            "effort": base._effort.get(), "streaming": outer is not None,
        }
        self.calls.append(call)
        try:
            with base.streaming(on_text):
                answer = await self.inner.chat(system, messages, temperature, max_tokens)
        except Exception as exc:
            call["error"] = str(exc)[:300]
            raise
        finally:
            call["seconds"] = round(time.monotonic() - started, 2)
            call["first_text_seconds"] = round(first[0], 2) if first else None
            used = collector[before:] if collector is not None else []
            call["tokens_in"] = sum(u[2] for u in used)
            call["tokens_out"] = sum(u[3] for u in used)
            call["models"] = [u[1] for u in used]
        call["answer"] = answer
        return answer

    async def chat_json(self, system, messages, temperature=0.1, max_tokens=4096):
        from echo_api.services.llm.base import LLMProvider

        return await LLMProvider.chat_json(self, system, messages, temperature, max_tokens)


def _cost(calls: list[dict]) -> float:
    from echo_api.services.plans import llm_cost

    total = 0.0
    for call in calls:
        model = (call.get("models") or [None])[0]
        total += llm_cost(model, call.get("tokens_in", 0), call.get("tokens_out", 0)) or 0.0
    return total


async def run(args) -> None:
    data = json.loads(Path(args.meeting).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    await _recreate_database()
    await asyncio.to_thread(_migrate)

    from sqlalchemy import select, update
    from starlette.testclient import TestClient

    from echo_api.db import SessionLocal
    from echo_api.main import app
    from echo_api.models import (
        ActionItem, Meeting, MeetingParticipant, MeetingSummary, MinutesTemplate, MinutesVersion, Speaker,
        TranscriptSegment,
    )
    from echo_api.services import pipeline
    from echo_api.services.diarization import name_speakers
    from echo_api.services.llm import get_llm_provider
    from echo_api.services.minutes_gen import generate_minutes
    from echo_api.services.privacy import protect
    from echo_api.services.transcript_util import load_transcript_lines

    def setup() -> tuple[str, str, str]:
        with TestClient(app) as client:
            email = f"bench-{uuid.uuid4().hex[:8]}@test.echo"
            session = client.post(
                "/api/auth/register", json={"email": email, "password": "supersegura123", "name": "Banco Echo"}
            ).json()
            headers = {"Authorization": f"Bearer {session['access_token']}"}
            org = client.post("/api/auth/organizations", json={"name": "Colegio del banco"}, headers=headers).json()
            headers["X-Organization-Id"] = org["id"]
            meeting = client.post(
                "/api/meetings", json={"title": data["meeting"][0]["title"], "level": "primaria"}, headers=headers
            )
            assert meeting.status_code in (200, 201), meeting.text
            return session["user"]["id"], org["id"], meeting.json()["id"]

    user_id, org_id, meeting_id = await asyncio.to_thread(setup)
    org_uuid, meeting_uuid = uuid.UUID(org_id), uuid.UUID(meeting_id)

    async with SessionLocal() as db:
        meeting = await db.get(Meeting, meeting_uuid)
        meeting.duration_seconds = int(data["meeting"][0].get("duration_seconds") or 0)
        meeting.status = "processing"
        template = (data.get("minutes") or [{}])[-1].get("tpl")
        if template:
            await db.execute(
                update(MinutesTemplate).where(MinutesTemplate.organization_id == org_uuid).values(is_default=False)
            )
            db.add(MinutesTemplate(organization_id=org_uuid, name="Acta del banco", body_markdown=template,
                                   is_default=True, is_provisional=False))
        for person in data.get("participants") or []:
            db.add(MeetingParticipant(meeting_id=meeting_uuid, name=person["name"],
                                      role_label=person.get("role_label")))
        speakers: dict[str, Speaker] = {}
        for item in data.get("speakers") or []:
            # Sin nombre: que los ponga la IA, como al terminar una reunión.
            speaker = Speaker(meeting_id=meeting_uuid, label=item["label"])
            db.add(speaker)
            speakers[item["id"]] = speaker
        await db.flush()
        for line in data["lines"]:
            speaker = speakers.get(line.get("speaker_id") or "")
            db.add(TranscriptSegment(
                meeting_id=meeting_uuid, organization_id=org_uuid, seq=line["seq"], start_ms=line["start_ms"],
                end_ms=line["end_ms"], text=line["text"], speaker_id=speaker.id if speaker else None, is_final=True,
            ))
        await db.commit()

    calls: list[dict] = []
    inner = get_llm_provider("anthropic", os.environ["ANTHROPIC_API_KEY"], args.model)
    if hasattr(inner, "providers"):
        inner.providers = [Capture(link, calls) for link in inner.providers]
    else:
        inner = Capture(inner, calls)
    async with SessionLocal() as db:
        provider = await protect(db, org_uuid, inner, meeting_uuid, uuid.UUID(user_id))

    timings: dict[str, float] = {}
    started = time.monotonic()

    async def step(name: str, coroutine):
        token = _step.set(name)
        try:
            return await coroutine
        finally:
            _step.reset(token)
            timings[name] = round(time.monotonic() - started, 1)

    named = await step("nombres", name_speakers(meeting_uuid, provider))
    async with SessionLocal() as db:
        lines = await load_transcript_lines(db, meeting_uuid)

    async def tasks() -> dict:
        from echo_api.services.transcript_util import is_grounded

        insights = await pipeline._extract_final(provider, lines, "", "castellano")
        insights["tasks"] = [item for item in insights.get("tasks") or [] if is_grounded(item, lines)]
        await pipeline._persist_insights(meeting_uuid, insights, date.today())
        return insights

    # Como en el pipeline: acta, resumen y tareas a la vez.
    results = await asyncio.gather(
        step("acta", generate_minutes(meeting_uuid, provider)),
        step("resumen", pipeline._generate_summaries(provider, meeting_uuid, org_uuid, "castellano", lines)),
        step("tareas", tasks()),
        return_exceptions=True,
    )
    timings["total"] = round(time.monotonic() - started, 1)
    for result in results:
        if isinstance(result, Exception):
            print("FALLÓ:", repr(result))

    async with SessionLocal() as db:
        minutes = (await db.execute(select(MinutesVersion).order_by(MinutesVersion.created_at.desc()))).scalars().first()
        summaries = (await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == meeting_uuid))).scalars().all()
        items = (await db.execute(select(ActionItem).where(ActionItem.meeting_id == meeting_uuid))).scalars().all()
        people = (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_uuid))).scalars().all()
        report = {
            "model": args.model, "timings": timings, "named": named,
            "speakers": [{"label": s.label, "name": s.display_name} for s in people],
            "minutes": minutes.body_markdown if minutes else None,
            "verification": minutes.verification if minutes else None,
            "summaries": {s.kind: s.content for s in summaries},
            "tasks": [{"text": t.text, "assignee": t.suggested_assignee or t.assignee_name, "due": t.due_text} for t in items],
            "cost_usd": round(_cost(calls), 5),
            "tokens_in": sum(c.get("tokens_in", 0) for c in calls),
            "tokens_out": sum(c.get("tokens_out", 0) for c in calls),
        }
    (out / "calls.json").write_text(json.dumps(calls, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("segundos desde el arranque:", timings)
    print(f"llamadas: {len(calls)}  tokens: {report['tokens_in']} + {report['tokens_out']}  costo: US$ {report['cost_usd']}")
    by_step: dict[str, list[dict]] = {}
    for call in calls:
        by_step.setdefault(call["step"], []).append(call)
    for name, group in by_step.items():
        print(f"  {name}: {len(group)} llamadas, la más larga {max(c['seconds'] for c in group)} s, "
              f"{sum(c.get('tokens_in', 0) for c in group)} + {sum(c.get('tokens_out', 0) for c in group)} tokens")


async def replay(args) -> None:
    """Repite llamadas ya anotadas con otras variantes: `nombre=modelo:on|off:esfuerzo`."""
    import anthropic

    from echo_api.services.llm import base
    from echo_api.services.plans import llm_cost

    calls = json.loads(Path(args.calls).read_text(encoding="utf-8"))
    # Una de cada paso alcanza (las verificaciones del acta son treinta iguales).
    picked: list[dict] = []
    seen: set[tuple] = set()
    for call in calls:
        key = (call["step"], call["system"][:60])
        if key in seen or (args.steps and call["step"] not in args.steps):
            continue
        seen.add(key)
        picked.append(call)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    async with anthropic.AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"]) as client:
        for variant in args.variant:
            name, _, spec = variant.partition("=")
            model, thinking, effort = spec.split(":")

            async def one(call: dict) -> dict:
                request: dict = {
                    "model": model, "messages": base._claude_messages(call["messages"]),
                    "max_tokens": (call["max_tokens"] or 16000) + (0 if thinking == "off" else base.REASONING_TOKEN_MARGIN),
                    "system": call["system"], "output_config": {"effort": effort},
                }
                if thinking == "off":
                    off = base._claude_thinking_off(model)
                    if off:
                        request["thinking"] = off
                if args.cache:
                    request["cache_control"] = {"type": "ephemeral"}
                started = time.monotonic()
                first = None
                async with client.messages.stream(**request) as stream:
                    async for _ in stream.text_stream:
                        if first is None:
                            first = time.monotonic() - started
                    message = await stream.get_final_message()
                usage = message.usage
                tokens_in = usage.input_tokens + (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)
                text = "".join(b.text for b in message.content if b.type == "text")
                try:
                    base.parse_json_loose(text)
                    valid = True
                except base.LLMError:
                    valid = False
                return {
                    "variant": name, "step": call["step"], "system": call["system"][:50],
                    "seconds": round(time.monotonic() - started, 2), "first_text_seconds": round(first or 0, 2),
                    "tokens_in": tokens_in, "tokens_out": usage.output_tokens,
                    "cache_read": usage.cache_read_input_tokens, "cache_write": usage.cache_creation_input_tokens,
                    "stop": message.stop_reason, "json": valid,
                    "cost_usd": llm_cost(model, tokens_in, usage.output_tokens), "answer": text,
                }

            for _ in range(args.repeat):
                # A la vez, como en el pipeline.
                rows.extend(await asyncio.gather(*(one(call) for call in picked)))
    (out / f"replay-{args.tag}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'variante':<22}{'paso':<10}{'pedido':<34}{'1ª letra':>9}{'total':>8}{'entra':>8}{'sale':>7}{'caché':>7}  json  US$")
    for row in rows:
        print(f"{row['variant']:<22}{row['step']:<10}{row['system'][:32]:<34}{row['first_text_seconds']:>9}{row['seconds']:>8}"
              f"{row['tokens_in']:>8}{row['tokens_out']:>7}{row['cache_read'] or 0:>7}  {'sí' if row['json'] else 'NO'}  {row['cost_usd']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("meeting")
    run_parser.add_argument("out")
    run_parser.add_argument("--model", default="claude-haiku-5-5,claude-sonnet-5-5")
    replay_parser = sub.add_parser("replay")
    replay_parser.add_argument("calls")
    replay_parser.add_argument("out")
    replay_parser.add_argument("--variant", action="append", required=True)
    replay_parser.add_argument("--steps", nargs="*")
    replay_parser.add_argument("--repeat", type=int, default=1)
    replay_parser.add_argument("--cache", action="store_true", help="con prompt caching automático")
    replay_parser.add_argument("--tag", default="variantes")
    args = parser.parse_args()
    _bench_database()
    asyncio.run(run(args) if args.command == "run" else replay(args))


if __name__ == "__main__":
    main()
