"""Mediciones de uso: qué se guarda, qué se descarta y qué cuenta el reporte."""
import uuid

import pytest
from conftest import EchoTestUser
from test_levels import _sql, _sql_rows

from echo_api.config import get_settings
from echo_api.services import ui_usage

TOKEN = "clave-de-lectura-del-reporte-de-uso-1234"


@pytest.fixture(autouse=True)
def no_catalog(monkeypatch):
    """Sin salir a la red: el catálogo lo publica la web."""

    async def catalog():
        return {"pages": ["/", "/reports"], "controls": ["Layout · Buscar", "Reports · CSV", "Detalle · Pestañas"]}

    monkeypatch.setattr(ui_usage, "fetch_catalog", catalog)
    _sql("DELETE FROM ui_events")


def _send(user, *events, session=None, **extra):
    body = {
        "session": session or str(uuid.uuid4()),
        "device": "desktop",
        "events": [{"view": 1, "page": "/", "ago_ms": 0, **event} for event in events],
        **extra,
    }
    response = user.client.post("/api/ui-events", json=body, headers=user.headers)
    assert response.status_code == 204, response.text


def _rows(columns: str) -> list[tuple]:
    return _sql_rows(f"SELECT {columns} FROM ui_events ORDER BY id")


def _report(client, monkeypatch, query: str = "") -> dict:
    monkeypatch.setattr(get_settings(), "usage_report_token", TOKEN)
    response = client.get(f"/api/usage-report{query}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200, response.text
    return response.json()


def test_no_guarda_quien_fue_ni_datos(user):
    meeting = str(uuid.uuid4())
    _send(
        user,
        {"kind": "page", "page": "/meetings/:id?tab=minutes", "via": "click", "target": "Menú · Reuniones"},
        {"kind": "page", "page": f"/meetings/{meeting}"},
        {"kind": "page", "page": "/search?q=Allegra"},
        {"kind": "click", "target": "ana@colegio.edu"},
        {"kind": "error", "target": "No se encontró a Allegra"},
        {"kind": "leave", "ms": 10, "seen": ["Layout · Buscar", "<b>", "ana@colegio.edu"]},
    )
    assert _rows("kind, page, target, seen") == [
        ("page", "/meetings/:id?tab=minutes", "Menú · Reuniones", None),
        ("error", "/", "Error", None),
        ("leave", "/", None, ["Layout · Buscar"]),
    ]
    person, role = _rows("person, role")[0]
    assert role == "owner"
    assert len(person) == 16 and person not in user.user_id.replace("-", "")


def test_la_accion_se_guarda_con_la_ruta_de_la_api(user):
    _send(
        user,
        {"kind": "action", "target": "POST /api/meetings/:id/finish", "ok": True, "ms": 120},
        {"kind": "action", "target": "POST /api/families/Allegra-Munafo/inventada/x", "ok": True},
        {"kind": "action", "target": "TRACE /api/meetings"},
    )
    assert _rows("target, ok, ms") == [("POST /api/meetings/{meeting_id}/finish", True, 120)]


def test_no_mide_hasta_que_se_cierra_el_aviso(user):
    _sql(
        "INSERT INTO notifications (id, user_id, organization_id, kind, title, created_at, updated_at)"
        " VALUES (gen_random_uuid(), :u, :o, 'announcement:mediciones_de_uso', 'Aviso', now(), now())",
        u=user.user_id, o=user.org_id,
    )
    _send(user, {"kind": "page"})
    assert _rows("kind") == []
    _sql("UPDATE notifications SET read_at = now() WHERE user_id = :u", u=user.user_id)
    _send(user, {"kind": "page"})
    assert _rows("kind") == [("page",)]


def test_no_acepta_la_sede_de_otro(client, user):
    other = EchoTestUser(client, name="Otra", org_name="Otra sede")
    user_headers = {**user.headers, "X-Organization-Id": other.org_id}
    body = {"session": str(uuid.uuid4()), "device": "mobile", "events": [{"kind": "page", "view": 1, "page": "/", "ago_ms": 0}]}
    assert client.post("/api/ui-events", json=body, headers=user_headers).status_code == 204
    assert _rows("organization_id, role") == [(None, None)]


def test_reporte(client, user, monkeypatch):
    other = EchoTestUser(client, name="Beto", org_name="Sede B")
    session = str(uuid.uuid4())
    _send(
        user,
        {"kind": "page", "view": 1, "via": "direct"},
        {"kind": "click", "view": 1, "target": "Layout · Buscar", "ago_ms": 1500},
        {"kind": "click", "view": 1, "target": "Layout · Buscar", "ago_ms": 1000},
        {"kind": "click", "view": 1, "target": "Layout · Buscar", "ago_ms": 500},
        {"kind": "leave", "view": 1, "ms": 2000, "seen": ["Layout · Buscar", "Layout · Menú"]},
        {"kind": "leave", "view": 1, "ms": 2000, "seen": ["Layout · Buscar"]},
        {"kind": "page", "view": 2, "page": "/tasks", "from_page": "/", "via": "click", "target": "Menú · Mi trabajo"},
        {"kind": "action", "view": 2, "page": "/tasks", "target": "POST /api/meetings", "ok": False, "ms": 50},
        session=session,
    )
    for view in range(1, 11):
        _send(other, {"kind": "page", "view": view, "via": "direct"},
              {"kind": "leave", "view": view, "ms": 60_000,
               "seen": ["Layout · Buscar", "Layout · Menú", "Detalle · Pestañas › acta"]})
    data = _report(client, monkeypatch)

    assert (data["totals"]["people"], data["totals"]["page_views"], data["totals"]["clicks"]) == (2, 12, 3)
    home, tasks = data["pages"]
    assert (home["page"], home["views"], home["reach_pct"], home["short_views"]) == ("/", 11, 100, 1)
    assert home["median_seconds"] == 60
    assert tasks["reach_pct"] == 50
    assert tasks["arrivals"] == [
        {"via": "click", "from_page": "/", "control": "Menú · Mi trabajo", "times": 1, "people": 1}
    ]
    [search] = data["controls"]
    # Se vio en 11 pantallas y se tocó en una, aunque fueran tres toques.
    assert (search["clicks"], search["people"], search["views_seen"], search["click_rate_pct"]) == (3, 1, 11, 9.1)
    ignored = {item["control"]: item["views_seen"] for item in data["seen_not_clicked"]}
    assert ignored == {"Layout · Menú": 11, "Detalle · Pestañas › acta": 10}
    assert data["never_seen"] == {"pages": ["/reports"], "controls": ["Reports · CSV"]}
    assert data["actions"] == [
        {"action": "POST /api/meetings", "times": 1, "people": 1, "failed": 1, "median_ms": 50}
    ]
    assert data["repeated_clicks"] == [{"control": "Layout · Buscar", "page": "/", "sessions": 1, "people": 1}]

    assert _report(client, monkeypatch, f"?org_id={user.org_id}")["totals"]["people"] == 1


def test_las_cuentas_de_becode_no_cuentan(client, user, monkeypatch):
    _sql("UPDATE users SET is_superadmin = true WHERE id = :id", id=user.user_id)
    _send(user, {"kind": "page"})
    assert _report(client, monkeypatch)["totals"]["people"] == 0
    assert _report(client, monkeypatch, "?include_staff=true")["totals"]["people"] == 1


def test_quien_puede_leer_el_reporte(client, user, monkeypatch):
    assert client.get("/api/usage-report").status_code == 401
    assert client.get("/api/usage-report", headers=user.headers).status_code == 404
    # Sin clave configurada, o con una corta, no alcanza con mandar lo mismo.
    for weak in ("", "corta"):
        monkeypatch.setattr(get_settings(), "usage_report_token", weak)
        assert client.get("/api/usage-report", headers={"Authorization": f"Bearer {weak}"}).status_code == 401
    _sql("UPDATE users SET is_superadmin = true WHERE id = :id", id=user.user_id)
    assert client.get("/api/usage-report", headers=user.headers).status_code == 200


def test_borra_lo_viejo(client, user):
    import asyncio

    _send(user, {"kind": "page"}, {"kind": "page"})
    _sql("UPDATE ui_events SET at = now() - interval '181 days' WHERE id = (SELECT min(id) FROM ui_events)")
    assert asyncio.run(ui_usage.cleanup()) == 1
    assert len(_rows("id")) == 1
