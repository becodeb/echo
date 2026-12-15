"""Cuando una persona recibe su nombre después, el resumen y las tareas dejan de decir "Persona 2"."""
import asyncio
import uuid

from conftest import EchoTestUser
from sqlalchemy import select

from echo_api.db import SessionLocal
from echo_api.models import ActionItem, Decision, MeetingSummary, Speaker
from echo_api.services.diarization.transcript import _replace_transcript
from echo_api.services.speaker_labels import _pattern, _replace, put_known_names


def test_solo_cambia_la_etiqueta_entera():
    pattern = _pattern("Persona 2")
    content = {
        "points": ["Persona 2 pidió el informe.", "Lo revisan Persona 21 y Persona 2."],
        "people": [{"name": "Persona 2", "points": ["Habló con Persona 1"]}],
        "count": 2,
    }
    assert _replace(content, pattern, "Laura Gómez") == {
        "points": ["Laura Gómez pidió el informe.", "Lo revisan Persona 21 y Laura Gómez."],
        "people": [{"name": "Laura Gómez", "points": ["Habló con Persona 1"]}],
        "count": 2,
    }
    # Un nombre con caracteres de expresión regular no rompe nada.
    assert _replace("dijo Persona 2", pattern, r"Ana \1 (mamá)") == r"dijo Ana \1 (mamá)"


def _meeting_with_two_people(client) -> tuple[EchoTestUser, uuid.UUID, dict[str, str]]:
    user = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    meeting_id = uuid.UUID(
        client.post("/api/meetings", json={"title": "Prueba", "level": "primaria"}, headers=user.headers).json()["id"]
    )
    rows = [("a", "Hola, buenas tardes.", 0, 2000), ("b", "Hola, ¿cómo están?", 2000, 4000)]

    async def seed() -> dict[str, str]:
        await _replace_transcript(meeting_id, rows, {})
        async with SessionLocal() as db:
            org_id = uuid.UUID(user.org_id)
            db.add(MeetingSummary(
                meeting_id=meeting_id, organization_id=org_id, kind="executive",
                content={"points": ["Persona 2 va a mandar el informe.", "Persona 1 lo revisa."]},
            ))
            db.add(MeetingSummary(
                meeting_id=meeting_id, organization_id=org_id, kind="by_person",
                content={"people": [{"name": "Persona 2", "points": ["Pidió una reunión con Persona 1"]}]},
            ))
            db.add(ActionItem(
                meeting_id=meeting_id, organization_id=org_id, text="Persona 2 manda el informe",
                suggested_assignee="Persona 2", status="suggested",
            ))
            db.add(Decision(meeting_id=meeting_id, organization_id=org_id, text="Se acordó con Persona 2 otra reunión"))
            await db.commit()
            speakers = (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting_id))).scalars().all()
            return {speaker.label: str(speaker.id) for speaker in speakers}

    return user, meeting_id, asyncio.run(seed())


def _written(meeting_id: uuid.UUID) -> str:
    async def read() -> str:
        async with SessionLocal() as db:
            summaries = (await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == meeting_id))).scalars()
            tasks = (await db.execute(select(ActionItem).where(ActionItem.meeting_id == meeting_id))).scalars()
            decisions = (await db.execute(select(Decision).where(Decision.meeting_id == meeting_id))).scalars()
            return " | ".join(
                [str(summary.content) for summary in summaries]
                + [f"{task.text} ({task.suggested_assignee})" for task in tasks]
                + [decision.text for decision in decisions]
            )

    return asyncio.run(read())


def test_al_ponerle_el_nombre_a_mano_lo_escrito_deja_de_decir_persona_2(client):
    user, meeting_id, speakers = _meeting_with_two_people(client)
    response = client.patch(
        f"/api/meetings/{meeting_id}/speakers/{speakers['Persona 2']}", json={"display_name": "Laura Gómez"},
        headers=user.headers,
    )
    assert response.status_code == 200, response.text
    written = _written(meeting_id)
    assert "Persona 2" not in written and written.count("Laura Gómez") == 5
    assert "Persona 1" in written  # la otra persona sigue sin nombre
    # Cambiarle el nombre de nuevo no busca el nombre viejo por el texto (podría ser de otra persona).
    client.patch(
        f"/api/meetings/{meeting_id}/speakers/{speakers['Persona 2']}", json={"display_name": "Laura G."},
        headers=user.headers,
    )
    assert _written(meeting_id) == written


def test_al_unir_dos_personas_lo_escrito_pasa_a_la_que_queda(client):
    user, meeting_id, speakers = _meeting_with_two_people(client)
    response = client.post(
        f"/api/meetings/{meeting_id}/speakers/{speakers['Persona 2']}/merge",
        json={"into_speaker_id": speakers["Persona 1"]}, headers=user.headers,
    )
    assert response.status_code == 200, response.text
    assert "Persona 2" not in _written(meeting_id)


def test_si_la_ia_tarda_con_los_nombres_el_acta_no_espera_y_el_resumen_igual_sale_con_nombre(client, fake_ai, monkeypatch):
    from echo_api.services import pipeline

    user = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    meeting_id = uuid.UUID(
        client.post("/api/meetings", json={"title": "Prueba", "level": "primaria"}, headers=user.headers).json()["id"]
    )
    order: list[str] = []

    async def diarized(meeting: uuid.UUID) -> bool:
        await _replace_transcript(meeting, [("a", "Hola, les pido el informe para el lunes.", 0, 3000)], {})
        return True

    async def slow_names(meeting: uuid.UUID, provider) -> int:
        await asyncio.sleep(0.4)
        async with SessionLocal() as db:
            speaker = (await db.execute(select(Speaker).where(Speaker.meeting_id == meeting))).scalar_one()
            speaker.display_name = "Laura Gómez"
            await db.commit()
        order.append("nombres")
        return 1

    async def summaries(provider, meeting, org_id, language, lines) -> None:
        order.append("resumen")
        await pipeline._store_summaries(
            meeting, org_id, "fake", {"executive": {"points": [f"{lines[0]['speaker']} pidió el informe."]}}
        )

    monkeypatch.setattr(pipeline, "diarize_meeting", diarized)
    monkeypatch.setattr(pipeline, "name_speakers", slow_names)
    monkeypatch.setattr(pipeline, "_generate_summaries", summaries)
    monkeypatch.setattr(pipeline, "NAMES_WAIT_SECONDS", 0.05)
    asyncio.run(pipeline._run(meeting_id))

    # El resumen se escribió antes de que llegara el nombre, y aun así lo tiene.
    assert order == ["resumen", "nombres"]

    async def summary() -> dict:
        async with SessionLocal() as db:
            return (
                await db.execute(select(MeetingSummary.content).where(MeetingSummary.meeting_id == meeting_id))
            ).scalar_one()

    assert asyncio.run(summary()) == {"points": ["Laura Gómez pidió el informe."]}
    meeting = client.get(f"/api/meetings/{meeting_id}", headers=user.headers).json()
    assert meeting["status"] == "completed"
    assert {"transcripcion", "nombres", "embeddings", "total"} <= set(meeting["processing_state"]["timings"])


def test_los_nombres_que_llegan_tarde_se_ponen_en_lo_ya_escrito(client):
    _, meeting_id, speakers = _meeting_with_two_people(client)

    async def name_late() -> int:
        async with SessionLocal() as db:
            speaker = await db.get(Speaker, uuid.UUID(speakers["Persona 2"]))
            speaker.display_name = "Mamá de Pedro"
            await db.commit()
        return await put_known_names(meeting_id)

    assert asyncio.run(name_late()) == 5  # dos resúmenes, la tarea (texto y a quién) y la decisión
    written = _written(meeting_id)
    assert "Persona 2" not in written and "Mamá de Pedro" in written
