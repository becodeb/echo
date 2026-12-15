"""Pasada final por tramos (services/final_chunks/): cortes en silencio, unir personas por la voz."""
import uuid

import numpy as np
import pytest

from echo_api.services import final_chunks as fc
from echo_api.config import get_settings
from echo_api.services import voiceprint
from echo_api.services.final_chunks import CHUNK_MS, OVERLAP_MS, Chunk, link_voices, spans, stitch_segments, stitch_words
from echo_api.services.stt.base import SttSegment, SttWord


def _words(start: int, text: str, speaker: str, step: int = 400) -> list[SttWord]:
    return [SttWord(word, start + i * step, start + i * step + 300, speaker) for i, word in enumerate(text.split())]


_ROOM = np.random.default_rng(555).normal(size=256)
_ROOM *= 0.5 / np.linalg.norm(_ROOM)


def _voice(seed: int, noise: float = 0.0, ms: int = 15000, rng=None) -> dict:
    """Una huella como las reales: lo común del modelo + la sala + la persona (+ ruido del tramo).

    Con estas proporciones, sin lo común del modelo dos personas distintas
    dan ~0,65 y la misma ~0,95, como en la reunión real del 18/11.
    """
    person = np.random.default_rng(seed).normal(size=256)
    person /= np.linalg.norm(person)
    if noise:
        extra = (rng or np.random.default_rng(seed + 1000)).normal(size=256)
        person = person + noise * extra / np.linalg.norm(extra)
    base = voiceprint.global_mean() + _ROOM + 0.35 * person
    return {"vector": list(base / np.linalg.norm(base)), "ms": ms}


def _chunk(index: int, start: int, end: int, words: list[SttWord], voices: dict) -> Chunk:
    return Chunk(index, start, end, "elevenlabs", "es", words, [], [], voices)


def _speakers_by_text(words: list[SttWord]) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    for word in words:
        out.setdefault(word.speaker, []).append(word.text)
    return {speaker: " ".join(texts) for speaker, texts in out.items()}


def test_el_corte_cae_en_el_silencio():
    rng = np.random.default_rng(1)
    audio = (rng.normal(size=16000 * 30) * 3000).astype(np.int16)
    audio[16000 * 12:16000 * 13] = 0  # un segundo de silencio entre los 12 y 13 s
    cut = fc.quiet_point(audio.tobytes(), 60_000)
    assert 72_000 <= cut <= 73_000


def test_tramos_sin_repetir_audio_y_respaldo_con_solapamiento():
    plan = {"mode": "voice", "cuts": [298_000, 597_500]}
    assert spans(plan, 700_000) == [(0, 298_000), (298_000, 597_500), (597_500, 700_000)]
    old = {"mode": "overlap", "cuts": [CHUNK_MS, 2 * CHUNK_MS]}
    assert spans(old, 700_000)[1] == (CHUNK_MS - OVERLAP_MS, 2 * CHUNK_MS)


def test_los_cortes_se_deciden_cada_cinco_minutos_y_el_resto_va_al_ultimo(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "recordings_dir", str(tmp_path / "recordings"))
    monkeypatch.setattr(voiceprint, "available", lambda: True)
    audio = (np.random.default_rng(2).normal(size=16000 * 60 * 12) * 3000).astype(np.int16)
    audio[16000 * 290:16000 * 291] = 0
    path = tmp_path / "audio.pcm"
    path.write_bytes(audio.tobytes())
    meeting = uuid.uuid4()
    plan = fc.extend_plan(meeting, path, 7 * 60_000, final=False)
    assert plan["mode"] == "voice"
    assert len(plan["cuts"]) == 1 and 290_000 <= plan["cuts"][0] <= 291_000
    # Al finalizar a los 11 min: un corte más, y lo que queda (≤ 6 min) es el último tramo.
    plan = fc.extend_plan(meeting, path, 11 * 60_000, final=True)
    assert len(plan["cuts"]) == 2
    assert 11 * 60_000 - plan["cuts"][-1] <= CHUNK_MS + fc.TAIL_SLACK_MS
    # Lo decidido queda guardado: no cambia al volver a pedirlo.
    assert fc.load_plan(meeting)["cuts"] == plan["cuts"]


def test_las_personas_se_unen_por_la_voz_aunque_elevenlabs_las_numere_distinto():
    rng = np.random.default_rng(7)
    mama, docente, directora = 1, 2, 3
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(0, "buenas tardes gracias por venir", "speaker_1")
               + _words(10_000, "mi hijo no quiere ir a la escuela", "speaker_2"),
               {"speaker_1": _voice(docente, 0.4, rng=rng), "speaker_2": _voice(mama, 0.4, rng=rng)}),
        # La mamá no habla en el segundo tramo.
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 1_000, "vamos a hablar con la integradora", "speaker_1")
               + _words(CHUNK_MS + 20_000, "hola soy la directora", "speaker_2"),
               {"speaker_1": _voice(docente, 0.4, rng=rng), "speaker_2": _voice(directora, 0.4, rng=rng)}),
        # Vuelve en el tercero, con otro número.
        _chunk(2, 2 * CHUNK_MS, 3 * CHUNK_MS, _words(2 * CHUNK_MS + 1_000, "perfecto nos vemos el viernes", "speaker_1")
               + _words(2 * CHUNK_MS + 9_000, "gracias a ustedes", "speaker_2"),
               {"speaker_1": _voice(mama, 0.4, rng=rng), "speaker_2": _voice(docente, 0.4, rng=rng)}),
    ]
    words, prints = stitch_words(chunks)
    text_of = _speakers_by_text(words)
    assert len(text_of) == 3
    who = {next(s for s, t in text_of.items() if phrase in t): phrase for phrase in ("hijo", "buenas", "directora")}
    assert len(who) == 3
    mama_label = next(s for s, t in text_of.items() if "hijo" in t)
    docente_label = next(s for s, t in text_of.items() if "buenas" in t)
    assert "viernes" in text_of[mama_label]
    assert "integradora" in text_of[docente_label] and "ustedes" in text_of[docente_label]
    assert set(prints) == set(text_of)
    assert [w.start_ms for w in words] == sorted(w.start_ms for w in words)


def test_dos_personas_del_mismo_tramo_nunca_quedan_como_una():
    # Aunque ElevenLabs las haya separado y se parezcan mucho.
    chunks = [_chunk(0, 0, CHUNK_MS, _words(0, "hola", "speaker_1") + _words(5_000, "chau", "speaker_2"),
                     {"speaker_1": _voice(1, 0.05), "speaker_2": _voice(1, 0.05, rng=np.random.default_rng(99))})]
    mappings, _ = link_voices(chunks)
    assert mappings[0]["speaker_1"] != mappings[0]["speaker_2"]


def test_una_voz_distinta_es_otra_persona():
    # Nunca coincidieron en un tramo: se sabe por cuánto se parecen dos
    # personas distintas en los tramos donde sí hay dos.
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(0, "hola qué tal", "speaker_1") + _words(9_000, "todo bien", "speaker_2"),
               {"speaker_1": _voice(1, 0.3), "speaker_2": _voice(2, 0.3)}),
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 5_000, "otra cosa", "speaker_1"), {"speaker_1": _voice(3, 0.3)}),
        _chunk(2, 2 * CHUNK_MS, 3 * CHUNK_MS, _words(2 * CHUNK_MS + 5_000, "sigo yo", "speaker_1"),
               {"speaker_1": _voice(3, 0.3, rng=np.random.default_rng(8))}),
    ]
    mappings, prints = link_voices(chunks)
    assert mappings[1]["speaker_1"] not in mappings[0].values()
    assert mappings[2]["speaker_1"] == mappings[1]["speaker_1"]
    assert len(prints) == 3


def test_una_sola_persona_en_toda_la_reunion_es_una_sola():
    # Hasta el 19/11, quien hablaba solo (o en más tramos que el resto) salía
    # como una persona nueva en cada tramo: al restar el promedio de las
    # huellas, que era casi su voz, quedaba puro ruido.
    rng = np.random.default_rng(3)
    chunks = [
        _chunk(i, i * CHUNK_MS, (i + 1) * CHUNK_MS, _words(i * CHUNK_MS + 1_000, "sigo contando lo del viaje", "speaker_1"),
               {"speaker_1": _voice(1, 0.4, rng=rng)})
        for i in range(6)
    ]
    words, prints = stitch_words(chunks)
    assert {w.speaker for w in words} == {"speaker_0"}
    assert set(prints) == {"speaker_0"}


def test_quien_habla_en_un_solo_tramo_no_desarma_a_quien_habla_en_todos():
    rng = np.random.default_rng(4)
    chunks = [
        _chunk(i, i * CHUNK_MS, (i + 1) * CHUNK_MS,
               _words(i * CHUNK_MS + 1_000, f"docente tramo {i}", "speaker_1")
               + (_words(i * CHUNK_MS + 9_000, "soy la directora", "speaker_2") if i == 3 else []),
               {"speaker_1": _voice(1, 0.4, rng=rng), **({"speaker_2": _voice(2, 0.4, rng=rng)} if i == 3 else {})})
        for i in range(8)
    ]
    words, _ = stitch_words(chunks)
    text_of = _speakers_by_text(words)
    assert len(text_of) == 2
    docente = next(s for s, t in text_of.items() if "docente" in t)
    assert all(f"tramo {i}" in text_of[docente] for i in range(8))


def test_una_etiqueta_de_una_palabra_no_es_una_persona_mas():
    # ElevenLabs a veces inventa una etiqueta para una palabra suelta: va con
    # quien habló pegado a ella, no como "Persona 3".
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(0, "buenas tardes gracias por venir", "speaker_1")
               + _words(10_000, "mi hijo no quiere ir", "speaker_2"),
               {"speaker_1": _voice(1, 0.3), "speaker_2": _voice(2, 0.3)}),
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 1_000, "vamos a hablar con la integradora", "speaker_1")
               + _words(CHUNK_MS + 3_500, "claro", "speaker_3")
               + _words(CHUNK_MS + 20_000, "me parece bien", "speaker_2"),
               {"speaker_1": _voice(1, 0.3, rng=np.random.default_rng(5)), "speaker_2": _voice(2, 0.3, rng=np.random.default_rng(6))}),
    ]
    words, prints = stitch_words(chunks)
    text_of = _speakers_by_text(words)
    assert len(text_of) == 2 and len(prints) == 2
    docente = next(s for s, t in text_of.items() if "buenas" in t)
    assert "integradora claro" in text_of[docente]


def test_una_huella_floja_va_con_quien_mas_se_parece_y_no_crea_una_persona():
    # Dos frases en un tramo (menos de 4 s de voz): alcanza para saber a
    # quién se parece, no para decir que hay alguien más.
    rng = np.random.default_rng(9)
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(0, "buenas tardes", "speaker_1") + _words(10_000, "mi hijo", "speaker_2"),
               {"speaker_1": _voice(1, 0.3, rng=rng), "speaker_2": _voice(2, 0.3, rng=rng)}),
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 1_000, "seguimos", "speaker_1")
               + _words(CHUNK_MS + 9_000, "sí claro", "speaker_2"),
               {"speaker_1": _voice(1, 0.3, rng=rng), "speaker_2": _voice(2, 0.9, ms=1800, rng=rng)}),
        # Nadie más habla en este tramo: la floja no se parece a nadie, pero no alcanza para una persona.
        _chunk(2, 2 * CHUNK_MS, 3 * CHUNK_MS, _words(2 * CHUNK_MS + 1_000, "ajá", "speaker_1"),
               {"speaker_1": _voice(7, 0.9, ms=1200, rng=rng)}),
    ]
    mappings, prints = link_voices(chunks)
    assert mappings[1]["speaker_2"] == mappings[0]["speaker_2"]
    assert mappings[2]["speaker_1"] in mappings[0].values()
    assert len(prints) == 2


def _relevo(new_voice: dict, again: bool = False) -> list[Chunk]:
    """La mamá habla en los tres tramos; en el último, al terminar su primera frase, Scribe la renombra (speaker_4).

    Con `again`, la que tenía la etiqueta vieja vuelve a hablar después: no es un relevo.
    """
    def mama_dice(start: int, text: str) -> list[SttWord]:
        return _words(start, text, "speaker_1")

    chunks = []
    for i in range(3):
        base = i * CHUNK_MS
        words = (mama_dice(base + 1_000, f"en casa tramo {i} le cuesta dormirse")
                 + _words(base + 20_000, f"docente tramo {i} en el cole trabajamos", "speaker_2")
                 + _words(base + 40_000, f"directora tramo {i} los acompañamos", "speaker_3"))
        voices = {"speaker_1": _voice(1), "speaker_2": _voice(2), "speaker_3": _voice(3)}
        if i == 2:
            # La mamá termina a los 3,7 s del tramo y speaker_4 arranca medio segundo después.
            words += _words(base + 4_200, "y después a la noche se viene a mi cama", "speaker_4")
            voices["speaker_4"] = new_voice
            if again:
                words += mama_dice(base + 120_000, "como les decía")
        chunks.append(_chunk(i, base, base + CHUNK_MS, sorted(words, key=lambda w: w.start_ms), voices))
    return chunks


def test_quien_scribe_renombra_a_mitad_de_la_reunion_sigue_siendo_la_misma_persona():
    # 4/12, producción: la misma mamá en dos etiquetas desde un momento (Scribe
    # la renombró), dos personas que nunca hablan a la vez: la segunda arranca
    # al segundo de que la primera termina y la primera no vuelve.
    chunks = _relevo(_voice(1, 0.3, rng=np.random.default_rng(21)))
    mappings, prints = link_voices(chunks)
    assert mappings[2]["speaker_4"] == mappings[2]["speaker_1"] == mappings[0]["speaker_1"]
    assert len({p for m in mappings for p in m.values()}) == 3 and len(prints) == 3
    words, _ = stitch_words(chunks)
    assert "le cuesta dormirse y después a la noche se viene a mi cama" in _speakers_by_text(words)[mappings[0]["speaker_1"]]


def test_un_relevo_con_otra_voz_es_otra_persona():
    # Alguien que empieza a hablar justo cuando la mamá deja, pero con la voz
    # más parecida a la de otra persona de la reunión: no se junta con la mamá.
    chunks = _relevo(_voice(2, 0.3, rng=np.random.default_rng(22)))
    mappings, _ = link_voices(chunks)
    assert mappings[2]["speaker_4"] != mappings[2]["speaker_1"]


def test_si_la_primera_vuelve_a_hablar_no_es_un_relevo():
    chunks = _relevo(_voice(1, 0.3, rng=np.random.default_rng(21)), again=True)
    mappings, _ = link_voices(chunks)
    assert mappings[2]["speaker_4"] != mappings[2]["speaker_1"]


def test_con_dos_personas_un_relevo_no_alcanza():
    # Con dos personas no hay "la voz más parecida": quien llega cuando la
    # otra se va puede ser cualquiera.
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(1_000, "buenas tardes", "speaker_1") + _words(9_000, "me tengo que ir", "speaker_1"),
               {"speaker_1": _voice(1)}),
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 1_000, "chau", "speaker_1")
               + _words(CHUNK_MS + 3_000, "hola llegué recién", "speaker_2"),
               {"speaker_1": _voice(1), "speaker_2": _voice(1, 0.3, rng=np.random.default_rng(23))}),
    ]
    mappings, _ = link_voices(chunks)
    assert mappings[1]["speaker_2"] != mappings[1]["speaker_1"]


def test_sin_ninguna_huella_no_se_adivina():
    chunks = [
        _chunk(0, 0, CHUNK_MS, _words(0, "hola", "speaker_1") + _words(2_000, "chau", "speaker_2"), {}),
        _chunk(1, CHUNK_MS, 2 * CHUNK_MS, _words(CHUNK_MS + 5_000, "otra", "speaker_1"), {}),
    ]
    mappings, prints = link_voices(chunks)
    assert len({*mappings[0].values(), *mappings[1].values()}) == 3 and prints == {}


def test_voces_parecidas_se_marcan_para_revisar_por_contenido():
    rng = np.random.default_rng(11)

    def twin() -> dict:  # la voz 2, corrida apenas: otra persona con la voz casi igual
        base = np.asarray(_voice(2)["vector"]) + 0.12 * np.asarray(_voice(40)["vector"])
        return {"vector": list(base / np.linalg.norm(base)), "ms": 15000}

    chunks = [
        _chunk(i, i * CHUNK_MS, (i + 1) * CHUNK_MS,
               _words(i * CHUNK_MS, "a", "speaker_1") + _words(i * CHUNK_MS + 5_000, "b", "speaker_2")
               + _words(i * CHUNK_MS + 9_000, "c", "speaker_3"),
               {"speaker_1": _voice(1, 0.3, rng=rng), "speaker_2": _voice(2, 0.1, rng=rng), "speaker_3": twin()})
        for i in range(3)
    ]
    mappings, _ = link_voices(chunks)
    assert len(set(mappings[0].values())) == 3
    pairs = fc.similar_voices(chunks, mappings)
    assert [(a, b) for a, b, _ in pairs] == [tuple(sorted((mappings[0]["speaker_2"], mappings[0]["speaker_3"])))]


def test_respaldo_sin_modelo_de_voz_une_por_el_solapamiento():
    boundary = CHUNK_MS
    start = boundary - OVERLAP_MS
    first = (
        _words(0, "buenas tardes gracias por venir", "speaker_1")
        + _words(start + 1_000, "mi hijo no quiere ir a la escuela los lunes", "speaker_0")
    )
    second = (
        _words(start + 1_000, "mi hijo no quiere ir a la escuela los lunes", "speaker_1")
        + _words(boundary + 10_000, "perfecto nos vemos el viernes", "speaker_1")
    )
    chunks = [_chunk(0, 0, boundary, first, {}), _chunk(1, start, 2 * boundary, second, {})]
    words, prints = stitch_words(chunks, "overlap")
    text_of = _speakers_by_text(words)
    mama = next(s for s, t in text_of.items() if "hijo" in t)
    assert "viernes" in text_of[mama]
    assert sum(1 for w in words if w.text == "lunes") == 1
    assert prints == {}


def test_frases_sin_personas_sin_repetir():
    first = [SttSegment("uno", 1_000, 2_000), SttSegment("antes del corte", CHUNK_MS - 5_000, CHUNK_MS - 3_000)]
    second = [SttSegment("después del corte", CHUNK_MS + 1_000, CHUNK_MS + 2_000)]
    chunks = [Chunk(0, 0, CHUNK_MS, "groq", "es", [], first, []), Chunk(1, CHUNK_MS, 2 * CHUNK_MS, "groq", "es", [], second, [])]
    assert [s.text for s in stitch_segments(chunks)] == ["uno", "antes del corte", "después del corte"]


@pytest.mark.parametrize("ms", [2000, 15000])
def test_la_huella_de_cada_persona_del_tramo(ms, monkeypatch):
    calls = []

    def fake_embed(samples):
        calls.append(len(samples))
        return np.ones(256, dtype=np.float32) / 16

    monkeypatch.setattr(voiceprint, "embed", fake_embed)
    words = _words(0, " ".join(["palabra"] * (ms // 400)), "speaker_1") + _words(ms + 2_000, "otra persona habla un rato largo", "speaker_2")
    pcm = (np.zeros(16000 * 60)).astype(np.int16).tobytes()
    voices = fc.chunk_voices(pcm, words)
    # Una sola huella por persona, con hasta 15 s de su voz.
    assert len(calls) == len(voices)
    assert all(v["ms"] <= fc.VOICE_MS for v in voices.values())
    assert "speaker_1" in voices


def test_quien_solo_contesta_corto_tambien_tiene_huella(monkeypatch):
    monkeypatch.setattr(voiceprint, "embed", lambda samples: np.ones(256, dtype=np.float32) / 16)
    # "sí claro" (0,7 s) seis veces: ningún turno de 1 s, pero 4 s de voz en total.
    short = [w for i in range(6) for w in _words(10_000 * i, "sí claro", "speaker_2")]
    long = [w for i in range(6) for w in _words(10_000 * i + 2_000, "esto es lo que venimos trabajando en la sala", "speaker_1")]
    words = sorted(short + long, key=lambda w: w.start_ms)
    voices = fc.chunk_voices(np.zeros(16000 * 70, dtype=np.int16).tobytes(), words)
    assert voices["speaker_2"]["ms"] >= fc.VOICE_SOLID_MS
