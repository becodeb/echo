"""Provider STT para Whisper servido por Groq (whisper-large-v3-turbo).

El audio viaja en memoria (multipart) y no se persiste nunca. Se pide
`verbose_json`: frases con tiempos y las señales de confianza; acepta idioma y
el diccionario de la sede como prompt.
"""
import logging
import time

import httpx

from .base import SttResult, SttSegment, TranscriptionProvider, pcm16_to_wav, post_with_rate_limit

log = logging.getLogger("echo.stt")

def build_prompt(vocabulary: list[str] | None, context: str | None = None) -> str | None:
    """Prompt de transcripción: términos del diccionario y lo último que se dijo."""
    parts = []
    if vocabulary:
        parts.append(", ".join(vocabulary[:80]) + ".")
    if context:
        parts.append(context.strip()[-300:])
    return " ".join(parts) or None


def _float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class WhisperApiProvider(TranscriptionProvider):
    supports_streaming = False

    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float | None = None,
    ):
        self.name = name
        self.temperature = temperature
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    async def _request(
        self,
        data: bytes,
        filename: str,
        language: str | None,
        vocabulary: list[str] | None,
        model: str,
        context: str | None = None,
    ) -> dict:
        form: dict = {"model": model, "response_format": "verbose_json"}
        if self.temperature is not None:
            form["temperature"] = str(self.temperature)
        if language and language != "auto":
            form["language"] = language
        # El diccionario de la sede (apellidos, programas) y lo último que
        # se dijo van como prompt: con tramos cortos, sin ese contexto el
        # modelo "completa" con frases inventadas.
        prompt = build_prompt(vocabulary, context)
        if prompt:
            form["prompt"] = prompt
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=300) as client:
            response = await post_with_rate_limit(
                client,
                f"{self.base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                data=form,
                files={"file": (filename, data, "audio/wav")},
            )
        latency_ms = int((time.monotonic() - started) * 1000)
        log.info("stt %s model=%s latency_ms=%d status=%d", self.name, model, latency_ms, response.status_code)
        if response.status_code >= 400:
            log.warning("stt %s rechazó el pedido: %s", self.name, response.text[:300])
        response.raise_for_status()
        return response.json()

    def _parse(self, payload: dict, offset_ms: int, duration_ms: int | None = None) -> SttResult:
        result = SttResult(language=payload.get("language"))
        segments = payload.get("segments") or []
        if segments:
            for seg in segments:
                text = (seg.get("text") or "").strip()
                if not text:
                    continue
                # avg_logprob de whisper ≈ confianza; se mapea a [0,1] aproximado
                confidence = None
                if seg.get("avg_logprob") is not None:
                    confidence = max(0.0, min(1.0, 1.0 + float(seg["avg_logprob"]) / 2.0))
                speaker = seg.get("speaker")
                result.segments.append(
                    SttSegment(
                        text=text,
                        start_ms=offset_ms + int(float(seg.get("start", 0)) * 1000),
                        end_ms=offset_ms + int(float(seg.get("end", 0)) * 1000),
                        confidence=confidence,
                        speaker=f"Speaker {speaker}" if speaker else None,
                        no_speech_prob=_float(seg.get("no_speech_prob")),
                        avg_logprob=_float(seg.get("avg_logprob")),
                        compression_ratio=_float(seg.get("compression_ratio")),
                    )
                )
        elif payload.get("text"):
            # Respuesta sin frases: una sola que ocupa todo el tramo.
            end_ms = offset_ms + (duration_ms or 0)
            result.segments.append(
                SttSegment(text=" ".join(payload["text"].split()), start_ms=offset_ms, end_ms=end_ms)
            )
        return result

    async def transcribe_chunk(
        self,
        pcm16: bytes,
        sample_rate: int,
        language: str | None,
        vocabulary: list[str] | None = None,
        offset_ms: int = 0,
        context: str | None = None,
    ) -> SttResult:
        wav = pcm16_to_wav(pcm16, sample_rate)
        payload = await self._request(wav, "chunk.wav", language, vocabulary, self.model, context)
        duration_ms = int(len(pcm16) / 2 / sample_rate * 1000)
        return self._parse(payload, offset_ms, duration_ms)

    async def transcribe_file(
        self,
        data: bytes,
        filename: str,
        language: str | None,
        vocabulary: list[str] | None = None,
    ) -> SttResult:
        payload = await self._request(data, filename, language, vocabulary, self.model)
        duration = payload.get("duration")
        return self._parse(payload, 0, int(float(duration) * 1000) if duration else None)
