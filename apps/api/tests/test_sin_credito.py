"""Quedarse sin crédito en un proveedor de IA no pierde nada: se hace después."""
import asyncio
import os
import time
import uuid

import httpx
import pytest
from test_final_pass import _cleanup, _FakeApis, _meeting, _setup, _transcript, _usage
from test_levels import _sql, _sql_rows

from echo_api.config import get_settings
from echo_api.services import catch_up, credit_alerts, diarization, pipeline
from echo_api.services import recording as rec
from echo_api.services.ai_settings import EmbeddingsConfig
from echo_api.services.embeddings import EmbeddingsCreditError
from echo_api.services.llm import LLMCreditError, LLMError
from echo_api.services.llm.base import FallbackLLMProvider, LLMProvider, _is_anthropic_credit
from echo_api.services.stt import base

LINES = [(0, 4000, "El lanzamiento se mueve al viernes.", None), (4000, 9000, "Marcos pide tres presupuestos.", None)]


@pytest.fixture(autouse=True)
def clean_alerts():
    credit_alerts._noted.clear()
    credit_alerts._told.clear()
    yield
    credit_alerts._noted.clear()
    credit_alerts._told.clear()


def _titles(user) -> list[str]:
    return [title for (title,) in _sql_rows("SELECT title FROM notifications WHERE user_id = :u", u=user.user_id)]


def _response(status, body, url="https://x"):
    return httpx.Response(status, json=body, request=httpx.Request("POST", url))


# ── Reconocer la falta de crédito ────────────────────────────────


def test_each_provider_says_no_credit_its_own_way():
    # ElevenLabs: 402 según su documentación, 401 con quota_exceeded antes.
    assert base.is_quota_exhausted(_response(402, {"detail": {"code": "insufficient_credits"}}))
    assert base.is_quota_exhausted(_response(401, {"detail": {"status": "quota_exceeded"}}))
    assert not base.is_quota_exhausted(_response(401, {"detail": {"status": "invalid_api_key"}}))
    # OpenAI: siempre 429, con el motivo en el código.
    for code in ("credit_balance_exhausted", "organization_spend_limit_exceeded", "organization_usage_limit_exceeded"):
        assert base.is_quota_exhausted(_response(429, {"error": {"code": code}}))
    assert not base.is_quota_exhausted(_response(429, {"detail": {"code": "concurrent_limit_exceeded"}}))
    assert not base.is_quota_exhausted(_response(500, {"error": "quota"}))


def test_anthropic_says_it_with_a_400():
    import anthropic

    def error(status, message):
        return anthropic.APIStatusError(message, response=_response(status, {}), body=None)

    assert _is_anthropic_credit(error(400, "Your credit balance is too low to access the Anthropic API."))
    assert _is_anthropic_credit(error(402, "billing"))
    assert not _is_anthropic_credit(error(400, "max_tokens: invalid"))


def test_the_chain_keeps_the_reason():
    class Fails(LLMProvider):
        def __init__(self, exc):
            self.exc = exc

        async def chat(self, *args, **kwargs):
            raise self.exc

    with pytest.raises(LLMCreditError):
        asyncio.run(FallbackLLMProvider([Fails(LLMCreditError("a")), Fails(LLMError("vacía"))]).chat("", []))


# ── ElevenLabs y Groq: el audio espera ───────────────────────────


def test_without_elevenlabs_credit_it_keeps_trying_while_the_audio_exists(client, monkeypatch):
    _setup(monkeypatch, "2026-09-27", scribe_status=402)
    user, meeting_id = _meeting(client, 20.4, [(0, 20400, "Hola, soy Vanina.", None)], people=True)
    assert asyncio.run(diarization.diarize_meeting(meeting_id)) is False
    # Un solo pedido a ElevenLabs: el rechazo corta los demás.
    assert len([url for url, _ in _FakeApis.requests if "elevenlabs" in url]) == 1
    _sql("UPDATE meetings SET status = 'completed' WHERE id = :id", id=str(meeting_id))
    for _ in range(10):  # antes, al sexto intento se borraba el audio
        base._blocked_until.clear()
        assert asyncio.run(diarization.retry_pending_people()) == 0
    _, meeting = _transcript(client, user, meeting_id)
    assert meeting["meta"]["people_status"] == "pending" and meeting["meta"]["people_retry"]["attempts"] == 1
    assert diarization.people_path(meeting_id).exists()
    assert "ElevenLabs" in credit_alerts._noted

    _FakeApis.scribe_status = 200
    base._blocked_until.clear()
    assert asyncio.run(diarization.retry_pending_people()) == 1
    monkeypatch.undo()
    rows, meeting = _transcript(client, user, meeting_id)
    assert len({name for name, _ in rows}) == 3 and meeting["meta"]["people_status"] == "done"
    assert "Ya está separado quién habló" in _titles(user)
    _cleanup(meeting_id)


def test_after_48_hours_the_audio_goes_and_the_credit_comes_back(client, monkeypatch):
    _setup(monkeypatch, "2026-09-27", scribe_status=402)
    user, meeting_id = _meeting(client, 20.4, [(0, 20400, "Hola.", None)], people=True)
    asyncio.run(diarization.diarize_meeting(meeting_id))
    _sql("UPDATE meetings SET status = 'completed' WHERE id = :id", id=str(meeting_id))
    old = time.time() - (rec.PEOPLE_RETRY_HOURS + 1) * 3600
    os.utime(diarization.people_path(meeting_id), (old, old))
    asyncio.run(rec.cleanup_recordings())
    assert not diarization.people_path(meeting_id).exists()
    asyncio.run(diarization.retry_pending_people())
    monkeypatch.undo()
    _, meeting = _transcript(client, user, meeting_id)
    assert meeting["meta"]["people_status"] == "failed"
    assert [u.provider for u in _usage(meeting_id)] == ["groq"]
    assert "No se pudo separar quién habló" in _titles(user)
    _cleanup(meeting_id)


def test_with_no_text_at_all_the_meeting_is_analyzed_when_it_arrives(client, monkeypatch, fake_ai):
    """Sin crédito en ElevenLabs ni cupo en Groq, ni siquiera hay texto en vivo."""
    _setup(monkeypatch, "2026-09-27", scribe_status=402)
    _FakeApis.groq_status = 402
    user, meeting_id = _meeting(client, 20.4, [], people=True)
    _sql("UPDATE meetings SET status = 'processing' WHERE id = :id", id=str(meeting_id))
    asyncio.run(pipeline.run_finalize_pipeline(str(meeting_id)))
    rows, meeting = _transcript(client, user, meeting_id)
    assert rows == [] and meeting["status"] == "completed"
    assert (meeting["meta"]["people_status"], meeting["meta"]["text_status"]) == ("pending", "pending")
    assert not any("está lista" in title for title in _titles(user))

    # Vuelve Groq antes que ElevenLabs: el texto, y con él el análisis entero.
    _FakeApis.groq_status = 200
    base._blocked_until.clear()
    assert asyncio.run(diarization.retry_pending_people()) == 0
    assert asyncio.run(diarization.retry_pending_text()) == 1
    rows, meeting = _transcript(client, user, meeting_id)
    assert len(rows) == 10 and meeting["status"] == "completed"
    assert "analysis_pending" not in meeting["meta"]
    assert client.get(f"/api/meetings/{meeting_id}/minutes", headers=user.headers).json()["generation_status"] == "ok"
    assert any("está lista" in title for title in _titles(user))

    # Y después ElevenLabs: las personas reemplazan al texto, que ya no se vuelve a pedir.
    _FakeApis.scribe_status = 200
    base._blocked_until.clear()
    assert asyncio.run(diarization.retry_pending_people()) == 1
    rows, _ = _transcript(client, user, meeting_id)
    assert len({name for name, _ in rows}) == 3
    monkeypatch.undo()
    _cleanup(meeting_id)


def test_if_the_people_arrive_first_the_text_retry_does_not_erase_them(client, monkeypatch, fake_ai):
    _setup(monkeypatch, "2026-09-27", scribe_status=402)
    _FakeApis.groq_status = 402
    user, meeting_id = _meeting(client, 20.4, [], people=True)
    _sql("UPDATE meetings SET status = 'processing' WHERE id = :id", id=str(meeting_id))
    asyncio.run(pipeline.run_finalize_pipeline(str(meeting_id)))
    _FakeApis.scribe_status = _FakeApis.groq_status = 200
    base._blocked_until.clear()
    assert asyncio.run(diarization.retry_pending_people()) == 1
    assert asyncio.run(diarization.retry_pending_text()) == 0
    monkeypatch.undo()
    rows, meeting = _transcript(client, user, meeting_id)
    # El análisis de después no mezcla las etiquetas de las personas.
    assert len({name for name, _ in rows}) == 3 and len(meeting["speakers"]) == 3
    assert meeting["meta"]["text_status"] == "skipped"
    assert not diarization.text_retry_path(meeting_id).exists()
    _cleanup(meeting_id)


# ── Claude: el análisis espera ───────────────────────────────────


def _no_credit(monkeypatch, fake_ai, when=lambda system: True):
    real = type(fake_ai).chat

    async def chat(self, system, messages, temperature=0.2, max_tokens=4096):
        if when(system):
            raise LLMCreditError("anthropic")
        return await real(self, system, messages, temperature, max_tokens)

    monkeypatch.setattr(type(fake_ai), "chat", chat)
    monkeypatch.setattr(catch_up, "resolve_llm", pipeline.resolve_llm)
    monkeypatch.setattr(catch_up, "get_llm_provider", pipeline.get_llm_provider)
    return lambda: monkeypatch.setattr(type(fake_ai), "chat", real)


def _finish_meeting(client, **meta):
    user, meeting_id = _meeting(client, 0, LINES, **meta)
    rec.pcm_path(meeting_id).unlink(missing_ok=True)
    _sql("UPDATE meetings SET status = 'processing' WHERE id = :id", id=str(meeting_id))
    asyncio.run(pipeline.run_finalize_pipeline(str(meeting_id)))
    return user, meeting_id


def test_without_claude_credit_the_analysis_waits_and_then_is_done(client, monkeypatch, fake_ai):
    credit_back = _no_credit(monkeypatch, fake_ai)
    user, meeting_id = _finish_meeting(client)
    rows, meeting = _transcript(client, user, meeting_id)
    assert len(rows) == 2 and meeting["status"] == "completed"
    assert meeting["meta"]["analysis_pending"]["parts"] == ["insights", "minutes", "summary"]
    titles = _titles(user)
    assert any("se demora" in title for title in titles) and not any("está lista" in title for title in titles)

    # Mientras no haya crédito no se la toca.
    assert asyncio.run(catch_up.analyze_pending()) == 0
    assert _transcript(client, user, meeting_id)[1]["processing_state"] == meeting["processing_state"]

    credit_back()
    assert asyncio.run(catch_up.analyze_pending()) >= 1
    _, meeting = _transcript(client, user, meeting_id)
    assert meeting["status"] == "completed" and "analysis_pending" not in meeting["meta"]
    minutes = client.get(f"/api/meetings/{meeting_id}/minutes", headers=user.headers).json()
    assert minutes["generation_status"] == "ok" and minutes["current_version"] == 1
    assert _sql_rows("SELECT 1 FROM meeting_summaries WHERE meeting_id = :m LIMIT 1", m=str(meeting_id))
    assert sum("está lista" in title for title in _titles(user)) == 1
    assert asyncio.run(catch_up.analyze_pending()) == 0


def test_only_the_missing_part_is_done_again(client, monkeypatch, fake_ai):
    # El crédito se acabó justo en el resumen: el acta que salió no se rehace.
    credit_back = _no_credit(monkeypatch, fake_ai, when=lambda system: "redactor de resúmenes" in system)
    user, meeting_id = _finish_meeting(client)
    parts = _transcript(client, user, meeting_id)[1]["meta"]["analysis_pending"]["parts"]
    assert parts == ["summary"]
    credit_back()
    assert asyncio.run(catch_up.analyze_pending()) >= 1
    assert "analysis_pending" not in _transcript(client, user, meeting_id)[1]["meta"]
    assert client.get(f"/api/meetings/{meeting_id}/minutes", headers=user.headers).json()["current_version"] == 1


def test_the_minutes_made_by_hand_meanwhile_are_not_replaced(client, monkeypatch, fake_ai):
    credit_back = _no_credit(monkeypatch, fake_ai)
    user, meeting_id = _finish_meeting(client)
    credit_back()
    client.post(f"/api/meetings/{meeting_id}/minutes/generate", json={}, headers=user.headers)
    before = client.get(f"/api/meetings/{meeting_id}/minutes", headers=user.headers).json()["current_version"]
    assert before == 1
    assert asyncio.run(catch_up.analyze_pending()) >= 1
    assert client.get(f"/api/meetings/{meeting_id}/minutes", headers=user.headers).json()["current_version"] == 1


def test_the_late_analysis_does_not_touch_an_uploaded_recording(client):
    user, meeting_id = _meeting(client, 0, LINES)
    rec.pcm_path(meeting_id).unlink(missing_ok=True)
    _sql("UPDATE meetings SET recording = CAST('{\"enabled\": true, \"status\": \"uploaded\"}' AS jsonb) WHERE id = :id",
         id=str(meeting_id))
    asyncio.run(rec.finalize_recording(meeting_id))
    assert _transcript(client, user, meeting_id)[1]["recording"]["status"] == "uploaded"


# ── OpenAI: el índice se completa después ────────────────────────


def _missing(meeting_id) -> int:
    [(count,)] = _sql_rows("SELECT count(*) FROM transcript_segments WHERE meeting_id = :m AND embedding IS NULL",
                           m=str(meeting_id))
    return count


def test_the_search_index_is_filled_in_when_openai_is_back(client, monkeypatch):
    from echo_api.services import rag

    user, meeting_id = _meeting(client, 0, LINES)
    rec.pcm_path(meeting_id).unlink(missing_ok=True)
    _sql("UPDATE meetings SET status = 'completed' WHERE id = :id", id=str(meeting_id))

    async def config(db, org_id):
        return EmbeddingsConfig("fake", "fake-embed", "x")

    real = rag.embed_texts
    calls = []

    async def no_credit(*args, **kwargs):
        calls.append(1)
        raise EmbeddingsCreditError("sin crédito")

    monkeypatch.setattr(catch_up, "resolve_embeddings", config)
    monkeypatch.setattr(rag, "embed_texts", no_credit)
    assert asyncio.run(catch_up.index_pending()) == 0
    # Con el primer rechazo alcanza: no se prueba reunión por reunión.
    assert len(calls) == 1 and _missing(meeting_id) == 2
    monkeypatch.setattr(rag, "embed_texts", real)
    assert asyncio.run(catch_up.index_pending()) >= 1
    assert _missing(meeting_id) == 0


def test_openai_without_credit_is_asked_once_and_noted(monkeypatch):
    from echo_api.services.embeddings import embed_texts

    sent = []

    class NoCredit(_FakeApis):
        async def post(self, url, headers=None, json=None):
            sent.append(url)
            return _response(429, {"error": {"type": "insufficient_quota", "code": "credit_balance_exhausted"}}, url)

    monkeypatch.setattr(httpx, "AsyncClient", NoCredit)
    config = EmbeddingsConfig("openai", "text-embedding-3-small", f"sk-{uuid.uuid4().hex}")
    for _ in range(3):
        with pytest.raises(EmbeddingsCreditError):
            asyncio.run(embed_texts(config, ["hola"], org_id=None))
    assert len(sent) == 1 and credit_alerts._noted == {"OpenAI"}


# ── El aviso a Becode ────────────────────────────────────────────


def test_becode_is_told_once_a_day(client, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from echo_api.services import mailer

    mails = []

    async def send(to, subject, body, reply_to=None):
        mails.append((to, subject))

    monkeypatch.setattr(mailer, "send_mail", send)
    user, _ = _meeting(client, 0)
    _sql("UPDATE users SET is_superadmin = true WHERE id = :id", id=user.user_id)
    _sql("DELETE FROM notifications WHERE kind = 'provider_credit'")

    async def tell(now=None):
        credit_alerts.note("https://api.openai.com/v1/embeddings")
        told = await credit_alerts.tell_becode(now)
        await asyncio.sleep(0)
        return told

    try:
        assert asyncio.run(tell()) == ["OpenAI"]
        assert asyncio.run(tell()) == []
        credit_alerts._told.clear()  # un reinicio no lo repite
        assert asyncio.run(tell()) == []
        assert asyncio.run(tell(datetime.now(UTC) + timedelta(days=2))) == ["OpenAI"]
    finally:
        _sql("UPDATE users SET is_superadmin = false WHERE id = :id", id=user.user_id)
    assert _titles(user).count("OpenAI rechaza pedidos por falta de crédito o cupo") == 2
    assert [to for to, _ in mails] == [get_settings().sales_email] * 2
