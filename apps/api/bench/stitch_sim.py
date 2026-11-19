"""Unión de tramos por la voz, simulada sobre reuniones ya separadas (sin pagar ElevenLabs).

Una reunión ya transcripta tiene a cada persona con una sola etiqueta. Con su audio:
- se corta en tramos como en producción (en silencio, cada 5 o 2 minutos),
- en cada tramo las personas se renumeran al azar (lo que hace ElevenLabs),
- se saca la huella de cada una y se unen con `final_chunks.link_voices`,
- y se compara con la etiqueta real de cada turno.

No reemplaza una pasada real por tramos (ahí ElevenLabs además puede separar
distinto dentro de un tramo), pero prueba la unión, que es lo que fallaba, con
cualquier cantidad de cortes y sin costo: solo CPU.

Una reunión sola prueba una sola composición (el 18/11: dos personas que
hablan parejo todo el tiempo, y ahí la unión andaba bien). Lo que fallaba en
producción eran las otras, así que de la misma grabación se arman:
- `cut`: la reunión sin algunos turnos (alguien que habla solo, alguien que
  aparece cinco minutos, dos que se turnan). Se recorta el audio, no se
  silencia: un turno "limpio" con la voz de otro adentro no prueba nada.
- `more_voices`: 3 o 4 personas, pasando bloques de una persona a otra voz
  (el mismo audio más lento o más rápido: cambian el tono y los formantes;
  para el modelo, una queda bien distinta y la otra parecida a la original).
- `ghosts`: etiquetas inventadas de una o dos frases cortas, como las que
  devuelve ElevenLabs.

Uso (en apps/api, con el modelo en models/):
    python bench/stitch_sim.py audio.pcm turnos.txt
`audio.pcm`: PCM16 mono 16 kHz. `turnos.txt`: una línea por turno,
`persona|inicio_ms|fin_ms` (de la base: speakers.label y transcript_segments).

`simulate`-`evaluate` son puros; el script de producción les pasa los turnos
de la base y el audio guardado.
"""
from __future__ import annotations

import itertools
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from echo_api.services import final_chunks as fc  # noqa: E402
from echo_api.services import voiceprint  # noqa: E402
from echo_api.services.stt.base import SttWord  # noqa: E402

Turn = tuple[str, int, int]


def cuts_for(pcm: bytes, total_ms: int, size: int) -> list[int]:
    cuts: list[int] = []
    while True:
        start = cuts[-1] if cuts else 0
        if total_ms - start <= size + min(fc.TAIL_SLACK_MS, size // 5):
            return cuts
        target = start + size
        search = target - min(fc.CUT_SEARCH_MS, size // 10)
        cuts.append(fc.quiet_point(pcm[search * 32:target * 32], search))


def build_chunks(pcm: bytes, turns: list[Turn], size: int, seed: int, cache: dict) -> tuple[list[fc.Chunk], list[dict[str, str]]]:
    """Tramos con las personas renumeradas al azar; y, por tramo, etiqueta → persona real."""
    total_ms = len(pcm) // 32
    cuts = cuts_for(pcm, total_ms, size)
    spans = fc.spans({"mode": "voice", "cuts": cuts}, total_ms)
    rng = random.Random(seed)
    chunks, truth = [], []
    for index, (start, end) in enumerate(spans):
        mine = [(who, s, min(e, end)) for who, s, e in turns if start <= s < end]
        people = list(dict.fromkeys(who for who, _, _ in mine))
        labels = [f"speaker_{n}" for n in range(len(people))]
        rng.shuffle(labels)
        relabel = dict(zip(people, labels, strict=True))
        # "x.": cada turno termina una frase, así dos turnos de la misma
        # persona separados por una pausa larga no se juntan en uno (con lo
        # que haya en el medio).
        words = [SttWord("x.", s, e, relabel[who]) for who, s, e in mine]
        key = (start, end, tuple((who, s, e) for who, s, e in mine))
        if key not in cache:
            relative = [SttWord("x.", s - start, e - start, who) for who, s, e in mine]
            by_person = fc.chunk_voices(pcm[start * 32:end * 32], relative)
            cache[key] = by_person
        voices = {relabel[who]: data for who, data in cache[key].items()}
        chunks.append(fc.Chunk(index, start, end, "elevenlabs", "es", words, [], [], voices))
        truth.append({label: who for who, label in relabel.items()})
    return chunks, truth


def evaluate(chunks: list[fc.Chunk], truth: list[dict[str, str]], link=None) -> dict:
    """`link`: otra `link_voices` para comparar (por ejemplo, la de antes de un cambio)."""
    mappings, _ = (link or fc.link_voices)(chunks)
    time: dict[tuple[str, str], int] = {}
    for chunk, mapping, real in zip(chunks, mappings, truth, strict=True):
        for word in chunk.words:
            key = (real[word.speaker], mapping[word.speaker])
            time[key] = time.get(key, 0) + (word.end_ms - word.start_ms)
    refs = sorted({r for r, _ in time})
    outs = sorted({o for _, o in time})
    total = sum(time.values()) or 1
    rows, cols = (refs, outs) if len(refs) <= len(outs) else (outs, refs)
    cost = [[-time.get((r, c) if rows is refs else (c, r), 0) for c in cols] for r in rows]
    best = -sum(cost[i][j] for i, j in enumerate(voiceprint._hungarian(cost))) if rows else 0
    mixes = 0
    for o in outs:
        own = sum(time.get((r, o), 0) for r in refs)
        if sum(1 for r in refs if time.get((r, o), 0) >= max(3000, 0.1 * own)) > 1:
            mixes += 1
    real_people = [r for r in refs if sum(time.get((r, o), 0) for o in outs) >= 5000]
    # Personas de más: cuántas etiquetas finales con al menos 5 s, de más sobre las reales.
    found = [o for o in outs if sum(time.get((r, o), 0) for r in refs) >= 5000]
    return {
        "reales": len(real_people), "personas": len(found), "todas": len(outs),
        "exactitud": round(best / total, 4), "mezclas": mixes,
    }


# ── Otras composiciones de la misma grabación ────────────────────


def cut(audio: np.ndarray, turns: list[Turn], keep) -> tuple[np.ndarray, list[Turn]]:
    """La grabación sin los turnos que no cumplen `keep` (se recorta el audio y se corren los tiempos)."""
    gone: list[list[int]] = []
    for start, end in sorted((s, e) for who, s, e in turns if not keep((who, s, e))):
        if gone and start <= gone[-1][1]:
            gone[-1][1] = max(gone[-1][1], end)
        else:
            gone.append([start, end])

    def moved(ms: int) -> int:
        return ms - sum(min(end, ms) - start for start, end in gone if start < ms)

    pieces, last = [], 0
    for start, end in gone:
        pieces.append(audio[last * 16:start * 16])
        last = end
    pieces.append(audio[last * 16:])
    # Un turno que se pisa con uno que se va tiene la voz del otro: tampoco queda.
    out = [
        (who, moved(s), moved(e)) for who, s, e in turns
        if keep((who, s, e)) and not any(start < e and s < end for start, end in gone)
    ]
    return np.concatenate(pieces), [turn for turn in out if turn[2] - turn[1] >= 200]


def _resample(samples: np.ndarray, rate: float) -> np.ndarray:
    """El mismo audio más rápido (>1) o más lento: otra voz. Mismo largo (se repite o se corta)."""
    stretched = np.interp(np.arange(0, len(samples), rate), np.arange(len(samples)), samples.astype(np.float32))
    return np.resize(stretched, len(samples)).astype(np.int16) if len(stretched) else samples


def more_voices(
    audio: np.ndarray, turns: list[Turn], share: dict[str, float], seed: int,
    block_ms: int = 45_000, rates: tuple[float, ...] = (0.75, 1.4),
) -> tuple[np.ndarray, list[Turn]]:
    """Bloques de cada persona pasan a ser de otra voz (`persona` + "b"), con la probabilidad `share[persona]`."""
    rng = random.Random(seed)
    people = list(dict.fromkeys(who for who, _, _ in turns))
    out_audio, out_turns, choice = audio.copy(), [], {}
    for who, start, end in turns:
        key = (who, start // block_ms)
        if key not in choice:
            choice[key] = rng.random() < share.get(who, 0.0)
        if choice[key]:
            rate = rates[people.index(who) % len(rates)]
            out_audio[start * 16:end * 16] = _resample(audio[start * 16:end * 16], rate)
            out_turns.append((who + "b", start, end))
        else:
            out_turns.append((who, start, end))
    return out_audio, out_turns


def ghosts(chunks: list[fc.Chunk], truth: list[dict[str, str]], seed: int) -> tuple[list[fc.Chunk], list[dict[str, str]]]:
    """En la mitad de los tramos, uno o dos turnos cortos pasan a una etiqueta inventada (sin huella)."""
    rng = random.Random(seed)
    out_chunks, out_truth = [], []
    for chunk, real in zip(chunks, truth, strict=True):
        words, real = list(chunk.words), dict(real)
        short = [i for i, word in enumerate(words) if word.end_ms - word.start_ms < 1500]
        if rng.random() < 0.5 and len(words) > 4:
            for n, i in enumerate(rng.sample(short, min(len(short), rng.choice((1, 1, 2))))):
                label = f"ghost_{n}"
                real[label] = real[words[i].speaker]
                words[i] = SttWord(words[i].text, words[i].start_ms, words[i].end_ms, label)
        out_chunks.append(fc.Chunk(chunk.index, chunk.start_ms, chunk.end_ms, chunk.provider, chunk.language, words, [], [], chunk.voices))
        out_truth.append(real)
    return out_chunks, out_truth


def cases(audio: np.ndarray, turns: list[Turn]):
    """(nombre, audio, turnos) de cada composición. Las dos personas que más hablan son A y B."""
    spoken: dict[str, int] = {}
    for who, start, end in turns:
        spoken[who] = spoken.get(who, 0) + end - start
    a, b = sorted(spoken, key=spoken.get, reverse=True)[:2]
    yield "completa", audio, turns
    yield "solo A", *cut(audio, turns, lambda t: t[0] == a)
    yield "solo B", *cut(audio, turns, lambda t: t[0] == b)
    yield "B solo 10 minutos", *cut(audio, turns, lambda t: t[0] != b or 400_000 <= t[1] < 1_000_000)
    yield "A solo al principio", *cut(audio, turns, lambda t: t[0] != a or t[1] < 500_000)
    yield "B va y viene", *cut(audio, turns, lambda t: t[0] != b or (t[1] // 400_000) % 2 == 0)
    yield "A y B se turnan", *cut(audio, turns, lambda t: (t[1] // 400_000) % 2 == (0 if t[0] == a else 1))
    yield "B solo frases cortas", *cut(audio, turns, lambda t: t[0] != b or t[2] - t[1] < 2500)
    four = more_voices(audio, turns, {a: 0.4, b: 0.4}, 3)
    yield "4 voces", *four
    yield "3 voces", *more_voices(audio, turns, {b: 0.5}, 5)
    yield "3 voces (otra)", *more_voices(audio, turns, {a: 0.3}, 7)
    yield "4 voces, dos hablan poco", *more_voices(audio, turns, {a: 0.15, b: 0.15}, 11)
    yield "4 voces, cambian seguido", *more_voices(audio, turns, {a: 0.5, b: 0.5}, 13, block_ms=20_000)
    quick = more_voices(audio, turns, {a: 0.5, b: 0.5}, 13, block_ms=20_000)
    yield "4 voces sin B", *cut(*quick, lambda t: t[0] != b)
    yield "4 voces, A solo al principio", *cut(*quick, lambda t: t[0] != a or t[1] < 400_000)


def main(audio_path: str, turns_path: str) -> None:
    audio = np.frombuffer(Path(audio_path).read_bytes(), dtype=np.int16).copy()
    turns = []
    for line in Path(turns_path).read_text(encoding="utf-8").splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[1].isdigit():
            turns.append((parts[0], int(parts[1]), int(parts[2])))
    wrong = extra = count = 0
    accuracy = 0.0
    for size in (300_000, 120_000):
        print(f"== tramos de {size // 1000} s: reales -> personas con 5 s o más (todas), % del tiempo bien, mezclas")
        for name, case_audio, case_turns in cases(audio, turns):
            chunks, truth = build_chunks(case_audio.tobytes(), case_turns, size, 1, {})
            for with_ghosts in (False, True):
                result = evaluate(*(ghosts(chunks, truth, 1) if with_ghosts else (chunks, truth)))
                print(f"  {name + (' + inventadas' if with_ghosts else ''):42s} {result['reales']} -> {result['personas']} "
                      f"({result['todas']})  {100 * result['exactitud']:5.1f} %  {result['mezclas']}")
                wrong += abs(result["personas"] - result["reales"])
                extra += result["todas"] - result["reales"]
                accuracy += result["exactitud"]
                count += 1
    print(f"{count} casos: personas de más o de menos {wrong}, etiquetas de más {extra}, tiempo bien {100 * accuracy / count:.1f} %")


GRID = {
    "NEW_CENTERED": (-0.2, -0.1, 0.0, 0.1),
    "MERGE_CENTERED": (0.2, 0.3, 0.4, 0.5, 0.6),
    "NEW_ALONE": (0.6, 0.7, 0.8),
    "MERGE_ALONE": (0.8, 0.85, 0.9),
}


def grid(cases: list[tuple[str, list[fc.Chunk], list[dict[str, str]]]]) -> list[tuple]:
    """Umbrales ordenados por (mezclas, personas de más o de menos, -exactitud)."""
    saved = {k: getattr(fc, k) for k in GRID}
    results = []
    try:
        for values in itertools.product(*GRID.values()):
            params = dict(zip(GRID, values, strict=True))
            for k, v in params.items():
                setattr(fc, k, v)
            scores = [evaluate(chunks, truth) for _, chunks, truth in cases]
            mixes = sum(s["mezclas"] for s in scores)
            wrong_count = sum(abs(s["personas"] - s["reales"]) for s in scores)
            accuracy = min(s["exactitud"] for s in scores)
            mean = sum(s["exactitud"] for s in scores) / len(scores)
            results.append(((mixes, wrong_count, -accuracy, -mean), params))
    finally:
        for k, v in saved.items():
            setattr(fc, k, v)
    results.sort(key=lambda item: item[0])
    return results


if __name__ == "__main__":
    main(*sys.argv[1:3])
