"""Pasada final: la reunión entera, transcripta de nuevo y (si corresponde) con quién habló.

En vivo el audio va en tramos cortos; al finalizar se escucha el audio de
trabajo completo (services/recording.py), que tiene más contexto, y su
resultado reemplaza al texto en vivo. Una sola fuente por reunión
(docs/plan-transcripcion-y-planes.md, §3):

- **Con personas** (plan de la organización, plan individual o un crédito;
  services/plans.py): ElevenLabs Scribe v3 sobre el audio entero. Cada
  palabra trae su tiempo y su persona, así que texto y personas salen del
  MISMO resultado y los turnos se arman de las palabras. Ninguna palabra
  queda sin persona. Después, services/speaker_names.py pone los nombres: lo
  que cada uno dijo ("hola, soy...") y su voz comparada con "Mi voz".
- **Sin personas** (Base sin pedirlo, sin créditos, o con menores de 18):
  Groq whisper-large-v3-turbo sobre el audio entero, en partes de 10 min.

Antes se mezclaban dos transcripciones (el texto de un modelo con las voces
de otro) y una "red de seguridad" agregaba frases
que solo había oído la separación: dejaba duplicados y turnos "Hablante"
sin persona (reunión eb3ce903). Eso ya no existe.

Respaldo: si ElevenLabs falla (caída, sin cuota), el texto sale de Groq, la
reunión queda con "personas pendientes" y `retry_pending_people` vuelve a
intentar más tarde con una copia comprimida del audio. No se etiqueta mal:
mientras tanto, no hay personas.

Si el que falla es Groq, no hay otro proveedor de respaldo: queda el texto en vivo, se guarda una copia comprimida del audio
(como mucho 48 h) y `retry_pending_text` la vuelve a mandar a Groq más tarde.
Quien grabó recibe un aviso.

`name_speakers` le pide después a la IA que deduzca quién es cada persona que
siga sin nombre, con una lista cerrada de roles ("Mamá de Pedro"). Si no está
segura, queda sin nombre.

El paquete está partido por etapa: `common` (rutas, audio, Groq y Scribe),
`final_pass` (al terminar la reunión), `people` (quién habló, con sus
reintentos), `retries` (reintentos del texto y reservas colgadas),
`transcript` (reemplazar el texto en vivo) y `naming` (nombres con la IA).
"""
from .common import people_path, rows_from_scribe, text_retry_path
from .final_pass import diarize_meeting
from .naming import name_speakers, recorder_choice
from .people import retry_pending_people
from .retries import release_stale_holds, retry_loop, retry_pending_text

__all__ = [
    "diarize_meeting", "name_speakers", "people_path", "recorder_choice", "release_stale_holds",
    "retry_loop", "retry_pending_people", "retry_pending_text", "rows_from_scribe", "text_retry_path",
]
