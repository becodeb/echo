"""Constantes, rutas y el plan de cortes de la pasada final por tramos."""
import asyncio
import json
import logging
import uuid
from pathlib import Path

import numpy as np

from .. import voiceprint
from ..recording import recordings_dir

log = logging.getLogger("echo.final_chunks")



CHUNK_MS = 5 * 60 * 1000
# El corte se busca en los últimos 30 s antes de los 5 minutos: el momento
# más callado (400 ms de menor energía), para no partir una palabra.
CUT_SEARCH_MS = 30 * 1000
QUIET_WINDOW_MS = 400
# Al finalizar, un resto de hasta 1 minuto más va con el último tramo en vez
# de quedar como un tramo de segundos (personas con una sola frase).
TAIL_SLACK_MS = 60 * 1000
# Solo en el modo de respaldo (sin modelo de voz): tramos fijos de 5 minutos
# con 40 s del anterior, para unir a las personas por las palabras.
OVERLAP_MS = 40 * 1000
BYTES_PER_MS = 32  # PCM16 mono 16 kHz
SAMPLE_RATE = 16000
# Tramos en paralelo al finalizar (y entre todas las reuniones en el en vivo).
MAX_PARALLEL = 4
# Palabras iguales en los dos tramos a menos de esto se consideran la misma.
MATCH_MS = 600
MIN_VOTES = 3
CACHE_VERSION = 2

# ── Unir por la voz ──────────────────────────────────────────────
# Cuánto de cada persona en cada tramo: más no mejora y cuesta CPU (~40 ms
# por segundo de audio; el servidor tiene 2 vCPU).
VOICE_MS = 15000
# El tramo que se hace al tocar "Finalizar" está en la espera: ahí, 8 s.
VOICE_MS_FINAL = 8000
# Con menos que esto no se saca huella: ni con las frases cortas alcanza.
VOICE_MIN_MS = 800
# Si los turnos limpios de 1 s o más no llegan a esto, se suman los más cortos
# ("sí, claro", "no, para nada"): quien solo contesta también tiene voz.
VOICE_ENOUGH_MS = 8000
VOICE_SHORT_TURN_MS = 400
# Una huella con menos audio que esto es "floja": sirve para decidir a cuál de
# las personas de la reunión se parece, no para decir que hay una persona más.
VOICE_SOLID_MS = 4000
# Las huellas se comparan sin lo que tienen en común las personas de la
# reunión (la sala, el micrófono): crudas, dos personas distintas de una misma
# reunión dan 0,81 de mediana y la misma 0,96. Lo común es el promedio de las
# PERSONAS (una vez cada una), no de las huellas: hasta el 19/11 era el de las
# huellas, y si alguien hablaba en más tramos que el resto (o solo), el
# promedio era casi su voz, sus huellas "centradas" quedaban en puro ruido y
# cada tramo suyo salía como una persona nueva: 14 minutos de una sola voz
# daban 4 personas (bench/stitch_sim.py, 19/11).
# Una huella firme es alguien nuevo si se parece así de poco al resto de la
# persona que le tocó. Entre −0,2 y 0 da lo mismo en el banco (30 casos: la
# reunión real del 18/11 recortada de 8 maneras y 7 con 3-4 voces) y más alto
# empieza a sobrar gente; más bajo que 0, alguien que llega cuando otro dejó
# de hablar (da cerca de −0,1) queda mezclado con él, que es peor.
NEW_CENTERED = 0.0
# Dos personas que nunca coincidieron en un tramo y se parecen así son la
# misma (entre 0,2 y 0,6 da lo mismo en el banco).
MERGE_CENTERED = 0.40
# Con una sola persona (o dos que nunca coincidieron en un tramo) no hay con
# qué comparar dentro de la reunión: ahí se resta solo lo común del modelo
# (services/voiceprint_mean.py). En la reunión real del 18/11, así una huella
# contra el resto de su persona da 0,93 de mediana (mínimo 0,81) y contra la
# otra 0,70 (hasta 0,86). Ante la duda es la misma: que sobre gente era el
# problema, y dos que nunca hablan en los mismos 5 minutos es raro.
NEW_ALONE = 0.70
MERGE_ALONE = 0.85
# Dos personas con la voz así de parecida se revisan por lo que dice cada una
# (services/speaker_content.py).
SIMILAR_CENTERED = -0.10
SIMILAR_ALONE = 0.85
ITERATIONS = 20
# El relevo: una persona deja de hablar para siempre y en menos de esto
# aparece otra que no había hablado. Medido el 4/12 con las reuniones de
# producción desde el 16/11: 10 relevos así en 45 reuniones, casi siempre en
# un corte (de tramo, de un pedazo de la cola o del tramo adelantado de 75 s),
# y leyendo lo que dicen, en 6 la nueva sigue la frase o el tema de la
# anterior: es la misma persona con otra etiqueta. Por eso el relevo solo no
# alcanza (en 2 eran dos personas distintas): además la voz de la nueva tiene
# que parecerse más a la de quien dejó de hablar que a la de cualquier otra.
HANDOFF_MS = 5000
HANDOFF_OVERLAP_MS = 500

# ── La cola, al tocar "Finalizar" ────────────────────────────────
# Cuánto tarda Scribe según el audio (scribe_v3, 19/11, bench/finish_bench.py):
# 1 min 4,0 s · 2 min 6,5 s · 5 min 12,8 s. De ahí los pedazos de 90 s.
SCRIBE_BASE_SECONDS = 1.8
SCRIBE_SECONDS_PER_MINUTE = 3.75
PIECE_MS = 90 * 1000
# El corte entre dos pedazos se busca hasta 10 s antes o después, en el silencio.
PIECE_SEARCH_MS = 10 * 1000
# Sin ningún tramo hecho, una reunión de hasta 2 minutos va de una sola vez.
SINGLE_MS = 2 * 60 * 1000
# El primer tramo se adelanta: a los 75 s (corte en el silencio de los 15 s
# anteriores) ya hay uno hecho, con las personas que la cola va a necesitar.
EARLY_MS = 75 * 1000
EARLY_SEARCH_MS = 15 * 1000
# Más que esto sin transcribir (importada, con créditos): tramos de 5 minutos
# como siempre; no es la cola de una reunión que se venía transcribiendo.
SPLIT_MAX_MS = 11 * 60 * 1000
MIN_TAIL_MS = 500
# La muestra de cada persona del tramo anterior que va delante de cada pedazo.
ANCHOR_MS = 5000
ANCHOR_MIN_MS = 1500  # una muestra de menos de 1,5 s no le alcanza a Scribe para reconocer la voz
ANCHOR_PEOPLE = 6
ANCHOR_GAP_MS = 500
# Pedazos de la cola a la vez (aparte de los tramos del en vivo: quien tocó
# "Finalizar" no espera detrás de un tramo de otra reunión). Cuatro es lo
# que se probó contra ElevenLabs sin que frene ninguno; una cola de 6 minutos
# son cuatro pedazos.
FINISH_PARALLEL = 4
# Un tramo que el en vivo ya está transcribiendo al finalizar se espera si le
# falta esto o menos; si no, se corta y ese audio va con la cola.
WAIT_IN_FLIGHT_SECONDS = 4.0

_semaphore = asyncio.Semaphore(MAX_PARALLEL)
_finish_semaphore = asyncio.Semaphore(FINISH_PARALLEL)
_voice_semaphore = asyncio.Semaphore(1)
# Reunión → (tarea, cuándo arrancó, ms de audio) del tramo que el en vivo está transcribiendo.
_in_flight: dict[uuid.UUID, tuple[asyncio.Task, float, int]] = {}


def scribe_seconds(audio_ms: int) -> float:
    """Cuánto tarda Scribe con `audio_ms` de audio (estimado)."""
    return SCRIBE_BASE_SECONDS + SCRIBE_SECONDS_PER_MINUTE * audio_ms / 60000


def chunks_dir(meeting_id: uuid.UUID) -> Path:
    return recordings_dir() / f"{meeting_id}.chunks"


# ── Dónde se corta ───────────────────────────────────────────────


def _read_pcm(path: Path, start_ms: int, end_ms: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(start_ms * BYTES_PER_MS)
        return handle.read((end_ms - start_ms) * BYTES_PER_MS)


def quiet_point(pcm: bytes, offset_ms: int) -> int:
    """El centro de los 400 ms más callados de `pcm` (que empieza en `offset_ms`)."""
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
    frame = SAMPLE_RATE // 50  # 20 ms
    frames = len(samples) // frame
    width = QUIET_WINDOW_MS // 20
    if frames <= width:
        return offset_ms + len(samples) * 1000 // SAMPLE_RATE
    energy = (samples[: frames * frame].reshape(frames, frame) ** 2).mean(axis=1)
    windows = np.convolve(energy, np.ones(width), mode="valid")
    # Entre momentos igual de callados, el más cercano a los 5 minutos.
    best = int(len(windows) - 1 - np.argmin(windows[::-1]))
    return offset_ms + (best + width // 2) * 20


def _plan_path(meeting_id: uuid.UUID) -> Path:
    return chunks_dir(meeting_id) / "plan.json"


def load_plan(meeting_id: uuid.UUID) -> dict:
    """{"mode": "voice" | "overlap", "cuts": [ms...]}: dónde termina cada tramo."""
    try:
        plan = json.loads(_plan_path(meeting_id).read_text(encoding="utf-8"))
        if plan.get("version") == CACHE_VERSION:
            return plan
    except (OSError, ValueError):
        pass
    return {"version": CACHE_VERSION, "mode": "voice" if voiceprint.available() else "overlap", "cuts": []}


def _save_plan(meeting_id: uuid.UUID, plan: dict) -> None:
    folder = chunks_dir(meeting_id)
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / "plan.json.tmp"
    temp.write_text(json.dumps(plan), encoding="utf-8")
    temp.replace(_plan_path(meeting_id))


def extend_plan(meeting_id: uuid.UUID, path: Path, recorded_ms: int, final: bool, early: bool = False) -> dict:
    """Agrega los cortes que ya se pueden decidir con `recorded_ms` de audio.

    Mientras se graba, un corte apenas hay 5 minutos nuevos. Al finalizar, el
    resto se corta igual pero el último tramo puede tener hasta 6 minutos.

    `early` (mientras se graba, con personas): el primer tramo se adelanta a
    los ~75 s, para que una reunión corta no llegue a "Finalizar" sin nada
    hecho. Es provisorio (`plan["early"]`): cuando se juntan los primeros 5
    minutos, `plan["grow_to"]` dice hasta dónde crece (`grow_first`) y los
    tramos quedan como siempre: 0-5, 5-10...
    """
    plan = load_plan(meeting_id)
    cuts: list[int] = plan["cuts"]
    changed = False
    if early and not final and not cuts and plan["mode"] == "voice" and EARLY_MS <= recorded_ms < CHUNK_MS:
        search = EARLY_MS - EARLY_SEARCH_MS
        cuts.append(quiet_point(_read_pcm(path, search, EARLY_MS), search))
        plan["early"] = True
        changed = True
    if plan.get("early"):
        # El primer tramo de verdad todavía no está: su corte se decide igual
        # que siempre, pero queda aparte hasta que el provisorio crezca.
        if not final and "grow_to" not in plan and recorded_ms >= CHUNK_MS:
            search = CHUNK_MS - CUT_SEARCH_MS
            plan["grow_to"] = quiet_point(_read_pcm(path, search, CHUNK_MS), search)
            changed = True
        if not final:
            if changed:
                _save_plan(meeting_id, plan)
            return plan
    while True:
        start = cuts[-1] if cuts else 0
        remaining = recorded_ms - start
        if remaining < CHUNK_MS or (final and remaining <= CHUNK_MS + TAIL_SLACK_MS):
            break
        target = start + CHUNK_MS
        if plan["mode"] == "overlap":
            cut = target
        else:
            search = target - CUT_SEARCH_MS
            cut = quiet_point(_read_pcm(path, search, target), search)
        cuts.append(cut)
        changed = True
    if changed:
        _save_plan(meeting_id, plan)
    return plan


def spans(plan: dict, total_ms: int) -> list[tuple[int, int]]:
    """(inicio, fin) de cada tramo. En el respaldo, con 40 s del anterior."""
    ends = [cut for cut in plan["cuts"] if cut < total_ms] + [total_ms]
    out = []
    for index, end in enumerate(ends):
        start = ends[index - 1] if index else 0
        if plan["mode"] == "overlap" and index:
            start = max(0, start - OVERLAP_MS)
        out.append((start, end))
    return out
