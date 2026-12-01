import pytest
from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_window import describe_session, describe_session_short

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).astimezone()


@pytest.mark.parametrize("short", [False, True], ids=["full", "short"])
def test_describe_session_today_omits_date(short):
    expires = NOW.replace(hour=18, minute=40)
    now = NOW.replace(hour=10)
    if short:
        text = describe_session_short("claude-code", expires, now)
        assert text == "claude-code · caduca 18:40"
    else:
        text = describe_session("claude-code", ["curl", "bash", "claude"], expires, now)
        assert text == "claude-code · curl ← bash ← claude · caduca 18:40"


@pytest.mark.parametrize("short", [False, True], ids=["full", "short"])
def test_describe_session_other_day_includes_date(short):
    now = NOW.replace(hour=20, minute=0)
    expires = (now + timedelta(days=1)).replace(hour=8, minute=5)
    if short:
        text = describe_session_short("claude-code", expires, now)
        assert text == f"claude-code · caduca {expires:%d/%m} 08:05"
    else:
        text = describe_session("claude-code", ["curl"], expires, now)
        assert text == f"claude-code · curl · caduca {expires:%d/%m} 08:05"
