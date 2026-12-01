import pytest

from mk96_app_debian_rocket_tool.manual_session_dialog import can_create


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
    assert can_create(name, selection) is expected
