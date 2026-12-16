import pytest
from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    Session,
    SessionOptions,
    TemporaryGrant,
)
from mk96_app_debian_rocket_tool.local_api_window import describe_session, describe_session_short

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).astimezone()


def _session(grants, prefix="🤖 [{cliente}]", cwd="/home/u/repos/app", expires=None):
    return Session(
        session_id="s1",
        client_name="claude-code",
        process_chain=["curl", "bash", "claude"],
        program="Claude Code",
        cwd=cwd,
        pid=1,
        token_hash="h",
        expires_at=expires or NOW.replace(hour=18, minute=40),
        grants=grants,
        options=SessionOptions(ttl_hours=4, max_read=500, prefix_template=prefix),
    )


EXPOSURES = {
    "e1": {"id": "e1", "nombre": "Mk96TempChannel", "room_type": "c"},
    "e2": {"id": "e2", "nombre": "ana", "room_type": "d"},
}


def test_describe_session_two_short_lines():
    session = _session(
        {"e1": Grant("e1", frozenset({"READ", "POST"})), "e2": Grant("e2", frozenset({"READ"}))},
        prefix="🤖 [{cliente}] ",
    )
    first, second = describe_session(session, NOW.replace(hour=10))
    # client and origin only: the folder is in "Gestionar"
    assert first == "claude-code · Claude Code"
    assert second == "2 salas · caduca 18:40"


@pytest.mark.parametrize(
    "grants, expected",
    [({}, "sin salas"), ({"e1": Grant("e1", frozenset({"READ"}))}, "1 sala")],
)
def test_describe_session_room_count_wording(grants, expected):
    session = _session(grants, cwd=None)
    first, second = describe_session(session, NOW.replace(hour=10))
    assert first == "claude-code · Claude Code"
    assert second == f"{expected} · caduca 18:40"


def test_describe_session_other_day_includes_date():
    now = NOW.replace(hour=20, minute=0)
    expires = (now + timedelta(days=1)).replace(hour=8, minute=5)
    session = _session({"e1": Grant("e1", frozenset({"READ"}))}, expires=expires)
    _first, second = describe_session(session, now)
    assert second.endswith(f"caduca {expires:%d/%m} 08:05")


def test_describe_session_next_year_expiry_includes_year():
    now = NOW.replace(hour=14, minute=30)
    expires = now + timedelta(hours=8760)
    session = _session({"e1": Grant("e1", frozenset({"READ"}))}, expires=expires)
    _first, second = describe_session(session, now)
    assert second.endswith(f"caduca {expires:%d/%m/%Y} 14:30")
    short = describe_session_short("claude-code", expires, now)
    assert short == f"claude-code · caduca {expires:%d/%m/%Y} 14:30"


def test_same_year_expiry_keeps_format_without_year():
    now = NOW.replace(month=3, day=1, hour=10)
    expires = now.replace(month=3, day=10, hour=8, minute=5)
    assert describe_session_short("c", expires, now) == "c · caduca 10/03 08:05"


def test_session_row_without_expiry():
    session = _session({"e1": Grant("e1", frozenset({"READ"}))})
    session.expires_at = None
    _first, second = describe_session(session, NOW)
    assert second.endswith(" · sin caducidad")
    assert describe_session_short("claude-code", None, NOW) == "claude-code · sin caducidad"


@pytest.mark.parametrize("case", ["today", "other_day"])
def test_describe_session_short(case):
    if case == "today":
        expires, now = NOW.replace(hour=18, minute=40), NOW.replace(hour=10)
        assert describe_session_short("claude-code", expires, now) == "claude-code · caduca 18:40"
    else:
        now = NOW.replace(hour=20, minute=0)
        expires = (now + timedelta(days=1)).replace(hour=8, minute=5)
        text = describe_session_short("claude-code", expires, now)
        assert text == f"claude-code · caduca {expires:%d/%m} 08:05"


@pytest.mark.parametrize(
    "default_id, ttl, expected_prefix, expected_ttl",
    [
        ("client-bot", 8, "Client", "8 h"),
        ("pr", 0, "PR bot", "Sin caducidad"),
        (None, 24, "Sin prefijo", "1 d"),
        ("gone", 168, "Sin prefijo", "1 S"),
    ],
)
def test_describe_defaults_two_by_two_cells(default_id, ttl, expected_prefix, expected_ttl):
    from mk96_app_debian_rocket_tool.local_api_window import describe_defaults

    api_local = {
        "plantillas": [{"id": "pr", "nombre": "PR bot", "texto": "[PR {cliente}]"}],
        "plantilla_defecto": default_id,
        "ttl_horas": ttl,
        "max_mensajes_lectura": 500,
        "portapapeles_segundos": 60,
    }
    assert describe_defaults(api_local) == (
        (("Duración:", expected_ttl), ("Máx. mensajes:", "500")),
        (("Prefijo:", expected_prefix), ("Portapapeles:", "1 min")),
    )


def test_prefix_example_shows_a_message_with_the_prefix():
    from mk96_app_debian_rocket_tool.local_api_window import prefix_example

    assert prefix_example("🤖 [{cliente}] ") == 'Ej: "🤖 [cliente] mensaje"'
    assert prefix_example(None) == 'Ej: "mensaje"'


def test_flags_from_checks_never_write_permissions_the_rocket_user_lacks():
    from mk96_app_debian_rocket_tool.local_api_window import flags_from_checks

    active = {"READ": True, "POST": False, "EDIT": False, "DELETE": True, "CLEAN": False}
    capabilities = frozenset({"READ", "POST", "DELETE"})
    # EDIT and CLEAN are shown unticked but their stored flags must stay as they are.
    assert flags_from_checks(active, capabilities) == {
        "leer": True,
        "publicar": False,
        "borrar": True,
    }


def _temporary_grants():
    later, earlier = NOW + timedelta(hours=1), NOW - timedelta(minutes=1)
    return [
        TemporaryGrant("e1", frozenset({"POST", "EDIT"}), later),
        TemporaryGrant("own-1", frozenset({"READ"}), None),
        TemporaryGrant("e2", frozenset({"DELETE", "CLEAN"}), earlier),  # already ended
    ]


def test_describe_session_counts_temporary_permissions():
    session = _session({"e1": Grant("e1", frozenset({"READ"}))}, prefix=None)
    session.temporary = _temporary_grants()
    _first, second = describe_session(session, NOW)
    assert second == "1 sala · +3 temporales · caduca 18:40"
    # every grant ended: nothing appended
    session.temporary = _temporary_grants()[2:]
    _first, second = describe_session(session, NOW)
    assert second == "1 sala · caduca 18:40"


def test_describe_session_short_counts_temporary_permissions():
    expires = NOW.replace(hour=18, minute=40)
    text = describe_session_short("claude-code", expires, NOW, _temporary_grants())
    assert text == "claude-code · caduca 18:40 · +3 temporales"
    ended = _temporary_grants()[2:]
    assert describe_session_short("claude-code", expires, NOW, ended) == (
        "claude-code · caduca 18:40"
    )


@pytest.mark.parametrize(
    "enabled, running, error, expected",
    [
        (True, True, None, ("Activa · /run/user/1000/x/api.sock", "running")),
        (True, False, "Otra instancia usa el socket", ("Otra instancia usa el socket", "error")),
        (False, False, None, ("Desactivada", "off")),
        (True, False, None, ("Activa, sin escuchar todavía", "off")),
    ],
)
def test_api_state_text_running_error_off_or_starting(enabled, running, error, expected):
    from mk96_app_debian_rocket_tool.local_api_window import api_state_text

    assert api_state_text(enabled, running, error, "/run/user/1000/x/api.sock") == expected


def test_paused_session_says_so_first():
    session = _session({"e1": Grant("e1", frozenset({"READ"}))})
    session.paused = True
    _first, second = describe_session(session, NOW.replace(hour=10))
    assert second == "pausada · 1 sala · caduca 18:40"
    short = describe_session_short("claude-code", None, NOW, paused=True)
    assert short == "claude-code · pausada · sin caducidad"


def _room(enabled=True, read=True):
    return {"id": "e", "habilitada": enabled, "leer": read, "publicar": False,
            "editar": False, "borrar": False, "limpiar": False}


@pytest.mark.parametrize(
    ("running", "rooms", "capabilities", "expected"),
    [
        (True, [_room()], {"READ"}, None),
        (False, [_room()], {"READ"}, "Activa la API"),
        (True, [], {"READ"}, "Habilita una sala con permisos"),
        (True, [_room(enabled=False)], {"READ"}, "Habilita una sala con permisos"),
        (True, [_room(read=False)], {"READ"}, "Habilita una sala con permisos"),
        (True, [_room()], set(), "Habilita una sala con permisos"),  # Rocket.Chat lacks it
    ],
)
def test_new_session_blocker_says_why_a_session_cannot_be_created(
    running, rooms, capabilities, expected
):
    from mk96_app_debian_rocket_tool.local_api_window import new_session_blocker

    assert new_session_blocker(running, rooms, lambda e: frozenset(capabilities)) == expected
