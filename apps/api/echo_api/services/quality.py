"""Medidor de calidad: ¿los cambios que deployamos mejoran o empeoran Echo?

Casi todo sale de lo que la gente YA hace en Echo, así sirve para atrás: se
compara cualquier semana del historial contra hoy sin esperar a juntar datos.

- Lo que corrigen después de procesar (nombres puestos a mano, personas
  unidas, acta editada o regenerada, tareas descartadas, texto corregido): si
  lo tuvieron que arreglar, Echo se equivocó.
- Lo que deja el pipeline en cada reunión (personas detectadas contra las
  cargadas, tiempos desde "Terminar", pasos que fallaron, costo).
- El pulgar de "¿Salió bien?" del detalle de la reunión (models/feedback.py).

Cada corrección se cuenta en la reunión que corrige, no en el día en que se
hizo: editar hoy un acta de la semana pasada habla de la semana pasada, y eso
es lo que permite comparar antes y después de un deploy. La única excepción
son las personas unidas (ver `_merges`).

Son cinco consultas chicas acotadas por fecha (y por sede si se filtra); se
agrupa en Python porque en ocho semanas hay unos cientos de reuniones.
"""
import json
import re
import statistics
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Argentina no cambia la hora: fijo, así no depende de la base de zonas del sistema.
AR = timezone(timedelta(hours=-3))
DEFAULT_WEEKS = 8
MAX_WEEKS = 26
DAYS = 14
# Tope gratis de Groq para la transcripción en vivo: pedidos por día, de toda la instalación.
GROQ_DAILY_CAP = 2000
# El objetivo del deploy del 19/11: que el acta arranque antes de los 15 s de tocar Terminar.
ACTA_START_GOAL_SECONDS = 15
# Una reunión de 20 horas es una pestaña olvidada: no cuenta para el costo por hora.
MAX_REAL_SECONDS = 6 * 3600
# Con menos reuniones que esto un número no dice nada: el panel lo muestra apagado.
MIN_SAMPLE = 3
# Lo que se escuchó (4/12, reuniones de Sonia: videollamadas grabadas sin el
# audio de la llamada, el otro lado no quedó). Una persona dice al menos esto
# de las palabras, en una reunión de al menos `ONE_VOICE_MIN_SECONDS`.
ONE_VOICE_SHARE = 0.9
ONE_VOICE_MIN_SECONDS = 8 * 60
ONE_VOICE_MIN_WORDS = 200
# Un hueco sin ningún texto más largo que esto: audio que no llegó, o el
# otro lado de una llamada que no se escuchó.
GAP_MS = 90 * 1000
# Para la lista de reuniones para revisar.
SLOW_ACTA_SECONDS = 30
EXTRA_PEOPLE_ALERT = 3
ALERTS_LIMIT = 40

# Lo que cambió en producción, para comparar antes y después. Es una lista
# fija y no una tabla: un cambio que mueve la calidad viene con un deploy, y
# el que deploya agrega acá su línea. `at` en hora de Argentina.
CHANGES: list[dict] = [
    {
        "at": "2026-09-30T00:00:00-03:00",
        "title": "Pasada final con ElevenLabs",
        "detail": "Al terminar, la reunión se transcribe de nuevo con Scribe v2, que separa a las personas.",
    },
    {
        "at": "2026-10-28T00:00:00-03:00",
        "title": "Unión de tramos por la voz",
        "detail": "La grabación va en tramos de 5 minutos que se unen por huella de voz y, si hay voces parecidas, por lo que dicen.",
    },
    {
        "at": "2026-11-19T15:55:00-03:00",
        "title": "Vivo de 10 a 16 s y Grabar ya",
        "detail": "Transcripción en vivo con Groq gratis en tramos más largos; Scribe v3 solo para Becode.",
    },
    {
        "at": "2026-11-19T16:18:00-03:00",
        "title": "Scribe v3, cola en pedazos, huellas nuevas y Claude",
        "detail": "Scribe v3 para todas las sedes; el final de la grabación va en pedazos para que el acta arranque antes; "
        "huellas sin lo común del modelo para no inventar personas; acta, resumen y tareas con Claude Haiku; "
        "«Persona N» se reemplaza al poner el nombre.",
    },
    {
        "at": "2026-11-19T17:45:00-03:00",
        "title": "Mi voz aprende",
        "detail": "La huella de cada persona mejora con sus reuniones (solo cuando se sabe quién habló y sin alumnos); "
        "al finalizar se pregunta si se guardan las voces.",
    },
    {
        "at": "2026-12-04T11:50:00-03:00",
        "title": "Nombre de quien grabó",
        "detail": "Quien grabó queda con su nombre: por su voz (mismo umbral que para sugerir) o porque la IA "
        "reconoce que es quien abre y conduce. Se guarda cuánto tarda cada paso antes del acta.",
    },
    {
        "at": "2026-12-09T15:53:00-03:00",
        "title": "Relevos en los cortes y más mediciones",
        "detail": "Si una persona queda con dos nombres en un corte del audio y la voz no deja dudas, se unen. El medidor suma lo que "
        "se escuchó, los pasos antes del acta y las reuniones para revisar; la búsqueda ya no cuenta como reunión fallida.",
    },
]

# better: "down" = menos es mejor, "up" = más es mejor, None = solo contexto.
# unit: "n" número, "%" porcentaje, "s" segundos, "usd" dólares.
METRICS: list[dict] = [
    # ── Volumen ──
    {"key": "meetings", "group": "Volumen", "label": "Reuniones procesadas", "unit": "n", "better": None,
     "help": "Reuniones terminadas en el período (sin las borradas). Es sobre cuántas se calcula todo lo demás."},
    {"key": "audio_hours", "group": "Volumen", "label": "Horas de audio", "unit": "n", "better": None,
     "help": "Suma de la duración de esas reuniones."},
    # ── Personas ──
    {"key": "extra_people", "group": "Quién habló", "label": "Personas de más por reunión", "unit": "n", "better": "down",
     "help": "Personas que Echo separó menos los participantes cargados (promedio, en reuniones con participantes). "
             "Si hay 2 cargados y Echo ve 5, inventó 3. Quien graba no siempre está cargado: mirá la tendencia, no el valor."},
    {"key": "inflated", "group": "Quién habló", "label": "Reuniones con personas de más", "unit": "%", "better": "down",
     "help": "Porcentaje de reuniones donde Echo separó más personas que las cargadas."},
    {"key": "people", "group": "Quién habló", "label": "Personas detectadas por reunión", "unit": "n", "better": None,
     "help": "Promedio de personas que separó Echo. Contexto para la fila de arriba."},
    {"key": "merges", "group": "Quién habló", "label": "Personas unidas a mano (cada 100 reuniones)", "unit": "n", "better": "down",
     "help": "Veces que alguien unió dos personas porque eran la misma. Se cuenta el día en que se unió, no por reunión."},
    {"key": "auto_named", "group": "Quién habló", "label": "Personas con nombre automático", "unit": "%", "better": "up",
     "help": "De todas las personas separadas, cuántas quedaron con nombre puesto por Echo (por la voz, porque lo dijeron o por la IA)."},
    {"key": "manual_named", "group": "Quién habló", "label": "Personas con nombre puesto a mano", "unit": "%", "better": "down",
     "help": "Cuántas terminaron con un nombre escrito o corregido por una persona."},
    {"key": "unnamed", "group": "Quién habló", "label": "Personas que quedaron «Persona N»", "unit": "%", "better": "down",
     "help": "Cuántas quedaron sin nombre: ni Echo lo supo ni nadie se lo puso."},
    {"key": "renames", "group": "Quién habló", "label": "Nombres tocados a mano por reunión", "unit": "n", "better": "down",
     "help": "Veces que alguien puso o cambió el nombre de una persona (promedio por reunión)."},
    {"key": "wrong_auto", "group": "Quién habló", "label": "Nombres automáticos que estaban mal", "unit": "%", "better": "down",
     "help": "De los nombres que puso Echo (por la voz, porque lo dijeron o por la IA), cuántos corrigió una persona. "
             "Se registra desde el 19/11/2026: antes da 0 sin serlo."},
    {"key": "reassigns", "group": "Quién habló", "label": "Frases pasadas a otra persona por reunión", "unit": "n", "better": "down",
     "help": "Veces que alguien movió una frase a la persona que de verdad la dijo. Se registra desde el 19/11/2026."},
    {"key": "recorder_named", "group": "Quién habló", "label": "Quien grabó quedó con su nombre", "unit": "%", "better": "up",
     "help": "En las reuniones grabadas por una persona (no por un dispositivo), cuántas terminaron con esa persona nombrada "
             "entre las que hablaron. Desde el 4/12/2026 lo intenta Echo solo; antes dependía de que lo pusieran a mano."},
    {"key": "leftover_named", "group": "Quién habló", "label": "«Persona N» escrito aunque ya tiene nombre", "unit": "%", "better": "down",
     "help": "Reuniones donde el resumen, las tareas o el acta dicen «Persona 2» y esa persona ya tiene nombre. Tendría que ser 0."},
    {"key": "leftover_any", "group": "Quién habló", "label": "«Persona N» en resumen, tareas o acta", "unit": "%", "better": "down",
     "help": "Reuniones donde lo escrito nombra a alguien como «Persona N», tenga o no nombre después."},
    # ── Lo que se escuchó ──
    {"key": "one_voice", "group": "Lo que se escuchó", "label": "Reuniones donde se escucha a una sola persona", "unit": "%", "better": "down",
     "help": f"Reuniones de más de {ONE_VOICE_MIN_SECONDS // 60} minutos donde una persona dice el {round(ONE_VOICE_SHARE * 100)} % o más de las palabras. "
             "Casi siempre es una videollamada grabada sin «Incluir el audio de la llamada»: el otro lado no quedó."},
    {"key": "gap", "group": "Lo que se escuchó", "label": "Reuniones con huecos sin texto", "unit": "%", "better": "down",
     "help": f"Reuniones con algún tramo de más de {GAP_MS // 1000} segundos sin ninguna frase: audio que no llegó, micrófono "
             "silenciado o una parte de la llamada que no se escuchó. Un recreo largo también cuenta."},
    {"key": "wpm", "group": "Lo que se escuchó", "label": "Palabras por minuto", "unit": "n", "better": None,
     "help": "Mediana de palabras transcriptas por minuto de reunión. Una charla normal anda entre 100 y 150; si baja mucho, "
             "se está perdiendo audio o hay mucho silencio."},
    # ── Acta ──
    {"key": "minutes_edited", "group": "Acta", "label": "Actas editadas a mano", "unit": "%", "better": "down",
     "help": "De las actas generadas, cuántas tuvieron al menos una edición de una persona."},
    {"key": "minutes_changed", "group": "Acta", "label": "Cuánto cambia el acta al editarla", "unit": "%", "better": "down",
     "help": "En las editadas: porcentaje de palabras distintas entre lo que escribió Echo y lo que quedó. 2 % es un retoque; 30 % es reescribirla."},
    {"key": "approved_untouched", "group": "Acta", "label": "Actas aprobadas sin tocar", "unit": "%", "better": "up",
     "help": "Actas aprobadas tal como las escribió Echo, sin ninguna edición. La mejor señal de que salió bien."},
    {"key": "regenerations", "group": "Acta", "label": "Actas regeneradas (cada 100 reuniones)", "unit": "n", "better": "down",
     "help": "Veces que alguien tocó «Volver a generar» porque la primera no servía."},
    {"key": "minutes_failed", "group": "Acta", "label": "Actas que no se pudieron generar", "unit": "%", "better": "down",
     "help": "Reuniones con acta cuya última generación falló."},
    # ── Tareas y texto ──
    {"key": "tasks", "group": "Tareas y texto", "label": "Tareas detectadas por reunión", "unit": "n", "better": None,
     "help": "Promedio de tareas que propuso Echo. Contexto: muchas tareas descartadas es ruido."},
    {"key": "tasks_confirmed", "group": "Tareas y texto", "label": "Tareas confirmadas", "unit": "%", "better": "up",
     "help": "De las tareas que propuso Echo, cuántas confirmó o repartió una persona. "
             "Hasta fines de octubre nacían ya confirmadas: el 100 % de esas semanas no es comparable."},
    {"key": "tasks_dismissed", "group": "Tareas y texto", "label": "Tareas descartadas", "unit": "%", "better": "down",
     "help": "De las tareas que propuso Echo, cuántas descartó o canceló una persona."},
    {"key": "text_edits", "group": "Tareas y texto", "label": "Frases corregidas por reunión", "unit": "n", "better": "down",
     "help": "Veces que alguien corrigió el texto de la transcripción (promedio por reunión)."},
    # ── Velocidad ──
    {"key": "acta_start", "group": "Velocidad", "label": "De Terminar a que arranca el acta", "unit": "s", "better": "down",
     "help": "Mediana de segundos entre tocar Terminar y que Echo empieza a escribir el acta (ya transcribió y puso nombres)."},
    {"key": "acta_start_goal", "group": "Velocidad", "label": f"Arrancan el acta en menos de {ACTA_START_GOAL_SECONDS} s", "unit": "%", "better": "up",
     "help": "Porcentaje de reuniones que llegan al objetivo."},
    {"key": "t_tail", "group": "Velocidad", "label": "Transcribir el último tramo", "unit": "s", "better": "down",
     "help": "Mediana de segundos desde Terminar hasta tener transcripto lo que faltaba (lo anterior se transcribe mientras se graba). "
             "Se mide desde el 4/12/2026."},
    {"key": "t_after_tail", "group": "Velocidad", "label": "Unir voces y poner nombres", "unit": "s", "better": "down",
     "help": "Mediana de segundos entre tener todo transcripto y guardar la transcripción con quién habló. Se mide desde el 4/12/2026."},
    {"key": "t_transcript", "group": "Velocidad", "label": "Transcripción con personas", "unit": "s", "better": "down",
     "help": "Mediana de segundos desde Terminar hasta tener la transcripción final con quién habló."},
    {"key": "t_minutes", "group": "Velocidad", "label": "Acta lista", "unit": "s", "better": "down",
     "help": "Mediana de segundos desde Terminar hasta el acta escrita."},
    {"key": "t_total", "group": "Velocidad", "label": "Todo listo", "unit": "s", "better": "down",
     "help": "Mediana de segundos desde Terminar hasta que la reunión figura lista (acta, resumen, tareas y búsqueda)."},
    {"key": "t_total_worst", "group": "Velocidad", "label": "Todo listo, la más lenta", "unit": "s", "better": "down",
     "help": "La reunión que más tardó en el período."},
    # ── Fallas y costo ──
    {"key": "failed", "group": "Fallas y costo", "label": "Reuniones con algún paso fallido", "unit": "%", "better": "down",
     "help": "Reuniones que fallaron, quedaron sin separar personas o salteo algún paso (acta, resumen o tareas). "
             "La búsqueda va en la fila de abajo."},
    {"key": "search_failed", "group": "Fallas y costo", "label": "Reuniones sin índice de búsqueda", "unit": "%", "better": "down",
     "help": "Reuniones donde no se pudo armar la búsqueda por significado (queda la búsqueda por palabras). "
             "Desde el 25/11/2026 OpenAI no tiene crédito y falla en todas."},
    {"key": "empty", "group": "Fallas y costo", "label": "Reuniones sin transcripción", "unit": "%", "better": "down",
     "help": "Reuniones que terminaron sin ningún texto: no se escuchó nada o el audio no llegó."},
    {"key": "cost_meeting", "group": "Fallas y costo", "label": "Costo por reunión", "unit": "usd", "better": "down",
     "help": "Dólares de transcripción e IA por reunión (promedio), según lo anotado en consumo."},
    {"key": "cost_hour", "group": "Fallas y costo", "label": "Costo por hora de audio", "unit": "usd", "better": "down",
     "help": "Lo mismo, por hora grabada: compara períodos con reuniones de distinto largo."},
    {"key": "groq_peak", "group": "Fallas y costo", "label": "Pedidos a Groq, día pico", "unit": "n", "better": "down",
     "help": f"Pedidos de transcripción en vivo del día más cargado. El tope gratis es de {GROQ_DAILY_CAP} por día para todas las sedes juntas "
             "(este número no se filtra por sede)."},
    # ── Opinión ──
    {"key": "thumbs_up", "group": "Opinión", "label": "«Salió bien» en el pulgar", "unit": "%", "better": "up",
     "help": "De quienes respondieron «¿Salió bien esta reunión?» en el detalle, cuántos dijeron que sí."},
    {"key": "thumbs", "group": "Opinión", "label": "Respuestas al pulgar", "unit": "n", "better": None,
     "help": "Cuántas respuestas hubo. Con pocas, el porcentaje de arriba no dice mucho."},
]

# Motivos del pulgar para abajo (routers/quality.py valida contra esto).
RATING_REASONS: dict[str, str] = {
    "personas": "Confundió quién habló",
    "texto": "Transcribió mal",
    "acta": "El acta no refleja la reunión",
    "tareas": "Las tareas no sirven",
    "lento": "Tardó mucho",
}

_UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
# Entera, igual que speaker_labels._pattern: "Persona 2" no es "Persona 21".
_ANY_LABEL = "'Persona [0-9]+'"

_MEETINGS_SQL = f"""
SELECT m.id, m.organization_id AS org_id,
       coalesce(m.ended_at, m.started_at, m.created_at) AS at,
       m.status, m.duration_seconds AS seconds,
       m.meta->'people_stitch'->>'people' AS stitched,
       m.meta->>'people_status' AS people_status,
       m.processing_state->'timings' AS timings,
       m.processing_state->'skipped' AS skipped,
       m.meta->'final_timings' AS final_timings,
       m.title, m.created_by IS NOT NULL AS has_recorder,
       (SELECT o.name FROM organizations o WHERE o.id = m.organization_id) AS organization,
       (SELECT count(*) FROM meeting_participants p WHERE p.meeting_id = m.id) AS participants,
       sp.speakers, sp.auto, sp.manual, sp.unnamed, sp.recorder_named,
       tx.words, tx.top_words, tx.gaps,
       mi.id AS minutes_id, mi.status AS minutes_status, mi.generation_status,
       mi.versions, mi.human_versions,
       ta.tasks, ta.confirmed, ta.dismissed,
       (coalesce(mi.leftover, 0) + ta.leftover + su.leftover) AS leftover_any,
       (coalesce(mi.leftover_named, 0) + ta.leftover_named + su.leftover_named) AS leftover_named
FROM meetings m
LEFT JOIN LATERAL (
    SELECT count(*) AS speakers,
           count(*) FILTER (WHERE s.name_source IN ('voz', 'dijo', 'ia')) AS auto,
           count(*) FILTER (WHERE s.display_name IS NOT NULL AND coalesce(s.name_source, 'manual') = 'manual') AS manual,
           count(*) FILTER (WHERE s.display_name IS NULL) AS unnamed,
           count(*) FILTER (WHERE s.user_id = m.created_by
               OR lower(s.display_name) = (SELECT lower(u.name) FROM users u WHERE u.id = m.created_by)) > 0 AS recorder_named,
           -- "Persona (2|5)(?![0-9])": las etiquetas de quienes ya tienen nombre.
           'Persona (' || string_agg(substring(s.label FROM '^Persona ([0-9]+)$'), '|')
               FILTER (WHERE s.display_name IS NOT NULL AND s.label ~ '^Persona [0-9]+$') || ')(?![0-9])' AS named
    FROM speakers s WHERE s.meeting_id = m.id
) sp ON true
LEFT JOIN LATERAL (
    SELECT x.id, x.status, x.generation_status,
           (SELECT count(*) FROM minutes_versions v WHERE v.minutes_id = x.id) AS versions,
           (SELECT count(*) FROM minutes_versions v WHERE v.minutes_id = x.id AND v.created_by IS NOT NULL) AS human_versions,
           (SELECT count(*) FROM minutes_versions v WHERE v.minutes_id = x.id AND v.version = x.current_version
               AND v.body_markdown ~ {_ANY_LABEL}) AS leftover,
           (SELECT count(*) FROM minutes_versions v WHERE v.minutes_id = x.id AND v.version = x.current_version
               AND v.body_markdown ~ sp.named) AS leftover_named
    FROM minutes x WHERE x.meeting_id = m.id ORDER BY x.created_at LIMIT 1
) mi ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS tasks,
           count(*) FILTER (WHERE t.status IN ('pending', 'in_progress', 'done')) AS confirmed,
           count(*) FILTER (WHERE t.status IN ('dismissed', 'cancelled')) AS dismissed,
           count(*) FILTER (WHERE t.text ~ {_ANY_LABEL}) AS leftover,
           count(*) FILTER (WHERE t.text ~ sp.named) AS leftover_named
    FROM action_items t WHERE t.meeting_id = m.id AND t.source = 'ai'
) ta ON true
-- Lo que se escuchó: palabras, las de quien más habló y los huecos sin texto
-- (contra el final más tardío de lo anterior: los tramos se pisan).
LEFT JOIN LATERAL (
    SELECT sum(z.words) AS words, max(z.person_words) AS top_words,
           count(*) FILTER (WHERE z.start_ms - z.before_end > {GAP_MS}) AS gaps
    FROM (
        SELECT t.start_ms,
               coalesce(array_length(regexp_split_to_array(nullif(btrim(t.text), ''), '[[:space:]]+'), 1), 0) AS words,
               sum(coalesce(array_length(regexp_split_to_array(nullif(btrim(t.text), ''), '[[:space:]]+'), 1), 0))
                   OVER (PARTITION BY t.speaker_id) AS person_words,
               max(t.end_ms) OVER (ORDER BY t.start_ms ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before_end
        FROM transcript_segments t WHERE t.meeting_id = m.id
    ) z
) tx ON true
LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE u.content::text ~ {_ANY_LABEL}) AS leftover,
           count(*) FILTER (WHERE u.content::text ~ sp.named) AS leftover_named
    FROM meeting_summaries u WHERE u.meeting_id = m.id
) su ON true
WHERE m.deleted_at IS NULL AND m.status IN ('completed', 'failed')
  AND coalesce(m.ended_at, m.started_at, m.created_at) >= :since /*org*/
"""

# Cada corrección, en su reunión. El CASE asegura que solo se convierta a uuid
# lo que tiene forma de uuid (así se usa la clave primaria y nunca explota).
_CORRECTIONS_SQL = f"""
WITH a AS (
    SELECT action, CASE WHEN target_id ~ {_UUID} THEN target_id::uuid END AS target,
           detail->>'from_source' AS from_source
    FROM audit_logs
    WHERE created_at >= :since /*org*/
      AND action IN ('speaker.rename', 'transcript.edit', 'minutes.regenerate', 'transcript.reassign')
)
SELECT 'renames' AS kind, s.meeting_id, count(*) AS n
  FROM a JOIN speakers s ON s.id = a.target WHERE a.action = 'speaker.rename' GROUP BY 2
UNION ALL
SELECT 'text_edits', t.meeting_id, count(*)
  FROM a JOIN transcript_segments t ON t.id = a.target WHERE a.action = 'transcript.edit' GROUP BY 2
UNION ALL
SELECT 'regenerations', a.target, count(*) FROM a WHERE a.action = 'minutes.regenerate' GROUP BY 2
UNION ALL
SELECT 'reassigns', a.target, count(*) FROM a WHERE a.action = 'transcript.reassign' GROUP BY 2
UNION ALL
SELECT 'wrong_auto', s.meeting_id, count(*)
  FROM a JOIN speakers s ON s.id = a.target
  WHERE a.action = 'speaker.rename' AND a.from_source IN ('voz', 'dijo', 'ia') GROUP BY 2
"""

# Al unir dos personas, la que sobra se borra y el registro apunta a ella: ya
# no se sabe de qué reunión era. Se cuenta por el día en que se unió.
_MERGES_SQL = """
SELECT created_at AS at FROM audit_logs
WHERE created_at >= :since /*org*/ AND action = 'speaker.merge'
"""

_COST_SQL = """
SELECT meeting_id, sum(cost_usd) AS cost FROM usage_events
WHERE meeting_id = ANY(:ids) GROUP BY 1
"""

# El tope de Groq es de toda la instalación: no se filtra por sede.
_GROQ_SQL = """
SELECT (created_at AT TIME ZONE 'America/Argentina/Buenos_Aires')::date AS day, count(*) AS n
FROM usage_events
WHERE created_at >= :since AND kind = 'stt_live' AND provider = 'groq'
GROUP BY 1
"""

# Lo que escribió Echo (la última versión automática) contra lo que quedó.
_EDITS_SQL = """
SELECT x.meeting_id,
       (SELECT v.body_markdown FROM minutes_versions v
         WHERE v.minutes_id = x.id AND v.created_by IS NULL ORDER BY v.version DESC LIMIT 1) AS before,
       (SELECT v.body_markdown FROM minutes_versions v
         WHERE v.minutes_id = x.id AND v.version = x.current_version) AS after
FROM minutes x WHERE x.id = ANY(:ids)
"""

_RATINGS_SQL = """
SELECT meeting_id, ok, reasons FROM meeting_ratings WHERE meeting_id = ANY(:ids)
"""

_WORD = re.compile(r"\w+")


def changed_share(before: str | None, after: str | None) -> float | None:
    """Qué parte del acta cambió al editarla, de 0 a 1.

    Compara las palabras como bolsa (`quick_ratio`): no ve un párrafo movido de
    lugar, pero sí lo agregado, lo sacado y lo reescrito, y cuesta poco aunque
    el acta sea larga (la comparación exacta es cuadrática).
    """
    if not before or after is None:
        return None
    a, b = _WORD.findall(before.lower()), _WORD.findall(after.lower())
    if not a and not b:
        return 0.0
    return round(1 - SequenceMatcher(None, a, b, autojunk=False).quick_ratio(), 4)


def _json(value):
    """JSONB leído con SQL crudo: según el driver llega ya armado o como texto."""
    return json.loads(value) if isinstance(value, str) else value


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def meeting_fact(row: dict) -> dict:
    """Lo que se mide de una reunión, ya interpretado a partir de su fila."""
    timings = _json(row.get("timings")) or {}
    skipped = [str(item) for item in (_json(row.get("skipped")) or [])]
    empty = "sin_transcript" in skipped
    speakers = row.get("speakers") or 0
    # Lo que separó el pipeline; en reuniones anteriores al 28/10 (no lo
    # anotaba) vale lo que hay hoy, que es lo mismo salvo que hayan unido.
    stitched = _number(row.get("stitched"))
    people = int(stitched) if stitched is not None else (speakers or None)
    participants = row.get("participants") or 0
    # El acta arranca cuando termina de poner nombres (services/pipeline.py).
    acta_start = _number(timings.get("nombres"))
    if acta_start is None and timings.get("acta") is not None:
        acta_start = _number(timings.get("transcripcion"))
    has_minutes = row.get("minutes_id") is not None and (row.get("versions") or 0) > 0
    edited = has_minutes and (row.get("human_versions") or 0) > 0
    seconds = row.get("seconds") or 0
    words = int(row.get("words") or 0)
    # Una sola voz: solo en reuniones largas y con texto (una charla corta de
    # una persona sola es normal).
    one_voice = None
    if not empty and seconds >= ONE_VOICE_MIN_SECONDS and words >= ONE_VOICE_MIN_WORDS:
        one_voice = (row.get("top_words") or 0) / words >= ONE_VOICE_SHARE
    final_timings = _json(row.get("final_timings")) or {}
    tail = _number(final_timings.get("cola"))
    saved = _number(final_timings.get("guardado"))
    # La búsqueda va aparte: un índice que no se armó no le cambia nada a quien
    # mira el acta (25/11: OpenAI sin crédito marcaba "falló" el 100 %).
    search_failed = any(item.startswith("embeddings:") and item != "embeddings:no_configurado" for item in skipped)
    failed_steps = [
        item.split(":", 1)[0] for item in skipped if item != "sin_transcript" and not item.startswith("embeddings:")
    ]
    return {
        "id": row["id"],
        "at": row["at"],
        "seconds": row.get("seconds") or 0,
        "people": people,
        "extra": max(0, people - participants) if people and participants else None,
        "speakers": speakers,
        "auto": row.get("auto") or 0,
        "manual": row.get("manual") or 0,
        "unnamed": row.get("unnamed") or 0,
        "leftover_any": None if empty else bool(row.get("leftover_any")),
        "leftover_named": None if empty else bool(row.get("leftover_named")),
        "has_minutes": has_minutes,
        "minutes_id": row.get("minutes_id"),
        "edited": edited,
        "approved_untouched": has_minutes and row.get("minutes_status") == "approved" and not edited,
        "minutes_failed": row.get("minutes_id") is not None and row.get("generation_status") == "failed",
        "tasks": row.get("tasks") or 0,
        "tasks_confirmed": row.get("confirmed") or 0,
        "tasks_dismissed": row.get("dismissed") or 0,
        "acta_start": acta_start,
        "t_transcript": _number(timings.get("transcripcion")),
        "t_minutes": _number(timings.get("acta")),
        "t_total": _number(timings.get("total")),
        "empty": empty,
        "failed": row.get("status") == "failed"
        or row.get("people_status") == "failed"
        or row.get("generation_status") == "failed"
        or bool(failed_steps),
        "failed_steps": failed_steps,
        "search_failed": search_failed,
        "one_voice": one_voice,
        "gap": None if empty else (row.get("gaps") or 0) > 0,
        "wpm": round(words / (seconds / 60), 1) if not empty and seconds >= 120 else None,
        "t_tail": tail,
        "t_after_tail": round(saved - tail, 1) if saved is not None and tail is not None else None,
        "recorder_named": bool(row.get("recorder_named")) if row.get("has_recorder") and speakers else None,
        "title": row.get("title"),
        "organization": row.get("organization"),
        # Lo que se suma después, de las otras consultas.
        "renames": 0, "text_edits": 0, "regenerations": 0, "reassigns": 0, "wrong_auto": 0,
        "cost": 0.0, "changed": None, "ratings": [],
    }


def _share(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _mean(values: list[float], digits: int = 2) -> float | None:
    return round(sum(values) / len(values), digits) if values else None


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def summarize(facts: list[dict], merges: int = 0, groq_peak: int | None = None) -> dict:
    """Las métricas de un grupo de reuniones (una semana, un día o un período).

    Devuelve `values` (clave de METRICS → número o None si no hay con qué
    calcularlo) y `samples` (sobre cuántos casos salió cada número).
    """
    values: dict[str, float | None] = {}
    samples: dict[str, int] = {}

    def put(key: str, value: float | None, sample: int) -> None:
        values[key] = value
        samples[key] = sample

    count = len(facts)
    heard = [fact for fact in facts if not fact["empty"]]
    put("meetings", count, count)
    put("audio_hours", round(sum(fact["seconds"] for fact in facts) / 3600, 1), count)

    extra = [fact["extra"] for fact in facts if fact["extra"] is not None]
    put("extra_people", _mean(extra), len(extra))
    put("inflated", _share(sum(1 for value in extra if value > 0), len(extra)), len(extra))
    people = [fact["people"] for fact in facts if fact["people"]]
    put("people", _mean(people, 1), len(people))
    put("merges", round(100 * merges / count, 1) if count else None, count)
    speakers = sum(fact["speakers"] for fact in facts)
    put("auto_named", _share(sum(fact["auto"] for fact in facts), speakers), speakers)
    put("manual_named", _share(sum(fact["manual"] for fact in facts), speakers), speakers)
    put("unnamed", _share(sum(fact["unnamed"] for fact in facts), speakers), speakers)
    put("renames", _mean([fact["renames"] for fact in heard]), len(heard))
    put("reassigns", _mean([fact["reassigns"] for fact in heard]), len(heard))
    # Los corregidos ya no cuentan como automáticos: el total es la suma.
    guessed = sum(fact["auto"] + fact["wrong_auto"] for fact in facts)
    put("wrong_auto", _share(sum(fact["wrong_auto"] for fact in facts), guessed), guessed)
    recorders = [fact["recorder_named"] for fact in facts if fact["recorder_named"] is not None]
    put("recorder_named", _share(sum(1 for value in recorders if value), len(recorders)), len(recorders))
    put("leftover_named", _share(sum(1 for fact in heard if fact["leftover_named"]), len(heard)), len(heard))
    put("leftover_any", _share(sum(1 for fact in heard if fact["leftover_any"]), len(heard)), len(heard))

    with_minutes = [fact for fact in facts if fact["has_minutes"]]
    put("minutes_edited", _share(sum(1 for fact in with_minutes if fact["edited"]), len(with_minutes)), len(with_minutes))
    changed = [fact["changed"] for fact in with_minutes if fact["changed"] is not None]
    put("minutes_changed", round(100 * sum(changed) / len(changed), 1) if changed else None, len(changed))
    put(
        "approved_untouched",
        _share(sum(1 for fact in with_minutes if fact["approved_untouched"]), len(with_minutes)),
        len(with_minutes),
    )
    put("regenerations", round(100 * sum(fact["regenerations"] for fact in facts) / count, 1) if count else None, count)
    tried = [fact for fact in facts if fact["minutes_id"] is not None]
    put("minutes_failed", _share(sum(1 for fact in tried if fact["minutes_failed"]), len(tried)), len(tried))

    tasks = sum(fact["tasks"] for fact in facts)
    put("tasks", _mean([fact["tasks"] for fact in heard], 1), len(heard))
    put("tasks_confirmed", _share(sum(fact["tasks_confirmed"] for fact in facts), tasks), tasks)
    put("tasks_dismissed", _share(sum(fact["tasks_dismissed"] for fact in facts), tasks), tasks)
    put("text_edits", _mean([fact["text_edits"] for fact in heard]), len(heard))

    for key in ("one_voice", "gap"):
        known = [fact[key] for fact in facts if fact[key] is not None]
        put(key, _share(sum(1 for value in known if value), len(known)), len(known))
    rates = [fact["wpm"] for fact in facts if fact["wpm"] is not None]
    put("wpm", _median(rates), len(rates))

    starts = [fact["acta_start"] for fact in facts if fact["acta_start"] is not None]
    put("acta_start", _median(starts), len(starts))
    put("acta_start_goal", _share(sum(1 for value in starts if value < ACTA_START_GOAL_SECONDS), len(starts)), len(starts))
    for key in ("t_tail", "t_after_tail", "t_transcript", "t_minutes", "t_total"):
        times = [fact[key] for fact in facts if fact[key] is not None]
        put(key, _median(times), len(times))
        if key == "t_total":
            put("t_total_worst", round(max(times), 1) if times else None, len(times))

    put("failed", _share(sum(1 for fact in facts if fact["failed"]), count), count)
    put("empty", _share(len(facts) - len(heard), count), count)
    put("search_failed", _share(sum(1 for fact in facts if fact["search_failed"]), count), count)
    cost = sum(fact["cost"] for fact in facts)
    put("cost_meeting", round(cost / count, 3) if count else None, count)
    real = [fact for fact in facts if 0 < fact["seconds"] <= MAX_REAL_SECONDS]
    hours = sum(fact["seconds"] for fact in real) / 3600
    put("cost_hour", round(sum(fact["cost"] for fact in real) / hours, 3) if hours else None, len(real))
    put("groq_peak", groq_peak, 1 if groq_peak is not None else 0)

    ratings = [ok for fact in facts for ok, _ in fact["ratings"]]
    put("thumbs_up", _share(sum(1 for ok in ratings if ok), len(ratings)), len(ratings))
    put("thumbs", len(ratings), len(ratings))
    return {"values": values, "samples": samples}


def _local(moment: datetime) -> datetime:
    return moment.astimezone(AR)


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _bucket(start: datetime, end: datetime, label: str, facts, merges, groq) -> dict:
    """Un período [start, end) con sus métricas y los cambios que cayeron adentro."""
    inside = [fact for fact in facts if start <= fact["at"] < end]
    merged = sum(1 for at in merges if start <= at < end)
    days = [n for day, n in groq.items() if start.date() <= day <= (end - timedelta(seconds=1)).astimezone(AR).date()]
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "changes": [
            index for index, change in enumerate(CHANGES)
            if start <= datetime.fromisoformat(change["at"]) < end
        ],
        **summarize(inside, merged, max(days) if days else None),
    }


def meeting_problems(fact: dict) -> list[str]:
    """Lo que conviene mirar de una reunión, en palabras: para cuando avisan de un problema."""
    problems = []
    if fact["failed"]:
        steps = ", ".join(sorted(set(fact["failed_steps"])))
        problems.append(f"Falló algún paso ({steps})" if steps else "Falló el procesamiento")
    if fact["empty"]:
        problems.append("Terminó sin transcripción")
    if fact["one_voice"]:
        problems.append("Se escucha a una sola persona")
    if fact["gap"]:
        problems.append(f"Tiene huecos de más de {GAP_MS // 1000} s sin texto")
    if fact["acta_start"] is not None and fact["acta_start"] > SLOW_ACTA_SECONDS:
        problems.append(f"El acta tardó {round(fact['acta_start'])} s en arrancar")
    if fact["extra"] is not None and fact["extra"] >= EXTRA_PEOPLE_ALERT:
        problems.append(f"{fact['extra']} personas más que las cargadas")
    if fact["recorder_named"] is False:
        problems.append("Quien grabó quedó sin nombre")
    if any(not ok for ok, _ in fact["ratings"]):
        reasons = sorted({RATING_REASONS.get(why, why) for ok, whys in fact["ratings"] if not ok for why in (whys or [])})
        problems.append("Dijeron que no salió bien" + (f": {', '.join(reasons).lower()}" if reasons else ""))
    return problems


def review_list(facts: list[dict], since: datetime) -> list[dict]:
    """Las reuniones recientes con algo para mirar, la más nueva primero."""
    out = []
    for fact in sorted(facts, key=lambda item: item["at"] or since, reverse=True):
        if fact["at"] is None or fact["at"] < since:
            continue
        problems = meeting_problems(fact)
        if problems:
            out.append({
                "id": str(fact["id"]), "at": fact["at"].isoformat(), "title": fact["title"],
                "organization": fact.get("organization"), "minutes": round(fact["seconds"] / 60), "problems": problems,
            })
        if len(out) >= ALERTS_LIMIT:
            break
    return out


def _day_label(day: date) -> str:
    return f"{day.day}/{day.month}"


def build_report(facts: list[dict], merges: list[datetime], groq: dict[date, int], since: date, now: datetime) -> dict:
    """Arma las tres vistas: por semana, por día y entre cambios."""
    now = _local(now)

    def at_midnight(day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=AR)

    weeks = []
    day = _week_start(since)
    while day <= now.date():
        last = min(day + timedelta(days=6), now.date())
        weeks.append(_bucket(
            at_midnight(day), at_midnight(day + timedelta(days=7)),
            f"{_day_label(day)} al {_day_label(last)}", facts, merges, groq,
        ))
        day += timedelta(days=7)

    days = []
    day = max(since, now.date() - timedelta(days=DAYS - 1))
    while day <= now.date():
        days.append(_bucket(at_midnight(day), at_midnight(day + timedelta(days=1)), _day_label(day), facts, merges, groq))
        day += timedelta(days=1)

    # Entre cambios: de un cambio al siguiente. Un tramo sin reuniones (dos
    # deploys seguidos) no se muestra y su cambio se evalúa junto con el del
    # tramo que sigue; el último se muestra siempre ("todavía no hay datos").
    origin = at_midnight(since)
    inside = [
        (moment, index)
        for index, moment in enumerate(datetime.fromisoformat(change["at"]) for change in CHANGES)
        if origin < moment <= now
    ]
    edges = [origin] + [moment for moment, _ in inside] + [now + timedelta(seconds=1)]
    periods: list[dict] = []
    pending: list[int] = []
    for position, (start, end) in enumerate(zip(edges, edges[1:])):
        final = position == len(edges) - 2
        opened = [index for moment, index in inside if moment == start]
        label = (
            f"Desde el {_day_label(start.date())}" if final and position
            else f"{_day_label(start.date())} al {_day_label(_local(end - timedelta(seconds=1)).date())}"
        )
        bucket = _bucket(start, end, label, facts, merges, groq)
        if not bucket["values"]["meetings"] and not final:
            pending += opened
            continue
        # Los cambios que abren el tramo: son los que se evalúan en él.
        bucket["changes"] = pending + opened
        pending = []
        periods.append(bucket)

    reasons = Counter(
        reason for fact in facts for ok, why in fact["ratings"] if not ok for reason in (why or [])
    )
    return {
        "since": since.isoformat(),
        "min_sample": MIN_SAMPLE,
        "groq_daily_cap": GROQ_DAILY_CAP,
        "metrics": METRICS,
        "changes": CHANGES,
        "weeks": weeks,
        "days": days,
        "periods": periods,
        "review": review_list(facts, at_midnight(now.date() - timedelta(days=DAYS - 1))),
        "thumbs_down_reasons": [
            {"key": key, "label": RATING_REASONS.get(key, key), "count": n} for key, n in reasons.most_common()
        ],
    }



def _rows(result) -> list[dict]:
    return [dict(row._mapping) for row in result]


async def load_ratings(db: AsyncSession, ids: list[uuid.UUID]) -> list[dict]:
    return _rows(await db.execute(text(_RATINGS_SQL), {"ids": ids}))


async def quality_report(
    db: AsyncSession, weeks: int = DEFAULT_WEEKS, org_id: uuid.UUID | None = None, now: datetime | None = None
) -> dict:
    """El informe del panel: las últimas `weeks` semanas, de una sede o de todas."""
    now = now or datetime.now(UTC)
    weeks = max(1, min(weeks, MAX_WEEKS))
    since = _week_start(_local(now).date()) - timedelta(weeks=weeks - 1)
    start = datetime(since.year, since.month, since.day, tzinfo=AR)
    params: dict = {"since": start}
    if org_id:
        params["org"] = org_id

    def scoped(sql: str, column: str) -> str:
        return sql.replace("/*org*/", f"AND {column} = :org" if org_id else "")

    facts = {
        row["id"]: meeting_fact(row)
        for row in _rows(await db.execute(text(scoped(_MEETINGS_SQL, "m.organization_id")), params))
    }
    ids = list(facts)
    # Una corrección de una reunión de otra sede o de antes del rango no entra:
    # solo suma si la reunión está entre las que se cargaron arriba.
    for row in _rows(await db.execute(text(scoped(_CORRECTIONS_SQL, "organization_id")), params)):
        fact = facts.get(row["meeting_id"])
        if fact:
            fact[row["kind"]] += row["n"]
    merges = [row["at"] for row in _rows(await db.execute(text(scoped(_MERGES_SQL, "organization_id")), params))]
    groq = {
        row["day"]: row["n"] for row in _rows(await db.execute(text(_GROQ_SQL), {"since": start}))
    }
    if ids:
        for row in _rows(await db.execute(text(_COST_SQL), {"ids": ids})):
            facts[row["meeting_id"]]["cost"] = float(row["cost"] or 0)
        edited = [fact["minutes_id"] for fact in facts.values() if fact["edited"]]
        if edited:
            for row in _rows(await db.execute(text(_EDITS_SQL), {"ids": edited})):
                facts[row["meeting_id"]]["changed"] = changed_share(row["before"], row["after"])
        for row in await load_ratings(db, ids):
            facts[row["meeting_id"]]["ratings"].append((row["ok"], _json(row["reasons"])))
    return build_report(list(facts.values()), merges, groq, since, now)
