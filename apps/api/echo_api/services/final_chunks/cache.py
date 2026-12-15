"""Los tramos ya transcriptos, guardados en disco."""
import json
import logging
import shutil
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..stt.base import SttEntity, SttSegment, SttWord
from .common import CACHE_VERSION, chunks_dir

log = logging.getLogger("echo.final_chunks")



@dataclass
class Chunk:
    index: int
    start_ms: int
    end_ms: int
    provider: str  # elevenlabs | groq
    language: str | None
    words: list[SttWord]  # elevenlabs: palabra por palabra, con persona
    segments: list[SttSegment]  # groq: frases sin persona
    entities: list[SttEntity]
    # Etiqueta de ElevenLabs en este tramo → {"vector": huella, "ms": audio usado}.
    voices: dict[str, dict] = field(default_factory=dict)


def _key(text: str) -> str:
    return "".join(char for char in text.lower() if char.isalnum())


def _load(path: Path) -> Chunk | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != CACHE_VERSION:
        return None
    return Chunk(
        index=data["index"], start_ms=data["start_ms"], end_ms=data["end_ms"], provider=data["provider"],
        language=data.get("language"),
        words=[SttWord(**word) for word in data.get("words") or []],
        segments=[SttSegment(**segment) for segment in data.get("segments") or []],
        entities=[SttEntity(**entity) for entity in data.get("entities") or []],
        voices=data.get("voices") or {},
    )


def _save(meeting_id: uuid.UUID, chunk: Chunk) -> None:
    folder = chunks_dir(meeting_id)
    folder.mkdir(parents=True, exist_ok=True)
    data = {"version": CACHE_VERSION, **asdict(chunk)}
    temp = folder / f"{chunk.index}.json.tmp"
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(folder / f"{chunk.index}.json")


def cached(
    meeting_id: uuid.UUID, index: int, start_ms: int, end_ms: int, provider: str, language: str | None
) -> Chunk | None:
    chunk = _load(chunks_dir(meeting_id) / f"{index}.json")
    if (
        chunk
        and chunk.start_ms == start_ms
        and chunk.end_ms == end_ms
        and chunk.provider == provider
        and chunk.language == language
    ):
        return chunk
    return None


def discard(meeting_id: uuid.UUID) -> None:
    shutil.rmtree(chunks_dir(meeting_id), ignore_errors=True)
