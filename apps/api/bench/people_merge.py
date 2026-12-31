"""Unir un texto con tiempos por palabra (Groq) con quién habló en cada momento (otro motor)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from echo_api.services.stt.base import SttWord


@dataclass
class Span:
    speaker: str
    start_ms: int
    end_ms: int


def _norm(text: str) -> str:
    return "".join(char.lower() for char in text if char.isalnum())


def groq_words(payload: dict, offset_ms: int = 0) -> list[SttWord]:
    """Palabras de Groq con la puntuación del texto.

    Con `timestamp_granularities[]=word`, `words` puede venir sin puntuación y
    `segments` sí la trae: se alinean las dos listas y se usa la escritura de
    `segments` donde coinciden.
    """
    words = [
        SttWord(
            (word.get("word") or "").strip(),
            offset_ms + int(float(word.get("start") or 0) * 1000),
            offset_ms + int(float(word.get("end") or 0) * 1000),
        )
        for word in payload.get("words") or []
        if (word.get("word") or "").strip()
    ]
    written = " ".join(segment.get("text") or "" for segment in payload.get("segments") or []).split()
    matcher = SequenceMatcher(None, [_norm(word.text) for word in words], [_norm(text) for text in written], autojunk=False)
    for block in matcher.get_matching_blocks():
        for step in range(block.size):
            words[block.a + step] = replace(words[block.a + step], text=written[block.b + step])
    return words


def openrouter_words(payload: dict) -> list[SttWord]:
    """Palabras con persona de OpenRouter; si solo la frase la trae, la toma de ahí."""
    def who(item: dict) -> str | None:
        value = item.get("speaker_label")
        value = item.get("speaker") if value is None else value
        return None if value is None else str(value)

    turns = [
        Span(who(segment), int(float(segment["start"]) * 1000), int(float(segment["end"]) * 1000))
        for segment in payload.get("segments") or []
        if who(segment) is not None
    ]
    words = [
        SttWord(word["word"].strip(), int(float(word["start"]) * 1000), int(float(word["end"]) * 1000), who(word))
        for word in payload.get("words") or []
        if (word.get("word") or "").strip() and word.get("type") != "audio_event"
    ]
    return words if any(word.speaker for word in words) else assign_people(words, turns)


def assign_people(words: list[SttWord], spans: list[Span]) -> list[SttWord]:
    """A cada palabra, la persona que más se superpone con ella; si no hay
    ninguna, la más cercana en el tiempo."""
    if not spans:
        return list(words)
    out = []
    for word in words:
        end = max(word.end_ms, word.start_ms + 1)

        def score(span: Span) -> tuple[int, int]:
            overlap = min(end, span.end_ms) - max(word.start_ms, span.start_ms)
            # Hablan dos a la vez: gana el turno más largo. Probado con 7 charlas
            # argentinas: el transcript casi siempre trae al que venía hablando.
            return (overlap, span.end_ms - span.start_ms)

        out.append(replace(word, speaker=max(spans, key=score).speaker))
    return out
