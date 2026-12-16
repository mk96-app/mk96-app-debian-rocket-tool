"""What the Rocket.Chat user is allowed to do, per room.

Pure mapping from the user's global roles, room roles, the workspace permission table and
two message settings to the local API permissions (READ, POST, EDIT, DELETE, CLEAN).
"""

from dataclasses import dataclass

from .local_api_sessions import (
    PERMISSION_CLEAN,
    PERMISSION_DELETE,
    PERMISSION_EDIT,
    PERMISSION_POST,
    PERMISSION_READ,
)

SETTING_ALLOW_EDITING = "Message_AllowEditing"
SETTING_ALLOW_DELETING = "Message_AllowDeleting"
# Subscription types offered as rooms: channel, private group, direct message.
LISTED_ROOM_TYPES = ("c", "p", "d")


@dataclass(frozen=True)
class ServerAccess:
    """Per-server snapshot. A setting that could not be read is None."""

    global_roles: frozenset[str]
    permission_roles: dict[str, frozenset[str]]
    allow_editing: bool | None
    allow_deleting: bool | None


def room_capabilities(
    access: ServerAccess | None, room_roles: frozenset[str], read_only: bool
) -> frozenset[str]:
    """Local API permissions the user has in a room. Never fetched -> READ and POST."""
    if access is None:
        return frozenset({PERMISSION_READ, PERMISSION_POST})
    roles = access.global_roles | room_roles

    def has(permission_id: str) -> bool:
        return bool(roles & access.permission_roles.get(permission_id, frozenset()))

    caps = {PERMISSION_READ}
    if not read_only or has("post-readonly"):
        caps.add(PERMISSION_POST)
    if has("edit-message") or access.allow_editing is True:
        caps.add(PERMISSION_EDIT)
    if has("delete-message") or (has("delete-own-message") and access.allow_deleting is True):
        caps.add(PERMISSION_DELETE)
    if has("clean-channel-history"):
        caps.add(PERMISSION_CLEAN)
    return frozenset(caps)


def fetch_server_access(client) -> ServerAccess:
    """Read roles, permission table and settings from the server. Raises the client's
    RestApiError/AuthError on failure."""
    roles = client.get_own_roles()
    permissions = client.list_permission_roles()
    settings = client.get_public_settings([SETTING_ALLOW_EDITING, SETTING_ALLOW_DELETING])

    def flag(name: str) -> bool | None:
        value = settings.get(name)
        return value if isinstance(value, bool) else None

    return ServerAccess(
        global_roles=frozenset(roles),
        permission_roles={k: frozenset(v) for k, v in permissions.items()},
        allow_editing=flag(SETTING_ALLOW_EDITING),
        allow_deleting=flag(SETTING_ALLOW_DELETING),
    )


@dataclass(frozen=True, slots=True)
class RoomListing:
    """One room or DM of the owner. `name` is the room name (a DM: the other user's
    username), `display_name` the visible name if any, `room_type` the subscription type
    (c, p, d...)."""

    room_id: str
    name: str
    display_name: str | None
    room_type: str


@dataclass(frozen=True)
class ServerSnapshot:
    """Everything needed to answer "what may the user do in room X" for one server, plus
    the owner's room list. Never mutated once built: a refresh builds a new one."""

    access: ServerAccess
    rooms: dict[str, tuple[frozenset[str], bool]]  # room id -> (room roles, read-only)
    listings: tuple[RoomListing, ...] = ()


def exposure_capabilities(snapshot: ServerSnapshot | None, room_id: str) -> frozenset[str]:
    """Capabilities in one Rocket.Chat room. No snapshot yet -> READ and POST; a room
    missing from the subscriptions -> no room roles and not read-only."""
    if snapshot is None:
        return room_capabilities(None, frozenset(), False)
    room_roles, read_only = snapshot.rooms.get(room_id, (frozenset(), False))
    return room_capabilities(snapshot.access, room_roles, read_only)


def fetch_server_snapshot(client) -> ServerSnapshot:
    """Network: access plus the room roles/read-only flags and the room list of every
    subscription (one subscriptions request). Raises the client's RestApiError/AuthError
    on failure."""
    access = fetch_server_access(client)
    subscriptions = client.list_subscriptions()
    return ServerSnapshot(
        access,
        room_access_from_subscriptions(subscriptions),
        room_listings_from_subscriptions(subscriptions),
    )


def room_access_from_subscriptions(
    subscriptions: list[dict],
) -> dict[str, tuple[frozenset[str], bool]]:
    """room id -> (room roles, read-only) from subscription records."""
    return {
        sub["rid"]: (frozenset(sub.get("roles") or ()), bool(sub.get("ro")))
        for sub in subscriptions
        if sub.get("rid")
    }


def room_listings_from_subscriptions(subscriptions: list[dict]) -> tuple[RoomListing, ...]:
    """Owner's channels, private groups and DMs from subscription records, sorted by name
    (case-insensitive). Entries without a room id or a name, and other room types
    (omnichannel and the like, where history and posting do not work), are skipped."""
    listings = [
        RoomListing(sub["rid"], sub["name"], sub.get("fname") or None, sub["t"])
        for sub in subscriptions
        if sub.get("rid") and sub.get("name") and sub.get("t") in LISTED_ROOM_TYPES
    ]
    listings.sort(key=lambda listing: listing.name.lower())
    return tuple(listings)
