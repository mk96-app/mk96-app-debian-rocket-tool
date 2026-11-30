from datetime import datetime, timedelta, timezone

import pytest

from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    LoginGuard,
    PostRateLimiter,
    SessionStore,
    effective_grant,
    sanitize_client_name,
    utc_now,
)

START = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def _store(clock):
    return SessionStore(clock=clock)


def _create(store, ttl=timedelta(hours=8)):
    return store.create("claude-code", ["bash", "claude"], {"r1": Grant("r1", True, True)}, ttl)


def test_utc_now_is_timezone_aware():
    assert utc_now().tzinfo is not None


def test_create_returns_token_and_stores_only_hash():
    store = _store(FakeClock())
    session, token = _create(store)
    assert session.token_hash != token
    assert token not in session.token_hash
    assert store.authenticate(token) is session


def test_authenticate_wrong_token_is_none():
    store = _store(FakeClock())
    _create(store)
    assert store.authenticate("nope") is None


def test_expired_session_is_removed():
    clock = FakeClock()
    store = _store(clock)
    _, token = _create(store, ttl=timedelta(hours=1))
    clock.advance(hours=1, seconds=1)
    assert store.authenticate(token) is None
    assert store.active() == []


def test_prune_expired_reports_removal():
    clock = FakeClock()
    store = _store(clock)
    _create(store, ttl=timedelta(hours=1))
    assert store.prune_expired() is False
    clock.advance(hours=2)
    assert store.prune_expired() is True
    assert store.active() == []


def test_revoke_and_revoke_all():
    store = _store(FakeClock())
    first, token1 = _create(store)
    second, token2 = _create(store)
    assert store.revoke(first.session_id) is True
    assert store.revoke(first.session_id) is False
    assert store.authenticate(token1) is None
    assert store.authenticate(token2) is second
    store.revoke_all()
    assert store.active() == []


def test_effective_grant_is_intersection_with_config():
    grant = Grant("r1", True, True)
    exposure = {"id": "r1", "leer": True, "publicar": False}
    assert effective_grant(grant, exposure) == Grant("r1", True, False)
    assert effective_grant(grant, None) is None
    assert effective_grant(None, exposure) is None
    assert effective_grant(grant, {"id": "r1", "leer": False, "publicar": False}) is None


def test_login_guard_single_pending():
    guard = LoginGuard(clock=FakeClock())
    assert guard.try_begin() == (None, 0)
    assert guard.try_begin() == ("PENDING", 0)
    guard.finish(True)
    assert guard.try_begin() == (None, 0)


def test_login_guard_locks_after_three_denials():
    guard = LoginGuard(clock=FakeClock())
    for _ in range(3):
        assert guard.try_begin() == (None, 0)
        guard.finish(False)
    assert guard.try_begin() == ("LOCKED", 600)


def test_login_guard_unlocks_after_ten_minutes():
    clock = FakeClock()
    guard = LoginGuard(clock=clock)
    for _ in range(3):
        guard.try_begin()
        guard.finish(False)
    clock.advance(seconds=599)
    assert guard.try_begin() == ("LOCKED", 1)
    clock.advance(seconds=1)
    assert guard.try_begin() == (None, 0)


def test_login_guard_old_denials_expire():
    clock = FakeClock()
    guard = LoginGuard(clock=clock)
    for _ in range(2):
        guard.try_begin()
        guard.finish(False)
    clock.advance(seconds=601)
    guard.try_begin()
    guard.finish(False)
    assert guard.try_begin() == (None, 0)


def test_post_rate_limiter_allows_120_then_waits():
    clock = FakeClock()
    limiter = PostRateLimiter(clock=clock)
    for _ in range(120):
        assert limiter.check("s1") is None
    assert limiter.check("s1") == 60
    assert limiter.check("s2") is None
    clock.advance(seconds=60)
    assert limiter.check("s1") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" claude-code ", "claude-code"),
        ("My App_1.0", "My App_1.0"),
        ("a" * 32, "a" * 32),
        ("a" * 33, None),
        ("", None),
        ("   ", None),
        ("x;rm", None),
        (None, None),
        (42, None),
    ],
)
def test_sanitize_client_name(raw, expected):
    assert sanitize_client_name(raw) == expected


@pytest.mark.parametrize("value", ["false", "no", "true", 1, None])
def test_effective_grant_non_boolean_exposure_values_deny(value):
    exposure = {"id": "r1", "leer": value, "publicar": value}
    assert effective_grant(Grant("r1", True, True), exposure) is None
