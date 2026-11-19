""""Mi voz" aprende de las reuniones (services/voice_learning.py).

Las huellas son vectores fijos: acá se prueba cuándo aprende, cuánto pesa y
que se puede deshacer. Los umbrales se miden en bench/voice_learning_bench.py.
"""
import asyncio
import uuid

import numpy as np
from conftest import EchoTestUser
from test_final_pass import _cleanup, _meeting, _setup
from test_levels import _sql, _sql_rows
from test_voice_names import BAUTI, LAURA, _diarize_with, _member, _near, _unit, _voice_sample

from echo_api.services import voice_learning, voiceprint
from echo_api.services.speaker_names import Candidate, decide
from echo_api.services.voice_learning import MAX_MEETINGS, SAMPLE_WEIGHT, notes, profile


def _part(vector: np.ndarray) -> np.ndarray:
    return voiceprint.speaker_part(vector)


def _rows(*people: tuple[str, int]) -> list[tuple[str, str, int, int]]:
    """Cada persona habla `ms` seguidos, una después de la otra."""
    out, at = [], 0
    for label, ms in people:
        out.append((label, "hola", at, at + ms))
        at += ms + 500
    return out


# ── La cuenta ────────────────────────────────────────────────────


def test_the_profile_is_the_sample_and_the_meetings_and_the_sample_keeps_its_weight():
    assert profile(BAUTI, []) is not None and np.allclose(profile(BAUTI, []), BAUTI)
    heard = _part(_near(BAUTI, 0.8))
    learned = profile(BAUTI, [heard])
    assert abs(float(np.linalg.norm(learned)) - 1.0) < 1e-6
    expected = SAMPLE_WEIGHT * _part(BAUTI) + heard
    assert np.allclose(_part(learned), expected / np.linalg.norm(expected), atol=1e-6)
    # Se parece más a cómo suena en las reuniones, y la muestra sigue mandando.
    assert float(heard @ _part(learned)) > float(heard @ _part(BAUTI))
    assert float(_part(BAUTI) @ _part(learned)) > 0.95
    # Una reunión equivocada (otra voz) no lo da vuelta, ni al principio ni después.
    wrong = profile(BAUTI, [_part(LAURA)])
    assert float(_part(BAUTI) @ _part(wrong)) > 0.9 > 0.35 > float(_part(LAURA) @ _part(wrong))
    many = profile(BAUTI, [heard] * 5 + [_part(LAURA)])
    assert float(_part(LAURA) @ _part(many)) < 0.2


def test_only_sure_voices_are_learned_from():
    bauti, laura = uuid.uuid4(), uuid.uuid4()
    candidates = [Candidate("Bautista Goñi", bauti, BAUTI, True), Candidate("Laura Belzunce", laura, LAURA, True)]
    prints = {"speaker_0": _near(BAUTI, 0.2), "speaker_1": _near(LAURA, 1.2), "speaker_2": _unit(0, 0, 0, 1)}
    rows = _rows(("speaker_0", 30000), ("speaker_1", 30000), ("speaker_2", 30000))
    names = decide(rows, candidates, prints)
    found = notes(rows, candidates, prints, names, minors=False)
    # Bautista coincide de sobra: se aprende ya. Laura apenas alcanza para
    # sugerirla: su voz queda guardada por si alguien la confirma. La tercera
    # no se parece a nadie que pueda aprender: no queda nada.
    assert found["speaker_0"].learn == bauti and found["speaker_0"].score >= voice_learning.LEARN_SCORE
    assert names["speaker_1"].user_id == laura and found["speaker_1"].learn is None
    assert "speaker_2" not in found
    assert abs(float(np.linalg.norm(found["speaker_1"].part)) - 1.0) < 1e-6

    # Con menores, sin la opción prendida, con una sola persona o si habló poco: nada.
    assert notes(rows, candidates, prints, names, minors=True) == {}
    off = [Candidate(c.name, c.user_id, c.voice, False) for c in candidates]
    assert notes(rows, off, prints, decide(rows, off, prints), minors=False) == {}
    alone = {"speaker_0": prints["speaker_0"]}
    assert notes(rows, candidates, alone, decide(rows, candidates, alone), minors=False) == {}
    short = _rows(("speaker_0", 12000), ("speaker_1", 30000), ("speaker_2", 30000))
    assert "speaker_0" not in notes(short, candidates, prints, decide(short, candidates, prints), minors=False)


def test_saying_your_name_teaches_only_if_the_voice_agrees():
    bauti = uuid.uuid4()
    candidates = [Candidate("Bautista Goñi", bauti, BAUTI, True)]
    rows = [("speaker_0", "Hola, soy Bautista Goñi.", 0, 30000), ("speaker_1", "Hola.", 31000, 61000)]
    agrees = {"speaker_0": _near(BAUTI, 0.6), "speaker_1": _unit(0, 0, 0, 1)}
    names = decide(rows, candidates, agrees)
    assert names["speaker_0"].source == "dijo" and names["speaker_0"].voice_agrees
    assert notes(rows, candidates, agrees, names, minors=False)["speaker_0"].learn == bauti
    # Dijo "soy Bautista" pero la voz que coincide es la de la otra persona.
    crossed = {"speaker_0": _unit(0, 0, 0, 1), "speaker_1": _near(BAUTI, 0.6)}
    names = decide(rows, candidates, crossed)
    assert not any(note.learn for note in notes(rows, candidates, crossed, names, minors=False).values())


# ── Con la base ──────────────────────────────────────────────────


def _speaker(meeting_id: str, part: np.ndarray | None, suggestion: str | None = None, days_ago: int = 0) -> str:
    speaker_id = str(uuid.uuid4())
    _sql("INSERT INTO speakers (id, meeting_id, label, color, identity_suggestion, voice_print, voice_ms, created_at,"
         " updated_at) VALUES (:id, :m, 'Persona 1', '#000', CAST(:s AS jsonb), CAST(:v AS vector), :ms,"
         " now() - make_interval(days => :d), now())",
         id=speaker_id, m=meeting_id, s=suggestion, v=None if part is None else str(voiceprint.to_list(part)),
         ms=None if part is None else 30000, d=days_ago)
    return speaker_id


def _state(user_id: str):
    [(count, same, rows)] = _sql_rows(
        "SELECT learned_count, embedding = sample_embedding,"
        " (SELECT count(*) FROM voice_learnings l WHERE l.sample_id = s.id)"
        " FROM user_voice_samples s WHERE user_id = :u", u=user_id)
    return count, same, rows


def _school(client):
    owner = EchoTestUser(client, name="Mariana Gibson", org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    _voice_sample(owner.user_id, BAUTI)

    def meeting(**body) -> str:
        return client.post("/api/meetings", json={"title": "x", "level": "primaria", **body},
                           headers=owner.headers).json()["id"]

    return owner, meeting


def _name(client, user, meeting_id, speaker_id, name, user_id=None):
    response = client.patch(f"/api/meetings/{meeting_id}/speakers/{speaker_id}",
                            json={"display_name": name, "user_id": user_id}, headers=user.headers)
    assert response.status_code == 200, response.text


def test_confirming_who_spoke_teaches_my_voice_and_correcting_it_undoes_it(client):
    owner, meeting = _school(client)
    meeting_id = meeting()
    heard = _part(_near(BAUTI, 0.8))
    speaker_id = _speaker(meeting_id, heard, '{"person_name": "Mariana Gibson", "source": "voz"}')
    assert _state(owner.user_id) == (0, True, 0)

    _name(client, owner, meeting_id, speaker_id, "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (1, False, 1)
    auth = {"Authorization": f"Bearer {owner.token}"}
    assert client.get("/api/me/voice", headers=auth).json()["learned_count"] == 1
    # El perfil ahora se parece más a cómo sonó en la reunión, y la voz de la
    # persona ya no queda guardada en la reunión.
    [(embedding, pending)] = _sql_rows(
        "SELECT (SELECT embedding::text FROM user_voice_samples WHERE user_id = :u),"
        " (SELECT voice_print IS NOT NULL FROM speakers WHERE id = :s)", u=owner.user_id, s=speaker_id)
    learned = np.array([float(x) for x in embedding.strip("[]").split(",")])
    assert float(heard @ _part(learned)) > float(heard @ _part(BAUTI)) + 0.05
    assert pending is False

    # Renombrarla de nuevo no suma dos veces.
    _name(client, owner, meeting_id, speaker_id, "Mariana G.", owner.user_id)
    assert _state(owner.user_id) == (1, False, 1)
    # Otra persona de la misma reunión con el mismo nombre tampoco.
    twin = _speaker(meeting_id, _part(_near(BAUTI, 0.5)))
    _name(client, owner, meeting_id, twin, "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (1, False, 1)

    # Era otra persona: se deshace, y el perfil vuelve a ser la muestra.
    _name(client, owner, meeting_id, speaker_id, "Vanina")
    assert _state(owner.user_id) == (0, True, 0)


def test_a_typed_name_teaches_only_if_it_is_one_member_who_could_be_there(client):
    owner, meeting = _school(client)
    heard = _part(_near(BAUTI, 0.8))
    # "Mariana" a secas: es quien grabó la reunión, la única Mariana que pudo estar.
    first = meeting()
    _name(client, owner, first, _speaker(first, heard), "mariana")
    assert _state(owner.user_id) == (1, False, 1)
    # Otra reunión: sin relación con ningún miembro, nada (y la voz se borra igual).
    second = meeting()
    stranger = _speaker(second, heard)
    _name(client, owner, second, stranger, "Mamá de Juan")
    assert _state(owner.user_id) == (1, False, 1)
    assert _sql_rows("SELECT voice_print IS NULL, user_id FROM speakers WHERE id = :s", s=stranger) == [(True, None)]
    # Hay una invitada que también se llama Mariana: no se sabe cuál es.
    third = meeting()
    _sql("INSERT INTO meeting_participants (id, meeting_id, name, created_at, updated_at)"
         " VALUES (gen_random_uuid(), :m, 'Mariana López', now(), now())", m=third)
    _name(client, owner, third, _speaker(third, heard), "Mariana")
    assert _state(owner.user_id) == (1, False, 1)
    _name(client, owner, third, _speaker(third, heard), "Mariana Gibson")
    assert _state(owner.user_id) == (2, False, 2)


def test_it_does_not_learn_against_the_voice_from_minors_or_when_turned_off(client):
    owner, meeting = _school(client)
    # La voz dice lo contrario: lo más probable es que hayan nombrado a la otra persona.
    meeting_id = meeting()
    _name(client, owner, meeting_id, _speaker(meeting_id, -_part(_near(BAUTI, 0.3))), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (0, True, 0)
    # Con menores: nunca.
    with_minors = meeting()
    _sql("UPDATE meetings SET meta = coalesce(meta, '{}'::jsonb) || jsonb_build_object('minors', true) WHERE id = :m",
         m=with_minors)
    heard = _part(_near(BAUTI, 0.8))
    _name(client, owner, with_minors, _speaker(with_minors, heard), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (0, True, 0)

    # Aprende de una, y al apagar la opción se olvida y no vuelve a sumar.
    _name(client, owner, meeting_id, _speaker(meeting_id, heard), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (1, False, 1)
    auth = {"Authorization": f"Bearer {owner.token}"}
    off = client.patch("/api/me/voice", json={"learn_from_meetings": False}, headers=auth).json()
    assert off["learned_count"] == 0 and _state(owner.user_id) == (0, True, 0)
    other = meeting()
    _name(client, owner, other, _speaker(other, heard), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (0, True, 0)

    # Borrar la muestra borra todo.
    client.patch("/api/me/voice", json={"learn_from_meetings": True}, headers=auth)
    _name(client, owner, other, _speaker(other, heard), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (1, False, 1)
    assert client.delete("/api/me/voice", headers=auth).status_code == 204
    assert _sql_rows("SELECT count(*) FROM voice_learnings WHERE meeting_id = :m", m=other) == [(0,)]


def test_only_the_last_meetings_count_and_one_odd_meeting_moves_little(client):
    owner, meeting = _school(client)
    heard = _part(_near(BAUTI, 0.8))
    for _ in range(MAX_MEETINGS + 2):
        meeting_id = meeting()
        _name(client, owner, meeting_id, _speaker(meeting_id, heard), "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (MAX_MEETINGS + 2, False, MAX_MEETINGS)
    [(before,)] = _sql_rows("SELECT embedding::text FROM user_voice_samples WHERE user_id = :u", u=owner.user_id)
    # Una reunión rara (otra voz que pasó el piso por poco).
    meeting_id = meeting()
    odd = _part(_unit(0.2, 0, 0, 1))
    _name(client, owner, meeting_id, _speaker(meeting_id, odd), "Mariana Gibson", owner.user_id)
    [(after,)] = _sql_rows("SELECT embedding::text FROM user_voice_samples WHERE user_id = :u", u=owner.user_id)
    vector = lambda text: _part(np.array([float(x) for x in text.strip("[]").split(",")]))  # noqa: E731
    assert float(vector(before) @ vector(after)) > 0.97


def test_unnamed_voices_are_dropped_after_a_week_and_with_the_meeting(client):
    owner, meeting = _school(client)
    meeting_id = meeting()
    heard = _part(_near(BAUTI, 0.8))
    old, recent = _speaker(meeting_id, heard, days_ago=8), _speaker(meeting_id, heard, days_ago=2)
    voice_learning._last_sweep = None
    assert asyncio.run(voice_learning.drop_stale()) >= 1
    assert dict(_sql_rows("SELECT id::text, voice_print IS NULL FROM speakers WHERE meeting_id = :m", m=meeting_id)) == {
        old: True, recent: False}
    assert client.delete(f"/api/meetings/{meeting_id}", headers=owner.headers).status_code == 204
    assert _sql_rows("SELECT count(*) FROM speakers WHERE meeting_id = :m AND voice_print IS NOT NULL",
                     m=meeting_id) == [(0,)]


def test_the_final_pass_learns_from_a_sure_voice_and_a_no_undoes_it(client, monkeypatch):
    _setup(monkeypatch, "2026-09-27")
    user, meeting_id = _meeting(client, 20.4, [(0, 20400, "hola", None)], people=True)
    monkeypatch.undo()
    laura = _member(client, meeting_id, "Laura Belzunce")
    _voice_sample(laura.user_id, LAURA)
    _sql("INSERT INTO meeting_participants (id, meeting_id, name, created_at, updated_at)"
         " VALUES (gen_random_uuid(), :m, 'Laura', now(), now())", m=str(meeting_id))
    # La reunión de prueba dura 20 s y sus turnos son de medio segundo: acá sin mínimo.
    # Y dos voces que no se parecen en nada dan 0,71 como mucho en una reunión de dos.
    monkeypatch.setattr(voice_learning, "MIN_LEARN_MS", 0)
    monkeypatch.setattr(voice_learning, "LEARN_SCORE", 0.7)
    _diarize_with(monkeypatch, meeting_id)
    # _diarize_with deshace los parches: la opción de arriba ya se usó.
    assert _state(laura.user_id) == (1, False, 1)
    [(speaker_id, source, pending)] = _sql_rows(
        "SELECT l.speaker_id::text, l.source, s.voice_print IS NOT NULL FROM voice_learnings l"
        " JOIN speakers s ON s.id = l.speaker_id WHERE l.meeting_id = :m", m=str(meeting_id))
    assert (source, pending) == ("voz", False)
    # La voz sola sigue sin poner el nombre: es una sugerencia.
    assert _sql_rows("SELECT display_name, identity_suggestion->>'source' FROM speakers WHERE id = :s",
                     s=speaker_id) == [(None, "voz")]

    # Procesarla de nuevo no suma dos veces.
    monkeypatch.setattr(voice_learning, "MIN_LEARN_MS", 0)
    monkeypatch.setattr(voice_learning, "LEARN_SCORE", 0.7)
    _diarize_with(monkeypatch, meeting_id)
    assert _state(laura.user_id) == (1, False, 1)
    [(speaker_id,)] = _sql_rows("SELECT speaker_id::text FROM voice_learnings WHERE meeting_id = :m", m=str(meeting_id))

    # "No es Laura": se deshace, y la voz queda por si la nombran como otra persona.
    url = f"/api/meetings/{meeting_id}/speakers/{speaker_id}/reject-suggestion"
    assert client.post(url, headers=user.headers).status_code == 200
    assert _state(laura.user_id) == (0, True, 0)
    assert _sql_rows("SELECT voice_print IS NOT NULL FROM speakers WHERE id = :s", s=speaker_id) == [(True,)]
    _cleanup(meeting_id)


def test_naming_is_never_blocked_by_learning(client):
    """Sin muestra, sin voz guardada: nombrar anda como siempre."""
    owner = EchoTestUser(client, name="Mariana Gibson", org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    meeting_id = client.post("/api/meetings", json={"title": "x", "level": "primaria"}, headers=owner.headers).json()["id"]
    speaker_id = _speaker(meeting_id, None)
    _name(client, owner, meeting_id, speaker_id, "Mariana Gibson", owner.user_id)
    assert _sql_rows("SELECT display_name FROM speakers WHERE id = :s", s=speaker_id) == [("Mariana Gibson",)]


def test_if_they_say_no_at_finish_no_voice_is_kept_and_nothing_is_learned(client):
    """Al finalizar se pregunta si se guardan las voces; con "No", nada."""
    owner, meeting = _school(client)
    meeting_id = meeting()
    url = f"/api/meetings/{meeting_id}/voices"
    # La dueña grabó su voz con la opción prendida: se pregunta.
    assert client.get(url, headers=owner.headers).json() == {"ask": True, "answer": None}

    # Aprendió de esta reunión y quedó otra voz sin nombre guardada.
    learned = _speaker(meeting_id, _part(_near(BAUTI, 0.8)), '{"person_name": "Mariana Gibson", "source": "voz"}')
    _name(client, owner, meeting_id, learned, "Mariana Gibson", owner.user_id)
    pending = _speaker(meeting_id, _part(_near(BAUTI, 0.3)))
    assert _state(owner.user_id) == (1, False, 1)

    assert client.put(url, json={"keep": False}, headers=owner.headers).json() == {"answer": "forget"}
    assert _state(owner.user_id) == (0, True, 0)
    [(kept,)] = _sql_rows("SELECT voice_print IS NOT NULL FROM speakers WHERE id = :s", s=pending)
    assert kept is False
    # Ya contestó: no se vuelve a preguntar, y nombrar después tampoco enseña.
    assert client.get(url, headers=owner.headers).json() == {"ask": False, "answer": "forget"}
    later = _speaker(meeting_id, _part(_near(BAUTI, 0.8)))
    _name(client, owner, meeting_id, later, "Mariana Gibson", owner.user_id)
    assert _state(owner.user_id) == (0, True, 0)


def test_the_voices_question_is_not_asked_with_students_or_without_anyone_learning(client):
    owner, meeting = _school(client)
    with_students = meeting(minors=True)
    assert client.get(f"/api/meetings/{with_students}/voices", headers=owner.headers).json()["ask"] is False
    nobody = EchoTestUser(client, org_name=f"Colegio {uuid.uuid4().hex[:4]}")
    plain = client.post("/api/meetings", json={"title": "x", "level": "primaria"}, headers=nobody.headers).json()["id"]
    assert client.get(f"/api/meetings/{plain}/voices", headers=nobody.headers).json()["ask"] is False
