"""Pasada final por tramos de ~5 minutos, hecha mientras la reunión sigue.

Antes la pasada final mandaba la reunión entera a ElevenLabs al tocar
"Finalizar": en una de una hora eran ~50 s de espera con la familia enfrente
(medición del 26/10, docs en la memoria del proyecto). Ahora:

- Mientras se graba, cada vez que se juntan ~5 minutos nuevos de audio de
  trabajo, ese tramo se transcribe y el resultado queda en disco
  (`<reunión>.chunks/<n>.json`). Ver `prepass_loop`.
- Al finalizar solo falta la cola: lo grabado después del último tramo, hasta
  6 minutos. Scribe tarda en proporción al audio (~1,8 s + 3,7 s por minuto:
  la cola entera eran hasta 15 s de espera con la familia enfrente), así que
  la cola se manda en pedazos de ~90 s a la vez y cada pedazo lleva adelante
  unos segundos de cada persona del tramo anterior: con eso Scribe mismo dice
  quién es quién y la cola sale con las mismas personas que ese tramo, sin
  comparar voces. Ver `split_tail`.
- Los tramos que no estén (una reunión importada, una que se paga con
  créditos, el servidor se reinició) se hacen al finalizar, de a varios a la
  vez.
- Cada tramo se corta en el momento más callado de los últimos 30 s antes de
  los 5 minutos, así no se parte ninguna palabra y no hace falta repetir audio:
  ElevenLabs cobra exactamente lo que duró la reunión.
- ElevenLabs numera a las personas de nuevo en cada tramo. Quién es quién se
  sabe por la voz: de cada persona de cada tramo se saca una huella (hasta
  15 s de sus turnos limpios, en la CPU de Echo, sin terceros) y se compara
  con todas las personas que ya aparecieron en la reunión. Ver `link_voices`.

Hasta el 28/10 las personas se unían por las palabras de 40 s repetidos entre
tramos: quien no hablaba justo ahí quedaba como persona nueva para siempre, y
una reunión de 2 horas con 4 participantes salió con 21 personas. Ese método
queda solo de respaldo, si el modelo de voz no está (`mode == "overlap"`).

Si algo de esto falla, quien llama vuelve a la pasada de siempre (la reunión
entera de una vez).

El paquete está partido por etapa: `common` (constantes y el plan de cortes),
`cache` (los tramos en disco), `transcription` (tramos y cola), `voices`
(quién es quién entre tramos) y `prepass` (el loop mientras se graba).
"""
from .cache import Chunk, cached, discard
from .common import (
    ANCHOR_MS,
    BYTES_PER_MS,
    CACHE_VERSION,
    CHUNK_MS,
    EARLY_MS,
    EARLY_SEARCH_MS,
    OVERLAP_MS,
    PIECE_MS,
    PIECE_SEARCH_MS,
    TAIL_SLACK_MS,
    VOICE_MS,
    VOICE_SOLID_MS,
    chunks_dir,
    extend_plan,
    load_plan,
    quiet_point,
    spans,
)
from .prepass import prepass_loop
from .transcription import all_chunks, anchors, chunk_voices, grow_first, piece_spans, split_tail, transcribe
from .voices import entities, link_voices, relabel, similar_voices, stitch_segments, stitch_words

__all__ = [
    "ANCHOR_MS", "BYTES_PER_MS", "CACHE_VERSION", "CHUNK_MS", "EARLY_MS", "EARLY_SEARCH_MS", "OVERLAP_MS",
    "PIECE_MS", "PIECE_SEARCH_MS", "TAIL_SLACK_MS", "VOICE_MS", "VOICE_SOLID_MS",
    "Chunk", "all_chunks", "anchors", "cached", "chunk_voices", "chunks_dir", "discard", "entities",
    "extend_plan", "grow_first", "link_voices", "load_plan", "piece_spans", "prepass_loop", "quiet_point",
    "relabel", "similar_voices", "spans", "split_tail", "stitch_segments", "stitch_words", "transcribe",
]
