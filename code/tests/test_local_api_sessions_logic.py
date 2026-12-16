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
    TemporaryGrant,
    effective_permissions,
    render_prefix,
    sanitize_client_name,
    session_exposure,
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


NONE = frozenset()  # no temporary permissions


def test_effective_permissions_is_intersection_with_config():
    grant = Grant("r1", frozenset({"READ", "POST"}))
    exposure = {"id": "r1", "leer": True, "publicar": False}
    assert effective_permissions(grant, exposure, NONE, ALL) == {"READ"}
    assert effective_permissions(None, exposure, NONE, ALL) == NONE
    no_flags = {"id": "r1", "leer": False, "publicar": False}
    assert effective_permissions(grant, no_flags, NONE, ALL) == NONE


def test_effective_permissions_drops_permissions_the_rocket_user_lacks():
    exposure = {"id": "r1", **{key: True for key in PERMISSION_CONFIG_KEYS.values()}}
    read_post = frozenset({"READ", "POST"})
    grant = Grant("r1", frozenset(PERMISSIONS))
    assert effective_permissions(grant, exposure, NONE, read_post) == read_post
    clean = Grant("r1", frozenset({"CLEAN"}))
    assert effective_permissions(clean, exposure, NONE, read_post) == NONE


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


def test_post_rate_limiter_forgets_sessions_idle_for_a_window():
    clock = FakeClock()
    limiter = PostRateLimiter(clock=clock)
    for session_id in ("s1", "s2", "s3"):
        limiter.check(session_id)
    clock.advance(seconds=60)
    limiter.check("s4")
    assert limiter.tracked_sessions() == 1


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
def test_effective_permissions_non_boolean_exposure_values_deny(value):
    exposure = {key: value for key in PERMISSION_CONFIG_KEYS.values()}
    grant = Grant("r1", frozenset(PERMISSIONS))
    assert effective_permissions(grant, exposure, NONE, ALL) == NONE


@pytest.mark.parametrize(
    ("template", "client", "expected"),
    [
        ("🤖 [{cliente}]", "claude", "🤖 [claude] "),
        ("[Bot]", "x", "[Bot] "),
        ("{x} {", "c", "{x} { "),
        # Templates saved with the old trailing space never give a double space.
        ("🤖 [{cliente}] ", "claude", "🤖 [claude] "),
        ("📢  ", "c", "📢 "),
        ("", "c", ""),
        ("   ", "c", ""),
        (None, "c", ""),
    ],
)
def test_render_prefix(template, client, expected):
    assert render_prefix(template, client) == expected


def _create_kept(store, ttl_hours=8, program=MANUAL_PROGRAM):
    options = SessionOptions(ttl_hours=ttl_hours, max_read=500, prefix_template=None)
    return store.create("mine", [], program, None, 0, {}, options)


@pytest.mark.parametrize("program", [MANUAL_PROGRAM, "Claude Code"])
def test_every_session_keeps_its_token_in_the_store_only(program):
    store = _store(FakeClock())
    session, token = _create_kept(store, program=program)
    assert store.token_for(session.session_id) == token
    assert store.authenticate(token) is session
    assert store.token_for("unknown") is None
    assert not hasattr(session, "token")


def test_revoked_or_expired_manual_session_drops_token():
    clock = FakeClock()
    store = _store(clock)
    a, _ = _create_kept(store)
    b, _ = _create_kept(store)
    c, token_c = _create_kept(store, ttl_hours=1)
    d, _ = _create_kept(store)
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
    e, _ = _create_kept(store)
    store.revoke_all()
    assert store.token_for(e.session_id) is None
    assert store.token_for(d.session_id) is None
    assert store._kept_tokens == {}


def test_token_for_never_hands_out_token_of_expired_session():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create_kept(store, ttl_hours=1)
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
def test_effective_permissions_intersects_five_permissions(granted, allowed, expected):
    result = effective_permissions(Grant("r1", frozenset(granted)), _flags(*allowed), NONE, ALL)
    assert result == frozenset(expected or ())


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


def _own_exposure(exposure_id="e1"):
    return {
        "id": exposure_id,
        "servidor_id": "s1",
        "room_id": "rid1",
        "room_type": "c",
        "nombre": "general",
        **{key: False for key in PERMISSION_CONFIG_KEYS.values()},
    }


def test_temporary_grant_active_until_expiry():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=24)
    grant = TemporaryGrant("e1", frozenset({"POST"}), clock() + timedelta(hours=1))
    assert store.add_temporary(session.session_id, grant) is True
    assert store.temporary_permissions(session.session_id) == {"e1": frozenset({"POST"})}
    clock.advance(minutes=60)
    assert store.temporary_permissions(session.session_id) == {}


def test_temporary_grant_until_session_end_never_expires_alone():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=NO_EXPIRY)
    store.add_temporary(session.session_id, TemporaryGrant("e1", frozenset({"POST"}), None))
    clock.advance(days=10)
    assert store.temporary_permissions(session.session_id) == {"e1": frozenset({"POST"})}


def test_own_exposure_dropped_with_its_last_temporary_grant():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=24)
    until = clock() + timedelta(hours=1)
    store.add_own_temporary(session.session_id, _own_exposure(), frozenset({"POST"}), until)
    assert "e1" in session.own_exposures
    clock.advance(hours=2)
    store.temporary_permissions(session.session_id)
    assert session.own_exposures == {}
    assert session.temporary == []


def test_add_grant_unions_permissions():
    store = _store(FakeClock())
    session, _ = _create(store)
    store.add_grant(session.session_id, "e1", frozenset({"READ"}))
    store.add_grant(session.session_id, "e1", frozenset({"POST"}))
    assert session.grants["e1"].permissions == frozenset({"READ", "POST"})


def test_effective_permissions_adds_temporary_over_config_flags():
    exposure = {**_own_exposure(), PERMISSION_CONFIG_KEYS["READ"]: True}
    grant = Grant("e1", frozenset({"READ", "POST"}))
    temporary = frozenset({"POST"})
    assert effective_permissions(grant, exposure, temporary, ALL) == {"READ", "POST"}
    assert effective_permissions(grant, exposure, temporary, frozenset({"READ"})) == {"READ"}
    assert effective_permissions(None, _own_exposure(), temporary, ALL) == {"POST"}


def test_session_exposure_looks_in_config_then_own():
    store = _store(FakeClock())
    session, _ = _create(store)
    session.own_exposures["e2"] = _own_exposure("e2")
    config = [_own_exposure("e1")]
    assert session_exposure(session, config, "e1") is config[0]
    assert session_exposure(session, config, "e2") is session.own_exposures["e2"]
    assert session_exposure(session, config, "e3") is None


def test_add_temporary_to_revoked_session_is_false():
    store = _store(FakeClock())
    session, _ = _create(store)
    store.revoke(session.session_id)
    grant = TemporaryGrant("e1", frozenset({"POST"}), None)
    assert store.add_temporary(session.session_id, grant) is False
    own = _own_exposure()
    assert store.add_own_temporary(session.session_id, own, grant.permissions, None) is None
    assert store.add_grant(session.session_id, "e1", frozenset({"POST"})) is False
    assert store.temporary_permissions(session.session_id) == {}


def test_move_temporary_rekeys_grants_and_drops_own_exposure():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=24)
    until = clock() + timedelta(hours=1)
    store.add_own_temporary(session.session_id, _own_exposure(), frozenset({"POST"}), until)
    store.add_temporary(session.session_id, TemporaryGrant("e2", frozenset({"READ"}), None))
    store.move_temporary(session.session_id, "e1", "cfg1")
    assert session.own_exposures == {}
    assert session.temporary == [
        TemporaryGrant("cfg1", frozenset({"POST"}), until),
        TemporaryGrant("e2", frozenset({"READ"}), None),
    ]
    store.move_temporary("gone", "e1", "cfg1")  # unknown session: nothing happens


def test_add_own_temporary_stores_the_copy_and_returns_it():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    own = _own_exposure()
    assert store.add_own_temporary(session.session_id, own, frozenset({"POST"}), None) is own
    assert session.own_exposures == {"e1": own}
    assert session.temporary == [TemporaryGrant("e1", frozenset({"POST"}), None)]


def test_add_own_temporary_reuses_an_existing_copy_of_the_same_room():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    first = _own_exposure("e1")
    store.add_own_temporary(session.session_id, first, frozenset({"READ"}), None)
    second = _own_exposure("e2")
    got = store.add_own_temporary(session.session_id, second, frozenset({"POST"}), None)
    assert got is first
    assert list(session.own_exposures) == ["e1"]
    assert store.temporary_permissions(session.session_id) == {"e1": frozenset({"READ", "POST"})}


def test_add_own_temporary_keeps_copies_of_other_rooms_apart():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    store.add_own_temporary(session.session_id, _own_exposure("e1"), frozenset({"READ"}), None)
    other_server = {**_own_exposure("e2"), "servidor_id": "s2"}
    other_room = {**_own_exposure("e3"), "room_id": "rid3"}
    for other in (other_server, other_room):
        stored = store.add_own_temporary(session.session_id, other, frozenset({"READ"}), None)
        assert stored is other
    assert list(session.own_exposures) == ["e1", "e2", "e3"]


def test_set_grant_replaces_the_room_permissions_and_empty_drops_the_room():
    store = _store(FakeClock())
    session, _ = _create(store)
    store.add_grant(session.session_id, "e1", frozenset({"READ", "POST"}))
    assert store.set_grant(session.session_id, "e1", frozenset({"READ"}))
    assert session.grants["e1"].permissions == frozenset({"READ"})
    assert store.set_grant(session.session_id, "e1", frozenset())
    assert "e1" not in session.grants
    assert not store.set_grant("gone", "e1", frozenset({"READ"}))


def test_remove_temporary_drops_that_grant_and_an_own_room_left_without_grants():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    store.add_own_temporary(session.session_id, _own_exposure(), frozenset({"POST"}), None)
    kept = TemporaryGrant("cfg1", frozenset({"READ"}), None)
    store.add_temporary(session.session_id, kept)
    assert store.remove_temporary(session.session_id, session.temporary[0])
    assert session.temporary == [kept]
    assert session.own_exposures == {}
    missing = TemporaryGrant("x", frozenset({"READ"}), None)
    assert not store.remove_temporary(session.session_id, missing)


def test_temporary_on_the_same_room_merges_into_one_grant_with_the_later_end():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=24)
    soon, later = clock() + timedelta(hours=1), clock() + timedelta(hours=4)
    store.add_temporary(session.session_id, TemporaryGrant("cfg1", frozenset({"POST"}), later))
    store.add_temporary(session.session_id, TemporaryGrant("cfg1", frozenset({"READ"}), soon))
    assert session.temporary == [TemporaryGrant("cfg1", frozenset({"READ", "POST"}), later)]
    # "until the session ends" (None) is the longest
    store.add_temporary(session.session_id, TemporaryGrant("cfg1", frozenset({"EDIT"}), None))
    assert session.temporary == [
        TemporaryGrant("cfg1", frozenset({"READ", "POST", "EDIT"}), None)
    ]


def test_own_temporary_on_the_same_room_merges_too():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    store.add_own_temporary(session.session_id, _own_exposure("e1"), frozenset({"POST"}), None)
    store.add_own_temporary(session.session_id, _own_exposure("e2"), frozenset({"READ"}), None)
    assert session.temporary == [TemporaryGrant("e1", frozenset({"READ", "POST"}), None)]


def test_set_temporary_permissions_replaces_and_empty_removes():
    store = _store(FakeClock())
    session, _ = _create(store, ttl_hours=24)
    store.add_own_temporary(session.session_id, _own_exposure(), frozenset({"POST"}), None)
    grant = session.temporary[0]
    assert store.set_temporary_permissions(session.session_id, grant, frozenset({"READ"}))
    assert session.temporary == [TemporaryGrant("e1", frozenset({"READ"}), None)]
    assert store.set_temporary_permissions(session.session_id, session.temporary[0], frozenset())
    assert session.temporary == [] and session.own_exposures == {}
    assert not store.set_temporary_permissions(session.session_id, grant, frozenset({"READ"}))


def test_set_options_changes_what_a_renewal_uses():
    clock = FakeClock()
    store = _store(clock)
    session, _ = _create(store, ttl_hours=8)
    expires = session.expires_at
    options = SessionOptions(ttl_hours=1, max_read=100, prefix_template="[x] ")
    assert store.set_options(session.session_id, options)
    assert session.options == options and session.expires_at == expires
    assert store.renew(session.session_id)
    assert session.expires_at == clock() + timedelta(hours=1)
    assert not store.set_options("gone", options)


def test_renew_applies_a_duration_changed_to_or_from_no_expiry():
    clock = FakeClock()
    store = _store(clock)
    timed, _ = _create(store, ttl_hours=8)
    store.set_options(timed.session_id, SessionOptions(NO_EXPIRY, 500, None))
    assert store.renew(timed.session_id) and timed.expires_at is None
    forever, _ = _create(store, ttl_hours=NO_EXPIRY)
    store.set_options(forever.session_id, SessionOptions(4, 500, None))
    assert store.renew(forever.session_id)
    assert forever.expires_at == clock() + timedelta(hours=4)


def test_set_paused_marks_and_unmarks_a_live_session():
    clock = FakeClock()
    store = _store(clock)
    session, token = _create(store)
    assert session.paused is False
    assert store.set_paused(session.session_id, True)
    assert store.authenticate(token).paused is True  # still found: the routes refuse it
    assert store.set_paused(session.session_id, False)
    assert session.paused is False
    assert not store.set_paused("gone", True)
