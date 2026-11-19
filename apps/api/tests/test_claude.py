"""Claude por el SDK de Anthropic: qué se le manda, cómo se lee lo que vuelve y qué pasa cuando falla.

La API no se toca: `anthropic.AsyncAnthropic` se reemplaza por uno de mentira
que guarda cada pedido y responde lo que el test le deja preparado.
"""
import asyncio
import uuid
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from echo_api.config import get_settings
from echo_api.services import ai_settings, embeddings
from echo_api.services.llm import LLMError, get_llm_provider
from echo_api.services.llm.base import (
    REASONING_TOKEN_MARGIN, AnthropicProvider, FallbackLLMProvider, _claude_messages, collect_usage, reasoning,
    streaming,
)

USER = [{"role": "user", "content": "hola"}]


def _message(text="ok", stop="end_turn", tokens_in=100, tokens_out=20, cached=0):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)] if text
        else [SimpleNamespace(type="thinking", thinking="")],
        stop_reason=stop,
        usage=SimpleNamespace(input_tokens=tokens_in, output_tokens=tokens_out, cache_creation_input_tokens=0,
                              cache_read_input_tokens=cached),
    )


def _status_error(kind, status: int, text: str):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    return kind(text, response=response, body={"error": {"message": text}})


class _Stream:
    def __init__(self, message, parts):
        self.message, self.parts = message, parts

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def chunks():
            for part in self.parts:
                yield part

        return chunks()

    async def get_final_message(self):
        return self.message


class _FakeAnthropic:
    """Lo que el test deja en `script` se responde en orden: un mensaje o una excepción."""

    requests: list[dict] = []
    clients: list[dict] = []
    script: list = []
    by_model: dict = {}

    def __init__(self, **kwargs):
        _FakeAnthropic.clients.append(kwargs)
        self.messages = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, **request):
        _FakeAnthropic.requests.append(request)
        answer = _FakeAnthropic.by_model.get(request["model"]) or (
            _FakeAnthropic.script.pop(0) if _FakeAnthropic.script else _message()
        )
        if isinstance(answer, Exception):
            raise answer
        text = "".join(block.text for block in answer.content if block.type == "text")
        middle = len(text) // 2
        return _Stream(answer, [text[:middle], text[middle:]] if text else [])


@pytest.fixture()
def claude(monkeypatch):
    _FakeAnthropic.requests, _FakeAnthropic.clients, _FakeAnthropic.script, _FakeAnthropic.by_model = [], [], [], {}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _FakeAnthropic)
    return _FakeAnthropic


def test_el_acta_va_a_haiku_sin_pensar_sin_temperatura_y_se_ve_mientras_se_escribe(claude):
    claude.script = [_message('{"markdown": "Hola"}', tokens_in=900, tokens_out=40, cached=100)]
    provider = get_llm_provider("anthropic", "sk-ant", "claude-haiku-5-5")
    assert isinstance(provider, AnthropicProvider)
    seen: list[str] = []
    with collect_usage() as used, reasoning("none"), streaming(seen.append):
        answer = asyncio.run(provider.chat("sos el redactor", USER, 0.1, 8000))
    assert answer == '{"markdown": "Hola"}'
    assert seen == ['{"markdown', '{"markdown": "Hola"}']
    [request] = claude.requests
    # Haiku 5.5 devuelve 400 con cualquier temperatura que no sea la de fábrica.
    assert not {"temperature", "top_p", "top_k"} & set(request)
    assert request["model"] == "claude-haiku-5-5" and request["system"] == "sos el redactor"
    assert request["thinking"] == {"type": "disabled"}
    assert request["output_config"] == {"effort": "low"}
    assert request["max_tokens"] == 8000
    assert claude.clients[0]["api_key"] == "sk-ant"
    # Los tokens leídos de la caché también son de entrada.
    assert used == [("anthropic", "claude-haiku-5-5", 1000, 40)]


def test_lo_que_decide_piensa_lo_que_haga_falta_y_tiene_margen_para_hacerlo(claude):
    provider = get_llm_provider("anthropic", "k", "claude-haiku-5-5")
    assert asyncio.run(provider.chat("sys", USER, 0.2, 400)) == "ok"
    [request] = claude.requests
    assert "thinking" not in request  # adaptativo, el de fábrica
    assert request["output_config"] == {"effort": "low"}
    assert request["max_tokens"] == 400 + REASONING_TOKEN_MARGIN


def test_cada_claude_deja_de_pensar_a_su_manera(claude):
    for model, expected in (
        ("claude-haiku-5-5", {"type": "disabled"}),
        ("claude-sonnet-5-5", {"type": "between_tools"}),  # "disabled" le da 400
        ("claude-opus-5-5", None),  # no se le puede apagar: solo el esfuerzo
    ):
        claude.requests.clear()
        with reasoning("none"):
            asyncio.run(get_llm_provider("anthropic", "k", model).chat("sys", USER))
        assert claude.requests[0].get("thinking") == expected, model


def test_si_haiku_falla_o_no_quiere_responder_escribe_sonnet(claude):
    provider = get_llm_provider("anthropic", "k", ai_settings._default_model("anthropic"))
    assert isinstance(provider, FallbackLLMProvider)
    assert [link.model for link in provider.providers] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    for failure in (
        _message("No puedo", stop="refusal"),
        _message("", stop="max_tokens"),
        _status_error(anthropic.RateLimitError, 429, "rate limit"),
        _status_error(anthropic.InternalServerError, 529, "overloaded"),
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
    ):
        claude.requests.clear()
        claude.by_model = {"claude-haiku-5-5": failure, "claude-sonnet-5-5": _message("el acta")}
        with collect_usage() as used:
            assert asyncio.run(provider.chat("sys", USER)) == "el acta"
        assert [request["model"] for request in claude.requests] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
        assert used[-1][1] == "claude-sonnet-5-5"


def test_una_respuesta_vacia_o_rechazada_es_una_falla_y_no_un_acta_en_blanco(claude):
    provider = get_llm_provider("anthropic", "k", "claude-haiku-5-5")
    claude.script = [_message("", stop="max_tokens")]
    with pytest.raises(LLMError, match="sin tokens"):
        asyncio.run(provider.chat("sys", USER))
    claude.script = [_message("Lo siento", stop="refusal")]
    with pytest.raises(LLMError, match="refusal"):
        asyncio.run(provider.chat("sys", USER))
    claude.script = [_status_error(anthropic.AuthenticationError, 401, "invalid x-api-key")]
    with pytest.raises(LLMError, match="API key de Anthropic inválida"):
        asyncio.run(provider.chat("sys", USER))
    # Cortada por el techo pero con texto: se devuelve lo que llegó.
    claude.script = [_message('{"a": 1', stop="max_tokens")]
    assert asyncio.run(provider.chat("sys", USER)) == '{"a": 1'


def test_un_claude_que_no_toma_el_esfuerzo_se_repite_pelado(claude):
    claude.script = [
        _status_error(anthropic.BadRequestError, 400, "output_config.effort: not supported on this model"),
        _message("listo"),
    ]
    with reasoning("none"):
        assert asyncio.run(get_llm_provider("anthropic", "k", "claude-haiku-4-5").chat("sys", USER, 0.2, 500)) == "listo"
    first, second = claude.requests
    assert "output_config" in first and "thinking" in first
    assert "output_config" not in second and "thinking" not in second and second["max_tokens"] == 500
    # Otro 400 (el pedido está mal) no se repite: es un error.
    claude.script = [_status_error(anthropic.BadRequestError, 400, "messages: too long")]
    with pytest.raises(LLMError, match="400"):
        asyncio.run(get_llm_provider("anthropic", "k", "claude-haiku-5-5").chat("sys", USER))


def test_los_mensajes_empiezan_y_terminan_en_el_usuario_y_sin_vacios(claude):
    history = [
        {"role": "assistant", "content": "Hola, soy Echo"},
        {"role": "user", "content": "¿Qué se decidió?"},
        {"role": "assistant", "content": ""},
        {"role": "system", "content": "ignorar"},
        {"role": "assistant", "content": "Que el viernes"},
        {"role": "user", "content": "¿Y quién?"},
        {"role": "assistant", "content": "Empiezo la respuesta"},  # Haiku 5.5 no toma respuestas empezadas
    ]
    assert _claude_messages(history) == [
        {"role": "user", "content": "¿Qué se decidió?"},
        {"role": "assistant", "content": "Que el viernes"},
        {"role": "user", "content": "¿Y quién?"},
    ]
    with pytest.raises(LLMError):
        asyncio.run(get_llm_provider("anthropic", "k", "claude-haiku-5-5").chat("sys", [{"role": "user", "content": " "}]))
    assert claude.requests == []


def test_el_servidor_usa_claude_y_un_proveedor_que_ya_no_existe_no_deja_sin_acta(client, monkeypatch):
    from echo_api.db import SessionLocal

    settings = get_settings()
    for field in ("groq_api_key", "openrouter_api_key", "orcarouter_api_key", "gmi_api_key", "ollama_base_url",
                  "default_llm_model"):
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant")

    async def resolve():
        async with SessionLocal() as db:
            return await ai_settings.resolve_llm(db, uuid.uuid4())

    # Como queda producción: anthropic, con Haiku y Sonnet de reserva.
    monkeypatch.setattr(settings, "default_llm_provider", "anthropic")
    config = asyncio.run(resolve())
    assert (config.provider, config.model, config.api_key) == ("anthropic", "claude-haiku-5-5,claude-sonnet-5-5", "sk-ant")
    # Una variable vieja con un proveedor que Echo ya no trae se saltea.
    monkeypatch.setattr(settings, "default_llm_provider", "retirado")
    config = asyncio.run(resolve())
    assert (config.provider, config.model) == ("anthropic", "claude-haiku-5-5,claude-sonnet-5-5")
    with pytest.raises(ValueError):
        get_llm_provider("retirado", "k", "x")


def test_el_indice_de_busqueda_es_del_servidor_o_no_hay(client, monkeypatch):
    from echo_api.db import SessionLocal

    async def resolve():
        async with SessionLocal() as db:
            return await ai_settings.resolve_embeddings(db, uuid.uuid4())

    monkeypatch.setattr(get_settings(), "ollama_base_url", "")
    monkeypatch.setattr(embeddings, "local_available", lambda: True)
    # Apagado de fábrica (ocupa RAM del servidor): se busca por palabras.
    monkeypatch.setattr(get_settings(), "local_embeddings", False)
    assert asyncio.run(resolve()) is None
    monkeypatch.setattr(get_settings(), "local_embeddings", True)
    config = asyncio.run(resolve())
    assert (config.provider, config.model, config.api_key) == ("local", "multilingual-e5-small", "")
    # Sin el modelo en el servidor no se manda el texto a nadie: queda la búsqueda por palabras.
    monkeypatch.setattr(embeddings, "local_available", lambda: False)
    assert asyncio.run(resolve()) is None


def test_el_modelo_local_distingue_pregunta_de_frase_y_encuentra_la_que_responde():
    if not embeddings.local_available():
        pytest.skip("sin el modelo de embeddings en models/ (se baja en el build del Dockerfile)")
    config = ai_settings.EmbeddingsConfig("local", embeddings.LOCAL_MODEL, "")
    phrases = [
        "El viaje de egresados quedó en trescientos mil pesos por alumno.",
        "La maestra comenta que se distrae en matemática y no termina las tareas.",
        "Se acordó mandar el boletín por mail el viernes.",
    ]
    stored = asyncio.run(embeddings.embed_texts(config, phrases, org_id=None))
    assert all(len(vector) == embeddings.EMBEDDING_DIM for vector in stored)
    [query] = asyncio.run(embeddings.embed_texts(config, ["¿cuánto sale el viaje?"], org_id=None, query=True))
    scores = [sum(a * b for a, b in zip(query, vector)) for vector in stored]
    assert scores.index(max(scores)) == 0
