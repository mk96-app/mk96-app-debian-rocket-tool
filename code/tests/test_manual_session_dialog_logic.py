import pytest

from mk96_app_debian_rocket_tool.manual_session_dialog import can_create


@pytest.mark.parametrize(
    ("name", "selection", "expected"),
    [
        ("my-tool", {"a": (True, False)}, True),
        ("my-tool", {"a": (False, False), "b": (False, True)}, True),
        ("", {"a": (True, True)}, False),
        ("   ", {"a": (True, True)}, False),
        ("bad/name!", {"a": (True, True)}, False),
        ("my-tool", {"a": (False, False)}, False),
        ("my-tool", {}, False),
    ],
)
def test_can_create(name, selection, expected):
    assert can_create(name, selection) is expected
