from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_window import describe_session

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).astimezone()


def test_describe_session_today():
    expires = NOW.replace(hour=18, minute=40)
    text = describe_session("claude-code", ["curl", "bash", "claude"], expires, NOW.replace(hour=10))
    assert text == "claude-code · curl ← bash ← claude · caduca 18:40"


def test_describe_session_other_day_includes_date():
    now = NOW.replace(hour=20, minute=0)
    expires = (now + timedelta(days=1)).replace(hour=8, minute=5)
    text = describe_session("claude-code", ["curl"], expires, now)
    assert text == f"claude-code · curl · caduca {expires:%d/%m} 08:05"
