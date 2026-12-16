"""Cada modelo de transcripción recibe lo que acepta y se lee lo que devuelve.

Mandarle a un modelo lo que no acepta es un 400 por cada tramo de la reunión.
"""
import asyncio
import uuid

import httpx

from conftest import EchoTestUser
from test_levels import _sql

from echo_api.services.stt.base import get_stt_provider


class _Capture:
    """Reemplaza httpx.AsyncClient: guarda el formulario y responde `payload`."""

    sent: list[dict] = []
    payload: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, data=None, files=None):
        _Capture.sent.append(dict(data or {}))
        return httpx.Response(200, json=_Capture.payload, request=httpx.Request("POST", url))


def _run(monkeypatch, payload, call):
    _Capture.sent = []
    _Capture.payload = payload
    monkeypatch.setattr(httpx, "AsyncClient", _Capture)
    return asyncio.run(call)


def test_model_chosen_by_the_school_is_used_for_everything(monkeypatch):
    provider = get_stt_provider("groq", "k", "whisper-large-v3")
    _run(monkeypatch, {"segments": []}, provider.transcribe_chunk(bytes(3200), 16000, "es", ["x"]))
    _run(monkeypatch, {"segments": []}, provider.transcribe_file(b"RIFF", "a.wav", "es", ["x"]))
    assert [form["model"] for form in _Capture.sent] == ["whisper-large-v3"]
    assert _Capture.sent[0]["response_format"] == "verbose_json"


def test_announcement_is_shown_once_per_person_across_schools(client):
    user = EchoTestUser(client, org_name="Sede uno")
    second = client.post(
        "/api/auth/organizations", json={"name": "Sede dos"}, headers={"Authorization": f"Bearer {user.token}"}
    ).json()["id"]
    kind = "announcement:prueba"
    for org_id in (user.org_id, second):
        _sql(
            "INSERT INTO notifications (id, user_id, organization_id, kind, title, created_at, updated_at) "
            "VALUES (:id, :user, :org, :kind, 'Aviso', now(), now())",
            id=str(uuid.uuid4()), user=user.user_id, org=org_id, kind=kind,
        )
    unread = client.get("/api/notifications?unread_only=true", headers=user.headers).json()["notifications"]
    [announcement] = [item for item in unread if item["kind"] == kind]
    assert client.post(f"/api/notifications/{announcement['id']}/read", headers=user.headers).status_code == 204

    other_headers = {**user.headers, "X-Organization-Id": second}
    unread_other = client.get("/api/notifications?unread_only=true", headers=other_headers).json()["notifications"]
    assert not [item for item in unread_other if item["kind"] == kind]


def test_groq_is_deterministic_and_whisper_turbo(monkeypatch):
    provider = get_stt_provider("groq", "k")
    assert provider.model == "whisper-large-v3-turbo"
    _run(monkeypatch, {"segments": []}, provider.transcribe_chunk(bytes(3200), 16000, "es", ["Glifing"]))
    form = _Capture.sent[0]
    assert form["temperature"] == "0.0"
    assert form["language"] == "es"
    assert form["response_format"] == "verbose_json"
    assert form["prompt"] == "Glifing."


# Respuesta de Scribe v2 recortada con la forma real de la API: palabras con
# espacios intercalados, speaker_id desde speaker_0 y entidades.
SCRIBE_PAYLOAD = {
    "language_code": "spa",
    "text": "Hola, soy Vanina. ¿Cómo están? Bien.",
    "words": [
        {"text": "Hola,", "start": 0.1, "end": 0.4, "type": "word", "speaker_id": "speaker_3", "logprob": -0.1},
        {"text": " ", "start": 0.4, "end": 0.45, "type": "spacing", "speaker_id": "speaker_3"},
        {"text": "soy", "start": 0.45, "end": 0.6, "type": "word", "speaker_id": "speaker_3"},
        {"text": " ", "start": 0.6, "end": 0.62, "type": "spacing"},
        {"text": "Vanina.", "start": 0.62, "end": 1.1, "type": "word", "speaker_id": None},
        {"text": "(risas)", "start": 1.1, "end": 1.5, "type": "audio_event"},
        {"text": "¿Cómo", "start": 3.0, "end": 3.2, "type": "word", "speaker_id": "speaker_3"},
        {"text": "están?", "start": 3.2, "end": 3.6, "type": "word", "speaker_id": "speaker_3"},
        {"text": "Bien.", "start": 4.0, "end": 4.3, "type": "word", "speaker_id": "speaker_0"},
    ],
    "entities": [{"text": "Vanina", "entity_type": "person_name", "start_char": 10, "end_char": 16}],
}


def test_elevenlabs_takes_the_working_audio_as_raw_pcm(monkeypatch):
    """Los pedazos de la cola van en PCM, sin pasar por ffmpeg (services/final_chunks/)."""
    provider = get_stt_provider("elevenlabs", "k")
    _run(monkeypatch, SCRIBE_PAYLOAD, provider.transcribe_file(bytes(3200), "cola-0-0-100.pcm", "es"))
    assert _Capture.sent[0]["file_format"] == "pcm_s16le_16"


def test_elevenlabs_request_asks_for_words_speakers_and_entities(monkeypatch):
    provider = get_stt_provider("elevenlabs", "k")
    vocabulary = ["Glifing", "x" * 60, "uno dos tres cuatro cinco seis", "Glifing"]
    _run(monkeypatch, SCRIBE_PAYLOAD, provider.transcribe_file(b"RIFF", "a.wav", "es", vocabulary))
    form = _Capture.sent[0]
    assert form["model_id"] == "scribe_v3"
    assert "file_format" not in form  # solo el PCM crudo de la cola lo lleva
    assert form["language_code"] == "spa"
    assert form["diarize"] == "true"
    assert form["timestamps_granularity"] == "word"
    assert form["tag_audio_events"] == "false"
    # Los términos que la API rechazaría (largos o de más de 5 palabras) no van.
    assert form["keyterms"] == ["Glifing"]
    assert form["entity_detection"] == ["pii", "phi"]
    assert "enable_logging" not in form


def test_elevenlabs_words_become_turns_with_a_person_each(monkeypatch):
    provider = get_stt_provider("elevenlabs", "k")
    result = _run(monkeypatch, SCRIBE_PAYLOAD, provider.transcribe_file(b"RIFF", "a.wav", "es"))
    assert [w.text for w in result.words] == ["Hola,", "soy", "Vanina.", "¿Cómo", "están?", "Bien."]
    # Nadie queda sin persona: "Vanina." hereda la de la palabra de al lado.
    assert all(w.speaker for w in result.words)
    assert [(s.speaker, s.text) for s in result.segments] == [
        ("speaker_1", "Hola, soy Vanina."),
        ("speaker_1", "¿Cómo están?"),
        ("speaker_2", "Bien."),
    ]
    assert (result.segments[0].start_ms, result.segments[0].end_ms) == (100, 1100)
    assert [(e.text, e.entity_type) for e in result.entities] == [("Vanina", "person_name")]


def test_a_rate_limit_waits_and_retries_instead_of_losing_the_window(monkeypatch):
    import echo_api.services.stt.base as base

    waits: list[float] = []

    async def no_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    class Limited(_Capture):
        async def post(self, url, headers=None, data=None, files=None):
            _Capture.sent.append(dict(data or {}))
            request = httpx.Request("POST", url)
            if len(_Capture.sent) < 3:
                return httpx.Response(429, headers={"retry-after": "7"}, json={}, request=request)
            return httpx.Response(200, json={"segments": [{"start": 0, "end": 1, "text": " Hola."}]}, request=request)

    _Capture.sent = []
    monkeypatch.setattr(httpx, "AsyncClient", Limited)
    result = asyncio.run(get_stt_provider("groq", "k").transcribe_chunk(bytes(3200), 16000, "es"))
    assert [s.text for s in result.segments] == ["Hola."]
    assert waits == [7.0, 7.0] and len(_Capture.sent) == 3
    assert base.retry_after_seconds(httpx.Response(429, headers={"retry-after": "600"})) == base.RATE_LIMIT_MAX_WAIT


def test_elevenlabs_never_gets_a_live_chunk():
    # Un tramo en vivo no sabe si hablan menores: ElevenLabs solo ve la pasada final.
    import pytest

    provider = get_stt_provider("elevenlabs", "k")
    with pytest.raises(RuntimeError):
        asyncio.run(provider.transcribe_chunk(bytes(3200), 16000, "es"))


def test_groq_daily_limit_is_not_retried_and_blocks_until_reset(monkeypatch):
    # 16/12: con el tope del día de Groq gratis cada tramo en vivo esperaba
    # 3 × 20 s por intento. Un 429 de cupo vuelve enseguida y, hasta que la API
    # diga, no se le vuelve a pedir nada con esa clave.
    import pytest

    from echo_api.services.stt import base

    base._blocked_until.clear()
    waits: list[float] = []

    async def no_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    body = {
        "error": {
            "message": "Rate limit reached for model `whisper-large-v3-turbo` in organization `org_x` service tier "
            "`on_demand` on requests per day (RPD): Limit 100, Used 100, Requested 1. Please try again in 14m24s.",
            "type": "requests",
        }
    }

    class DailyLimited(_Capture):
        async def post(self, url, headers=None, data=None, files=None):
            _Capture.sent.append(dict(data or {}))
            return httpx.Response(429, json=body, request=httpx.Request("POST", url))

    _Capture.sent = []
    monkeypatch.setattr(httpx, "AsyncClient", DailyLimited)
    provider = get_stt_provider("groq", "k")
    with pytest.raises(httpx.HTTPStatusError) as first:
        asyncio.run(provider.transcribe_chunk(bytes(3200), 16000, "es"))
    assert base.is_quota_exhausted(first.value.response)
    assert waits == [] and len(_Capture.sent) == 1
    # El siguiente tramo ni sale: 429 propio, al instante.
    with pytest.raises(httpx.HTTPStatusError) as second:
        asyncio.run(provider.transcribe_chunk(bytes(3200), 16000, "es"))
    assert base.is_quota_exhausted(second.value.response)
    assert len(_Capture.sent) == 1
    # Otra clave sí sale.
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(get_stt_provider("groq", "otra").transcribe_chunk(bytes(3200), 16000, "es"))
    assert len(_Capture.sent) == 2
    base._blocked_until.clear()


def test_quota_detection_reads_wait_and_hints():
    from echo_api.services.stt import base

    request = httpx.Request("POST", "https://x")
    assert base._asked_wait(httpx.Response(429, text="Please try again in 1h2m3.5s.", request=request)) == 3723.5
    assert base._asked_wait(httpx.Response(429, text="try again in 2.1s", request=request)) == 2.1
    assert base.retry_after_seconds(httpx.Response(429, text="try again in 3s", request=request)) == 3.0
    # Un 429 por minuto se sigue reintentando como siempre.
    per_minute = httpx.Response(
        429, text="Rate limit reached on requests per minute (RPM): Limit 20. Please try again in 2.5s.", request=request
    )
    assert not base.is_quota_exhausted(per_minute)
    no_credits = httpx.Response(429, json={"error": {"message": "You have no credits remaining."}}, request=request)
    assert base.is_quota_exhausted(no_credits)
    assert base.is_quota_exhausted(httpx.Response(429, headers={"retry-after": "900"}, request=request))
