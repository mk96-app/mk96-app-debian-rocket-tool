from datetime import datetime, timedelta, timezone

import pytest

from mk96_app_debian_rocket_tool.config import NO_EXPIRY
from mk96_app_debian_rocket_tool.local_api_sessions import (
    MANUAL_PROGRAM,
    PERMISSION_CONFIG_KEYS,
    PERMISSIONS,
    Grant,
    LoginGuard,
    PostRateLimiter,
    SessionOptions,
    SessionStore,
    effective_grant,
    render_prefix,
    sanitize_client_name,
)

START = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
ALL = frozenset(PERMISSIONS)  # a Rocket.Chat user who can do everything


class FakeClock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def _store(clock):
    return SessionStore(clock=clock)


def _create(store, ttl_hours=8):
    options = SessionOptions(ttl_hours=ttl_hours, max_read=500, prefix_template=None)
    return store.create(
        "claude-code",
        ["bash", "claude"],
        "Claude Code",
        "/home/u/proj",
        4242,
        {"r1": Grant("r1", frozenset({"READ", "POST"}))},
        options,
    )


@pytest.mark.parametrize("ttl_hours, max_read", [(2, 500), (8, 50), (-1, 100), (8, 2000)])
def test_session_options_reject_values_outside_options(ttl_hours, max_read):
    with pytest.raises(ValueError):
        SessionOptions(ttl_hours=ttl_hours, max_read=max_read, prefix_template=None)


def test_create_uses_session_ttl():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    assert session.expires_at == START + timedelta(hours=24)
    assert session.options.ttl_hours == 24 and session.options.max_read == 500
    assert (session.program, session.cwd, session.pid) == ("Claude Code", "/home/u/proj", 4242)


def test_create_returns_token_and_stores_only_hash():
    store = _store(FakeClock())
    session, token = _create(store)
    assert session.token_hash != token
    assert token not in session.token_hash
    assert store.authenticate(token) is session
    assert store.authenticate("nope") is None


def test_expired_session_is_removed_and_prune_reports_removal():
    clock = FakeClock()
    store = _store(clock)
    _, token = _create(store, ttl_hours=1)
    _create(store, ttl_hours=1)
    assert store.prune_expired() is False
    clock.advance(hours=1, seconds=1)
    assert store.authenticate(token) is None
    assert store.prune_expired() is True
    assert store.active() == []


def test_no_expiry_session_never_expires():
    clock = FakeClock()
    store = _store(clock)
    session, token = _create(store, ttl_hours=NO_EXPIRY)
    assert session.expires_at is None
    clock.advance(days=365 * 50)
    assert store.authenticate(token) is session
    assert store.prune_expired() is False
    assert store.active() == [session]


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
    grant = Grant("r1", frozenset({"READ", "POST"}))
    exposure = {"id": "r1", "leer": True, "publicar": False}
    assert effective_grant(grant, exposure, ALL) == Grant("r1", frozenset({"READ"}))
    assert effective_grant(grant, None, ALL) is None
    assert effective_grant(None, exposure, ALL) is None
    assert effective_grant(grant, {"id": "r1", "leer": False, "publicar": False}, ALL) is None


def test_effective_grant_drops_permissions_the_rocket_user_lacks():
    exposure = {"id": "r1", **{key: True for key in PERMISSION_CONFIG_KEYS.values()}}
    read_post = frozenset({"READ", "POST"})
    grant = Grant("r1", frozenset(PERMISSIONS))
    assert effective_grant(grant, exposure, read_post) == Grant("r1", read_post)
    assert effective_grant(Grant("r1", frozenset({"CLEAN"})), exposure, read_post) is None


def test_login_guard_single_pending():
    guard = LoginGuard(clock=FakeClock())
    assert guard.try_begin() == (None, 0)
    assert guard.try_begin() == ("PENDING", 0)
    guard.finish(True)
    assert guard.try_begin() == (None, 0)


def test_login_guard_locks_after_three_denials_and_unlocks_after_ten_minutes():
    clock = FakeClock()
    guard = LoginGuard(clock=clock)
    for _ in range(3):
        assert guard.try_begin() == (None, 0)
        guard.finish(False)
    assert guard.try_begin() == ("LOCKED", 600)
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


@pytest.mark.parametrize("value", ["false", 1, None])
def test_effective_grant_non_boolean_exposure_values_deny(value):
    exposure = {key: value for key in PERMISSION_CONFIG_KEYS.values()}
    assert effective_grant(Grant("r1", frozenset(PERMISSIONS)), exposure, ALL) is None


@pytest.mark.parametrize(
    ("template", "client", "expected"),
    [
        ("🤖 [{cliente}] ", "claude", "🤖 [claude] "),
        ("[Bot] ", "x", "[Bot] "),
        ("{x} {", "c", "{x} {"),
        (None, "c", ""),
    ],
)
def test_render_prefix(template, client, expected):
    assert render_prefix(template, client) == expected


def _create_kept(store, keep_token, ttl_hours=8):
    options = SessionOptions(ttl_hours=ttl_hours, max_read=500, prefix_template=None)
    return store.create(
        "mine", [], MANUAL_PROGRAM, None, 0, {}, options, keep_token=keep_token
    )


def test_manual_session_keeps_token():
    store = _store(FakeClock())
    session, token = _create_kept(store, True)
    assert session.is_manual is True
    assert store.token_for(session.session_id) == token
    assert store.authenticate(token) is session


def test_requested_session_has_no_token():
    store = _store(FakeClock())
    session, _token = _create_kept(store, False)
    assert session.is_manual is False
    assert store.token_for(session.session_id) is None
    assert store.token_for("unknown") is None
    assert not hasattr(session, "token")


def test_revoked_or_expired_manual_session_drops_token():
    clock = FakeClock()
    store = _store(clock)
    a, _ = _create_kept(store, True)
    b, _ = _create_kept(store, True)
    c, token_c = _create_kept(store, True, ttl_hours=1)
    d, _ = _create_kept(store, True)
    store.revoke(a.session_id)
    assert store.token_for(a.session_id) is None
    assert a.session_id not in store._kept_tokens
    clock.advance(hours=2)
    assert store.authenticate(token_c) is None  # expired on authenticate
    assert store.token_for(c.session_id) is None
    assert store.token_for(b.session_id) is not None  # 8h sessions still alive at 2h
    clock.advance(hours=7)
    assert store.prune_expired() is True
    assert store.token_for(b.session_id) is None
    assert b.session_id not in store._kept_tokens
    e, _ = _create_kept(store, True)
    store.revoke_all()
    assert store.token_for(e.session_id) is None
    assert store.token_for(d.session_id) is None
    assert store._kept_tokens == {}


def test_token_for_never_hands_out_token_of_expired_session():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create_kept(store, True, ttl_hours=1)
    clock.advance(hours=2)
    assert store.token_for(session.session_id) is None  # before any authenticate/prune
    assert store.token_for(session.session_id) is None
    assert session not in store.active()


def test_grant_allows_only_its_permissions():
    grant = Grant("r1", frozenset({"READ", "CLEAN"}))
    assert [p for p in PERMISSIONS if grant.allows(p)] == ["READ", "CLEAN"]


@pytest.mark.parametrize("permissions", [frozenset({"ADMIN"}), frozenset({"read"}), {"READ"}])
def test_grant_rejects_unknown_names_and_non_frozensets(permissions):
    with pytest.raises(ValueError):
        Grant("r1", permissions)


def _flags(*allowed):
    return {"id": "r1", **{key: p in allowed for p, key in PERMISSION_CONFIG_KEYS.items()}}


@pytest.mark.parametrize(
    "granted, allowed, expected",
    [
        (PERMISSIONS, PERMISSIONS, PERMISSIONS),
        (PERMISSIONS, ("READ", "POST"), ("READ", "POST")),
        (("EDIT", "DELETE", "CLEAN"), ("READ", "POST"), None),
        (("READ", "EDIT"), ("EDIT", "CLEAN"), ("EDIT",)),
        (("DELETE",), ("DELETE",), ("DELETE",)),
        (("CLEAN",), PERMISSIONS, ("CLEAN",)),
        ((), PERMISSIONS, None),
        (PERMISSIONS, (), None),
    ],
)
def test_effective_grant_intersects_five_permissions(granted, allowed, expected):
    result = effective_grant(Grant("r1", frozenset(granted)), _flags(*allowed), ALL)
    assert result == (None if expected is None else Grant("r1", frozenset(expected)))


def test_renew_extends_from_now_and_keeps_token():
    clock = FakeClock()
    store = _store(clock)
    session, token = _create(store, ttl_hours=4)
    clock.advance(hours=3)
    assert store.renew(session.session_id) is True
    assert session.expires_at == START + timedelta(hours=7)
    assert store.authenticate(token) is session
    clock.advance(hours=3, minutes=59)
    assert store.authenticate(token) is session


def test_renew_refuses_revoked_expired_or_no_expiry():
    clock = FakeClock()
    store = _store(clock)
    revoked, _ = _create(store)
    store.revoke(revoked.session_id)
    expired, _ = _create(store, ttl_hours=1)
    forever, _ = _create(store, ttl_hours=NO_EXPIRY)
    clock.advance(hours=2)
    assert store.renew(revoked.session_id) is False
    assert store.renew(expired.session_id) is False
    assert store.renew("unknown") is False
    assert store.renew(forever.session_id) is False
    assert forever.expires_at is None
    assert store.authenticate("whatever") is None
    assert expired.expires_at == START + timedelta(hours=1)
    assert revoked.session_id not in [s.session_id for s in store.active()]
