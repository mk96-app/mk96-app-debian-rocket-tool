import pytest

from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CLEAN,
    PERMISSION_DELETE,
    PERMISSION_EDIT,
    PERMISSION_POST,
    PERMISSION_READ,
)
from mk96_app_debian_rocket_tool.rc_capabilities import (
    RoomListing,
    ServerAccess,
    ServerSnapshot,
    exposure_capabilities,
    fetch_server_access,
    fetch_server_snapshot,
    room_access_from_subscriptions,
    room_capabilities,
    room_listings_from_subscriptions,
)


def _access(perms=None, roles=(), editing=None, deleting=None):
    return ServerAccess(
        global_roles=frozenset(roles),
        permission_roles={k: frozenset(v) for k, v in (perms or {}).items()},
        allow_editing=editing,
        allow_deleting=deleting,
    )


def caps(access, room_roles=(), read_only=False):
    return room_capabilities(access, frozenset(room_roles), read_only)


def test_none_access_gives_read_and_post():
    assert caps(None) == {PERMISSION_READ, PERMISSION_POST}


def test_no_roles_no_settings_only_read_and_post():
    assert caps(_access()) == {PERMISSION_READ, PERMISSION_POST}


@pytest.mark.parametrize("permission_id, permission", [
    ("edit-message", PERMISSION_EDIT),
    ("delete-message", PERMISSION_DELETE),
    ("clean-channel-history", PERMISSION_CLEAN),
])
def test_permission_by_global_role(permission_id, permission):
    access = _access({permission_id: ["admin"]}, roles=["admin"])
    assert permission in caps(access)
    assert permission not in caps(_access({permission_id: ["admin"]}, roles=["employee"]))


@pytest.mark.parametrize("permission_id, permission", [
    ("edit-message", PERMISSION_EDIT),
    ("delete-message", PERMISSION_DELETE),
    ("clean-channel-history", PERMISSION_CLEAN),
])
def test_permission_by_room_role(permission_id, permission):
    access = _access({permission_id: ["owner"]}, roles=["employee"])
    assert permission in caps(access, room_roles=["owner"])
    assert permission not in caps(access, room_roles=["leader"])


def test_edit_by_setting_only():
    assert PERMISSION_EDIT in caps(_access(editing=True))
    assert PERMISSION_EDIT not in caps(_access(editing=False))
    assert PERMISSION_EDIT not in caps(_access(editing=None))


def test_delete_own_needs_setting_on():
    perms = {"delete-own-message": ["employee"]}
    assert PERMISSION_DELETE in caps(_access(perms, roles=["employee"], deleting=True))
    assert PERMISSION_DELETE not in caps(_access(perms, roles=["employee"], deleting=False))
    assert PERMISSION_DELETE not in caps(_access(perms, roles=["employee"], deleting=None))
    assert PERMISSION_DELETE not in caps(_access(perms, roles=["other"], deleting=True))


def test_delete_message_does_not_need_setting():
    access = _access({"delete-message": ["employee"]}, roles=["employee"], deleting=False)
    assert PERMISSION_DELETE in caps(access)


def test_read_only_room_needs_post_readonly():
    assert PERMISSION_POST not in caps(_access(), read_only=True)
    access = _access({"post-readonly": ["owner"]})
    assert PERMISSION_POST in caps(access, room_roles=["owner"], read_only=True)
    assert PERMISSION_POST in caps(_access({"post-readonly": ["admin"]}, roles=["admin"]), read_only=True)
    assert PERMISSION_READ in caps(_access(), read_only=True)


def test_subscriptions_parsing():
    result = room_access_from_subscriptions([
        {"rid": "a", "roles": ["owner", "leader"], "ro": True},
        {"rid": "b"},
        {"name": "no-rid"},
    ])
    assert result == {
        "a": (frozenset({"owner", "leader"}), True),
        "b": (frozenset(), False),
    }


class FakeClient:
    def get_own_roles(self):
        return ["employee"]

    def list_permission_roles(self):
        return {"edit-message": ["admin"]}

    def get_public_settings(self, ids):
        assert set(ids) == {"Message_AllowEditing", "Message_AllowDeleting"}
        return {"Message_AllowEditing": True}


def test_fetch_server_access_combines_calls():
    access = fetch_server_access(FakeClient())
    assert access == _access({"edit-message": ["admin"]}, roles=["employee"], editing=True, deleting=None)


def test_fetch_server_access_non_bool_setting_is_none():
    class Odd(FakeClient):
        def get_public_settings(self, ids):
            return {"Message_AllowEditing": "true"}

    assert fetch_server_access(Odd()).allow_editing is None


def test_exposure_capabilities_without_snapshot_is_read_and_post():
    assert exposure_capabilities(None, "a") == {PERMISSION_READ, PERMISSION_POST}


def test_exposure_capabilities_uses_room_roles_and_read_only_flag():
    access = _access({"clean-channel-history": ["owner"]}, roles=["employee"])
    snapshot = ServerSnapshot(access, {"a": (frozenset({"owner"}), True)})
    assert exposure_capabilities(snapshot, "a") == {PERMISSION_READ, PERMISSION_CLEAN}
    # A room missing from the subscriptions: no room roles, not read-only.
    assert exposure_capabilities(snapshot, "gone") == {PERMISSION_READ, PERMISSION_POST}


def test_fetch_server_snapshot_reads_access_and_subscriptions():
    class WithSubscriptions(FakeClient):
        def list_subscriptions(self):
            return [{"rid": "a", "roles": ["owner"], "ro": True}]

    snapshot = fetch_server_snapshot(WithSubscriptions())
    assert snapshot.access == fetch_server_access(FakeClient())
    assert snapshot.rooms == {"a": (frozenset({"owner"}), True)}


def test_room_listings_from_subscriptions_dm_uses_username_and_fname():
    subs = [{"rid": "d1", "t": "d", "name": "ana.garcia", "fname": "Ana García"}]
    assert room_listings_from_subscriptions(subs) == (
        RoomListing("d1", "ana.garcia", "Ana García", "d"),
    )


def test_room_listings_without_fname_has_no_display_name():
    subs = [{"rid": "g1", "t": "c", "name": "general"}]
    assert room_listings_from_subscriptions(subs) == (RoomListing("g1", "general", None, "c"),)


def test_room_listings_skip_entries_without_rid_or_name():
    subs = [
        {"t": "c", "name": "no-rid"},
        {"rid": "x", "t": "c"},
        {"rid": "ok", "t": "p", "name": "ok"},
    ]
    assert room_listings_from_subscriptions(subs) == (RoomListing("ok", "ok", None, "p"),)


def test_room_listings_sorted_case_insensitively():
    subs = [
        {"rid": "1", "t": "c", "name": "beta"},
        {"rid": "2", "t": "c", "name": "Alpha"},
        {"rid": "3", "t": "c", "name": "alpine"},
    ]
    names = [r.name for r in room_listings_from_subscriptions(subs)]
    assert names == ["Alpha", "alpine", "beta"]


def test_fetch_server_snapshot_fills_listings_with_one_subscriptions_call():
    calls = []

    class Counting(FakeClient):
        def list_subscriptions(self):
            calls.append(1)
            return [
                {"rid": "a", "t": "c", "name": "general", "fname": "General", "roles": ["owner"]}
            ]

    snapshot = fetch_server_snapshot(Counting())
    assert len(calls) == 1
    assert snapshot.listings == (RoomListing("a", "general", "General", "c"),)
    assert snapshot.rooms == {"a": (frozenset({"owner"}), False)}


def test_room_listings_keep_only_channels_groups_and_dms():
    subs = [
        {"rid": "c1", "t": "c", "name": "chan"},
        {"rid": "p1", "t": "p", "name": "group"},
        {"rid": "d1", "t": "d", "name": "dm"},
        {"rid": "l1", "t": "l", "name": "livechat"},
        {"rid": "v1", "t": "v", "name": "voip"},
        {"rid": "x1", "name": "no-type"},
    ]
    assert [listing.room_id for listing in room_listings_from_subscriptions(subs)] == [
        "c1",
        "d1",
        "p1",
    ]
