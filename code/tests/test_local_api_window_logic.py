import pytest
from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_sessions import Grant, Session, SessionOptions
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


def test_describe_session_two_lines():
    session = _session(
        {"e1": Grant("e1", frozenset({"READ", "POST"})), "e2": Grant("e2", frozenset({"READ"}))},
        prefix="🤖 [{cliente}] ",
    )
    first, second = describe_session(session, EXPOSURES, "/home/u", NOW.replace(hour=10))
    assert first == "claude-code   Claude Code · ~/repos/app"
    assert second == (
        "#Mk96TempChannel (leer, publicar), @ana (DM) (leer)"
        " · prefijo 🤖 [{cliente}] · caduca 18:40"
    )


def test_describe_session_lists_all_permissions_in_order():
    granted = frozenset({"CLEAN", "DELETE", "EDIT", "POST", "READ"})
    session = _session({"e1": Grant("e1", granted)}, prefix=None)
    _first, second = describe_session(session, EXPOSURES, "/home/u", NOW.replace(hour=10))
    assert second.startswith("#Mk96TempChannel (leer, publicar, editar, borrar, limpiar) · ")
    session = _session({"e1": Grant("e1", frozenset({"CLEAN", "READ"}))}, prefix=None)
    _first, second = describe_session(session, EXPOSURES, "/home/u", NOW.replace(hour=10))
    assert second.startswith("#Mk96TempChannel (leer, limpiar) · ")


def test_describe_session_no_prefix_and_unknown_cwd():
    session = _session({"e1": Grant("e1", frozenset({"POST"}))}, prefix=None, cwd=None)
    first, second = describe_session(session, EXPOSURES, "/home/u", NOW.replace(hour=10))
    assert first == "claude-code   Claude Code · desconocida"
    assert second == "#Mk96TempChannel (publicar) · sin prefijo · caduca 18:40"


def test_describe_session_room_removed_from_config_shows_id_fallback():
    session = _session({"gone": Grant("gone", frozenset({"READ"}))})
    _first, second = describe_session(session, {}, "/home/u", NOW.replace(hour=10))
    assert second.startswith("gone (leer) · prefijo ")


def test_describe_session_other_day_includes_date():
    now = NOW.replace(hour=20, minute=0)
    expires = (now + timedelta(days=1)).replace(hour=8, minute=5)
    session = _session({"e1": Grant("e1", frozenset({"READ"}))}, expires=expires)
    _first, second = describe_session(session, EXPOSURES, "/home/u", now)
    assert second.endswith(f"caduca {expires:%d/%m} 08:05")


def test_describe_session_next_year_expiry_includes_year():
    now = NOW.replace(hour=14, minute=30)
    expires = now + timedelta(hours=8760)
    session = _session({"e1": Grant("e1", frozenset({"READ"}))}, expires=expires)
    _first, second = describe_session(session, EXPOSURES, "/home/u", now)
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
    _first, second = describe_session(session, EXPOSURES, "/home/u", NOW)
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
        (None, 24, "Sin prefijo", "1 día"),
        ("gone", 168, "Sin prefijo", "1 semana"),
    ],
)
def test_describe_defaults_one_short_line(default_id, ttl, expected_prefix, expected_ttl):
    from mk96_app_debian_rocket_tool.local_api_window import describe_defaults

    api_local = {
        "plantillas": [{"id": "pr", "nombre": "PR bot", "texto": "[PR {cliente}]"}],
        "plantilla_defecto": default_id,
        "ttl_horas": ttl,
        "max_mensajes_lectura": 500,
        "portapapeles_segundos": 60,
    }
    assert describe_defaults(api_local) == (
        f"Duración: {expected_ttl} · Máx. mensajes: 500 · Prefijo: {expected_prefix}"
        " · Portapapeles: 1 min"
    )


def test_prefix_example_shows_a_message_with_the_prefix():
    from mk96_app_debian_rocket_tool.local_api_window import prefix_example

    assert prefix_example("🤖 [{cliente}] ") == 'Ejemplo: "🤖 [claude-code] este es tu mensaje"'
    assert prefix_example(None) == 'Ejemplo: "este es tu mensaje"'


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
