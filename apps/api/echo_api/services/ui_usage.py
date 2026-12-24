"""Mediciones de uso de la interfaz: qué se guarda y qué se cuenta.

Sirven para decidir qué mejorar: lo que nadie toca no tiene que molestar, lo
que se usa todo el tiempo tiene que estar a mano. Regla: nunca entra contenido
de reuniones ni datos personales. La web manda patrones de página ("/meetings/:id")
y nombres de botones que salen del código, no de la pantalla (apps/web/vite/uiIds.ts),
y acá se descarta todo lo que no tenga esa forma.

El reporte está explicado en docs/mediciones.md.
"""
import asyncio
import hashlib
import hmac
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import Match

from ..config import get_settings
from ..db import SessionLocal
from ..models import UiEvent

log = logging.getLogger("echo.ui_usage")

RETENTION_DAYS = 180
CLEANUP_EVERY_SECONDS = 24 * 3600
STAFF_ROLE = "becode"

# Letras, guiones y ":id": un identificador o un token no pasan.
PAGE = re.compile(r"/(?:[a-z-]+|:id)?(?:/(?:[a-z-]+|:id)){0,3}(?:\?tab=[a-z-]{1,24})?")
# "Archivo · Texto del botón", con el sufijo de la opción elegida.
CONTROL = re.compile(r"[\w/-]{1,50} · [^@<>\n]{1,100}")
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}

# Un botón que se vio tantas veces sin que nadie lo toque ya dice algo.
IGNORED_MIN_VIEWS = 10
# Tres toques seguidos al mismo botón: algo no respondió.
RAGE_CLICKS = 3
RAGE_WINDOW_SECONDS = 2


def person_code(user_id: uuid.UUID) -> str:
    """El mismo código siempre para la misma persona, sin poder volver a ella."""
    key = f"ui-usage:{get_settings().jwt_secret}".encode()
    return hmac.new(key, user_id.bytes, hashlib.sha256).hexdigest()[:16]


def clean_page(page: str | None) -> str | None:
    return page if page and len(page) <= 80 and PAGE.fullmatch(page) else None


def clean_control(control: str | None) -> str | None:
    return control if control and CONTROL.fullmatch(control) else None


def route_template(target: str | None) -> str | None:
    """"POST /api/meetings/:id/finish" → la ruta tal como está declarada en la API.

    Sale de las rutas de FastAPI y no de lo que mandó la web: así es imposible
    que quede guardado un dato que venía en la dirección.
    """
    from ..main import app

    method, _, path = (target or "").partition(" ")
    if method not in METHODS or not path.startswith("/api/"):
        return None
    scope = {"type": "http", "method": method, "path": path, "headers": []}
    for route in app.routes:
        if route.matches(scope)[0] == Match.FULL:
            return f"{method} {route.path}"
    return None


async def cleanup() -> int:
    async with SessionLocal() as db:
        limit = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
        result = await db.execute(delete(UiEvent).where(UiEvent.at < limit))
        await db.commit()
        return result.rowcount


async def cleanup_loop() -> None:
    while True:
        try:
            await cleanup()
        except Exception:  # noqa: BLE001 - el loop nunca se cae
            log.exception("limpieza de mediciones de uso fallida")
        await asyncio.sleep(CLEANUP_EVERY_SECONDS)


async def fetch_catalog() -> dict | None:
    """Todas las pantallas y botones que existen (los lista el build de la web)."""
    try:
        async with httpx.AsyncClient(timeout=4) as http:
            response = await http.get(get_settings().web_origin.rstrip("/") + "/ui-catalog.json")
            response.raise_for_status()
            data = response.json()
        return {"pages": list(data["pages"]), "controls": list(data["controls"])}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("no se pudo leer el catálogo de la web: %s", exc)
        return None


# Las filas del período. Todo el reporte sale de acá.
_EVENTS = """
WITH e AS (
    SELECT * FROM ui_events
    WHERE at >= :since
      AND (:staff OR role IS DISTINCT FROM 'becode')
      AND (CAST(:org AS uuid) IS NULL OR organization_id = CAST(:org AS uuid))
)
"""

_TOTALS = """
SELECT count(DISTINCT person) AS people, count(DISTINCT session) AS sessions,
       count(*) FILTER (WHERE kind = 'page') AS page_views,
       count(*) FILTER (WHERE kind = 'click') AS clicks,
       min(at) AS first_event, max(at) AS last_event
FROM e
"""

_WEEKS = """
SELECT to_char(date_trunc('week', at AT TIME ZONE 'America/Argentina/Buenos_Aires'), 'YYYY-MM-DD') AS week,
       count(DISTINCT person) AS people, count(DISTINCT session) AS sessions,
       count(*) FILTER (WHERE kind = 'page') AS page_views
FROM e GROUP BY 1 ORDER BY 1
"""

_AUDIENCE = """
SELECT coalesce(role, 'sin sede') AS role, device, installed,
       count(DISTINCT person) AS people, count(DISTINCT session) AS sessions
FROM e GROUP BY 1, 2, 3 ORDER BY people DESC, sessions DESC
"""

_PAGES = """
, time AS (
    SELECT session, view, page, sum(ms) AS ms FROM e WHERE kind = 'leave' GROUP BY 1, 2, 3
)
SELECT p.page, count(*) AS views, count(DISTINCT p.person) AS people,
       count(*) FILTER (WHERE p.device = 'mobile') AS mobile_views,
       round((percentile_cont(0.5) WITHIN GROUP (ORDER BY t.ms) / 1000)::numeric, 1)::float AS median_seconds,
       count(*) FILTER (WHERE t.ms < 5000) AS short_views
FROM e p LEFT JOIN time t USING (session, view, page)
WHERE p.kind = 'page' GROUP BY p.page ORDER BY views DESC, p.page
"""

_ARRIVALS = """
SELECT page, via, from_page, target AS control, count(*) AS times, count(DISTINCT person) AS people
FROM e WHERE kind = 'page' GROUP BY 1, 2, 3, 4 ORDER BY page, times DESC
"""

# Se junta por pantalla abierta: "de cada 100 veces que se vio, se tocó en N".
_CONTROLS = """
, shown AS (
    SELECT DISTINCT person, session, view, page, jsonb_array_elements_text(seen) AS control
    FROM e WHERE kind = 'leave' AND seen IS NOT NULL
), clicked AS (
    SELECT person, session, view, page, target AS control, count(*) AS clicks
    FROM e WHERE kind = 'click' GROUP BY 1, 2, 3, 4, 5
), both_ AS (
    SELECT person, session, view, page, control, coalesce(clicks, 0) AS clicks
    FROM shown FULL JOIN clicked USING (person, session, view, page, control)
)
SELECT control, sum(clicks)::int AS clicks, count(DISTINCT person) FILTER (WHERE clicks > 0) AS people,
       count(*) AS views_seen, count(DISTINCT person) AS people_seen,
       count(*) FILTER (WHERE clicks > 0) AS views_clicked,
       array_agg(DISTINCT page) AS pages
FROM both_ GROUP BY control ORDER BY clicks DESC, views_seen DESC, control
"""

_ACTIONS = """
SELECT target AS action, count(*) AS times, count(DISTINCT person) AS people,
       count(*) FILTER (WHERE ok IS FALSE) AS failed,
       round((percentile_cont(0.5) WITHIN GROUP (ORDER BY ms))::numeric)::int AS median_ms
FROM e WHERE kind = 'action' GROUP BY 1 ORDER BY times DESC, action
"""

_ERRORS = """
SELECT page, target AS error, count(*) AS times, count(DISTINCT person) AS people
FROM e WHERE kind = 'error' GROUP BY 1, 2 ORDER BY times DESC
"""

_RAGE = """
, c AS (
    SELECT page, target, person, session, at,
           lag(at, :before) OVER (PARTITION BY session, view, target ORDER BY at, id) AS earlier
    FROM e WHERE kind = 'click'
)
SELECT target AS control, page, count(DISTINCT session) AS sessions, count(DISTINCT person) AS people
FROM c WHERE at - earlier <= make_interval(secs => :window) GROUP BY 1, 2 ORDER BY sessions DESC, control
"""


def _missing(existing: list[str], used: set[str]) -> list[str]:
    """Lo del catálogo que no apareció. Un grupo de pestañas u opciones cuenta
    como visto si se vio cualquiera de sus opciones ("Tabs › summary")."""
    bases = {name.split(" › ")[0] for name in used} | used
    return sorted(name for name in existing if name not in bases)


async def report(db: AsyncSession, days: int, org_id: uuid.UUID | None = None, staff: bool = False) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    params = {"since": since, "org": str(org_id) if org_id else None, "staff": staff}

    async def rows(query: str, **extra) -> list[dict]:
        result = await db.execute(text(_EVENTS + query), {**params, **extra})
        return [dict(row) for row in result.mappings()]

    totals = (await rows(_TOTALS))[0]
    active = totals["people"]
    arrivals: dict[str, list[dict]] = {}
    for row in await rows(_ARRIVALS):
        page = arrivals.setdefault(row.pop("page"), [])
        if len(page) < 8:
            page.append(row)
    pages = await rows(_PAGES)
    for page in pages:
        page["reach_pct"] = round(100 * page["people"] / active) if active else 0
        page["arrivals"] = arrivals.get(page["page"], [])
    controls = await rows(_CONTROLS)
    for control in controls:
        control["click_rate_pct"] = round(100 * control.pop("views_clicked") / control["views_seen"], 1)
    catalog = await fetch_catalog()
    return {
        "since": since.isoformat(),
        "days": days,
        "totals": {**totals, "first_event": _iso(totals["first_event"]), "last_event": _iso(totals["last_event"])},
        "weeks": await rows(_WEEKS),
        "audience": await rows(_AUDIENCE),
        "pages": pages,
        "controls": [control for control in controls if control["clicks"]],
        "seen_not_clicked": [
            {"control": c["control"], "views_seen": c["views_seen"], "people_seen": c["people_seen"], "pages": c["pages"]}
            for c in controls
            if not c["clicks"] and c["views_seen"] >= IGNORED_MIN_VIEWS
        ],
        # Nulo si no se pudo leer el catálogo: no es lo mismo que "se vio todo".
        "never_seen": {
            "pages": _missing(catalog["pages"], {page["page"].split("?")[0] for page in pages}),
            "controls": _missing(catalog["controls"], {control["control"] for control in controls}),
        } if catalog else None,
        "actions": await rows(_ACTIONS),
        "repeated_clicks": await rows(_RAGE, before=RAGE_CLICKS - 1, window=RAGE_WINDOW_SECONDS),
        "errors": await rows(_ERRORS),
    }


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None
