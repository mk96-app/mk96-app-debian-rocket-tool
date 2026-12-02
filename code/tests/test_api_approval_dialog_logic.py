import pytest

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    grants_from_selection,
    initial_selection,
    options_from_selection,
    short_path,
)
from mk96_app_debian_rocket_tool.config import NO_EXPIRY
from mk96_app_debian_rocket_tool.local_api_routes import SessionRequestOptions
from mk96_app_debian_rocket_tool.local_api_sessions import Grant


def _exposure(
    exposure_id: str,
    leer: bool,
    publicar: bool,
    editar: bool = False,
    borrar: bool = False,
    limpiar: bool = False,
) -> dict:
    return {
        "id": exposure_id,
        "servidor_id": "srv",
        "room_id": f"room-{exposure_id}",
        "room_type": "c",
        "nombre": f"sala-{exposure_id}",
        "leer": leer,
        "publicar": publicar,
        "editar": editar,
        "borrar": borrar,
        "limpiar": limpiar,
    }


READ, POST = frozenset({"READ"}), frozenset({"POST"})
READ_POST = READ | POST
NONE = frozenset()


@pytest.mark.parametrize(
    "leer, publicar, selected, expected",
    [
        (True, False, READ_POST, Grant("a", READ)),
        (False, True, READ_POST, Grant("a", POST)),
        (True, True, READ, Grant("a", READ)),
        (True, True, READ_POST, Grant("a", READ_POST)),
    ],
)
def test_selection_clipped_to_config(leer, publicar, selected, expected):
    grants = grants_from_selection([_exposure("a", leer, publicar)], {"a": selected})
    assert grants == {"a": expected}


@pytest.mark.parametrize(
    "leer, publicar, selected",
    [
        (True, True, NONE),
        (True, False, POST),
        (False, False, READ_POST),
    ],
)
def test_rooms_with_nothing_selected_are_dropped(leer, publicar, selected):
    assert grants_from_selection([_exposure("a", leer, publicar)], {"a": selected}) == {}


def test_selection_missing_room_is_dropped():
    assert grants_from_selection([_exposure("a", True, True)], {}) == {}


def test_selection_of_new_permissions_clipped_to_config():
    exposure = _exposure("a", False, False, editar=True, borrar=False, limpiar=True)
    selection = {"a": frozenset({"READ", "EDIT", "DELETE", "CLEAN"})}
    assert grants_from_selection([exposure], selection) == {
        "a": Grant("a", frozenset({"EDIT", "CLEAN"}))
    }


def test_initial_selection_ticks_allowed_new_permissions():
    exposure = _exposure("a", True, False, editar=True, borrar=True, limpiar=False)
    assert _initial([exposure], NOTHING)["checks"] == {"a": frozenset({"READ", "EDIT", "DELETE"})}
    wanted = frozenset({"POST", "DELETE", "CLEAN"})
    requested = SessionRequestOptions(None, None, wanted, None, False)
    assert _initial([exposure], requested)["checks"] == {"a": frozenset({"DELETE"})}


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/home/u/repos/x", "~/repos/x"),
        ("/home/u", "~"),
        ("/tmp/x", "/tmp/x"),
        ("/home/user2/x", "/home/user2/x"),
        (None, "desconocida"),
    ],
)
def test_short_path(path, expected):
    assert short_path(path, "/home/u") == expected


TEMPLATES = [{"id": "t1", "nombre": "Robot", "texto": "🤖 [{cliente}] "}]


def test_options_from_selection_snapshots_template_text():
    templates = [dict(t) for t in TEMPLATES]  # local copy: mutated below
    options = options_from_selection("t1", templates, 4, 500)
    assert (options.ttl_hours, options.max_read) == (4, 500)
    assert options.prefix_template == "🤖 [{cliente}] "
    templates[0]["texto"] = "changed"
    assert options.prefix_template == "🤖 [{cliente}] "


@pytest.mark.parametrize("template_id", [None, "gone"])
def test_options_from_selection_no_prefix(template_id):
    assert options_from_selection(template_id, TEMPLATES, 8, 100).prefix_template is None


# -- initial values of the popup (requested by the client or owner defaults) ------------

DEFAULTS = {"template_id": "t1", "ttl_hours": 8, "max_read": 500}
TEMPLATE_IDS = ["t1", "t2"]
NOTHING = SessionRequestOptions(None, None, None, None, False)
NOTHING_FLAGGED = {"template": False, "ttl_hours": False, "max_read": False, "permissions": False}


def _initial(exposures, requested):
    return initial_selection(exposures, requested, DEFAULTS, TEMPLATE_IDS)


def test_initial_selection_without_request_uses_owner_defaults_and_allowed_ticks():
    exposures = [_exposure("a", True, True), _exposure("b", True, False)]
    result = _initial(exposures, NOTHING)
    assert result == {
        "checks": {"a": READ_POST, "b": READ},
        "template_id": "t1",
        "ttl_hours": 8,
        "max_read": 500,
        "requested": NOTHING_FLAGGED,
    }


def test_initial_selection_requested_read_only_leaves_post_unticked():
    requested = SessionRequestOptions(None, None, frozenset({"READ"}), None, False)
    result = _initial([_exposure("a", True, True)], requested)
    assert result["checks"] == {"a": READ}
    assert result["requested"] == {**NOTHING_FLAGGED, "permissions": True}


def test_initial_selection_requested_post_on_read_only_room_is_not_ticked():
    requested = SessionRequestOptions(None, None, frozenset({"POST"}), None, False)
    result = _initial([_exposure("a", True, False)], requested)
    assert result["checks"] == {"a": NONE}


def test_initial_selection_requested_empty_permissions_ticks_nothing():
    requested = SessionRequestOptions(None, None, frozenset(), None, False)
    result = _initial([_exposure("a", True, True)], requested)
    assert result["checks"] == {"a": NONE}
    assert result["requested"]["permissions"] is True


def test_initial_selection_requested_values_replace_defaults_and_are_flagged():
    requested = SessionRequestOptions(1, 1000, None, "t2", True)
    result = _initial([_exposure("a", True, True)], requested)
    assert (result["template_id"], result["ttl_hours"], result["max_read"]) == ("t2", 1, 1000)
    assert result["requested"] == {
        "template": True,
        "ttl_hours": True,
        "max_read": True,
        "permissions": False,
    }


def test_initial_selection_requested_no_expiry_is_preselected_and_flagged():
    requested = SessionRequestOptions(None, None, None, None, False, no_expiry=True)
    result = _initial([_exposure("a", True, True)], requested)
    assert result["ttl_hours"] == NO_EXPIRY
    assert result["requested"]["ttl_hours"] is True


def test_initial_selection_requested_no_prefix_is_flagged():
    requested = SessionRequestOptions(None, None, None, None, True)
    result = _initial([_exposure("a", True, True)], requested)
    assert result["template_id"] is None
    assert result["requested"]["template"] is True


def test_initial_selection_requested_template_deleted_meanwhile_falls_back_to_default():
    # Validated at login, but the owner may delete it before the popup opens.
    requested = SessionRequestOptions(None, None, None, "gone", True)
    result = _initial([_exposure("a", True, True)], requested)
    assert result["template_id"] == "t1"
    assert result["requested"]["template"] is False


def test_grid_shows_the_five_permissions_in_order():
    from mk96_app_debian_rocket_tool.api_approval_dialog import GRID_PERMISSIONS

    assert GRID_PERMISSIONS == (
        ("READ", "Leer"),
        ("POST", "Publicar"),
        ("EDIT", "Editar"),
        ("DELETE", "Borrar"),
        ("CLEAN", "Limpiar"),
    )
