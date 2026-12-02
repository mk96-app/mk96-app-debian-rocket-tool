import os
import time
from datetime import datetime, timezone

import pytest

from mk96_app_debian_rocket_tool.clean_confirm_dialog import describe_clean_range, describe_pinned

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def madrid_time(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Madrid")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_whole_history_ignores_the_dates():
    text = describe_clean_range("1970-01-01T00:00:00Z", "2026-12-05T12:00:00Z", True, NOW)
    assert text == "todo el historial"


@pytest.mark.parametrize(
    "oldest, latest, expected",
    [
        ("2026-12-05T08:30:00Z", "2026-12-05T11:00:00Z", "del 05/12/2026 09:30 al 05/12/2026 12:00"),
        ("2026-12-01T22:30:00.000Z", "2026-12-04T10:00:00Z", "del 01/12/2026 23:30 al 04/12/2026 11:00"),
    ],
)
def test_range_is_shown_in_local_time(oldest, latest, expected):
    assert describe_clean_range(oldest, latest, False, NOW) == expected


def test_pinned_kept_or_deleted():
    assert describe_pinned(True) == "se conservan"
    assert describe_pinned(False) == "también se borran"
