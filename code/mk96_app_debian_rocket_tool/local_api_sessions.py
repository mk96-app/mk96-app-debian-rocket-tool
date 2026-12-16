"""Sessions, grants and limits for the local API. Pure logic, no I/O or GTK.

Used from several HTTP request threads, so the stateful classes guard their data with a
lock. Sessions are matched by the SHA-256 of their token. The plain token is also kept in
memory, in the store only, so the owner can copy it from the app; it is dropped with its
session (revoke, expiry, app exit) and never written to disk or logs.
"""

import hashlib
import hmac
import logging
import math
import re
import secrets
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.config import (
    API_PERMISSION_KEYS,
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    NO_EXPIRY,
)

logger = logging.getLogger(__name__)

LOGIN_PENDING = "PENDING"
LOGIN_LOCKED = "LOCKED"
LOGIN_MAX_DENIALS = 3
LOGIN_DENIAL_WINDOW_S = 600
LOGIN_LOCK_S = 600
POST_LIMIT_PER_WINDOW = 120
POST_WINDOW_S = 60
IDEMPOTENCY_TTL_S = 3600
IDEMPOTENCY_NEW = "NEW"
IDEMPOTENCY_IN_FLIGHT = "IN_FLIGHT"
IDEMPOTENCY_MISMATCH = "MISMATCH"
IDEMPOTENCY_REPLAY = "REPLAY"
TOKEN_BYTES = 32
CLIENT_NAME_RE = re.compile(r"[A-Za-z0-9 ._-]{1,32}")
KNOWN_PROGRAMS = {
    "claude": "Claude Code",
    "code": "VS Code",
    "codex": "Codex",
    "cursor": "Cursor",
}
SHELLS = frozenset({"bash", "sh", "zsh", "fish", "dash"})
UNKNOWN_PROGRAM = "desconocido"
MANUAL_PROGRAM = "Manual"  # origin of a session the owner created in the app

PERMISSION_READ = "READ"
PERMISSION_POST = "POST"
PERMISSION_EDIT = "EDIT"
PERMISSION_DELETE = "DELETE"
PERMISSION_CLEAN = "CLEAN"
# Per-room permissions, in the order used everywhere they are listed (JSON, UI).
PERMISSIONS: tuple[str, ...] = (
    PERMISSION_READ,
    PERMISSION_POST,
    PERMISSION_EDIT,
    PERMISSION_DELETE,
    PERMISSION_CLEAN,
)
# Permission name -> flag of an exposed room in config.yaml (`api_local.salas`).
PERMISSION_CONFIG_KEYS: dict[str, str] = dict(zip(PERMISSIONS, API_PERMISSION_KEYS))
# Durations (hours) the owner can pick for a temporary grant; "until the session ends" is
# a grant with no expiry.
TEMPORARY_HOURS_OPTIONS: tuple[int, ...] = (1, 4, 8, 24)
DEFAULT_TEMPORARY_HOURS = 1


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Grant:
    """What a session may do in one exposed room: a subset of PERMISSIONS."""

    room_id: str  # exposure id
    permissions: frozenset[str]

    def __post_init__(self) -> None:
        if not isinstance(self.permissions, frozenset):
            raise ValueError("permissions must be a frozenset")
        unknown = self.permissions.difference(PERMISSIONS)
        if unknown:
            raise ValueError(f"unknown permissions {sorted(unknown)}")

    def allows(self, permission: str) -> bool:
        return permission in self.permissions


@dataclass(frozen=True, slots=True)
class TemporaryGrant:
    """Permissions a session holds on one room for a limited time, on top of the config.

    `expires_at` None means until the session ends."""

    exposure_id: str
    permissions: frozenset[str]
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class SessionOptions:
    """What the owner chose for one session in the approval popup.

    `prefix_template` is a snapshot of the template TEXT (not its id), so editing or
    deleting the template later does not change a live session. None means no prefix."""

    ttl_hours: int
    max_read: int
    prefix_template: str | None

    def __post_init__(self) -> None:
        if self.ttl_hours not in API_TTL_HOURS_OPTIONS:
            raise ValueError(f"ttl_hours must be one of {API_TTL_HOURS_OPTIONS}")
        if self.max_read not in API_READ_LIMIT_OPTIONS:
            raise ValueError(f"max_read must be one of {API_READ_LIMIT_OPTIONS}")


@dataclass(slots=True)
class Session:
    session_id: str
    client_name: str
    process_chain: list[str]
    program: str  # friendly name, see describe_program
    cwd: str | None  # working folder of the client when it logged in; None if unreadable
    pid: int
    token_hash: str
    expires_at: datetime | None  # None: never expires
    grants: dict[str, Grant]
    options: SessionOptions
    # Rooms that are not in the config, usable only through temporary grants: exposure
    # dicts like config.normalize_exposure with every permission flag False.
    own_exposures: dict[str, dict] = field(default_factory=dict)
    temporary: list[TemporaryGrant] = field(default_factory=list)
    # Paused by the owner: the token stays valid but the routes refuse every request
    # (logging out excepted) until it is resumed.
    paused: bool = False


def _is_expired(session: Session, now: datetime) -> bool:
    return session.expires_at is not None and session.expires_at <= now


def _later_end(first: datetime | None, second: datetime | None) -> datetime | None:
    """The later of two temporary ends; None ("until the session ends") is the latest."""
    if first is None or second is None:
        return None
    return max(first, second)


def _merge_temporary(session: Session, grant: TemporaryGrant) -> None:
    """Store `grant`, merged into the session's temporary grant on the same room if there
    is one (permissions joined, the later end kept): one room, one temporary grant."""
    for index, current in enumerate(session.temporary):
        if current.exposure_id == grant.exposure_id:
            session.temporary[index] = TemporaryGrant(
                grant.exposure_id,
                current.permissions | grant.permissions,
                _later_end(current.expires_at, grant.expires_at),
            )
            return
    session.temporary.append(grant)


class SessionStore:
    def __init__(
        self,
        clock: Callable[[], datetime] = utc_now,
        token_factory: Callable[[], str] = lambda: secrets.token_urlsafe(TOKEN_BYTES),
    ) -> None:
        self._clock = clock
        self._token_factory = token_factory
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._kept_tokens: dict[str, str] = {}  # session_id -> plain token

    def create(
        self,
        client_name: str,
        process_chain: list[str],
        program: str,
        cwd: str | None,
        pid: int,
        grants: dict[str, Grant],
        options: SessionOptions,
    ) -> tuple[Session, str]:
        token = self._token_factory()
        session = Session(
            session_id=secrets.token_hex(8),
            client_name=client_name,
            process_chain=list(process_chain),
            program=program,
            cwd=cwd,
            pid=pid,
            token_hash=_hash_token(token),
            expires_at=(
                None
                if options.ttl_hours == NO_EXPIRY
                else self._clock() + timedelta(hours=options.ttl_hours)
            ),
            grants=dict(grants),
            options=options,
        )
        with self._lock:
            self._sessions[session.session_id] = session
            self._kept_tokens[session.session_id] = token
        return session, token

    def authenticate(self, token: str) -> Session | None:
        candidate = _hash_token(token)
        now = self._clock()
        with self._lock:
            found = None
            for session in list(self._sessions.values()):
                if hmac.compare_digest(session.token_hash, candidate):
                    found = session
            if found is None:
                return None
            if _is_expired(found, now):
                self._drop(found.session_id)
                return None
            return found

    def _drop(self, session_id: str) -> bool:
        """Remove a session and its kept token. Caller must hold the lock."""
        self._kept_tokens.pop(session_id, None)
        return self._sessions.pop(session_id, None) is not None

    def token_for(self, session_id: str) -> str | None:
        """Plain token of an active session; None when it is gone or expired."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                self._kept_tokens.pop(session_id, None)
                return None
            if _is_expired(session, self._clock()):
                self._drop(session_id)
                return None
            return self._kept_tokens.get(session_id)

    def revoke(self, session_id: str) -> bool:
        with self._lock:
            return self._drop(session_id)

    def renew(self, session_id: str) -> bool:
        """Restart the clock of a live session with its current duration (the owner may
        have changed it, see set_options): expiry becomes now + duration, or none for
        "Sin caducidad". The token is kept. False (nothing changes) for an unknown, revoked
        or already expired session, or one that never expires and keeps no expiry."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            now = self._clock()
            if _is_expired(session, now):
                return False
            never_expires = session.options.ttl_hours == NO_EXPIRY
            if never_expires and session.expires_at is None:
                return False
            session.expires_at = (
                None if never_expires else now + timedelta(hours=session.options.ttl_hours)
            )
            return True

    def add_temporary(self, session_id: str, grant: TemporaryGrant) -> bool:
        """Add a temporary grant on a config exposure, merged into the one the room already
        has (see _merge_temporary). False when the session is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            _merge_temporary(session, grant)
            return True

    def add_own_temporary(
        self,
        session_id: str,
        own_exposure: dict,
        permissions: frozenset[str],
        expires_at: datetime | None,
    ) -> dict | None:
        """Add a temporary grant on an unconfigured room through the session's own copy of
        it: an existing copy of the same room (same server and Rocket.Chat room id) is
        reused, else `own_exposure` is stored, so two requests racing for the same room
        never make two copies. Returns the copy the grant went to; None when the session
        is gone."""
        room = (own_exposure["servidor_id"], own_exposure["room_id"])
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            exposure = next(
                (
                    e
                    for e in session.own_exposures.values()
                    if (e["servidor_id"], e["room_id"]) == room
                ),
                own_exposure,
            )
            session.own_exposures[exposure["id"]] = exposure
            _merge_temporary(session, TemporaryGrant(exposure["id"], permissions, expires_at))
            return exposure

    def add_grant(self, session_id: str, exposure_id: str, permissions: frozenset[str]) -> bool:
        """Union `permissions` into the session's grant for a room. False when the session
        is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            current = session.grants.get(exposure_id)
            merged = permissions if current is None else current.permissions | permissions
            session.grants[exposure_id] = Grant(exposure_id, merged)
            return True

    def set_grant(self, session_id: str, exposure_id: str, permissions: frozenset[str]) -> bool:
        """Owner edit: the session's grant for a room becomes exactly `permissions`; empty
        drops the room from the session. False when the session is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            if permissions:
                session.grants[exposure_id] = Grant(exposure_id, permissions)
            else:
                session.grants.pop(exposure_id, None)
            return True

    def set_temporary_permissions(
        self, session_id: str, grant: TemporaryGrant, permissions: frozenset[str]
    ) -> bool:
        """Owner edit: `grant` keeps its room and end with exactly `permissions`; empty
        removes it (see remove_temporary). False when the session or the grant is gone."""
        if not permissions:
            return self.remove_temporary(session_id, grant)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or grant not in session.temporary:
                return False
            index = session.temporary.index(grant)
            session.temporary[index] = TemporaryGrant(
                grant.exposure_id, permissions, grant.expires_at
            )
            return True

    def set_options(self, session_id: str, options: SessionOptions) -> bool:
        """Owner edit: duration, read limit and prefix of a live session. The current
        expiry is kept; the next renewal uses the new duration. False when it is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            session.options = options
            return True

    def set_paused(self, session_id: str, paused: bool) -> bool:
        """Owner edit: pause or resume a live session. False when it is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            session.paused = paused
            return True

    def remove_temporary(self, session_id: str, grant: TemporaryGrant) -> bool:
        """Owner edit: drop one temporary grant, and the session's own copy of its room when
        no other temporary grant uses it. False when the session or the grant is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or grant not in session.temporary:
                return False
            session.temporary.remove(grant)
            still_used = any(g.exposure_id == grant.exposure_id for g in session.temporary)
            if not still_used:
                session.own_exposures.pop(grant.exposure_id, None)
            return True

    def move_temporary(self, session_id: str, from_id: str, to_id: str) -> None:
        """Re-key the temporary grants of the session's own room `from_id` to the config
        exposure `to_id` (the room was just added to the config) and drop the own copy, so
        the room is not listed twice. Nothing happens when the session is gone."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return
            session.temporary = [
                TemporaryGrant(to_id, g.permissions, g.expires_at) if g.exposure_id == from_id
                else g
                for g in session.temporary
            ]
            session.own_exposures.pop(from_id, None)

    def temporary_permissions(self, session_id: str) -> dict[str, frozenset[str]]:
        """Active temporary permissions per exposure id. Expired grants are dropped, and so
        are own exposures left without any temporary grant."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return {}
            now = self._clock()
            session.temporary = [
                g for g in session.temporary if g.expires_at is None or g.expires_at > now
            ]
            active: dict[str, frozenset[str]] = {}
            for grant in session.temporary:
                active[grant.exposure_id] = active.get(grant.exposure_id, frozenset()) | (
                    grant.permissions
                )
            for exposure_id in list(session.own_exposures):
                if exposure_id not in active:
                    del session.own_exposures[exposure_id]
            return active

    def revoke_all(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._kept_tokens.clear()

    def prune_expired(self) -> bool:
        now = self._clock()
        with self._lock:
            expired = [sid for sid, s in self._sessions.items() if _is_expired(s, now)]
            for sid in expired:
                self._drop(sid)
        return bool(expired)

    def active(self) -> list[Session]:
        with self._lock:
            return list(self._sessions.values())


def exposure_permissions(exposure: dict) -> frozenset[str]:
    """Permissions the config allows on an exposed room (only flags that are really True)."""
    return frozenset(p for p in PERMISSIONS if exposure.get(PERMISSION_CONFIG_KEYS[p]) is True)


def available_permissions(exposure: dict, capabilities: frozenset[str]) -> frozenset[str]:
    """Permissions usable on an exposed room: allowed by the config AND by what the
    Rocket.Chat user can do there (`capabilities`, see rc_capabilities)."""
    return exposure_permissions(exposure) & capabilities


def session_exposure(session: Session, exposures: list[dict], exposure_id: str) -> dict | None:
    """The exposure with this id: from the config list, else the session's own rooms."""
    for exposure in exposures:
        if exposure.get("id") == exposure_id:
            return exposure
    return session.own_exposures.get(exposure_id)


def effective_permissions(
    grant: Grant | None,
    exposure: dict,
    temporary: frozenset[str],
    capabilities: frozenset[str],
) -> frozenset[str]:
    """((session grant ∩ config flags) ∪ temporary) ∩ what the Rocket.Chat user can do."""
    granted = frozenset() if grant is None else grant.permissions & exposure_permissions(exposure)
    return (granted | temporary) & capabilities


class LoginGuard:
    """Allows one pending login at a time and locks after repeated denials."""

    def __init__(self, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pending = False
        self._denials: list[datetime] = []
        self._locked_until: datetime | None = None

    def try_begin(self) -> tuple[str | None, int]:
        now = self._clock()
        with self._lock:
            if self._locked_until is not None:
                if now < self._locked_until:
                    retry = math.ceil((self._locked_until - now).total_seconds())
                    return LOGIN_LOCKED, retry
                self._locked_until = None
            if self._pending:
                return LOGIN_PENDING, 0
            self._pending = True
            return None, 0

    def finish(self, approved: bool) -> None:
        now = self._clock()
        with self._lock:
            self._pending = False
            if approved:
                self._denials.clear()
                return
            window = timedelta(seconds=LOGIN_DENIAL_WINDOW_S)
            self._denials = [t for t in self._denials if now - t < window]
            self._denials.append(now)
            if len(self._denials) >= LOGIN_MAX_DENIALS:
                self._locked_until = now + timedelta(seconds=LOGIN_LOCK_S)
                self._denials.clear()
                logger.warning("Local API logins locked for %d s", LOGIN_LOCK_S)


class PostRateLimiter:
    """Sliding-window limit of posts per session."""

    def __init__(
        self,
        clock: Callable[[], datetime] = utc_now,
        limit: int = POST_LIMIT_PER_WINDOW,
        window_s: int = POST_WINDOW_S,
    ) -> None:
        self._clock = clock
        self._limit = limit
        self._window = timedelta(seconds=window_s)
        self._lock = threading.Lock()
        self._posts: dict[str, deque[datetime]] = {}

    def check(self, session_id: str) -> int | None:
        """None if the post is allowed (and counted), else seconds to wait.

        Sessions with no post inside the window are forgotten here, so ended sessions
        do not pile up."""
        now = self._clock()
        with self._lock:
            idle = [
                sid
                for sid, times in self._posts.items()
                if sid != session_id and (not times or now - times[-1] >= self._window)
            ]
            for sid in idle:
                del self._posts[sid]
            posts = self._posts.setdefault(session_id, deque())
            while posts and now - posts[0] >= self._window:
                posts.popleft()
            if len(posts) >= self._limit:
                wait = (posts[0] + self._window - now).total_seconds()
                return max(1, math.ceil(wait))
            posts.append(now)
            return None

    def tracked_sessions(self) -> int:
        """How many sessions the limiter currently remembers."""
        with self._lock:
            return len(self._posts)


@dataclass(slots=True)
class _IdempotentCall:
    fingerprint: str
    result: object | None = None  # None while the first call is still running
    finished_at: datetime | None = None


class IdempotencyStore:
    """Remembers the result of each `Idempotency-Key` per session for IDEMPOTENCY_TTL_S
    (counted from when the call finished), so a client that retries does not repeat the
    action. Memory only: the keys die with the app."""

    def __init__(
        self, clock: Callable[[], datetime] = utc_now, ttl_s: int = IDEMPOTENCY_TTL_S
    ) -> None:
        self._clock = clock
        self._ttl = timedelta(seconds=ttl_s)
        self._lock = threading.Lock()
        self._calls: dict[tuple[str, str], _IdempotentCall] = {}

    def begin(self, session_id: str, key: str, fingerprint: str) -> tuple[str, object | None]:
        """(IDEMPOTENCY_NEW, None): go ahead, then call `finish` or `abandon`.
        (IDEMPOTENCY_REPLAY, result): already done, answer `result` again.
        IDEMPOTENCY_IN_FLIGHT: the first call is still running. IDEMPOTENCY_MISMATCH: the
        key was used with another request."""
        now = self._clock()
        with self._lock:
            expired = [
                k
                for k, call in self._calls.items()
                if call.finished_at is not None and now - call.finished_at >= self._ttl
            ]
            for k in expired:
                del self._calls[k]
            call = self._calls.get((session_id, key))
            if call is None:
                self._calls[(session_id, key)] = _IdempotentCall(fingerprint)
                return IDEMPOTENCY_NEW, None
            if not hmac.compare_digest(call.fingerprint, fingerprint):
                return IDEMPOTENCY_MISMATCH, None
            if call.finished_at is None:
                return IDEMPOTENCY_IN_FLIGHT, None
            return IDEMPOTENCY_REPLAY, call.result

    def finish(self, session_id: str, key: str, result: object) -> None:
        """Store the result of a call started with `begin`."""
        with self._lock:
            call = self._calls.get((session_id, key))
            if call is not None:
                call.result = result
                call.finished_at = self._clock()

    def abandon(self, session_id: str, key: str) -> None:
        """Forget a call that failed, so a retry with the same key runs again."""
        with self._lock:
            self._calls.pop((session_id, key), None)


def sanitize_client_name(name: object) -> str | None:
    if not isinstance(name, str):
        return None
    trimmed = name.strip()
    return trimmed if CLIENT_NAME_RE.fullmatch(trimmed) else None


PREFIX_SEPARATOR = " "


def render_prefix(template_text: str | None, client_name: str) -> str:
    """Fill the `{cliente}` placeholder (any other brace stays literal) and add one space
    after it, so the text never sticks to the prefix. None or a blank text means no prefix.
    Trailing spaces in the template are dropped, so a template saved with one does not give
    a double space."""
    if template_text is None or not template_text.strip():
        return ""
    return template_text.rstrip().replace("{cliente}", client_name) + PREFIX_SEPARATOR


def _chain_item_names(item: str) -> list[str]:
    """Names in a chain item (`exe` or `exe (comm)`): the exe and, if present, the comm."""
    name, sep, rest = item.rpartition(" (")
    if sep and rest.endswith(")"):
        return [name, rest[:-1]]
    return [item]


def describe_program(chain: list[str]) -> str:
    """Friendly program name for the approval popup.

    A known program anywhere in the chain wins (matching exe or comm); otherwise the
    first item from the client end that is not a shell; otherwise "desconocido"."""
    items = [_chain_item_names(item) for item in chain]
    for names in items:
        for name in names:
            if name in KNOWN_PROGRAMS:
                return KNOWN_PROGRAMS[name]
    for names in items:
        if not any(name in SHELLS for name in names):
            return names[0]
    return UNKNOWN_PROGRAM
