import pytest

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    grants_from_selection,
    options_from_selection,
    short_path,
)
from mk96_app_debian_rocket_tool.local_api_sessions import Grant


def _exposure(exposure_id: str, leer: bool, publicar: bool) -> dict:
    return {
        "id": exposure_id,
        "servidor_id": "srv",
        "room_id": f"room-{exposure_id}",
        "room_type": "c",
        "nombre": f"sala-{exposure_id}",
        "leer": leer,
        "publicar": publicar,
    }


@pytest.mark.parametrize(
    "leer, publicar, selected, expected",
    [
        (True, False, (True, True), Grant("a", True, False)),
        (False, True, (True, True), Grant("a", False, True)),
        (True, True, (True, False), Grant("a", True, False)),
        (True, True, (True, True), Grant("a", True, True)),
    ],
)
def test_selection_clipped_to_config(leer, publicar, selected, expected):
    grants = grants_from_selection([_exposure("a", leer, publicar)], {"a": selected})
    assert grants == {"a": expected}


@pytest.mark.parametrize(
    "leer, publicar, selected",
    [
        (True, True, (False, False)),
        (True, False, (False, True)),
        (False, False, (True, True)),
    ],
)
def test_rooms_with_nothing_selected_are_dropped(leer, publicar, selected):
    assert grants_from_selection([_exposure("a", leer, publicar)], {"a": selected}) == {}


def test_selection_missing_room_is_dropped():
    assert grants_from_selection([_exposure("a", True, True)], {}) == {}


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
    options = options_from_selection("t1", TEMPLATES, 4, 500)
    assert (options.ttl_hours, options.max_read) == (4, 500)
    assert options.prefix_template == "🤖 [{cliente}] "
    TEMPLATES[0]["texto"] = "changed"
    assert options.prefix_template == "🤖 [{cliente}] "
    TEMPLATES[0]["texto"] = "🤖 [{cliente}] "


@pytest.mark.parametrize("template_id", [None, "gone"])
def test_options_from_selection_no_prefix(template_id):
    assert options_from_selection(template_id, TEMPLATES, 8, 100).prefix_template is None
