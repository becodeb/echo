"""¿Sirve que "Mi voz" aprenda de las reuniones? (services/voice_learning.py)

Con una reunión ya separada (su audio y sus turnos), sin pagar nada:
- la reunión se parte en `PIECES` pedazos, y cada pedazo hace de "una reunión";
- la muestra de "Mi voz" de cada persona son 12 s de su turno más largo de un
  pedazo (como la que se graba), limpia o pasada por un filtro que la deja
  como grabada con otro micrófono o lejos;
- el perfil aprende de los primeros `LEARN` pedazos, como en producción
  (`voice_learning.profile`: la muestra pesa SAMPLE_WEIGHT reuniones);
- y se mide, en los pedazos de los que NO aprendió, el parecido de la persona
  con su perfil ("propia") y el de la otra persona con ese perfil ("ajena"),
  antes y después. También qué pasa si aprende una vez de la persona equivocada.

Es la misma sala y el mismo día: mide que aprender acerca el perfil a cómo
suena la persona en una reunión, no que sirva entre salas distintas.

Uso (en apps/api, con el modelo en models/ y ffmpeg en el PATH):
    python bench/voice_learning_bench.py audio.pcm turnos.txt
`audio.pcm`: PCM16 mono 16 kHz. `turnos.txt`: `persona|inicio_ms|fin_ms` por línea.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from echo_api.services import voice_learning, voiceprint  # noqa: E402

PIECES = 6
LEARN = 3
SAMPLE_MS = 12000
FILTERS = {
    "limpia": None,
    "otro micrófono": "highpass=f=300,lowpass=f=3000",
    "lejos": "highpass=f=200,lowpass=f=2500,aecho=0.8:0.9:40|90|170:0.6|0.4|0.3,volume=0.25",
}


def _filtered(samples: np.ndarray, audio_filter: str | None) -> np.ndarray:
    if audio_filter is None:
        return samples
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "-", "-af", audio_filter,
         "-f", "s16le", "-ar", "16000", "-ac", "1", "-"],
        input=samples.tobytes(), capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.int16)


def _turns(path: Path) -> list[tuple[str, int, int]]:
    turns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[1].isdigit():
            turns.append((parts[0], int(parts[1]), int(parts[2])))
    return turns


def main(audio: Path, turns_file: Path) -> None:
    pcm = np.frombuffer(audio.read_bytes(), dtype=np.int16)
    turns = _turns(turns_file)
    total = len(pcm) * 1000 // voiceprint.SAMPLE_RATE
    people = sorted({who for who, _, _ in turns})
    meetings: list[dict[str, np.ndarray]] = []
    longest: list[dict[str, tuple[int, int]]] = []
    for piece in range(PIECES):
        start, end = total * piece // PIECES, total * (piece + 1) // PIECES
        inside = [(who, s, e) for who, s, e in turns if s >= start and e <= end]
        meetings.append(voiceprint.people_prints(pcm, inside))
        clean = voiceprint.clean_turns(inside)
        longest.append({
            who: max(((s, e) for w, s, e in clean if w == who), key=lambda span: span[1] - span[0], default=(0, 0))
            for who in people
        })

    def parts(piece: int) -> dict[str, np.ndarray]:
        names = list(meetings[piece])
        return dict(zip(names, voiceprint.people_parts([meetings[piece][name] for name in names]), strict=True))

    def measure(who: str, embedding: np.ndarray) -> tuple[list[float], list[float]]:
        own, other = [], []
        for piece in range(LEARN, PIECES):
            for name, part in parts(piece).items():
                (own if name == who else other).append(voice_learning.similarity(part, embedding))
        return own, other

    def show(tag: str, who: str, embedding: np.ndarray) -> None:
        own, other = measure(who, embedding)
        print(f"    {tag:34s} propia {' '.join(f'{x:5.2f}' for x in own)}   ajena máx {max(other):5.2f}")

    print(f"{audio.name}: {total // 60000} min, {len(people)} personas, {PIECES} pedazos; aprende de los primeros {LEARN}")
    print(f"muestra pesa {voice_learning.SAMPLE_WEIGHT:g} reuniones; a mano desde {voice_learning.MANUAL_FLOOR:g}; "
          f"por la voz sola desde {voice_learning.LEARN_SCORE:g} con margen {voice_learning.LEARN_MARGIN:g}")
    for who in people:
        rival = next(name for name in people if name != who)
        start, end = longest[0][who]
        spoken = pcm[start * 16:min(end, start + SAMPLE_MS) * 16]
        for label, audio_filter in FILTERS.items():
            sample = voiceprint.embed(_filtered(spoken, audio_filter))
            if sample is None:
                continue
            print(f"  {who}, muestra {label}:")
            show("antes (solo la muestra)", who, sample)
            learned: list[np.ndarray] = []
            by_voice = 0
            for piece in range(LEARN):
                part = parts(piece).get(who)
                if part is None:
                    continue
                # ¿La habría aprendido sola, sin que nadie confirme?
                current = voice_learning.profile(sample, learned)
                score = voice_learning.similarity(part, current)
                by_voice += score >= voice_learning.LEARN_SCORE and 2 * score >= voice_learning.LEARN_MARGIN
                if score >= voice_learning.MANUAL_FLOOR:
                    learned.append(part)
                show(f"después de {len(learned)} reunión(es)", who, voice_learning.profile(sample, learned))
            print(f"    (de esas {LEARN}, por la voz sola habría aprendido de {by_voice}; el resto necesita que alguien confirme)")
            wrong = parts(0).get(rival)
            if wrong is not None:
                show("ERROR: 1 de la otra persona", who, voice_learning.profile(sample, [wrong]))
                show("ERROR + las propias", who, voice_learning.profile(sample, [wrong, *learned]))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
