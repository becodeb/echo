"""La cola al tocar "Finalizar" (services/final_chunks/): en pedazos, con las personas del tramo anterior.

Y el primer tramo adelantado, que crece hasta los 5 minutos. Sin ElevenLabs
ni el modelo de voz: un Scribe de mentira que numera a las personas a su
manera en cada pedido, como el de verdad.
"""
import asyncio
import time
import uuid

import numpy as np

from echo_api.services import final_chunks as fc
from echo_api.config import get_settings
from echo_api.services import voiceprint
from echo_api.services.final_chunks import cache as fc_cache, common as fc_common, transcription as fc_transcription
from echo_api.services.final_chunks import Chunk, stitch_words
from echo_api.services.stt.base import SttResult, SttWord

TONES = {"ana": 1000, "beto": 2000, "caro": 3000}
LABELS = {"ana": "speaker_1", "beto": "speaker_2", "caro": "speaker_3"}


class _FakeScribe:
    """`who(ms)`: quién habla en ese momento de la reunión (None = nadie).

    Las muestras de adelante las reconoce por el audio: en el PCM de prueba
    cada persona "suena" a un valor constante distinto.
    """

    def __init__(self, who):
        self.who = who
        self.files: list[str] = []

    async def transcribe_file(self, data, filename, language, vocabulary=None):
        self.files.append(filename)
        kind, first, start, end = filename.rsplit(".", 1)[0].split("-")
        start, end = int(start), int(end)
        prefix_ms = int(first) if kind == "cola" else 0
        labels: dict[str, str] = {}

        def label(person: str) -> str:
            # Al revés que en el tramo anterior, para que haga falta la muestra.
            return labels.setdefault(person, f"speaker_{9 - len(labels)}")

        words = []
        if kind == "cola":
            samples = np.frombuffer(data, dtype=np.int16)
            people = {tone: person for person, tone in TONES.items()}
            for at in range(0, prefix_ms, 500):
                tone = int(samples[at * 16 + 800])
                if tone in people:
                    words.append(SttWord("muestra", at, at + 400, label(people[tone])))
        for at in range(-(-start // 1000) * 1000, end, 1000):
            person = self.who(at)
            if person:
                begin = prefix_ms + at - start
                words.append(SttWord(f"{person}{at // 1000}", begin, begin + 800, label(person)))
        return SttResult(words=words)


def _setup(tmp_path, monkeypatch, seconds: int, who) -> tuple:
    """PCM donde cada persona es un valor constante, y lo necesario para no usar ffmpeg ni el modelo de voz."""
    monkeypatch.setattr(get_settings(), "recordings_dir", str(tmp_path / "recordings"))
    monkeypatch.setattr(voiceprint, "available", lambda: True)
    audio = np.zeros(16 * 1000 * seconds, dtype=np.int16)
    for at in range(0, seconds * 1000, 1000):
        person = who(at)
        if person:
            audio[at * 16:(at + 800) * 16] = TONES[person]
    path = tmp_path / "audio.pcm"
    path.write_bytes(audio.tobytes())

    def fake_voices(pcm, words, limit_ms=fc.VOICE_MS):
        # La "huella" es el tono de la persona: una dirección distinta por cada una.
        samples = np.frombuffer(pcm, dtype=np.int16)
        out = {}
        for word in words:
            vector = np.zeros(256)
            vector[int(samples[word.start_ms * 16 + 80]) % 256] = 1.0
            out.setdefault(word.speaker, {"vector": list(vector), "ms": 3000})
        return out

    async def no_mp3(pcm):
        return pcm

    monkeypatch.setattr(fc_transcription, "chunk_voices", fake_voices)
    monkeypatch.setattr(fc_transcription, "_mp3", no_mp3)
    return path, _FakeScribe(who)


def _two(at: int) -> str | None:
    return "ana" if (at // 10_000) % 2 == 0 else "beto"


def _previous(who, end: int) -> Chunk:
    """El tramo anterior, como lo deja el en vivo: ana = speaker_1, beto = speaker_2..."""
    words = [SttWord(f"{who(at)}{at // 1000}", at, at + 800, LABELS[who(at)]) for at in range(0, end, 1000) if who(at)]
    voices = {}
    for word in words:
        vector = np.zeros(256)
        vector[TONES[word.text.rstrip("0123456789")] % 256] = 1.0
        voices.setdefault(word.speaker, {"vector": list(vector), "ms": 15000})
    return Chunk(0, 0, end, "elevenlabs", "es", words, [], [], voices)


def _people(chunk: Chunk) -> dict[str, set[str]]:
    """Etiqueta del tramo → quiénes (de verdad) quedaron con esa etiqueta."""
    out: dict[str, set[str]] = {}
    for word in chunk.words:
        out.setdefault(word.speaker, set()).add(word.text.rstrip("0123456789"))
    return out


def _saved(meeting, chunk: Chunk, cuts: list[int]) -> None:
    fc_cache._save(meeting, chunk)
    fc_common._save_plan(meeting, {"version": fc.CACHE_VERSION, "mode": "voice", "cuts": cuts})


def test_la_cola_se_parte_en_pedazos_parejos_sin_perder_ni_repetir_audio(tmp_path):
    audio = (np.random.default_rng(3).normal(size=16000 * 400) * 3000).astype(np.int16)
    audio[16000 * 230:16000 * 231] = 0  # a 5 s de donde caería el segundo corte (225 s)
    path = tmp_path / "audio.pcm"
    path.write_bytes(audio.tobytes())
    pieces = fc.piece_spans(path, 60_000, 390_000)  # 5 min 30 s: cuatro pedazos
    assert len(pieces) == 4
    assert pieces[0][0] == 60_000 and pieces[-1][1] == 390_000
    assert all(a[1] == b[0] for a, b in zip(pieces, pieces[1:], strict=False))
    assert all(end - start <= fc.PIECE_MS + fc.PIECE_SEARCH_MS for start, end in pieces)
    assert 230_000 <= pieces[2][0] <= 231_000  # corta en el silencio
    # Una cola corta va en un solo pedido.
    assert fc.piece_spans(path, 300_000, 380_000) == [(300_000, 380_000)]


def test_la_cola_sale_con_las_personas_del_tramo_anterior_aunque_scribe_las_numere_distinto(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 560, _two)
    previous = _previous(_two, 300_000)
    samples = fc.anchors(path, previous)
    assert [label for label, _ in samples] == ["speaker_1", "speaker_2"]
    assert all(len(audio) // fc.BYTES_PER_MS <= fc.ANCHOR_MS + 200 for _, audio in samples)

    fused = asyncio.run(fc.split_tail(path, previous, (300_000, 560_000), samples, scribe, "es", []))
    # Tres pedidos a la vez, en PCM y con las muestras adelante.
    assert len(scribe.files) == 3 and all(name.startswith("cola-") and name.endswith(".pcm") for name in scribe.files)
    # Un solo tramo (el anterior + la cola) con las mismas dos personas y los tiempos de la reunión.
    assert (fused.start_ms, fused.end_ms) == (0, 560_000)
    assert _people(fused) == {"speaker_1": {"ana"}, "speaker_2": {"beto"}}
    assert [w.start_ms for w in fused.words if w.text == "beto555"] == [555_000]
    assert len(fused.words) == 560 and not any(w.text == "muestra" for w in fused.words)
    assert fused.voices == previous.voices  # sin calcular huellas con la familia esperando


def test_alguien_que_llega_en_la_cola_es_una_sola_persona_nueva(tmp_path, monkeypatch):
    def who(at: int) -> str | None:
        if at >= 300_000 and (at // 10_000) % 3 == 2:
            return "caro"  # no habló en el tramo anterior: no hay muestra de ella
        return _two(at)

    path, scribe = _setup(tmp_path, monkeypatch, 560, who)
    previous = _previous(who, 300_000)
    fused = asyncio.run(fc.split_tail(path, previous, (300_000, 560_000), fc.anchors(path, previous), scribe, "es", []))
    assert _people(fused) == {"speaker_1": {"ana"}, "speaker_2": {"beto"}, "cola_1": {"caro"}}
    # Con su huella, para unirla con el resto de la reunión (`link_voices`).
    assert set(fused.voices) == {"speaker_1", "speaker_2", "cola_1"}


def test_quien_dijo_dos_palabras_en_el_tramo_anterior_no_queda_como_otra_persona(tmp_path, monkeypatch):
    def who(at: int) -> str | None:
        if at < 70_000:
            return "beto" if at == 63_000 else "ana"  # beto: apenas "claro"
        return _two(at)

    path, scribe = _setup(tmp_path, monkeypatch, 240, who)
    previous = _previous(who, 70_000)
    samples = fc.anchors(path, previous)
    assert [label for label, _ in samples] == ["speaker_1"]  # de beto no hay 1,5 s seguidos
    fused = asyncio.run(fc.split_tail(path, previous, (70_000, 240_000), samples, scribe, "es", []))
    assert _people(fused) == {"speaker_1": {"ana"}, "cola_1": {"beto"}}


def test_al_finalizar_solo_se_pide_la_cola_y_en_pedazos(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 560, _two)
    meeting = uuid.uuid4()
    _saved(meeting, _previous(_two, 300_000), [300_000])
    chunks, mode = asyncio.run(fc.all_chunks(meeting, path, 560_000, "elevenlabs", scribe, "es", []))
    assert mode == "voice" and len(chunks) == 1
    assert (chunks[0].start_ms, chunks[0].end_ms) == (0, 560_000)
    assert len(scribe.files) == 3 and not any(name.startswith("tramo-") for name in scribe.files)
    # Lo que une a las personas después no cambia: un tramo con sus etiquetas y sus huellas.
    words, _ = stitch_words(chunks, mode)
    assert len({w.speaker for w in words}) == 2 and len(words) == 560


def test_si_la_cola_en_pedazos_falla_va_entera_como_antes(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 560, _two)
    meeting = uuid.uuid4()
    _saved(meeting, _previous(_two, 300_000), [300_000])

    async def broken(*args, **kwargs):
        raise RuntimeError("ElevenLabs no quiso el PCM")

    monkeypatch.setattr(fc_transcription, "split_tail", broken)
    chunks, _ = asyncio.run(fc.all_chunks(meeting, path, 560_000, "elevenlabs", scribe, "es", []))
    assert [(c.start_ms, c.end_ms) for c in chunks] == [(0, 300_000), (300_000, 560_000)]
    assert scribe.files == ["tramo-1-300000-560000.mp3"]


def test_una_reunion_corta_sin_tramos_va_de_una_y_una_mas_larga_en_dos_tiempos(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 240, _two)
    chunks, _ = asyncio.run(fc.all_chunks(uuid.uuid4(), path, 100_000, "elevenlabs", scribe, "es", []))
    assert scribe.files == ["tramo-0-0-100000.mp3"] and len(chunks) == 1
    # 4 minutos sin nada hecho (el en vivo no llegó): el primer pedazo solo y el resto con sus personas.
    scribe.files.clear()
    chunks, _ = asyncio.run(fc.all_chunks(uuid.uuid4(), path, 240_000, "elevenlabs", scribe, "es", []))
    assert len(chunks) == 1 and (chunks[0].start_ms, chunks[0].end_ms) == (0, 240_000)
    assert scribe.files[0].startswith("tramo-0-0-") and len(scribe.files) == 3
    assert all(name.startswith("cola-") for name in scribe.files[1:])
    assert len(_people(chunks[0])) == 2 and len(chunks[0].words) == 240


def test_una_importada_o_con_creditos_va_en_tramos_de_cinco_minutos_como_siempre(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 1500, _two)
    chunks, _ = asyncio.run(fc.all_chunks(uuid.uuid4(), path, 1_500_000, "elevenlabs", scribe, "es", []))
    assert len(chunks) == 5 and all(name.startswith("tramo-") for name in scribe.files)


def test_el_primer_tramo_se_adelanta_y_despues_crece_hasta_los_cinco_minutos(tmp_path, monkeypatch):
    path, scribe = _setup(tmp_path, monkeypatch, 400, _two)
    meeting = uuid.uuid4()
    # Antes de los 75 s no hay nada que cortar; después, un primer tramo provisorio.
    assert fc.extend_plan(meeting, path, 60_000, final=False, early=True)["cuts"] == []
    plan = fc.extend_plan(meeting, path, 80_000, final=False, early=True)
    [early_cut] = plan["cuts"]
    assert plan["early"] and fc.EARLY_MS - fc.EARLY_SEARCH_MS <= early_cut <= fc.EARLY_MS
    # Sin personas (Groq) no se adelanta nada.
    assert fc.extend_plan(uuid.uuid4(), path, 80_000, final=False)["cuts"] == []

    asyncio.run(fc.transcribe(meeting, path, 0, (0, early_cut), "elevenlabs", scribe, "es", [], True))
    # A los 5 minutos se decide hasta dónde crece; el corte provisorio sigue hasta que crezca.
    plan = fc.extend_plan(meeting, path, 310_000, final=False, early=True)
    assert plan["cuts"] == [early_cut] and 270_000 <= plan["grow_to"] <= 300_000
    scribe.files.clear()
    asyncio.run(fc.grow_first(meeting, path, scribe, "es", []))
    plan = fc.load_plan(meeting)
    [grown] = plan["cuts"]
    assert "early" not in plan and "grow_to" not in plan and grown >= 270_000
    # Un solo pedido, con muestras y sin volver a mandar los primeros 75 s.
    [name] = scribe.files
    assert name.startswith("cola-") and name.endswith(f"-{early_cut}-{grown}.mp3")
    chunk = fc.cached(meeting, 0, 0, grown, "elevenlabs", "es")
    assert chunk is not None and _people(chunk) == {"speaker_9": {"ana"}, "speaker_8": {"beto"}}
    assert set(chunk.voices) == {"speaker_9", "speaker_8"}
    # Y sigue como siempre: el próximo corte, 5 minutos después.
    assert fc.extend_plan(meeting, path, 400_000, final=False, early=True)["cuts"] == [grown]


def test_si_en_el_tramo_adelantado_alguien_casi_no_hablo_el_primer_tramo_se_hace_entero(tmp_path, monkeypatch):
    def who(at: int) -> str | None:
        if at < 75_000:
            return "beto" if at == 43_000 else "ana"
        return _two(at)

    path, scribe = _setup(tmp_path, monkeypatch, 320, who)
    meeting = uuid.uuid4()
    [early_cut] = fc.extend_plan(meeting, path, 80_000, final=False, early=True)["cuts"]
    asyncio.run(fc.transcribe(meeting, path, 0, (0, early_cut), "elevenlabs", scribe, "es", [], True))
    grow_to = fc.extend_plan(meeting, path, 310_000, final=False, early=True)["grow_to"]
    scribe.files.clear()
    asyncio.run(fc.grow_first(meeting, path, scribe, "es", []))
    assert scribe.files == [f"tramo-0-0-{grow_to}.mp3"]
    assert fc.load_plan(meeting)["cuts"] == [grow_to]


def test_un_tramo_en_curso_al_finalizar_se_espera_si_le_falta_poco_y_si_no_se_corta():
    async def scenario(started_ago: float, audio_ms: int) -> tuple[bool, bool]:
        meeting = uuid.uuid4()
        done = asyncio.Event()

        async def job():
            await asyncio.sleep(0.3)
            done.set()

        task = asyncio.ensure_future(job())
        fc_common._in_flight[meeting] = (task, time.monotonic() - started_ago, audio_ms)
        await fc_transcription._settle_in_flight(meeting)
        fc_common._in_flight.pop(meeting, None)
        return done.is_set(), task.cancelled()

    # Un tramo de 5 minutos tarda ~20 s: si arrancó hace 18, se espera.
    assert asyncio.run(scenario(18.0, 300_000)) == (True, False)
    # Si arrancó recién, se corta: ese audio va con la cola, en pedazos.
    assert asyncio.run(scenario(1.0, 300_000)) == (False, True)
