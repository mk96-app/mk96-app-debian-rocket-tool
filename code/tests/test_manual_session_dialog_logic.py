import pytest

from mk96_app_debian_rocket_tool.local_api_sessions import PERMISSION_CONFIG_KEYS, PERMISSIONS
from mk96_app_debian_rocket_tool.manual_session_dialog import can_create

EXPOSURES = [
    {"id": room, **{key: True for key in PERMISSION_CONFIG_KEYS.values()}} for room in ("a", "b")
]


def everything(_exposure):
    return frozenset(PERMISSIONS)


@pytest.mark.parametrize(
    ("name", "selection", "expected"),
    [
        ("my-tool", {"a": frozenset({"READ"})}, True),
        ("my-tool", {"a": frozenset(), "b": frozenset({"POST"})}, True),
        ("", {"a": frozenset({"READ", "POST"})}, False),
        ("   ", {"a": frozenset({"READ", "POST"})}, False),
        ("bad/name!", {"a": frozenset({"READ", "POST"})}, False),
        ("my-tool", {"a": frozenset()}, False),
        ("my-tool", {}, False),
        ("my-tool", {"a": frozenset({"CLEAN"})}, True),
    ],
)
def test_can_create(name, selection, expected):
    assert can_create(name, EXPOSURES, selection, everything) is expected


def test_can_create_counts_only_permissions_the_rocket_user_has():
    read_post = lambda _exposure: frozenset({"READ", "POST"})  # noqa: E731
    assert can_create("my-tool", EXPOSURES, {"a": frozenset({"CLEAN"})}, read_post) is False
    assert can_create("my-tool", EXPOSURES, {"a": frozenset({"CLEAN", "READ"})}, read_post)
