"""Huella de voz: sugerir el nombre de quien habló a partir de "Mi voz".

Después de que la pasada final separa a las personas (ElevenLabs Scribe), se
saca la huella (embedding) de cada persona de la reunión con hasta 30 s de
sus turnos limpios, y se compara con las huellas de "Mi voz" de quienes
pueden haber estado (services/speaker_names.py). La voz sola nunca pone el
nombre: con coincidencia alta Y margen sobre la segunda opción queda como
"¿Puede ser X?" para confirmar con un toque; si no, nada. Un nombre
equivocado es peor que "Persona 1".

El modelo (WeSpeaker ResNet34, ONNX, vía sherpa-onnx) corre en la CPU del
servidor de Echo: ni la muestra ni el audio salen a terceros. Si el modelo
no está (desarrollo sin descargarlo), todo esto se saltea sin error.

Las huellas nunca se comparan crudas: el modelo deja en todas un vector común
enorme (services/voiceprint_mean.py) y la sala de cada reunión otro; el
coseno crudo es casi todo eso y no dice quién habla. Ver `speaker_part` y
`match_scores`.

Calibrado con bench/voiceprint_bench.py (docs/plan-correcciones.md §7.2) y,
el 19/11, con las muestras de producción (python -m echo_api.voiceprints).
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("echo.voiceprint")

MODEL_NAME = "wespeaker_resnet34"
MODEL_FILE = "wespeaker_en_voxceleb_resnet34.onnx"
DIM = 256
SAMPLE_RATE = 16000
# Turnos que sirven para la huella: al menos esto, sin pisarse con otra persona.
MIN_TURN_MS = 1000
# Cuánto audio de cada persona: más no mejora y cuesta CPU (servidor de 2 vCPU).
MAX_PERSON_MS = 30000
# Menos que esto de una persona y la huella no es confiable: no se nombra.
MIN_PERSON_MS = 3000
# Una muestra de Mi voz más corta que esto no se compara: la de 4,7 s de
# producción se parecía a cualquier voz de las reuniones (27/10).
MIN_SAMPLE_MS = 8000
# Parecido entre la huella de "Mi voz" y la de la persona en la reunión
# (`match_scores`: sin lo común de la reunión de un lado y sin lo común del
# modelo del otro). Crudas no servían: en producción (27/10, 14 personas
# nombradas a mano) daban 0,80 contra la muestra propia y 0,85 contra la ajena
# más parecida, y una muestra grabada lejos del micrófono se parecía 0,82-0,88
# a todas las personas de tres reuniones distintas (19/11).
# Medido el 19/11 con las grabaciones de prueba contra las 19 muestras de
# producción: contra la propia 0,62 (y dos que no llegan: 0,24 y 0,23); contra
# 19 ajenas, a lo sumo 0,39. Son 3 casos: por eso la voz sigue sin nombrar sola.
SUGGEST = 0.45
# Con una sola persona en la reunión no hay con quién compararla y solo se
# resta lo común del modelo: ahí una ajena llegó a 0,69 y la propia dio 0,78.
SUGGEST_ALONE = 0.75
# Además, tiene que ganarle por esto a la segunda opción, y a la otra persona
# de la reunión que más se parece a la misma muestra; si no, no se sugiere.
MARGIN = 0.12

_lock = threading.Lock()
_extractor = None
_missing = False


def model_path() -> Path:
    default = Path(__file__).resolve().parents[2] / "models" / MODEL_FILE
    return Path(os.environ.get("VOICEPRINT_MODEL") or default)


def available() -> bool:
    return _get_extractor() is not None


def _get_extractor():
    global _extractor, _missing
    if _extractor is not None or _missing:
        return _extractor
    with _lock:
        if _extractor is not None or _missing:
            return _extractor
        path = model_path()
        try:
            import sherpa_onnx

            if not path.exists():
                raise FileNotFoundError(path)
            # 2 hilos: 1,6 veces más rápido (15 s de audio: 0,37 s en vez de 0,59 s, 28/10).
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2, provider="cpu")
            _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        except Exception as exc:  # noqa: BLE001 - sin modelo no hay nombres por voz, nada más
            log.warning("huella de voz no disponible (%s): %s", path, exc)
            _missing = True
    return _extractor


def warm_up() -> None:
    """Carga el modelo y hace una huella de prueba.

    El primer cálculo después de cargar tarda varias veces más (28/10, en el
    servidor: 1,3 s contra 0,3 s para 8 s de audio); sin esto lo pagaba el
    primer "Finalizar" después de cada reinicio.
    """
    embed(np.zeros(SAMPLE_RATE * 2, dtype=np.int16) + 1)


def embed(samples: np.ndarray) -> np.ndarray | None:
    """Huella normalizada de audio PCM16 (int16) o float32 en [-1, 1], 16 kHz mono."""
    extractor = _get_extractor()
    if extractor is None or samples is None or len(samples) < SAMPLE_RATE // 2:
        return None
    wave = samples.astype(np.float32) / 32768.0 if samples.dtype == np.int16 else samples.astype(np.float32)
    with _lock:  # el extractor no es seguro entre hilos
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate=SAMPLE_RATE, waveform=wave)
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        vector = np.array(extractor.compute(stream), dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else None


def global_mean() -> np.ndarray:
    """Lo que el modelo pone igual en todas las huellas (services/voiceprint_mean.py)."""
    from . import voiceprint_mean

    if voiceprint_mean.MODEL_NAME != MODEL_NAME or len(voiceprint_mean.MEAN) != DIM:
        return np.zeros(DIM)
    return np.asarray(voiceprint_mean.MEAN, dtype=np.float64)


def speaker_part(vectors: np.ndarray, common: np.ndarray | None = None) -> np.ndarray:
    """La huella sin lo común (por defecto, lo común del modelo), normalizada.

    Con esto se compara: el coseno de las huellas crudas es casi todo ese
    vector común y no dice quién habla.
    """
    centered = np.asarray(vectors, dtype=np.float64) - (global_mean() if common is None else common)
    return centered / (np.linalg.norm(centered, axis=-1, keepdims=True) + 1e-9)


def match_scores(people: list[np.ndarray], samples: list[np.ndarray]) -> np.ndarray:
    """Parecido de cada persona de la reunión (fila) con cada muestra de "Mi voz" (columna).

    A las personas se les resta lo que tienen en común entre ellas (la sala y
    el micrófono de la reunión; si hay una sola, lo común del modelo) y a las
    muestras lo común del modelo: queda lo de cada voz.
    """
    if not people or not samples:
        return np.zeros((len(people), len(samples)), dtype=np.float32)
    return (people_parts(people) @ speaker_part(np.array(samples, dtype=np.float64)).T).astype(np.float32)


def people_parts(people: list[np.ndarray]) -> np.ndarray:
    """La voz de cada persona de la reunión sin lo que tienen en común entre
    ellas (la sala; si hay una sola, lo común del modelo). Es lo que
    `match_scores` compara con las muestras, y lo que "Mi voz" aprende de las
    reuniones (services/voice_learning.py)."""
    raw = speaker_part(np.array(people, dtype=np.float64), np.zeros(DIM))  # solo normaliza
    room = raw.mean(axis=0) if len(raw) >= 2 else None
    return speaker_part(raw, room)


def clean_turns(turns: list[tuple[str | None, int, int]], min_ms: int = MIN_TURN_MS) -> list[tuple[str, int, int]]:
    """Turnos de al menos 1 s (o `min_ms`) que no se pisan con los de otra persona."""
    out = []
    for index, (who, start, end) in enumerate(turns):
        if who is None or end - start < min_ms:
            continue
        overlaps = any(
            other != who and s < end and start < e
            for j, (other, s, e) in enumerate(turns)
            if j != index
        )
        if not overlaps:
            out.append((who, start, end))
    return out


def embed_spans(pcm: np.ndarray, spans: list[tuple[int, int]], limit_ms: int = MAX_PERSON_MS) -> np.ndarray | None:
    """Huella de una persona: sus tramos (ms) en fila, hasta `limit_ms`."""
    pieces, taken = [], 0
    for start, end in spans:
        if taken >= limit_ms:
            break
        end = min(end, start + limit_ms - taken)
        piece = pcm[start * SAMPLE_RATE // 1000:end * SAMPLE_RATE // 1000]
        if len(piece):
            pieces.append(piece)
            taken += end - start
    if taken < MIN_PERSON_MS or not pieces:
        return None
    return embed(np.concatenate(pieces))


def people_prints(pcm: np.ndarray, turns: list[tuple[str | None, int, int]]) -> dict[str, np.ndarray]:
    """La huella de cada persona de la reunión (las que tienen audio suficiente)."""
    clean = clean_turns(turns)
    prints = {}
    for who in dict.fromkeys(w for w, _, _ in clean):
        vector = embed_spans(pcm, [(s, e) for w, s, e in clean if w == who])
        if vector is not None:
            prints[who] = vector
    return prints


def _hungarian(cost: list[list[float]]) -> list[int]:
    """Asignación de costo mínimo, filas ≤ columnas. Devuelve la columna de cada fila."""
    n, m = len(cost), len(cost[0])
    inf = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    result = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            result[p[j] - 1] = j - 1
    return result


@dataclass
class Match:
    person: str  # la persona de la reunión ("speaker_1")
    candidate: int  # índice del candidato
    score: float
    # Por cuánto le ganó a la segunda opción (services/voice_learning.py).
    margin: float = 0.0


def assign(scores: np.ndarray, margin: float = MARGIN, suggest: float = SUGGEST,
           people: list[str] | None = None) -> list[Match]:
    """Uno a uno (nadie se sugiere dos veces), con umbral y margen.

    `scores[i][j]`: coseno entre la persona i de la reunión y el candidato j.
    El margen se mide contra la segunda mejor opción de la persona y contra la
    otra persona que más se parece al mismo candidato: con más personas que
    candidatos, el uno a uno le "da" a cada candidato alguien, y sin margen
    eso no dice nada (7/10: tres sugerencias de gente que no estuvo).
    """
    scores = np.asarray(scores, dtype=np.float32)
    if scores.size == 0:
        return []
    people = people or [str(i) for i in range(scores.shape[0])]
    transposed = scores.shape[0] > scores.shape[1]
    matrix = scores.T if transposed else scores
    columns = _hungarian((-matrix).tolist())
    pairs = [(col, row) for row, col in enumerate(columns)] if transposed else list(enumerate(columns))
    out = []
    for i, j in pairs:
        if i < 0 or j < 0:
            continue
        score = float(scores[i, j])
        if score < suggest:
            continue
        rival_candidate = max((float(x) for k, x in enumerate(scores[i]) if k != j), default=-1.0)
        rival_person = max((float(x) for k, x in enumerate(scores[:, j]) if k != i), default=-1.0)
        lead = score - max(rival_candidate, rival_person)
        if lead >= margin:
            out.append(Match(people[i], j, round(score, 3), round(lead, 3)))
    return out


def to_list(vector: np.ndarray | None) -> list[float] | None:
    return None if vector is None else [float(x) for x in vector]
