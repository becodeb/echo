"""Medidor de calidad: lo que cuenta de cada reunión, cómo lo agrupa y quién lo ve."""
import json
import uuid
from datetime import UTC, date, datetime, timedelta

from conftest import EchoTestUser
from test_levels import _sql

from echo_api.services import quality


def _superadmin(client) -> EchoTestUser:
    admin = EchoTestUser(client, name="Becode", org_name="Sede Becode")
    _sql("UPDATE users SET is_superadmin = true WHERE id = :id", id=admin.user_id)
    return admin


def _auth(user) -> dict:
    return {"Authorization": f"Bearer {user.token}"}


def _finished(client, owner, title: str, days_ago: float = 0.01, people: int | None = None,
              timings: dict | None = None, skipped: list | None = None) -> str:
    """Una reunión ya procesada, terminada hace `days_ago` días."""
    meeting = client.post("/api/meetings", json={"title": title}, headers=owner.headers).json()
    state = {"stage": "done", "skipped": skipped or [], **({"timings": timings} if timings else {})}
    meta = {"people_stitch": {"people": people}} if people is not None else {}
    _sql(
        "UPDATE meetings SET status = 'completed', duration_seconds = 1800,"
        " ended_at = now() - make_interval(secs => :ago), processing_state = CAST(:state AS jsonb),"
        " meta = CAST(:meta AS jsonb) WHERE id = :id",
        id=meeting["id"], ago=days_ago * 86400, state=json.dumps(state), meta=json.dumps(meta),
    )
    return meeting["id"]


def _speaker(meeting_id: str, label: str, name: str | None = None, source: str | None = None) -> str:
    speaker_id = str(uuid.uuid4())
    _sql(
        "INSERT INTO speakers (id, meeting_id, label, display_name, name_source, color, created_at, updated_at)"
        " VALUES (:id, :m, :label, :name, :source, '#6366f1', now(), now())",
        id=speaker_id, m=meeting_id, label=label, name=name, source=source,
    )
    return speaker_id


def _participants(meeting_id: str, *names: str) -> None:
    for name in names:
        _sql(
            "INSERT INTO meeting_participants (id, meeting_id, name, created_at, updated_at)"
            " VALUES (gen_random_uuid(), :m, :name, now(), now())",
            m=meeting_id, name=name,
        )


def _minutes(meeting_id: str, org_id: str, body: str, status: str = "draft") -> None:
    _sql(
        "INSERT INTO minutes (id, meeting_id, organization_id, status, current_version, generation_status,"
        " created_at, updated_at) VALUES (gen_random_uuid(), :m, :o, :status, 1, 'ok', now(), now())",
        m=meeting_id, o=org_id, status=status,
    )
    _sql(
        "INSERT INTO minutes_versions (id, minutes_id, version, body_markdown, note, created_at, updated_at)"
        " SELECT gen_random_uuid(), id, 1, :body, 'automática', now(), now() FROM minutes WHERE meeting_id = :m",
        m=meeting_id, body=body,
    )


def _task(meeting_id: str, org_id: str, text: str, status: str = "suggested") -> None:
    _sql(
        "INSERT INTO action_items (id, meeting_id, organization_id, text, status, source, created_at, updated_at)"
        " VALUES (gen_random_uuid(), :m, :o, :text, :status, 'ai', now(), now())",
        m=meeting_id, o=org_id, text=text, status=status,
    )


def _report(client, admin, **params) -> dict:
    response = client.get("/api/admin/quality", params=params, headers=_auth(admin))
    assert response.status_code == 200, response.text
    return response.json()


def _this_week(report: dict) -> dict:
    return report["weeks"][-1]["values"]


# ── Lo que se calcula, sin base ──────────────────────────────────


def test_cuanto_cambio_el_acta_al_editarla():
    original = "La familia pidió una reunión con la maestra. Se acordó volver a hablar en marzo."
    assert quality.changed_share(original, original) == 0
    retouched = quality.changed_share(original, original.replace("marzo", "abril"))
    rewritten = quality.changed_share(original, "Nada que ver: se habló del viaje de egresados y de los costos.")
    assert 0 < retouched < 0.1 < rewritten
    assert quality.changed_share(None, "algo") is None


def _fact(**over) -> dict:
    row = {"id": uuid.uuid4(), "at": datetime(2026, 11, 10, 15, tzinfo=UTC), "status": "completed", "seconds": 1800}
    fact = quality.meeting_fact(row)
    fact.update(over)
    return fact


def test_personas_de_mas_solo_donde_hay_participantes_cargados():
    two_loaded = quality.meeting_fact({"id": 1, "at": None, "stitched": "5", "participants": 2, "speakers": 5})
    none_loaded = quality.meeting_fact({"id": 2, "at": None, "stitched": "4", "participants": 0, "speakers": 4})
    fewer = quality.meeting_fact({"id": 3, "at": None, "stitched": "2", "participants": 3, "speakers": 2})
    # Sin people_stitch (reuniones viejas) vale la cantidad de personas que quedó.
    old = quality.meeting_fact({"id": 4, "at": None, "participants": 2, "speakers": 3})
    assert [two_loaded["extra"], none_loaded["extra"], fewer["extra"], old["extra"]] == [3, None, 0, 1]
    result = quality.summarize([two_loaded, none_loaded, fewer, old])
    assert result["values"]["extra_people"] == round(4 / 3, 2)
    assert result["samples"]["extra_people"] == 3
    assert result["values"]["inflated"] == 66.7


def test_el_acta_arranca_cuando_terminan_los_nombres_y_se_mide_contra_el_objetivo():
    fast = quality.meeting_fact({"id": 1, "at": None, "timings": {"transcripcion": 9, "nombres": 12.5, "acta": 30, "total": 41}})
    slow = quality.meeting_fact({"id": 2, "at": None, "timings": '{"transcripcion": 24, "nombres": 28, "acta": 60, "total": 90}'})
    unmeasured = quality.meeting_fact({"id": 3, "at": None})
    values = quality.summarize([fast, slow, unmeasured])
    assert (fast["acta_start"], slow["acta_start"], unmeasured["acta_start"]) == (12.5, 28, None)
    assert values["values"]["acta_start"] == 20.2
    assert values["values"]["acta_start_goal"] == 50
    assert values["values"]["t_total_worst"] == 90
    assert values["samples"]["acta_start"] == 2


def test_una_videollamada_sin_el_audio_de_la_llamada_se_ve():
    # 20 minutos, una persona dice casi todo: el otro lado no se escuchó.
    alone = quality.meeting_fact({"id": 1, "at": None, "seconds": 1200, "words": 2000, "top_words": 1900, "gaps": 3})
    talk = quality.meeting_fact({"id": 2, "at": None, "seconds": 1200, "words": 2400, "top_words": 1200, "gaps": 0})
    # Corta: una persona sola dictando una nota es normal, no se juzga.
    short = quality.meeting_fact({"id": 3, "at": None, "seconds": 240, "words": 500, "top_words": 500})
    empty = quality.meeting_fact({"id": 4, "at": None, "seconds": 1200, "skipped": ["sin_transcript"]})
    assert (alone["one_voice"], talk["one_voice"], short["one_voice"], empty["one_voice"]) == (True, False, None, None)
    assert (alone["gap"], talk["gap"], empty["gap"]) == (True, False, None)
    values = quality.summarize([alone, talk, short, empty])
    assert values["values"]["one_voice"] == 50 and values["samples"]["one_voice"] == 2
    assert values["values"]["wpm"] == 120  # 100, 120 y 125
    assert quality.meeting_problems(alone) == [
        "Se escucha a una sola persona", "Tiene huecos de más de 90 s sin texto",
    ]
    assert quality.meeting_problems(talk) == []


def test_la_busqueda_que_falla_no_cuenta_como_reunion_fallida():
    search = quality.meeting_fact({"id": 1, "at": None, "skipped": ["embeddings:Error code: 429"]})
    off = quality.meeting_fact({"id": 2, "at": None, "skipped": ["embeddings:no_configurado"]})
    minutes = quality.meeting_fact({"id": 3, "at": None, "skipped": ["minutes:timeout"]})
    assert (search["failed"], search["search_failed"]) == (False, True)
    assert (off["failed"], off["search_failed"]) == (False, False)
    assert minutes["failed"] and quality.meeting_problems(minutes) == ["Falló algún paso (minutes)"]
    values = quality.summarize([search, off, minutes])["values"]
    assert round(values["failed"]) == 33 and round(values["search_failed"]) == 33


def test_quien_grabo_y_los_pasos_antes_del_acta():
    named = quality.meeting_fact({"id": 1, "at": None, "speakers": 3, "has_recorder": True, "recorder_named": True,
                                  "final_timings": {"cola": 6.5, "unir_voces": 8, "guardado": 9.5}})
    nameless = quality.meeting_fact({"id": 2, "at": None, "speakers": 2, "has_recorder": True, "recorder_named": False,
                                     "timings": {"nombres": 45}})
    device = quality.meeting_fact({"id": 3, "at": None, "speakers": 2, "has_recorder": False})
    assert (named["recorder_named"], nameless["recorder_named"], device["recorder_named"]) == (True, False, None)
    assert (named["t_tail"], named["t_after_tail"]) == (6.5, 3.0)
    values = quality.summarize([named, nameless, device])["values"]
    assert values["recorder_named"] == 50 and values["t_tail"] == 6.5
    assert quality.meeting_problems(nameless) == ["El acta tardó 45 s en arrancar", "Quien grabó quedó sin nombre"]


def test_reuniones_para_revisar_las_recientes_con_algo_para_mirar():
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    bad = quality.meeting_fact({"id": 1, "at": now - timedelta(days=1), "title": "Consejo", "seconds": 1800,
                                "status": "failed"})
    bad["ratings"] = [(False, ["texto"])]
    fine = quality.meeting_fact({"id": 2, "at": now - timedelta(hours=2), "title": "Bien", "seconds": 600})
    old = quality.meeting_fact({"id": 3, "at": now - timedelta(days=30), "title": "Vieja", "status": "failed"})
    review = quality.review_list([old, fine, bad], now - timedelta(days=14))
    assert [item["title"] for item in review] == ["Consejo"]
    assert review[0]["problems"] == ["Falló el procesamiento", "Dijeron que no salió bien: transcribió mal"]
    assert review[0]["minutes"] == 30


def test_un_periodo_sin_reuniones_no_inventa_numeros():
    values = quality.summarize([])["values"]
    assert values["meetings"] == 0
    assert values["extra_people"] is None and values["acta_start"] is None and values["thumbs_up"] is None


def test_entre_cambios_parte_en_cada_deploy_y_junta_los_que_no_tienen_reuniones(monkeypatch):
    monkeypatch.setattr(quality, "CHANGES", [
        {"at": "2026-11-05T00:00:00-03:00", "title": "A", "detail": ""},
        {"at": "2026-11-12T10:00:00-03:00", "title": "B", "detail": ""},
        {"at": "2026-11-12T10:30:00-03:00", "title": "C", "detail": ""},
        {"at": "2027-01-01T00:00:00-03:00", "title": "Futuro", "detail": ""},
    ])
    facts = [
        _fact(at=datetime(2026, 11, 3, 15, tzinfo=UTC)),
        _fact(at=datetime(2026, 11, 6, 15, tzinfo=UTC)),
        _fact(at=datetime(2026, 11, 13, 15, tzinfo=UTC)),
        _fact(at=datetime(2026, 11, 14, 15, tzinfo=UTC)),
    ]
    merges = [datetime(2026, 11, 13, 16, tzinfo=UTC)]
    report = quality.build_report(facts, merges, {date(2026, 11, 13): 900, date(2026, 11, 14): 400},
                                  date(2026, 11, 2), datetime(2026, 11, 16, 12, tzinfo=UTC))
    periods = report["periods"]
    assert [period["values"]["meetings"] for period in periods] == [1, 1, 2]
    # B y C salieron con media hora de diferencia: se evalúan juntos.
    assert [period["changes"] for period in periods] == [[], [0], [1, 2]]
    assert periods[-1]["label"] == "Desde el 12/11"
    assert periods[-1]["values"]["merges"] == 50
    assert periods[-1]["values"]["groq_peak"] == 900
    assert [week["values"]["meetings"] for week in report["weeks"]] == [2, 2, 0]
    assert report["weeks"][1]["changes"] == [1, 2]
    assert len(report["days"]) == quality.DAYS


# ── Con la base ──────────────────────────────────────────────────


def test_el_medidor_es_solo_para_superadmins(client):
    owner = EchoTestUser(client, org_name="Colegio común")
    assert client.get("/api/admin/quality", headers=_auth(owner)).status_code == 404
    assert client.get("/api/admin/quality").status_code == 401


def test_cuenta_las_correcciones_de_cada_reunion_y_no_mezcla_sedes(client):
    admin = _superadmin(client)
    owner = EchoTestUser(client, name="Dora Directora", org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    other = EchoTestUser(client, name="Otra Sede", org_name=f"Otro {uuid.uuid4().hex[:4]}")

    # Reunión 1: 2 cargados, Echo separó 4; una quedó sin nombre y el resumen la nombra.
    first = _finished(client, owner, "Familia Romero", people=4,
                      timings={"transcripcion": 20, "nombres": 24, "acta": 50, "total": 70})
    _participants(first, "Mamá", "Papá")
    named = _speaker(first, "Persona 1", "Dora", "voz")
    _speaker(first, "Persona 2", "Mamá", "ia")
    unnamed = _speaker(first, "Persona 3")
    _speaker(first, "Persona 4")
    _minutes(first, owner.org_id, "La Persona 3 pidió una reunión. Dora quedó en llamar a la familia el lunes.")
    _task(first, owner.org_id, "Llamar a la familia", status="pending")
    _task(first, owner.org_id, "Que Persona 1 mande el informe", status="dismissed")
    _task(first, owner.org_id, "Avisar a la maestra")
    _sql(
        "INSERT INTO meeting_summaries (id, meeting_id, organization_id, kind, content, created_at, updated_at)"
        " VALUES (gen_random_uuid(), :m, :o, 'executive', CAST(:c AS jsonb), now(), now())",
        m=first, o=owner.org_id, c=json.dumps({"text": "Persona 3 contó cómo viene el año."}),
    )
    # Le ponen nombre a mano y editan el acta: dos correcciones de ESTA reunión.
    renamed = client.patch(f"/api/meetings/{first}/speakers/{unnamed}", json={"display_name": "Papá"}, headers=owner.headers)
    assert renamed.status_code == 200, renamed.text
    edited = client.post(
        f"/api/meetings/{first}/minutes/versions",
        json={"body_markdown": "El papá pidió una reunión. Dora quedó en llamar a la familia el martes."},
        headers=owner.headers,
    )
    assert edited.status_code == 200, edited.text

    # Reunión 2: salió bien. 3 cargados, 3 personas, acta aprobada sin tocar.
    second = _finished(client, owner, "Familia Pérez", people=3,
                       timings={"transcripcion": 8, "nombres": 11, "acta": 30, "total": 40})
    _participants(second, "Mamá", "Papá", "Maestra")
    for index, name in enumerate(("Dora", "Mamá", "Maestra"), start=1):
        _speaker(second, f"Persona {index}", name, "voz")
    _minutes(second, owner.org_id, "Se acordó seguir igual.", status="approved")
    # Una reunión sin transcripción y una de otra sede, con una corrección propia.
    _finished(client, owner, "No se escuchó", skipped=["sin_transcript"])
    foreign = _finished(client, other, "De otra sede", people=9)
    _participants(foreign, "Alguien")
    foreign_speaker = _speaker(foreign, "Persona 1")
    client.patch(f"/api/meetings/{foreign}/speakers/{foreign_speaker}", json={"display_name": "X"}, headers=other.headers)
    assert named

    values = _this_week(_report(client, admin, org_id=owner.org_id))
    assert values["meetings"] == 3
    assert values["extra_people"] == 1  # (4 − 2) y (3 − 3)
    assert values["inflated"] == 50
    assert values["people"] == 3.5
    # 7 personas: 5 con nombre automático, 1 a mano (el renombre) y 1 sin nombre.
    assert (values["auto_named"], values["manual_named"], values["unnamed"]) == (71.4, 14.3, 14.3)
    assert values["renames"] == 0.5  # 1 renombre en 2 reuniones con transcripción
    # Una tarea dice "Persona 1", que ya se llama Dora. (Lo de "Persona 3" lo
    # arregló el renombre, y el acta editada ya no la nombra.)
    assert values["leftover_any"] == 50
    assert values["leftover_named"] == 50
    assert values["minutes_edited"] == 50
    assert 0 < values["minutes_changed"] < 60
    assert values["approved_untouched"] == 50
    assert values["tasks"] == 1.5
    assert (values["tasks_confirmed"], values["tasks_dismissed"]) == (33.3, 33.3)
    assert values["acta_start"] == 17.5
    assert values["acta_start_goal"] == 50
    assert values["empty"] == 33.3
    assert values["failed"] == 0

    # Todas las sedes: entra la otra, con su reunión y su corrección.
    everything = _this_week(_report(client, admin))
    assert everything["meetings"] >= 4
    only_other = _this_week(_report(client, admin, org_id=other.org_id))
    assert (only_other["meetings"], only_other["renames"], only_other["extra_people"]) == (1, 1, 8)


def test_una_reunion_borrada_o_sin_terminar_no_cuenta(client):
    admin = _superadmin(client)
    owner = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    deleted = _finished(client, owner, "Borrada")
    _sql("UPDATE meetings SET deleted_at = now() WHERE id = :id", id=deleted)
    client.post("/api/meetings", json={"title": "Borrador"}, headers=owner.headers)
    old = _finished(client, owner, "Vieja", days_ago=30)
    assert old
    report = _report(client, admin, org_id=owner.org_id, weeks=2)
    assert sum(week["values"]["meetings"] for week in report["weeks"]) == 0
    assert sum(week["values"]["meetings"] for week in _report(client, admin, org_id=owner.org_id, weeks=8)["weeks"]) == 1


def test_el_pulgar_se_responde_una_vez_por_persona_y_llega_al_medidor(client):
    admin = _superadmin(client)
    owner = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    outsider = EchoTestUser(client, org_name="Otra")
    meeting = _finished(client, owner, "Familia Sosa")
    url = f"/api/meetings/{meeting}/rating"

    assert client.get(url, headers=owner.headers).json() is None
    down = client.put(url, json={"ok": False, "reasons": ["personas", "inventado", "personas"]}, headers=owner.headers)
    assert down.status_code == 200, down.text
    assert down.json() == {"ok": False, "reasons": ["personas"]}
    assert client.get(url, headers=owner.headers).json() == {"ok": False, "reasons": ["personas"]}
    # Quien no ve la reunión no la puede calificar.
    assert client.put(url, json={"ok": True}, headers=outsider.headers).status_code == 404

    report = _report(client, admin, org_id=owner.org_id)
    assert (_this_week(report)["thumbs"], _this_week(report)["thumbs_up"]) == (1, 0)
    assert report["thumbs_down_reasons"] == [{"key": "personas", "label": "Confundió quién habló", "count": 1}]

    # Cambia de opinión: sigue siendo una sola respuesta, y los motivos se van.
    assert client.put(url, json={"ok": True, "reasons": ["lento"]}, headers=owner.headers).json() == {"ok": True, "reasons": []}
    report = _report(client, admin, org_id=owner.org_id)
    assert (_this_week(report)["thumbs"], _this_week(report)["thumbs_up"]) == (1, 100)
    assert report["thumbs_down_reasons"] == []


def test_nombres_automaticos_corregidos_y_frases_pasadas_a_otra_persona(client):
    """Lo que se registra desde el 19/11: si un nombre de Echo estaba mal y si
    una frase era de otra persona."""
    admin = _superadmin(client)
    owner = EchoTestUser(client, name="Dora Directora", org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    meeting = _finished(client, owner, "Familia Gómez", people=3)
    wrong = _speaker(meeting, "Persona 1", "Laura", "voz")
    _speaker(meeting, "Persona 2", "Mamá", "ia")
    right = _speaker(meeting, "Persona 3")
    segment = str(uuid.uuid4())
    _sql(
        "INSERT INTO transcript_segments (id, meeting_id, organization_id, speaker_id, seq, start_ms, end_ms, text,"
        " is_final, edited, created_at, updated_at)"
        " VALUES (:id, :m, :o, :s, 1, 0, 1000, 'Hola', true, false, now(), now())",
        id=segment, m=meeting, o=owner.org_id, s=wrong,
    )
    # La voz dijo "Laura" y era Dora: un nombre automático mal. Ponerle nombre a
    # quien no tenía no cuenta como corrección de Echo.
    assert client.patch(f"/api/meetings/{meeting}/speakers/{wrong}", json={"display_name": "Dora"},
                        headers=owner.headers).status_code == 200
    assert client.patch(f"/api/meetings/{meeting}/speakers/{right}", json={"display_name": "Papá"},
                        headers=owner.headers).status_code == 200
    moved = client.patch(f"/api/meetings/{meeting}/transcript/{segment}/speaker", json={"speaker_id": right},
                         headers=owner.headers)
    assert moved.status_code == 200, moved.text

    values = _this_week(_report(client, admin, org_id=owner.org_id))
    # Echo nombró a 2 (Laura por la voz, Mamá por la IA) y 1 estaba mal.
    assert values["wrong_auto"] == 50
    assert values["reassigns"] == 1


def test_lo_que_se_escucho_sale_de_la_transcripcion(client):
    """Palabras, quién dijo casi todo y huecos, contados en la base."""
    admin = _superadmin(client)
    owner = EchoTestUser(client, name="Sonia Prueba", org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    meeting = _finished(client, owner, "Videollamada sin la llamada")  # 30 minutos
    me = _speaker(meeting, "Persona 1", "Sonia Prueba", "voz")
    other = _speaker(meeting, "Persona 2")
    # 19 frases de 15 palabras de Sonia, una de 10 del otro lado y un hueco de
    # 3 minutos (tramos que se pisan no son hueco).
    lines = [(me, i * 20_000, i * 20_000 + 25_000, " ".join(["palabra"] * 15)) for i in range(19)]
    lines.append((other, 19 * 20_000 + 180_000, 19 * 20_000 + 190_000, "  sí, " + " ".join(["dale"] * 9) + "  "))
    lines.append((other, 19 * 20_000 + 191_000, 19 * 20_000 + 192_000, "   "))
    for seq, (speaker, start, end, text) in enumerate(lines):
        _sql(
            "INSERT INTO transcript_segments (id, meeting_id, organization_id, speaker_id, seq, start_ms, end_ms, text,"
            " is_final, edited, created_at, updated_at)"
            " VALUES (gen_random_uuid(), :m, :o, :s, :seq, :start, :end, :text, true, false, now(), now())",
            m=meeting, o=owner.org_id, s=speaker, seq=seq, start=start, end=end, text=text,
        )
    report = _report(client, admin, org_id=owner.org_id)
    week = _this_week(report)
    assert (week["one_voice"], week["gap"], week["wpm"]) == (100, 100, 9.8)  # 295 palabras en 30 min
    assert week["recorder_named"] == 100
    (item,) = report["review"]
    assert item["title"] == "Videollamada sin la llamada" and item["organization"].startswith("Colegio")
    assert item["problems"] == ["Se escucha a una sola persona", "Tiene huecos de más de 90 s sin texto"]
