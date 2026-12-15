"""Quién es quién entre tramos: huellas de voz y unión de personas."""
import logging
from collections import Counter
from dataclasses import replace

import numpy as np

from .. import voiceprint
from ..stt.base import SttEntity, SttSegment, SttWord
from .cache import Chunk, _key
from .common import (
    HANDOFF_MS,
    HANDOFF_OVERLAP_MS,
    ITERATIONS,
    MATCH_MS,
    MERGE_ALONE,
    MERGE_CENTERED,
    MIN_VOTES,
    NEW_ALONE,
    NEW_CENTERED,
    SIMILAR_ALONE,
    SIMILAR_CENTERED,
    VOICE_SOLID_MS,
)

log = logging.getLogger("echo.final_chunks")



# ── Unir los tramos por la voz ───────────────────────────────────


def _order(words: list[SttWord]) -> list[str]:
    return list(dict.fromkeys(word.speaker for word in words if word.speaker))


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / (np.linalg.norm(vectors, axis=-1, keepdims=True) + 1e-9)


def _centroid(vectors: np.ndarray, weights: np.ndarray, members: list[int]) -> np.ndarray:
    return _unit((vectors[members] * weights[members, None]).sum(axis=0))


def _speaker_parts(raw: np.ndarray, weights: np.ndarray, groups: list[list[int]]) -> np.ndarray:
    """Las huellas sin lo que tienen en común las personas de la reunión.

    Lo común es el promedio de las personas (`groups`), cada una una vez: no
    depende de quién habló en más tramos. Con una sola persona no hay con
    quién comparar y se resta solo lo común del modelo.
    """
    people = [group for group in groups if group]
    if len(people) >= 2:
        common = np.mean([_centroid(raw, weights, group) for group in people], axis=0)
    else:
        common = voiceprint.global_mean()
    return _unit(raw - common)


def _settle(raw: np.ndarray, weights: np.ndarray, by_chunk: dict[int, list[int]], groups: list[list[int]]) -> list[list[int]]:
    """Asignar / recalcular hasta que no cambia. Cada tramo va entero, como una
    permutación (algoritmo húngaro): nunca dos personas del mismo tramo a la misma."""
    for _ in range(ITERATIONS):
        vectors = _speaker_parts(raw, weights, groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        assigned: list[list[int]] = [[] for _ in groups]
        for members in by_chunk.values():
            cost = [[-float(vectors[i] @ centroid) for centroid in centroids] for i in members]
            for i, person in zip(members, voiceprint._hungarian(cost), strict=True):
                assigned[person].append(i)
        assigned = [sorted(group) for group in assigned if group]
        if assigned == groups:
            break
        groups = assigned
    return groups


def _misfit(raw: np.ndarray, weights: np.ndarray, groups: list[list[int]]) -> int | None:
    """La huella que menos se parece al resto de la persona que le tocó, si es
    tan distinta que tiene que ser alguien más (sin contarse a sí misma)."""
    vectors = _speaker_parts(raw, weights, groups)
    below = NEW_CENTERED if len(groups) >= 2 else NEW_ALONE
    worst, lowest = None, below
    for group in groups:
        for i in group:
            others = [j for j in group if j != i]
            if others:
                score = float(vectors[i] @ _centroid(vectors, weights, others))
                if score < lowest:
                    worst, lowest = i, score
    return worst


def _merge(raw: np.ndarray, weights: np.ndarray, chunk_of: list[int], groups: list[list[int]]) -> list[list[int]]:
    """Juntar a quienes nunca coincidieron en un tramo y tienen la misma voz."""
    while len(groups) >= 2:
        # Entre dos solas, sin lo común de ellas quedan siempre opuestas: se
        # comparan sin lo común del modelo.
        alone = len(groups) == 2
        vectors = _speaker_parts(raw, weights, groups[:1] if alone else groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        seen = [{chunk_of[i] for i in group} for group in groups]
        best = None
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                if seen[a] & seen[b]:
                    continue
                score = float(centroids[a] @ centroids[b])
                if score >= (MERGE_ALONE if alone else MERGE_CENTERED) and (best is None or score > best[0]):
                    best = (score, a, b)
        if best is None:
            break
        _, a, b = best
        groups = [group for index, group in enumerate(groups) if index not in (a, b)] + [sorted(groups[a] + groups[b])]
    return groups


def _people(raw: np.ndarray, weights: np.ndarray, chunk_of: list[int], solid: list[int]) -> list[list[int]]:
    """Las personas de la reunión: qué huellas firmes son de cada una."""
    by_chunk: dict[int, list[int]] = {}
    for i in solid:
        by_chunk.setdefault(chunk_of[i], []).append(i)
    # Se arranca por el tramo donde ElevenLabs separó a más personas a la vez.
    seed = max(by_chunk.values(), key=lambda members: (len(members), weights[members].sum()))
    groups = [[i] for i in seed]
    for _ in range(len(solid)):
        groups = _settle(raw, weights, by_chunk, groups)
        worst = _misfit(raw, weights, groups)
        if worst is None:
            break
        # Quien no se parece al resto de la persona que le tocó es alguien
        # nuevo: por ejemplo, la directora que llega cuando el papá ya no
        # habla ocuparía el lugar del papá. De a una, y se vuelve a repartir.
        groups = [[i for i in group if i != worst] for group in groups] + [[worst]]
    merged = _merge(raw, weights, chunk_of, groups)
    return merged if len(merged) == len(groups) else _settle(raw, weights, by_chunk, merged)


def _join_handoffs(
    chunks: list[Chunk], mappings: list[dict[str, str]], nodes: list[tuple], raw: np.ndarray, weights: np.ndarray,
) -> list[tuple[str, str]]:
    """Junta a quien aparece justo cuando otra persona deja de hablar para siempre, si su voz es la de esa.

    Una persona con otra etiqueta a partir de un momento (Scribe la renombró en
    un tramo o en un pedazo de la cola) queda como dos que nunca hablan a la
    vez: la segunda arranca a los pocos segundos de que la primera termina y la
    primera no vuelve a hablar. Hace falta además que, entre todas las personas
    de la reunión, la voz de la nueva se parezca más a la de esa (sin lo común
    de la reunión, como en `link_voices`). Con dos personas no hay "más
    parecida" que valga: no se toca. Cambia `mappings`; devuelve (quién, con quién).
    """
    joined: list[tuple[str, str]] = []
    while True:
        span: dict[str, list[int]] = {}
        for chunk, mapping in zip(chunks, mappings, strict=True):
            for word in chunk.words:
                person = mapping.get(word.speaker) if word.speaker else None
                if person is None:
                    continue
                seen = span.setdefault(person, [word.start_ms, word.end_ms])
                seen[0] = min(seen[0], word.start_ms)
                seen[1] = max(seen[1], word.end_ms)
        members: dict[str, list[int]] = {}
        for i, (position, label, *_) in enumerate(nodes):
            person = mappings[position].get(label)
            if person in span:
                members.setdefault(person, []).append(i)
        people = list(members)
        if len(people) < 3:
            return joined
        vectors = _speaker_parts(raw, weights, [members[p] for p in people])
        centroids = {p: _centroid(vectors, weights, members[p]) for p in people}
        best = None
        for new in people:
            for old in people:
                gap = span[new][0] - span[old][1]
                if old == new or not -HANDOFF_OVERLAP_MS <= gap <= HANDOFF_MS:
                    continue
                nearest = max((p for p in people if p != new), key=lambda p: float(centroids[new] @ centroids[p]))
                if nearest == old and (best is None or gap < best[0]):
                    best = (gap, old, new)
        if best is None:
            return joined
        _, old, new = best
        for mapping in mappings:
            for label, person in mapping.items():
                if person == new:
                    mapping[label] = old
        joined.append((new, old))


def _nearest_label(words: list[SttWord], label: str, known: dict[str, str]) -> str | None:
    """La persona (ya resuelta) que habló más cerca en el tiempo de `label`."""
    mine = [word for word in words if word.speaker == label]
    best, distance = None, None
    for word in words:
        if word.speaker in known:
            gap = min(max(word.start_ms - own.end_ms, own.start_ms - word.end_ms, 0) for own in mine)
            if distance is None or gap < distance:
                best, distance = known[word.speaker], gap
    return best


def link_voices(chunks: list[Chunk]) -> tuple[list[dict[str, str]], dict[str, np.ndarray]]:
    """Etiqueta de cada tramo → persona de la reunión, y la huella de cada persona.

    ElevenLabs ya separó bien a las personas dentro de cada tramo; lo que falta
    es saber cuál es cuál entre tramos. Con las huellas firmes (4 s o más de
    voz) se arman las personas: se arranca por el tramo donde hay más a la
    vez, cada tramo se asigna entero (algoritmo húngaro: la combinación que
    más se parece en conjunto, nunca dos del mismo tramo a la misma) y se
    repite asignar / recalcular hasta que no cambia. Comparar el tramo
    completo resuelve dos voces parecidas que, de a una, se confunden (27/10:
    la docente y la mamá). Alguien que no se parece a nadie es una persona
    nueva, y al final dos personas que nunca coincidieron en un tramo y tienen
    la misma voz se juntan.

    Las huellas flojas (alguien que en ese tramo dijo dos frases) van con la
    persona a la que más se parecen, y las etiquetas sin huella (una palabra
    suelta, o un invento de ElevenLabs) con quien habló pegado a ellas: no
    crean personas. Hasta el 19/11 cada una era una persona nueva, y en
    producción había reuniones con "Persona 8" de una sola palabra.

    Al final, un relevo (alguien deja de hablar para siempre y otra etiqueta
    arranca en menos de 5 s, con la voz más parecida a la suya) es la misma
    persona: Scribe la renombró en un corte (`_join_handoffs`).
    """
    labels_of = [_order(chunk.words) for chunk in chunks]
    nodes = [
        (position, label, np.asarray(chunk.voices[label]["vector"], dtype=np.float64), float(chunk.voices[label]["ms"]))
        for position, chunk in enumerate(chunks)
        for label in labels_of[position]
        if label in chunk.voices
    ]
    mappings: list[dict[str, str]] = [{} for _ in chunks]
    groups: list[list[int]] = []
    raw = np.zeros((0, voiceprint.DIM))
    weights = np.zeros(0)
    if nodes:
        raw = _unit(np.array([vector for _, _, vector, _ in nodes]))
        weights = np.array([ms for *_, ms in nodes])
        chunk_of = [position for position, *_ in nodes]
        solid = [i for i in range(len(nodes)) if weights[i] >= VOICE_SOLID_MS]
        if not solid:
            # Una reunión de frases sueltas: con lo que hay.
            solid = list(range(len(nodes)))
        groups = _people(raw, weights, chunk_of, solid)
        for person, group in enumerate(groups):
            for i in group:
                mappings[chunk_of[i]][nodes[i][1]] = f"p{person}"
        # Las flojas: a quien más se parecen. Si esa persona ya tiene otra
        # etiqueta en el tramo (ElevenLabs las separó), a la siguiente solo si
        # también se le parece; si no, es un pedazo de alguien que ElevenLabs
        # partió en dos.
        vectors = _speaker_parts(raw, weights, groups)
        centroids = [_centroid(vectors, weights, group) for group in groups]
        below = NEW_CENTERED if len(groups) >= 2 else NEW_ALONE
        loose = sorted((i for i in range(len(nodes)) if i not in set(solid)), key=lambda i: -weights[i])
        for i in loose:
            scores = [float(vectors[i] @ centroid) for centroid in centroids]
            taken = set(mappings[chunk_of[i]].values())
            person = int(np.argmax(scores))
            free = [p for p in range(len(groups)) if f"p{p}" not in taken]
            if f"p{person}" in taken and free:
                other = max(free, key=lambda p: scores[p])
                if scores[other] >= max(below, 0.0):
                    person = other
            mappings[chunk_of[i]][nodes[i][1]] = f"p{person}"
    # Sin huella (ni 0,8 s limpios en el tramo): con quien habló más cerca.
    extra = 0
    for position, labels in enumerate(labels_of):
        known = dict(mappings[position])
        for label in labels:
            if label in mappings[position]:
                continue
            person = _nearest_label(chunks[position].words, label, known) if known else None
            if person is None:
                # Un tramo donde nadie tiene huella: no se adivina.
                person = f"x{extra}"
                extra += 1
            mappings[position][label] = person
    solid_of = {f"p{person}": list(group) for person, group in enumerate(groups)}
    if nodes:
        for new, old in _join_handoffs(chunks, mappings, nodes, raw, weights):
            solid_of.setdefault(old, []).extend(solid_of.pop(new, []))
    # Numeración final en orden de aparición: speaker_0, speaker_1...
    order: dict[str, str] = {}
    for position, labels in enumerate(labels_of):
        for label in labels:
            person = mappings[position][label]
            if person not in order:
                order[person] = f"speaker_{len(order)}"
    final = [{label: order[person] for label, person in mapping.items()} for mapping in mappings]
    # La huella de cada persona para "Mi voz": cruda, como las muestras.
    prints: dict[str, np.ndarray] = {}
    for person, group in solid_of.items():
        if person in order and group:
            prints[order[person]] = _centroid(raw, weights, group).astype(np.float32)
    return final, prints


def _speaker_map(previous: list[SttWord], current: list[SttWord], start: int, end: int) -> dict[str, str]:
    """Respaldo: etiqueta del tramo nuevo → etiqueta global, por las palabras del solapamiento."""
    before: dict[str, list[SttWord]] = {}
    for word in previous:
        if start <= word.start_ms < end and word.speaker:
            before.setdefault(_key(word.text), []).append(word)
    votes: dict[str, Counter] = {}
    for word in current:
        if not (start <= word.start_ms < end) or not word.speaker:
            continue
        candidates = [w for w in before.get(_key(word.text), []) if abs(w.start_ms - word.start_ms) <= MATCH_MS]
        if not candidates or not _key(word.text):
            continue
        twin = min(candidates, key=lambda w: abs(w.start_ms - word.start_ms))
        votes.setdefault(word.speaker, Counter())[twin.speaker] += 1
    mapping = {}
    for raw, counter in votes.items():
        best, count = counter.most_common(1)[0]
        if count >= MIN_VOTES and count >= 0.6 * sum(counter.values()):
            mapping[raw] = best
    return mapping


def _overlap_mappings(chunks: list[Chunk]) -> list[dict[str, str]]:
    mappings: list[dict[str, str]] = []
    previous: list[SttWord] = []
    next_id = 0
    for position, chunk in enumerate(chunks):
        mapping: dict[str, str] = {}
        if position:
            mapping = _speaker_map(previous, chunk.words, chunk.start_ms, chunks[position - 1].end_ms)
        for word in chunk.words:
            if word.speaker and word.speaker not in mapping:
                mapping[word.speaker] = f"speaker_{next_id}"
                next_id += 1
        previous = [replace(word, speaker=mapping.get(word.speaker) if word.speaker else None) for word in chunk.words]
        mappings.append(mapping)
    return mappings


def relabel(chunks: list[Chunk], mappings: list[dict[str, str]]) -> list[SttWord]:
    """Las palabras de toda la reunión con la persona de la reunión (y sin repetir el solapamiento, si hay)."""
    words: list[SttWord] = []
    for position, (chunk, mapping) in enumerate(zip(chunks, mappings, strict=True)):
        relabeled = [replace(word, speaker=mapping.get(word.speaker) if word.speaker else None) for word in chunk.words]
        if position:
            # Del solapamiento (si hay), la primera mitad del tramo anterior y la segunda del nuevo.
            cut = (chunk.start_ms + chunks[position - 1].end_ms) // 2
            words = [w for w in words if w.start_ms < cut] + [w for w in relabeled if w.start_ms >= cut]
        else:
            words = relabeled
    return words


def stitch_words(chunks: list[Chunk], mode: str = "voice") -> tuple[list[SttWord], dict[str, np.ndarray]]:
    """Las palabras de toda la reunión, con una sola numeración de personas, y la huella de cada una.

    Las huellas (solo en el modo por voz) las usa "Mi voz" para sugerir
    nombres sin volver a calcularlas al finalizar.
    """
    if mode == "voice":
        mappings, prints = link_voices(chunks)
        return relabel(chunks, mappings), prints
    return relabel(chunks, _overlap_mappings(chunks)), {}


def similar_voices(chunks: list[Chunk], mappings: list[dict[str, str]]) -> list[tuple[str, str, float]]:
    """Pares de personas de la reunión con la voz parecida, del más parecido al menos.

    Son las que la voz puede confundir entre tramos: la docente y la mamá del
    27/10. Se comparan sin lo común de las personas de la reunión (como en
    `link_voices`); si son solo dos, sin lo común del modelo.
    """
    nodes = [
        (mappings[position][label], np.asarray(chunk.voices[label]["vector"], dtype=np.float64),
         float(chunk.voices[label]["ms"]))
        for position, chunk in enumerate(chunks)
        for label in chunk.voices
        if label in mappings[position] and chunk.voices[label]["ms"] >= VOICE_SOLID_MS
    ]
    names = sorted({person for person, _, _ in nodes})
    if len(names) < 2:
        return []
    raw = _unit(np.array([vector for _, vector, _ in nodes]))
    weights = np.array([ms for *_, ms in nodes])
    groups = [[i for i, (person, _, _) in enumerate(nodes) if person == name] for name in names]
    alone = len(names) == 2
    vectors = _speaker_parts(raw, weights, groups[:1] if alone else groups)
    centroids = [_centroid(vectors, weights, group) for group in groups]
    pairs = []
    for i, a in enumerate(names):
        for j in range(i + 1, len(names)):
            score = float(centroids[i] @ centroids[j])
            if score >= (SIMILAR_ALONE if alone else SIMILAR_CENTERED):
                pairs.append((a, names[j], score))
    return sorted(pairs, key=lambda pair: -pair[2])


def stitch_segments(chunks: list[Chunk]) -> list[SttSegment]:
    """Las frases de toda la reunión (sin personas), sin repetir el solapamiento."""
    segments: list[SttSegment] = []
    for position, chunk in enumerate(chunks):
        if position:
            cut = (chunk.start_ms + chunks[position - 1].end_ms) // 2
            segments = [s for s in segments if s.start_ms < cut] + [s for s in chunk.segments if s.start_ms >= cut]
        else:
            segments = list(chunk.segments)
    return segments


def entities(chunks: list[Chunk]) -> list[SttEntity]:
    seen, out = set(), []
    for chunk in chunks:
        for entity in chunk.entities:
            key = (entity.text, entity.entity_type)
            if key not in seen:
                seen.add(key)
                out.append(entity)
    return out
