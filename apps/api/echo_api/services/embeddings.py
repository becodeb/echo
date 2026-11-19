"""Embeddings para la búsqueda por significado (el índice del chat).

Se calculan en el servidor, con un modelo multilingüe chico en ONNX
(multilingual-e5-small, 384 dimensiones) que corre en la CPU: ningún texto
sale a un tercero para armar el índice ni para buscar en él, y no cuesta.

Está apagado de fábrica y se prende con `LOCAL_EMBEDDINGS=true`: cargado ocupa
unos 300 MB de RAM del proceso (medido en 2 vCPU, `bench/embeddings_bench.py`),
y eso lo tiene que decidir quien conoce el servidor. Apagado —o si faltan el
modelo, `onnxruntime` o `sentencepiece`— no hay búsqueda por significado y
queda la de palabras (services/rag.py), que anda siempre.

El modelo y su tokenizador se bajan en el build (Dockerfile) a `models/`.

pgvector exige dimensión fija por columna: EMBEDDING_DIM (384). Un proveedor
con menos dimensiones se rellena con ceros, que preserva exactamente la
similitud coseno entre vectores del mismo proveedor.
"""
import asyncio
import logging
import os
import threading
import uuid
from pathlib import Path

import httpx

from ..models import EMBEDDING_DIM
from .ai_settings import EmbeddingsConfig

log = logging.getLogger("echo.embeddings")

LOCAL_MODEL = "multilingual-e5-small"
MODEL_FILE = "multilingual-e5-small-int8.onnx"
# El vocabulario de XLM-RoBERTa en su formato original. Con `sentencepiece`
# ocupa ~50 MB de RAM; el mismo vocabulario como tokenizer.json (`tokenizers`)
# ocupaba 280, y los ids salen iguales (comparado frase por frase).
TOKENIZER_FILE = "multilingual-e5-small.spm"
# El modelo lee hasta 512 tokens; un tramo del transcript rara vez pasa de 100.
MAX_TOKENS = 256
# De a cuántos textos por pasada: más no acelera en CPU y sí ocupa memoria.
LOCAL_BATCH = 16
# Hilos de CPU para el modelo. El servidor tiene 2 vCPU y a la vez corren la
# huella de voz y las reuniones en vivo: con uno alcanza y no le saca el
# servidor a nadie.
LOCAL_THREADS = int(os.environ.get("EMBEDDINGS_THREADS") or 1)


class EmbeddingsError(Exception):
    pass


def _normalize(vector: list[float]) -> list[float]:
    if len(vector) == EMBEDDING_DIM:
        return vector
    if len(vector) > EMBEDDING_DIM:
        return vector[:EMBEDDING_DIM]
    return vector + [0.0] * (EMBEDDING_DIM - len(vector))


async def embed_texts(
    config: EmbeddingsConfig,
    texts: list[str],
    *,
    org_id: uuid.UUID | None,
    meeting_id: uuid.UUID | None = None,
    query: bool = False,
) -> list[list[float]]:
    """`query=True` para lo que se busca (la pregunta); False para lo que se
    guarda. El modelo local los distingue, y así encuentra mejor.

    `org_id` es obligatorio a propósito: cuando el texto sale del servidor
    (Ollama en otra máquina), los nombres de esa organización se reemplazan
    antes (services/privacy.py). Con el modelo local no sale nada, y no hace
    falta. None solo para texto que no es de nadie."""
    if not texts:
        return []
    if config.provider == "local":
        return await asyncio.to_thread(_local_embed, texts, query)
    if config.provider == "fake":
        return [_fake_embed(text) for text in texts]
    if org_id is not None:
        from ..db import SessionLocal
        from .privacy import scrub_for_embeddings

        async with SessionLocal() as db:
            texts = await scrub_for_embeddings(db, org_id, texts, meeting_id)
    if config.provider == "ollama":
        return await _ollama_embed(config, texts)
    raise EmbeddingsError(f"Proveedor de embeddings desconocido: {config.provider}")


# ── modelo local ─────────────────────────────────────────────────

_lock = threading.Lock()
_run_lock = threading.Lock()
_local = None
_missing = False


def model_dir() -> Path:
    default = Path(__file__).resolve().parents[2] / "models"
    return Path(os.environ.get("EMBEDDINGS_MODEL_DIR") or default)


def local_available() -> bool:
    """¿Están el modelo y sus librerías? Solo mira: no lo carga en memoria."""
    if _local is not None:
        return True
    if _missing:
        return False
    folder = model_dir()
    if not ((folder / MODEL_FILE).is_file() and (folder / TOKENIZER_FILE).is_file()):
        return False
    import importlib.util

    return all(importlib.util.find_spec(name) is not None for name in ("onnxruntime", "sentencepiece"))


def _get_local():
    """(sesión, tokenizador, nombres de entrada), cargados una sola vez (~200 MB de RAM, más lo que usa al calcular)."""
    global _local, _missing
    if _local is not None or _missing:
        return _local
    with _lock:
        if _local is not None or _missing:
            return _local
        folder = model_dir()
        try:
            import onnxruntime
            import sentencepiece

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = LOCAL_THREADS
            options.inter_op_num_threads = 1
            session = onnxruntime.InferenceSession(
                str(folder / MODEL_FILE), options, providers=["CPUExecutionProvider"]
            )
            tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(folder / TOKENIZER_FILE))
            _local = (session, tokenizer, {item.name for item in session.get_inputs()})
            log.info("embeddings: %s cargado (%d hilos)", LOCAL_MODEL, LOCAL_THREADS)
        except Exception as exc:  # noqa: BLE001 - sin modelo queda la búsqueda por palabras
            _missing = True
            log.warning("embeddings: no se pudo cargar %s de %s: %s", LOCAL_MODEL, folder, exc)
        return _local


def _token_ids(tokenizer, text: str) -> list[int]:
    """Los ids como los espera XLM-RoBERTa: <s> ... </s>, con las piezas de
    sentencepiece corridas un lugar (0 es <s>, 1 el relleno, 2 </s>, 3 lo desconocido)."""
    pieces = tokenizer.encode(text)[: MAX_TOKENS - 2]
    return [0] + [piece + 1 if piece else 3 for piece in pieces] + [2]


def _local_embed(texts: list[str], query: bool) -> list[list[float]]:
    import numpy as np

    loaded = _get_local()
    if loaded is None:
        raise EmbeddingsError(f"El modelo {LOCAL_MODEL} no está en el servidor")
    session, tokenizer, input_names = loaded
    # e5 se entrenó con estos prefijos; sin ellos encuentra peor.
    prefix = "query: " if query else "passage: "
    vectors: list[list[float]] = []
    for start in range(0, len(texts), LOCAL_BATCH):
        batch = [prefix + " ".join((text or "").split())[:4000] for text in texts[start : start + LOCAL_BATCH]]
        with _run_lock:  # de a una pasada: dos a la vez solo se pelean por la CPU
            encoded = [_token_ids(tokenizer, text) for text in batch]
            width = max(len(item) for item in encoded)
            ids = np.array([item + [1] * (width - len(item)) for item in encoded], dtype=np.int64)
            mask = np.array([[1] * len(item) + [0] * (width - len(item)) for item in encoded], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in input_names:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = session.run(None, feed)[0]
        # Promedio de los tokens de verdad (sin el relleno), llevado a largo 1.
        weights = mask[..., None].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        vectors.extend(_normalize(row) for row in pooled.astype(float).tolist())
    return vectors


# ── otros ────────────────────────────────────────────────────────


async def _ollama_embed(config: EmbeddingsConfig, texts: list[str]) -> list[list[float]]:
    results = []
    async with httpx.AsyncClient(timeout=120) as client:
        for text in texts:
            response = await client.post(
                (config.base_url or "http://localhost:11434").rstrip("/") + "/api/embeddings",
                json={"model": config.model, "prompt": text[:8000]},
            )
            if response.status_code >= 400:
                raise EmbeddingsError(f"Ollama embeddings {response.status_code}")
            results.append(_normalize(response.json()["embedding"]))
    return results


def _fake_embed(text: str) -> list[float]:
    """Embedding determinístico para tests (bag-of-hashes normalizado)."""
    import hashlib
    import math

    vector = [0.0] * EMBEDDING_DIM
    for word in text.lower().split():
        digest = int(hashlib.md5(word.encode()).hexdigest()[:8], 16)
        vector[digest % EMBEDDING_DIM] += 1.0
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]
