"""Grabar ya (pedido de Vanina Gerstner, 19/11/2026): un toque y graba.

La reunión se crea sin formulario y sin nivel. Mientras no se sabe si hablan
alumnos, nada de su audio va a ElevenLabs.
"""
import asyncio
import uuid

from conftest import EchoTestUser
from test_levels import _sql

from echo_api.config import get_settings
from echo_api.db import SessionLocal
from echo_api.models import Meeting
from echo_api.services import plans


def _final_pass(meeting_id: str):
    async def run():
        async with SessionLocal() as db:
            meeting = await db.get(Meeting, uuid.UUID(meeting_id))
            return await plans.final_pass_for(db, meeting, 600)

    return asyncio.run(run())


def _quick_user(client) -> EchoTestUser:
    user = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    _sql("UPDATE organizations SET plan = 'institucion' WHERE id = :id", id=user.org_id)
    _sql("UPDATE users SET quick_record = true WHERE id = :id", id=user.user_id)
    return user


def test_only_enabled_people_get_the_button(client):
    user = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    assert client.get("/api/auth/me", headers=user.headers).json()["user"]["quick_record"] is False
    refused = client.post("/api/meetings", json={"title": "Reunión", "quick": True}, headers=user.headers)
    assert refused.status_code == 403

    _sql("UPDATE users SET quick_record = true WHERE id = :id", id=user.user_id)
    assert client.get("/api/auth/me", headers=user.headers).json()["user"]["quick_record"] is True


def test_a_quick_meeting_waits_to_know_about_students(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "elevenlabs_api_key", "xi-test")
    user = _quick_user(client)
    meeting = client.post(
        "/api/meetings", json={"title": "Reunión 19/11/2026", "quick": True, "people": True}, headers=user.headers
    ).json()
    assert meeting["level"] is None and meeting["kind"] == "familia"
    assert meeting["meta"]["quick"] is True and meeting["meta"]["minors_pending"] is True

    # Sin respuesta, como con menores: Groq, nada a ElevenLabs.
    assert _final_pass(meeting["id"]).provider == "groq"

    answered = client.patch(f"/api/meetings/{meeting['id']}", json={"minors": False}, headers=user.headers)
    assert answered.status_code == 200
    assert "minors_pending" not in answered.json()["meta"]
    assert _final_pass(meeting["id"]).provider == "elevenlabs"


def test_students_can_always_be_marked_but_not_unmarked(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "elevenlabs_api_key", "xi-test")
    user = _quick_user(client)
    meeting = client.post("/api/meetings", json={"title": "Reunión", "quick": True}, headers=user.headers).json()
    url = f"/api/meetings/{meeting['id']}"
    assert client.patch(url, json={"minors": True}, headers=user.headers).json()["meta"]["minors"] is True
    assert _final_pass(meeting["id"]).reason == "minors"
    # Lo que ya se dijo que tiene alumnos no vuelve a ElevenLabs.
    assert client.patch(url, json={"minors": False}, headers=user.headers).status_code == 409


def test_a_quick_meeting_cannot_be_internal(client):
    user = _quick_user(client)
    sent = client.post("/api/meetings", json={"title": "x", "quick": True, "kind": "interna"}, headers=user.headers)
    assert sent.status_code == 400
