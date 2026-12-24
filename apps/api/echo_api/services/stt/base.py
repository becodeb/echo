"""Abstracción TranscriptionProvider.

Dos modos de uso:
  - transcribe_chunk(pcm16, ...): transcripción incremental de una ventana de
    audio en RAM (modo live cloud). El audio se descarta al retornar.
  - transcribe_file(data, ...): transcripción de un archivo importado. El
    caller es responsable de borrar el archivo/bytes después.

El provider "bridge" NO existe del lado del servidor: en modo bridge el audio
nunca llega al API (el browser habla con Echo Bridge en localhost y sube solo
texto). Acá viven los providers cloud y el fake para tests.
"""
from __future__ import annotations

import io
import logging
import re
import struct
from dataclasses import dataclass, field

log = logging.getLogger("echo.stt")


@dataclass
class SttSegment:
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None = None
    # Etiqueta de hablante del motor ("A", "B", "speaker_0"…). El pipeline la
    # agrupa en filas Speaker. None = el motor no diariza.
    speaker: str | None = None
    # Señales de Whisper por frase (verbose_json): probabilidad de que no haya
    # habla, confianza media y cuánto se repite el texto. None = no las da.
    no_speech_prob: float | None = None
    avg_logprob: float | None = None
    compression_ratio: float | None = None


@dataclass
class SttWord:
    """Una palabra con su tiempo y su hablante (solo los motores que las dan)."""

    text: str
    start_ms: int
    end_ms: int
    speaker: str | None = None
    logprob: float | None = None


@dataclass
class SttEntity:
    """Un nombre, dato de contacto o documento que el motor detectó en el audio."""

    text: str
    entity_type: str


@dataclass
class SttResult:
    segments: list[SttSegment] = field(default_factory=list)
    language: str | None = None
    # Palabra por palabra, cuando el motor lo da (ElevenLabs): de ahí salen
    # los turnos de la pasada final, con texto y persona de la misma fuente.
    words: list[SttWord] = field(default_factory=list)
    entities: list[SttEntity] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments).strip()


class TranscriptionProvider:
    name = "base"
    supports_streaming = False

    async def transcribe_chunk(
        self,
        pcm16: bytes,
        sample_rate: int,
        language: str | None,
        vocabulary: list[str] | None = None,
        offset_ms: int = 0,
        context: str | None = None,
    ) -> SttResult:
        raise NotImplementedError

    async def transcribe_file(
        self,
        data: bytes,
        filename: str,
        language: str | None,
        vocabulary: list[str] | None = None,
    ) -> SttResult:
        raise NotImplementedError


class FallbackSttProvider(TranscriptionProvider):
    """Prueba motores en orden: si uno falla (caído, sin cuota, 5xx), el tramo
    va al siguiente en vez de perderse. `name` y `model` quedan con los del
    último que respondió, para anotar el consumo al proveedor correcto."""

    def __init__(self, providers: list[TranscriptionProvider]):
        if not providers:
            raise ValueError("Hace falta al menos un motor")
        self.providers = providers
        self.name = providers[0].name
        self.model = getattr(providers[0], "model", None)

    async def _each(self, call):
        import logging

        last: Exception | None = None
        for index, provider in enumerate(self.providers):
            try:
                result = await call(provider)
            except Exception as exc:  # noqa: BLE001 - se prueba el siguiente
                last = exc
                logging.getLogger("echo.stt").warning(
                    "stt %s falló: %s; %s", provider.name, str(exc)[:200],
                    "pruebo el siguiente" if index + 1 < len(self.providers) else "no quedan más",
                )
                continue
            self.name = provider.name
            self.model = getattr(provider, "model", None)
            return result
        raise last  # type: ignore[misc]

    async def transcribe_chunk(self, pcm16, sample_rate, language, vocabulary=None, offset_ms=0, context=None):
        return await self._each(
            lambda p: p.transcribe_chunk(pcm16, sample_rate, language, vocabulary, offset_ms=offset_ms)
        )

    async def transcribe_file(self, data, filename, language, vocabulary=None):
        return await self._each(lambda p: p.transcribe_file(data, filename, language, vocabulary))


# Límite de pedidos (429): Groq gratis deja 20 por minuto, y una reunión en
# vivo manda uno cada 4-12 s. Se espera lo que dice la API y se reintenta;
# sin esto el tramo se perdía.
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_MAX_WAIT = 20.0
# Sin decir hasta cuándo, un cupo agotado se vuelve a probar a los 10 min.
QUOTA_BLOCK_SECONDS = 600.0
QUOTA_BLOCK_MAX = 3600.0


def _asked_wait(response) -> float | None:
    """Lo que pide esperar la API, sin tope: header Retry-After o el texto
    "try again in 14m24s" que manda Groq en el cuerpo."""
    if response is None:
        return None
    raw = response.headers.get("retry-after")
    if raw is not None:
        try:
            return float(raw)
        except ValueError:
            pass
    try:
        text = response.text
    except Exception:  # noqa: BLE001 - un cuerpo raro no rompe el reintento
        return None
    match = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", text or "")
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = match.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds or 0)


def retry_after_seconds(response) -> float:
    """Cuánto esperar antes de reintentar un 429 (header Retry-After, o 2 s)."""
    wait = _asked_wait(response)
    if wait is None:
        wait = 2.0
    return max(0.5, min(wait, RATE_LIMIT_MAX_WAIT))


# Un 429 que no se arregla esperando unos segundos: el tope del día de Groq
# gratis ("requests per day (RPD): Limit 100"), o la cuenta sin crédito. El
# 16/12 cada tramo en vivo esperaba 3 × 20 s y se reintentaba 3 veces más: 3
# minutos por tramo, con la API diciendo que no por 14 minutos.
_QUOTA_HINTS = (
    "per day", "(rpd)", "insufficient_quota", "no credits", "quota",
    # OpenAI, según qué tope sea: el saldo, el gasto del mes o el uso asignado.
    "credit_balance", "spend_limit", "usage_limit",
)
# ElevenLabs avisó durante años la falta de crédito con un 401, el mismo código
# que una clave mala: solo el cuerpo los distingue. Hoy documenta un 402.
_CREDIT_401_HINTS = ("quota_exceeded", "insufficient_credits")
# Hasta cuándo no se le pide nada a esa API con esa clave (url, clave) → reloj.
_blocked_until: dict[tuple[str, str], float] = {}
BLOCKED_HEADER = "x-echo-quota-blocked"


def is_quota_exhausted(response) -> bool:
    """El rechazo es de cupo (del día) o por falta de crédito: insistir no sirve."""
    if response is None:
        return False
    if response.status_code == 402:
        return True
    if response.status_code == 401:
        text = (response.text or "").lower()
        return any(hint in text for hint in _CREDIT_401_HINTS)
    if response.status_code != 429:
        return False
    if response.headers.get(BLOCKED_HEADER):
        return True
    wait = _asked_wait(response)
    if wait is not None and wait > RATE_LIMIT_MAX_WAIT * 3:
        return True
    try:
        text = (response.text or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return any(hint in text for hint in _QUOTA_HINTS)


def is_out_of_credit(exc: BaseException) -> bool:
    """La falla fue por crédito o cupo, no por el pedido: más tarde puede andar."""
    import httpx

    return isinstance(exc, httpx.HTTPStatusError) and is_quota_exhausted(exc.response)


def _block_key(url: str, kwargs: dict) -> tuple[str, str]:
    headers = kwargs.get("headers") or {}
    auth = headers.get("Authorization") or headers.get("xi-api-key") or headers.get("x-api-key") or ""
    return url, auth


async def post_with_rate_limit(client, url: str, *, retries: int = RATE_LIMIT_RETRIES, **kwargs):
    """POST que, ante un 429, espera lo que pide la API y reintenta.

    `retries=0`: sin esperas, para lo que alguien está mirando (la búsqueda).

    Si el rechazo es de cupo o crédito (`is_quota_exhausted`) no reintenta, y hasta que la
    API diga (o 10 min) los pedidos con esa clave vuelven al instante con un
    429 propio, sin gastar ni esperar.
    """
    import asyncio
    import time

    import httpx

    from .. import credit_alerts

    key = _block_key(url, kwargs)
    until = _blocked_until.get(key)
    if until is not None:
        if time.monotonic() < until:
            return httpx.Response(
                429,
                headers={BLOCKED_HEADER: "1", "retry-after": str(int(until - time.monotonic()) + 1)},
                text="Echo: cupo agotado en el proveedor, no se reintenta hasta que se renueve",
                request=httpx.Request("POST", url),
            )
        _blocked_until.pop(key, None)

    for attempt in range(retries + 1):
        response = await client.post(url, **kwargs)
        if is_quota_exhausted(response):
            wait = _asked_wait(response)
            _blocked_until[key] = time.monotonic() + min(wait if wait else QUOTA_BLOCK_SECONDS, QUOTA_BLOCK_MAX)
            log.warning("cupo agotado en %s: no se reintenta por %.0f s", url, _blocked_until[key] - time.monotonic())
            credit_alerts.note(url)
            return response
        if response.status_code != 429 or attempt == retries:
            return response
        await asyncio.sleep(retry_after_seconds(response))
    return response


def pcm16_to_wav(pcm16: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """Empaqueta PCM16 crudo como WAV en memoria (sin tocar disco)."""
    buffer = io.BytesIO()
    data_size = len(pcm16)
    byte_rate = sample_rate * channels * 2
    buffer.write(b"RIFF")
    buffer.write(struct.pack("<I", 36 + data_size))
    buffer.write(b"WAVEfmt ")
    buffer.write(struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, channels * 2, 16))
    buffer.write(b"data")
    buffer.write(struct.pack("<I", data_size))
    buffer.write(pcm16)
    return buffer.getvalue()


GROQ_MODEL = "whisper-large-v3-turbo"
# Scribe v3 para todas las sedes desde el 19/11 (antes v2; se probó primero con
# las cuentas de Becode). Mismos parámetros que v2. Las reuniones con menores
# siguen sin ir a ElevenLabs (services/plans.py).
SCRIBE_MODEL = "scribe_v3"


def get_stt_provider(provider: str, api_key: str, model: str | None = None) -> TranscriptionProvider:
    from .fake import FakeSttProvider
    from .whisper_api import WhisperApiProvider

    provider = (provider or "").lower()
    if provider == "groq":
        # temperature 0: sobre un tramo dudoso el modelo elige lo más
        # probable en vez de "inventar" (banco del 30/9: estable entre corridas).
        return WhisperApiProvider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key=api_key,
            model=model or GROQ_MODEL,
            temperature=0.0,
        )
    if provider == "elevenlabs":
        from .elevenlabs import ElevenLabsProvider

        return ElevenLabsProvider(api_key=api_key, model=model or SCRIBE_MODEL)
    if provider == "deepgram":
        from .deepgram import DeepgramProvider

        return DeepgramProvider(api_key=api_key, model=model or "nova-2")
    if provider == "fake":
        return FakeSttProvider()
    raise ValueError(f"Proveedor STT desconocido: {provider}")
