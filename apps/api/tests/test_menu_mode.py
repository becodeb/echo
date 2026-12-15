"""Menú por organización: colegio, empresa o ambas (sólo cambia lo que se ve)."""
import uuid

from conftest import EchoTestUser


def _org(client, user):
    me = client.get("/api/auth/me", headers=user.headers).json()
    return next(org for org in me["organizations"] if org["id"] == user.org_id)


def test_arranca_en_ambas_y_el_admin_lo_cambia(client):
    owner = EchoTestUser(client, name="Directora", org_name="Org Menú")
    assert _org(client, owner)["menu_mode"] == "ambas"

    response = client.put("/api/org/menu-mode", json={"mode": "colegio"}, headers=owner.headers)
    assert response.status_code == 200, response.text
    assert _org(client, owner)["menu_mode"] == "colegio"

    assert client.put("/api/org/menu-mode", json={"mode": "otra"}, headers=owner.headers).status_code == 422


def test_un_miembro_no_lo_cambia(client):
    owner = EchoTestUser(client, name="Dueña", org_name="Org Menú 2")
    email = f"miembro-{uuid.uuid4().hex[:8]}@test.echo"
    token = client.post(
        "/api/org/invites", json={"email": email, "role": "member"}, headers=owner.headers
    ).json()["token"]
    member_token = client.post(
        "/api/auth/register", json={"email": email, "password": "password123", "name": "Miembro"}
    ).json()["access_token"]
    client.post(
        "/api/auth/invites/accept",
        json={"token": token},
        headers={"Authorization": f"Bearer {member_token}"},
    )
    response = client.put(
        "/api/org/menu-mode",
        json={"mode": "empresa"},
        headers={"Authorization": f"Bearer {member_token}", "X-Organization-Id": owner.org_id},
    )
    assert response.status_code == 403
