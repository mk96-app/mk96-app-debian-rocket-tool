import pytest

from mk96_app_debian_rocket_tool.api_approval_dialog import grants_from_selection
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
