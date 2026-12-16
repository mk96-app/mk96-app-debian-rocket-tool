import pytest
from mk96_app_debian_rocket_tool.tray import MAX_RECENT_ITEMS, add_to_recent, remove_from_recent
from mk96_app_debian_rocket_tool.tray import add_pending_meeting, remove_pending_meeting


def test_add_to_recent_inserts_at_front():
    result = add_to_recent([], "Ana", "room1")
    assert result == [{"etiqueta": "Ana", "rid": "room1"}]


def test_add_to_recent_new_room_goes_before_existing():
    existing = [{"etiqueta": "Ana", "rid": "room1"}]
    result = add_to_recent(existing, "Bea", "room2")
    assert result == [
        {"etiqueta": "Bea", "rid": "room2"},
        {"etiqueta": "Ana", "rid": "room1"},
    ]


def test_add_to_recent_same_room_updates_and_moves_to_front_instead_of_duplicating():
    existing = [
        {"etiqueta": "Bea", "rid": "room2"},
        {"etiqueta": "Ana", "rid": "room1"},
    ]
    result = add_to_recent(existing, "Ana (2)", "room1")
    assert result == [
        {"etiqueta": "Ana (2)", "rid": "room1"},
        {"etiqueta": "Bea", "rid": "room2"},
    ]


def test_add_to_recent_caps_at_max_items():
    existing = [{"etiqueta": f"u{i}", "rid": f"room{i}"} for i in range(3)]
    result = add_to_recent(existing, "nuevo", "room-nuevo", max_items=3)
    assert len(result) == 3
    assert result[0] == {"etiqueta": "nuevo", "rid": "room-nuevo"}


def test_remove_from_recent_drops_matching_rid():
    existing = [
        {"etiqueta": "Ana", "rid": "room1"},
        {"etiqueta": "Bea", "rid": "room2"},
    ]
    result = remove_from_recent(existing, "room1")
    assert result == [{"etiqueta": "Bea", "rid": "room2"}]


def test_remove_from_recent_no_match_is_a_no_op():
    existing = [{"etiqueta": "Ana", "rid": "room1"}]
    result = remove_from_recent(existing, "room-inexistente")
    assert result == existing


def test_add_pending_meeting_inserts_at_front():
    result = add_pending_meeting([], {"id": "m1", "titulo": "Sync", "enlace": None})
    assert result == [{"id": "m1", "titulo": "Sync", "enlace": None}]


def test_add_pending_meeting_same_id_updates_and_moves_to_front_instead_of_duplicating():
    existing = [{"id": "m1", "titulo": "Sync", "enlace": None}]
    result = add_pending_meeting(existing, {"id": "m1", "titulo": "Sync (movida)", "enlace": "https://x"})
    assert result == [{"id": "m1", "titulo": "Sync (movida)", "enlace": "https://x"}]


def test_add_pending_meeting_same_id_moves_to_front_over_other_entries():
    existing = [
        {"id": "m2", "titulo": "Standup", "enlace": None},
        {"id": "m1", "titulo": "Sync", "enlace": None},
    ]
    result = add_pending_meeting(existing, {"id": "m1", "titulo": "Sync (movida)", "enlace": "https://x"})
    assert result == [
        {"id": "m1", "titulo": "Sync (movida)", "enlace": "https://x"},
        {"id": "m2", "titulo": "Standup", "enlace": None},
    ]


def test_add_pending_meeting_different_id_stacks_on_front():
    existing = [{"id": "m1", "titulo": "Sync", "enlace": None}]
    result = add_pending_meeting(existing, {"id": "m2", "titulo": "Standup", "enlace": "https://x"})
    assert result == [
        {"id": "m2", "titulo": "Standup", "enlace": "https://x"},
        {"id": "m1", "titulo": "Sync", "enlace": None},
    ]


def test_add_pending_meeting_caps_the_list_at_max_items():
    existing = [{"id": f"m{i}", "titulo": f"R{i}", "enlace": None} for i in range(MAX_RECENT_ITEMS)]
    result = add_pending_meeting(existing, {"id": "nuevo", "titulo": "Nueva", "enlace": None})
    assert len(result) == MAX_RECENT_ITEMS
    assert result[0]["id"] == "nuevo"
    assert all(entry["id"] != f"m{MAX_RECENT_ITEMS - 1}" for entry in result)


def test_remove_pending_meeting_drops_matching_id():
    existing = [
        {"id": "m1", "titulo": "Sync", "enlace": None},
        {"id": "m2", "titulo": "Standup", "enlace": None},
    ]
    result = remove_pending_meeting(existing, "m1")
    assert result == [{"id": "m2", "titulo": "Standup", "enlace": None}]


def test_remove_pending_meeting_no_match_is_a_no_op():
    existing = [{"id": "m1", "titulo": "Sync", "enlace": None}]
    assert remove_pending_meeting(existing, "m-inexistente") == existing


# -- línea(s) de estado de conexión ---------------------------------------------------

from mk96_app_debian_rocket_tool.tray import build_status_lines


def _conn(nombre="Trabajo", connected=True, username=None, error=None):
    return {"nombre": nombre, "connected": connected, "username": username, "error": error}


def test_status_lines_without_servers_says_disconnected():
    assert build_status_lines([]) == ["Desconectado"]


def test_status_lines_single_server_shows_only_the_user():
    assert build_status_lines([_conn(username="jane.doe")]) == ["Conectado: @jane.doe"]


def test_status_lines_several_servers_add_server_name():
    lines = build_status_lines([_conn("A", username="ana"), _conn("B", username="bea")])
    assert lines == ["Conectado: @ana · A", "Conectado: @bea · B"]


def test_status_lines_connecting_until_username_is_known():
    assert build_status_lines([_conn()]) == ["Conectando a Trabajo..."]


def test_status_lines_error_shows_server_and_message():
    lines = build_status_lines([_conn(connected=False, error="Credenciales rechazadas")])
    assert lines == ["Trabajo: Credenciales rechazadas"]


def test_status_lines_error_without_message_has_fallback():
    assert build_status_lines([_conn(connected=False)]) == ["Trabajo: sin conexión"]


# -- menú "API" -------------------------------------------------------------------------

from mk96_app_debian_rocket_tool.tray import (
    CONFIGURE_API_LABEL,
    COPY_TOKEN_LABEL,
    NEW_SESSION_LABEL,
    RENEW_LABEL,
    REVOKE_ALL_LABEL,
    REVOKE_LABEL,
    build_api_menu_rows,
)


def test_tray_api_menu_only_offers_settings_when_api_off():
    assert build_api_menu_rows([("s1", "cli · caduca 18:40", True)], visible=False) == [
        CONFIGURE_API_LABEL
    ]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            [("s1", "uno · caduca 18:40", True)],
            ["uno · caduca 18:40", COPY_TOKEN_LABEL, RENEW_LABEL, REVOKE_LABEL],
        ),
        (
            [("s1", "uno", True), ("s2", "dos · sin caducidad", False)],
            ["uno", COPY_TOKEN_LABEL, RENEW_LABEL, REVOKE_LABEL, "dos · sin caducidad", COPY_TOKEN_LABEL, REVOKE_LABEL],
        ),
        ([], []),
    ],
    ids=["renewable", "mixed", "no_sessions"],
)
def test_build_api_menu_rows_visible(rows, expected):
    assert build_api_menu_rows(rows, visible=True) == expected + [
        NEW_SESSION_LABEL,
        REVOKE_ALL_LABEL,
        CONFIGURE_API_LABEL,
    ]


def _tools_submenu_items(tray):
    for item in tray._menu.get_children():
        if getattr(item, "get_label", lambda: None)() == "Herramientas":
            return item.get_submenu().get_children()
    raise AssertionError("Herramientas not found")


@pytest.fixture
def tray():
    from gi.repository import Gdk
    from mk96_app_debian_rocket_tool.tray import Tray

    if Gdk.Display.get_default() is None:
        pytest.skip("needs a display (run under xvfb-run)")
    noop = lambda *args: None  # noqa: E731
    return Tray(noop, noop, noop, noop, noop, noop, noop)


def test_skill_item_is_last_in_herramientas_with_label_and_sensitivity(tray):
    clicks = []
    tray.set_skill_item("Actualizar skill de IA", True, lambda: clicks.append(1))
    items = _tools_submenu_items(tray)
    assert items[-2].get_label() == "Carpeta de sonidos"
    assert items[-1].get_label() == "Actualizar skill de IA"
    assert items[-1].get_sensitive()
    items[-1].activate()
    assert clicks == [1]
    tray.set_skill_item("Skill de IA al día", False, lambda: None)
    last = _tools_submenu_items(tray)[-1]
    assert last.get_label() == "Skill de IA al día"
    assert not last.get_sensitive()


def test_no_skill_item_until_set(tray):
    labels = [i.get_label() for i in _tools_submenu_items(tray)]
    assert "Carpeta de sonidos" in labels and not any("skill" in str(x) for x in labels)
