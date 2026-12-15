"""El reporte se descarga en CSV que abre Excel en castellano."""
from conftest import EchoTestUser


def test_reporte_en_csv(client):
    user = EchoTestUser(client, name="Directora", org_name="Org Reporte CSV")
    client.post("/api/meetings", json={"title": "Entrevista"}, headers=user.headers)

    response = client.get("/api/reports/overview.csv", headers=user.headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    body = response.content.decode("utf-8")
    # BOM para que Excel lea las tildes, y punto y coma como separador.
    assert body.startswith("﻿")
    assert "Reuniones;1" in body
    assert "Les falta clasificación;1" in body
    assert "Por familia" in body and "Por motivo" in body


def test_reporte_csv_es_de_la_propia_organizacion(client):
    ajena = EchoTestUser(client, name="Otra", org_name="Org Ajena CSV")
    client.post("/api/meetings", json={"title": "Ajena"}, headers=ajena.headers)
    propia = EchoTestUser(client, name="Propia", org_name="Org Propia CSV")
    body = client.get("/api/reports/overview.csv", headers=propia.headers).content.decode("utf-8")
    assert "Reuniones;0" in body
