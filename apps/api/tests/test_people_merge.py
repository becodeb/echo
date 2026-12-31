"""Unir el texto de un motor con las personas de otro (bench/people_merge.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))

from people_merge import Span, assign_people, groq_words, openrouter_words  # noqa: E402

from echo_api.services.stt.base import SttWord  # noqa: E402


def test_las_palabras_de_groq_recuperan_la_puntuacion():
    payload = {
        "words": [
            {"word": "hola", "start": 0.0, "end": 0.4},
            {"word": "cómo", "start": 0.5, "end": 0.7},
            {"word": "estás", "start": 0.7, "end": 1.0},
        ],
        "segments": [{"text": " Hola, ¿cómo estás?"}],
    }
    words = groq_words(payload, offset_ms=600_000)
    assert [word.text for word in words] == ["Hola,", "¿cómo", "estás?"]
    assert words[0].start_ms == 600_000


def test_cada_palabra_va_a_quien_hablaba_y_ninguna_queda_sin_persona():
    words = [SttWord("a", 0, 400), SttWord("b", 900, 1300), SttWord("c", 2600, 2800), SttWord("d", 9000, 9100)]
    spans = [Span("ana", 0, 1000), Span("beto", 1000, 2500)]
    assert [word.speaker for word in assign_people(words, spans)] == ["ana", "beto", "beto", "beto"]


def test_si_hablan_dos_a_la_vez_gana_el_turno_mas_largo():
    spans = [Span("ana", 0, 10_000), Span("beto", 4000, 5000)]
    assert assign_people([SttWord("sí", 4200, 4500)], spans)[0].speaker == "ana"


def test_openrouter_toma_la_persona_de_la_palabra_o_de_la_frase():
    words = [{"word": "hola", "start": 0, "end": 0.4}, {"word": "chau", "start": 2, "end": 2.4}]
    segments = [{"start": 0, "end": 1, "speaker": 0}, {"start": 2, "end": 3, "speaker": 1}]
    risa = {"word": "(risas)", "start": 1, "end": 1.5, "type": "audio_event"}
    labeled = [{**words[0], "speaker": 0}, risa, {**words[1], "speaker_label": "B"}]
    assert [w.speaker for w in openrouter_words({"words": labeled})] == ["0", "B"]
    assert [w.speaker for w in openrouter_words({"words": words, "segments": segments})] == ["0", "1"]
