import pytest

from mk96_app_debian_rocket_tool.api_approval_dialog import no_rooms_notice_visible
from mk96_app_debian_rocket_tool.local_api_sessions import PERMISSIONS
from mk96_app_debian_rocket_tool.rooms_table import MISSING_CAPABILITY_TOOLTIP, check_state

READ, POST = frozenset({"READ"}), frozenset({"POST"})
READ_POST = READ | POST
NONE = frozenset()


def test_grid_shows_the_five_permissions_in_order():
    from mk96_app_debian_rocket_tool.rooms_table import GRID_PERMISSIONS

    assert GRID_PERMISSIONS == (
        ("READ", "R", "Leer"),
        ("POST", "W", "Publicar"),
        ("EDIT", "Ed", "Editar"),
        ("DELETE", "Rm", "Borrar"),
        ("CLEAN", "Cls", "Limpiar"),
    )


# -- permissions limited to what the Rocket.Chat user can do ----------------------------


def test_check_state_tooltip_names_the_permission_and_why_it_is_missing():
    assert MISSING_CAPABILITY_TOOLTIP == "Tu usuario de Rocket.Chat no tiene este permiso"
    assert check_state("EDIT", True, True, READ_POST) == (
        False,
        False,
        "Editar: Tu usuario de Rocket.Chat no tiene este permiso",
    )
    assert check_state("EDIT", True, True, frozenset(PERMISSIONS)) == (True, True, "Editar")
    # Forbidden by the config only: insensitive, just the name.
    assert check_state("POST", False, False, READ_POST) == (False, False, "Publicar")


def test_text_matches_is_a_case_insensitive_substring_search():
    from mk96_app_debian_rocket_tool.rooms_table import text_matches

    assert text_matches("DC-4-RCM-PR", "rcm")
    assert text_matches("diego.caballe", "  ")
    assert not text_matches("diego.caballe", "abel")


def test_rooms_count_text_counts_included_rooms():
    from mk96_app_debian_rocket_tool.rooms_table import rooms_count_text

    assert rooms_count_text(2, 14) == "2 de 14 salas"
    assert rooms_count_text(0, 1) == "0 de 1 salas"


@pytest.mark.parametrize(
    "include, expected",
    [
        # Only the visible rooms that can be included change; hidden ones keep their state.
        (True, frozenset({"hidden", "a", "b"})),
        (False, frozenset({"hidden"})),
    ],
)
def test_bulk_include_acts_on_visible_includable_rooms(include, expected):
    from mk96_app_debian_rocket_tool.rooms_table import bulk_include

    included = frozenset({"hidden", "a"})
    visible = ["a", "b", "no-perms"]
    includable = ["hidden", "a", "b"]  # "no-perms" has no permission it could get
    assert bulk_include(included, visible, includable, include) == expected


def test_included_selection_empties_excluded_rooms():
    from mk96_app_debian_rocket_tool.rooms_table import included_selection

    selection = {"a": READ_POST, "b": READ}
    assert included_selection(selection, {"a"}) == {"a": READ_POST, "b": NONE}
    assert no_rooms_notice_visible(included_selection(selection, set())) is True


@pytest.mark.parametrize(
    "included, expected",
    [
        (frozenset({"a", "b"}), True),
        (frozenset({"a", "b", "hidden"}), True),
        (frozenset({"a"}), False),  # one shown room left out: the master check is off
        (frozenset(), False),
    ],
)
def test_all_included_looks_at_visible_includable_rooms(included, expected):
    from mk96_app_debian_rocket_tool.rooms_table import all_included

    visible = ["a", "b", "no-perms"]
    includable = ["hidden", "a", "b"]
    assert all_included(included, visible, includable) is expected


def test_all_included_is_false_with_nothing_to_include():
    from mk96_app_debian_rocket_tool.rooms_table import all_included

    assert all_included(frozenset(), ["no-perms"], []) is False


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, (3, False)),  # never smaller than min_rows
        (2, (3, False)),
        (4, (4, False)),
        (5, (5, False)),
        (9, (5, True)),  # past max_rows the list scrolls at max_rows' height
    ],
)
def test_visible_rows_clamps_between_min_and_max(count, expected):
    from mk96_app_debian_rocket_tool.rooms_table import visible_rows

    assert visible_rows(count, 3, 5) == expected
