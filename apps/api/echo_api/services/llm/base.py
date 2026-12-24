"""Abstracción LLMProvider.

Echo usa Claude (Anthropic) con su SDK oficial: `AnthropicProvider`. Un
cliente genérico del formato chat/completions cubre a los demás (Groq,
OpenRouter, GMI Cloud, Vercel AI Gateway, DeepSeek, Ollama y Gemini). El modelo
NUNCA está hardcodeado: viene de la configuración.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
import re
import time
import weakref

# Se importa al arrancar y no en la primera llamada: el SDK tarda en cargar
# (segundos), y esa espera caía en la primera acta después de cada deploy.
import anthropic
import httpx

from .. import credit_alerts
from ..stt.base import is_quota_exhausted, post_with_rate_limit

log = logging.getLogger("echo.llm")


class LLMError(Exception):
    pass


class LLMCreditError(LLMError):
    """La cuenta del proveedor no tiene crédito (o cupo): no es culpa del
    pedido, y lo que no se pudo hacer se hace más tarde (services/catch_up.py)."""

    def __init__(self, provider: str):
        super().__init__(f"El servicio de IA no tiene crédito en este momento ({provider}). Probá más tarde.")


# Anthropic avisa la falta de saldo con un 400 (y no con un código propio).
_ANTHROPIC_CREDIT_HINTS = ("credit balance", "usage limits", "billing_error")


def _is_anthropic_credit(exc: "anthropic.APIStatusError") -> bool:
    text = str(exc).lower()
    return exc.status_code == 402 or any(hint in text for hint in _ANTHROPIC_CREDIT_HINTS)


# Tokens de cada llamada, para el panel de consumo. Quien quiere contarlos
# (PrivateLLMProvider, por donde pasa toda llamada con datos de un colegio)
# abre un colector; los proveedores anotan ahí lo que informa la API.
_usage: ContextVar[list | None] = ContextVar("echo_llm_usage", default=None)


def note_usage(provider: str, model: str, tokens_in: int | None, tokens_out: int | None) -> None:
    collector = _usage.get()
    if collector is not None and (tokens_in or tokens_out):
        collector.append((provider, model, int(tokens_in or 0), int(tokens_out or 0)))


@contextmanager
def collect_usage():
    """Junta los tokens de las llamadas hechas adentro del bloque."""
    collected: list[tuple[str, str, int, int]] = []
    token = _usage.set(collected)
    try:
        yield collected
    finally:
        _usage.reset(token)


# Cuánto piensa el modelo (Claude) en las llamadas de adentro del bloque. Redactar el acta o el resumen a partir del transcript no gana
# nada pensando y sí tarda: medido el 27/10 con actas reales, sin razonar sale
# en ~8 s en vez de ~16 s, y con el mismo contenido. Lo que decide (tareas,
# verificación) sigue en "low".
_effort: ContextVar[str] = ContextVar("echo_llm_effort", default="low")


@contextmanager
def reasoning(effort: str):
    """Las llamadas de adentro del bloque razonan `effort` ("none", "low"...)."""
    token = _effort.set(effort)
    try:
        yield
    finally:
        _effort.reset(token)


# Quien quiere ver la respuesta a medida que se escribe (el acta, 28/10:
# "ver el acta mientras se escribe"). Recibe el texto acumulado hasta ahí.
_on_text: ContextVar[Callable[[str], None] | None] = ContextVar("echo_llm_on_text", default=None)


@contextmanager
def streaming(on_text: Callable[[str], None]):
    """Las llamadas de adentro del bloque van pasando su texto a `on_text` mientras llega."""
    token = _on_text.set(on_text)
    try:
        yield
    finally:
        _on_text.reset(token)


def current_on_text() -> Callable[[str], None] | None:
    return _on_text.get()


def _tell(on_text: Callable[[str], None], text: str) -> None:
    try:
        on_text(text)
    except Exception:  # noqa: BLE001 - mostrar el borrador nunca corta la respuesta
        log.exception("llm: falló el aviso de texto parcial")


class LLMProvider:
    name = "base"

    async def chat(
        self,
        system: str,
        messages: list[dict],
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> str:
        raise NotImplementedError

    async def chat_json(
        self,
        system: str,
        messages: list[dict],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> dict | list:
        """Pide JSON y lo parsea tolerando fences de markdown."""
        text = await self.chat(
            system + "\n\nRespondé ÚNICAMENTE con JSON válido, sin texto adicional.",
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return parse_json_loose(text)


def parse_json_loose(text: str) -> dict | list:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # último recurso: primer objeto/array balanceado
        for open_char, close_char in (("{", "}"), ("[", "]")):
            start = text.find(open_char)
            if start == -1:
                continue
            depth = 0
            for index in range(start, len(text)):
                if text[index] == open_char:
                    depth += 1
                elif text[index] == close_char:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start : index + 1])
                        except json.JSONDecodeError:
                            break
        raise LLMError("El modelo no devolvió JSON válido")


REASONING_TOKEN_MARGIN = 8000


class ChatCompletionsProvider(LLMProvider):
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        omit_max_tokens: bool = False,
    ):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        # Sin techo de salida el modelo corta por finish_reason en vez de
        # truncar a mitad de frase (necesario para minutas largas en GMI).
        self.omit_max_tokens = omit_max_tokens

    async def chat(self, system, messages, temperature=0.2, max_tokens: int | None = 4096) -> str:
        on_text = _on_text.get()
        if on_text is not None:
            streamed = await self._chat_streaming(system, messages, temperature, max_tokens, on_text)
            if streamed is not None:
                return streamed
        return await self._chat_once(system, messages, temperature, max_tokens)

    def _payload(self, system, messages, temperature, max_tokens) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        payload["temperature"] = temperature
        if not self.omit_max_tokens and max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if self.name == "deepseek":
            # DeepSeek V4 razona por defecto y el razonamiento sale del mismo
            # max_tokens: el verificador (400 tokens) volvía vacío y la cadena
            # caía siempre al modelo de reserva. Sin razonar el acta sale igual
            # de bien (medido), en ~7s en vez de ~33s y con un cuarto de tokens.
            payload["thinking"] = {"type": "disabled"}
        return payload

    async def _chat_streaming(self, system, messages, temperature, max_tokens, on_text) -> str | None:
        """La misma llamada, pero leyendo la respuesta a medida que llega.

        None = no se pudo empezar (el proveedor no acepta streaming, un 429, un
        nivel de razonamiento que no toma...): quien llama repite sin streaming,
        con los reintentos de siempre. Una falla a mitad de camino sí es error.
        """
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {**self._payload(system, messages, temperature, max_tokens), "stream": True,
                   "stream_options": {"include_usage": True}}
        started = time.monotonic()
        text, usage, finish = "", {}, None
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                async with client.stream(
                    "POST", f"{self.base_url}/chat/completions", json=payload, headers=headers
                ) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode(errors="ignore")[:200]
                        log.info("llm %s: sin streaming (%s %s)", self.name, response.status_code, body)
                        return None
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        usage = chunk.get("usage") or usage
                        for choice in chunk.get("choices") or []:
                            delta = (choice.get("delta") or {}).get("content")
                            if delta:
                                text += delta
                                _tell(on_text, text)
                            finish = choice.get("finish_reason") or finish
        except httpx.HTTPError as exc:
            if not text:
                log.info("llm %s: sin streaming (%s)", self.name, exc)
                return None
            raise LLMError(f"Error de red con {self.name}: {exc}") from exc
        log.info("llm %s model=%s latency_ms=%d streaming", self.name, self.model, int((time.monotonic() - started) * 1000))
        note_usage(self.name, self.model, usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if not text.strip():
            detail = " (se quedó sin tokens razonando)" if finish == "length" else ""
            raise LLMError(f"{self.name} devolvió una respuesta vacía{detail}")
        return text

    async def _chat_once(self, system, messages, temperature=0.2, max_tokens: int | None = 4096) -> str:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = self._payload(system, messages, temperature, max_tokens)
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                # Un 429 (Groq gratis: pocos pedidos por minuto) se espera y se
                # reintenta en vez de perder el acta o la respuesta.
                response = await post_with_rate_limit(
                    client, f"{self.base_url}/chat/completions", json=payload, headers=headers
                )
        except httpx.HTTPError as exc:
            raise LLMError(f"Error de red con {self.name}: {exc}") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        log.info("llm %s model=%s latency_ms=%d status=%d", self.name, self.model, latency_ms, response.status_code)
        if is_quota_exhausted(response):
            raise LLMCreditError(self.name)
        if response.status_code == 401:
            raise LLMError(f"API key inválida para {self.name}")
        if response.status_code == 429:
            raise LLMError(f"Rate limit de {self.name}; probá de nuevo en unos segundos")
        if response.status_code >= 400:
            raise LLMError(f"{self.name} devolvió {response.status_code}: {response.text[:300]}")
        data = response.json()
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise LLMError(f"Respuesta inesperada de {self.name}") from exc
        usage = data.get("usage") or {}
        note_usage(self.name, self.model, usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if not content.strip():
            # Los modelos razonadores pueden gastar todo el presupuesto pensando
            # y devolver 200 con contenido vacío. Tratarlo como éxito produce
            # actas en blanco sin que nadie se entere; es una falla y como tal
            # tiene que poder disparar el siguiente modelo de la cadena.
            reason = choice.get("finish_reason")
            detail = " (se quedó sin tokens razonando)" if reason == "length" else ""
            raise LLMError(f"{self.name} devolvió una respuesta vacía{detail}")
        return content


# Claude (19/11: "acta, summaries, tasks, names... que lo haga Haiku"). Qué se
# le manda según lo que pide quien llama con `reasoning(...)`:
#   "none" → sin pensar: redactar el acta, el resumen o los nombres a partir del
#            transcript no gana nada pensando y sí tarda.
#   "low"  → piensa lo que le haga falta (adaptativo) con esfuerzo bajo: lo que
#            decide (tareas, verificación, chat).
# El esfuerzo también regula cuánto escribe, así que va aunque no piense.
# Medido con una reunión real de 28 minutos (bench/claude_bench.py), Haiku 5.5:
# el acta sin pensar, 5-7 s con esfuerzo bajo, medio o alto (el mismo
# contenido); pensando, 12-20 s. La primera letra llega a los 0,6 s. Sonnet 5.5
# tarda el doble y cuesta veinte veces más: queda de reserva.
CLAUDE_EFFORT = {"none": "low", "low": "low", "medium": "medium", "high": "high"}
CLAUDE_DEFAULT_MAX_TOKENS = 16000
CLAUDE_TIMEOUT_SECONDS = 180


def _claude_thinking_off(model: str) -> dict | None:
    """Cómo se le pide a cada Claude que no piense (None = no se puede: se omite)."""
    name = (model or "").lower()
    if name.startswith("claude-sonnet-5-5"):
        # Sonnet 5.5 rechaza "disabled" con un 400; su forma de apagarlo es esta.
        return {"type": "between_tools"}
    if name.startswith(("claude-opus-5-5", "claude-fable", "claude-mythos")):
        return None  # siempre piensan; solo se les regula el esfuerzo
    return {"type": "disabled"}


_claude_clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _claude_client(api_key: str, base_url: str | None):
    """Un cliente por key (y por loop): las llamadas reusan las conexiones.

    El acta, el resumen, las tareas y las verificaciones son decenas de
    llamadas seguidas; con un cliente nuevo cada vez, cada una vuelve a
    negociar la conexión con Anthropic antes de empezar.
    """
    per_loop = _claude_clients.setdefault(asyncio.get_running_loop(), {})
    key = (api_key, base_url)
    if key not in per_loop:
        per_loop[key] = anthropic.AsyncAnthropic(api_key=api_key, base_url=base_url, timeout=CLAUDE_TIMEOUT_SECONDS)
    return per_loop[key]


def _claude_messages(messages: list[dict]) -> list[dict]:
    """Lo que la API de Claude acepta: turnos user/assistant con texto, que
    empiezan y terminan en el usuario (Haiku 5.5 no toma respuestas empezadas)."""
    clean = [
        {"role": m["role"], "content": str(m.get("content") or "")}
        for m in messages
        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
    ]
    while clean and clean[0]["role"] == "assistant":
        clean.pop(0)
    while clean and clean[-1]["role"] == "assistant":
        clean.pop()
    return clean


class AnthropicProvider(LLMProvider):
    """Claude por el SDK oficial de Anthropic.

    No se manda `temperature`: los Claude actuales (Haiku 5.5, Sonnet 5.5)
    devuelven 400 con cualquier valor que no sea el de fábrica. Siempre se lee
    en streaming: es lo que deja ver el acta mientras se escribe y lo que evita
    que una respuesta larga se corte por tiempo.
    """

    name = "anthropic"

    def __init__(self, api_key: str, model: str, base_url: str | None = None):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url

    def _request(self, system, messages, max_tokens) -> tuple[dict, dict]:
        """El pedido y, aparte, lo opcional (pensar o no, esfuerzo)."""
        effort = _effort.get()
        thinking_off = effort == "none"
        budget = max_tokens or CLAUDE_DEFAULT_MAX_TOKENS
        if not thinking_off:
            # Lo que piensa sale del mismo techo: sin margen puede gastárselo
            # todo pensando y devolver la respuesta vacía.
            budget += REASONING_TOKEN_MARGIN
        request: dict = {"model": self.model, "messages": _claude_messages(messages), "max_tokens": budget}
        if system:
            request["system"] = system
        knobs: dict = {"output_config": {"effort": CLAUDE_EFFORT.get(effort, "low")}}
        if thinking_off:
            off = _claude_thinking_off(self.model)
            if off is not None:
                knobs["thinking"] = off
        return request, knobs

    async def _send(self, client, request: dict, on_text):
        async with client.messages.stream(**request) as stream:
            if on_text is not None:
                text = ""
                async for delta in stream.text_stream:
                    text += delta
                    _tell(on_text, text)
            return await stream.get_final_message()

    async def chat(self, system, messages, temperature=0.2, max_tokens: int | None = 4096) -> str:
        request, knobs = self._request(system, messages, max_tokens)
        if not request["messages"]:
            raise LLMError("No hay nada para preguntarle a Claude")
        on_text = _on_text.get()
        started = time.monotonic()
        try:
            client = _claude_client(self.api_key, self.base_url)
            try:
                message = await self._send(client, {**request, **knobs}, on_text)
            except anthropic.BadRequestError as exc:
                # Un Claude que no toma el esfuerzo o esa forma de no pensar
                # (los anteriores): se repite pelado en vez de perder el acta.
                if not any(word in str(exc) for word in ("thinking", "effort", "output_config")):
                    raise
                log.info("llm anthropic model=%s: sin esfuerzo ni thinking (%s)", self.model, str(exc)[:160])
                message = await self._send(client, request, on_text)
        except anthropic.AuthenticationError as exc:
            raise LLMError("API key de Anthropic inválida") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Rate limit de Anthropic; probá de nuevo en unos segundos") from exc
        except anthropic.APIStatusError as exc:
            if _is_anthropic_credit(exc):
                credit_alerts.note("anthropic")
                raise LLMCreditError("anthropic") from exc
            raise LLMError(f"Anthropic devolvió {exc.status_code}: {str(exc.message)[:300]}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Error de red con Anthropic: {exc}") from exc
        except anthropic.AnthropicError as exc:
            raise LLMError(f"Error con Anthropic: {exc}") from exc
        usage = message.usage
        tokens_in = (
            (usage.input_tokens or 0)
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        )
        log.info(
            "llm anthropic model=%s latency_ms=%d stop=%s in=%d out=%d",
            self.model, int((time.monotonic() - started) * 1000), message.stop_reason, tokens_in, usage.output_tokens or 0,
        )
        note_usage("anthropic", self.model, tokens_in, usage.output_tokens)
        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "refusal":
            # Los filtros de seguridad cortaron la respuesta: es una falla, y
            # como tal puede probar el siguiente modelo de la cadena.
            raise LLMError("Claude no quiso responder este pedido (refusal)")
        if not text.strip():
            detail = " (se quedó sin tokens pensando)" if message.stop_reason == "max_tokens" else ""
            raise LLMError(f"Anthropic devolvió una respuesta vacía{detail}")
        if message.stop_reason == "max_tokens":
            log.warning("llm anthropic model=%s: respuesta cortada por max_tokens (%d)", self.model, request["max_tokens"])
        return text


class FakeLLMProvider(LLMProvider):
    """SOLO para tests. Devuelve respuestas registradas por la suite."""

    name = "fake"

    def __init__(self, responses: list[str] | None = None):
        self.responses = responses or []
        self.calls: list[dict] = []
        self._index = 0

    async def chat(self, system, messages, temperature=0.2, max_tokens=4096) -> str:
        self.calls.append({"system": system, "messages": messages})
        if self._index < len(self.responses):
            response = self.responses[self._index]
            self._index += 1
            return response
        return "{}"


class FallbackLLMProvider(LLMProvider):
    """Prueba varios modelos en orden hasta que uno responda.

    Los modelos gratuitos se caen, se saturan o devuelven vacío con más
    frecuencia que los pagos. Con una sola opción, cada una de esas veces es
    un acta que no sale; con la cadena, es un reintento que nadie nota.

    Solo cubre fallas del modelo. Si ninguno responde, propaga el error del
    último para no esconder el motivo real.
    """

    name = "fallback"

    def __init__(self, providers: list[LLMProvider]):
        if not providers:
            raise ValueError("La cadena de modelos no puede estar vacía")
        self.providers = providers
        self.model = ", ".join(getattr(p, "model", p.name) for p in providers)

    async def chat(self, system, messages, temperature=0.2, max_tokens: int | None = 4096) -> str:
        last: Exception | None = None
        no_credit: LLMCreditError | None = None
        for index, provider in enumerate(self.providers):
            try:
                return await provider.chat(system, messages, temperature, max_tokens)
            except LLMError as exc:
                last = exc
                if isinstance(exc, LLMCreditError):
                    no_credit = exc
                log.warning(
                    "llm: %s (%s) fallo: %s; %s",
                    getattr(provider, "model", provider.name),
                    provider.name,
                    str(exc)[:200],
                    "probando el siguiente" if index + 1 < len(self.providers) else "no quedan más",
                )
        if no_credit is not None:
            # Con crédito en ese eslabón esto salía: que se reintente después.
            raise no_credit
        raise LLMError(str(last))


KNOWN_PROVIDERS = {
    "anthropic", "gemini", "groq", "openrouter", "orcarouter", "gmi", "vercel",
    "deepseek", "ollama",
}


def get_llm_provider(provider: str, api_key: str, model: str, base_url: str | None = None) -> LLMProvider:
    # Varios modelos separados por coma = cadena con reserva, en ese orden.
    # Un eslabón puede ser de otro proveedor con `proveedor:modelo`
    # (ej. "deepseek-v4-pro,anthropic:claude-haiku-5-5"): usa la key de ese proveedor en
    # el entorno. Así quedarse sin saldo en uno no deja la reunión sin acta.
    if "," in (model or ""):
        chain = [
            _chain_link(provider, api_key, name.strip(), base_url)
            for name in model.split(",")
            if name.strip()
        ]
        chain = [link for link in chain if link is not None]
        if len(chain) > 1:
            return FallbackLLMProvider(chain)
        if chain:
            return chain[0]
    return _single_provider(provider, api_key, model, base_url)


def _chain_link(provider: str, api_key: str, name: str, base_url: str | None) -> LLMProvider | None:
    prefix, sep, rest = name.partition(":")
    # "llama3.1:8b" de Ollama también lleva dos puntos: solo cuenta como
    # cambio de proveedor si el prefijo es un proveedor conocido.
    if not sep or prefix.lower() not in KNOWN_PROVIDERS or prefix.lower() == (provider or "").lower():
        model = rest if sep and prefix.lower() == (provider or "").lower() else name
        return _single_provider(provider, api_key, model, base_url)
    from ..ai_settings import _env_key_for

    other_key = _env_key_for(prefix.lower())
    if not other_key and prefix.lower() != "ollama":
        log.warning("llm: %s sin key en el entorno, se saltea de la cadena", prefix)
        return None
    return _single_provider(prefix.lower(), other_key, rest, None)


def _single_provider(provider: str, api_key: str, model: str, base_url: str | None = None) -> LLMProvider:
    provider = (provider or "").lower()
    if provider == "anthropic":
        return AnthropicProvider(api_key, model)
    if provider == "groq":
        return ChatCompletionsProvider("groq", base_url or "https://api.groq.com/openai/v1", api_key, model)
    if provider == "openrouter":
        return ChatCompletionsProvider("openrouter", base_url or "https://openrouter.ai/api/v1", api_key, model)
    if provider == "orcarouter":
        return ChatCompletionsProvider(
            "orcarouter", base_url or "https://api.orcarouter.ai/v1", api_key, model
        )
    if provider == "deepseek":
        return ChatCompletionsProvider(
            "deepseek", base_url or "https://api.deepseek.com/v1", api_key, model
        )
    if provider == "vercel":
        return ChatCompletionsProvider(
            "vercel", base_url or "https://ai-gateway.vercel.sh/v1", api_key, model
        )
    if provider == "gmi":
        return ChatCompletionsProvider(
            "gmi",
            base_url or "https://api.gmi-serving.com/v1",
            api_key,
            model,
            omit_max_tokens=True,
        )
    if provider == "gemini":
        return ChatCompletionsProvider(
            "gemini",
            base_url or "https://generativelanguage.googleapis.com/v1beta/openai",
            api_key,
            model,
        )
    if provider == "ollama":
        return ChatCompletionsProvider("ollama", (base_url or "http://localhost:11434") + "/v1", api_key, model)
    if provider == "fake":
        return FakeLLMProvider()
    raise ValueError(f"Proveedor LLM desconocido: {provider}")
