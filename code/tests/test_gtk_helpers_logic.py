import pytest

from mk96_app_debian_rocket_tool.config import CLIPBOARD_NEVER
from mk96_app_debian_rocket_tool.gtk_helpers import copy_secret_to_clipboard


class FakeClipboard:
    def __init__(self):
        self.text = None
        self.stored = False

    def set_text(self, text, length):
        self.text = text

    def store(self):
        self.stored = True

    def request_text(self, callback):
        callback(self, self.text)


class FakeScheduler:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds, callback):
        self.calls.append((seconds, callback))
        return 1


@pytest.mark.parametrize(
    "copied_later, expected_text",
    [
        (None, ""),
        ("something the user copied", "something the user copied"),
    ],
)
def test_copy_secret_clears_it_later_only_if_still_there(copied_later, expected_text):
    clipboard = FakeClipboard()
    scheduler = FakeScheduler()
    copy_secret_to_clipboard("secret-token", 30, clipboard, scheduler)
    assert clipboard.text == "secret-token" and clipboard.stored
    [(seconds, clear)] = scheduler.calls
    assert seconds == 30
    if copied_later is not None:
        clipboard.text = copied_later
    assert clear() is False
    assert clipboard.text == expected_text


def test_copy_secret_never_cleared_when_set_to_never():
    clipboard = FakeClipboard()
    scheduler = FakeScheduler()
    copy_secret_to_clipboard("secret-token", CLIPBOARD_NEVER, clipboard, scheduler)
    assert clipboard.text == "secret-token" and scheduler.calls == []
