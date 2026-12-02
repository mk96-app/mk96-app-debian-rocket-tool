"""Sessions, grants and limits for the local API. Pure logic, no I/O or GTK.

Used from several HTTP request threads, so the stateful classes guard their data with a
lock. Only the SHA-256 of a session token is kept; the plain token is returned once.
The one exception is a manual session (created by the owner in the app): its plain token
is also kept in memory, in the store only, so the owner can copy it later.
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
from dataclasses import dataclass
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
MANUAL_PROGRAM = "Manual (creada desde la app)"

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
    is_manual: bool = False  # created by the owner in the app, so its token is kept


def _is_expired(session: Session, now: datetime) -> bool:
    return session.expires_at is not None and session.expires_at <= now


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
        self._kept_tokens: dict[str, str] = {}  # session_id -> plain token, manual only

    def create(
        self,
        client_name: str,
        process_chain: list[str],
        program: str,
        cwd: str | None,
        pid: int,
        grants: dict[str, Grant],
        options: SessionOptions,
        keep_token: bool = False,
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
            is_manual=keep_token,
        )
        with self._lock:
            self._sessions[session.session_id] = session
            if keep_token:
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
        """Plain token of an active manual session; None for any other session."""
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
        """Restart the clock of a live session: expiry becomes now + its own duration.
        The token is kept. False (nothing changes) for an unknown, revoked or already
        expired session, or one that never expires."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.expires_at is None:
                return False
            now = self._clock()
            if _is_expired(session, now):
                return False
            session.expires_at = now + timedelta(hours=session.options.ttl_hours)
            return True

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


def effective_grant(
    grant: Grant | None, exposure: dict | None, capabilities: frozenset[str]
) -> Grant | None:
    """Intersect a session grant with the current config exposure and the Rocket.Chat
    user's capabilities on that room; None when nothing is left."""
    if grant is None or exposure is None:
        return None
    permissions = grant.permissions & available_permissions(exposure, capabilities)
    if not permissions:
        return None
    return Grant(grant.room_id, permissions)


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
        """None if the post is allowed (and counted), else seconds to wait."""
        now = self._clock()
        with self._lock:
            posts = self._posts.setdefault(session_id, deque())
            while posts and now - posts[0] >= self._window:
                posts.popleft()
            if len(posts) >= self._limit:
                wait = (posts[0] + self._window - now).total_seconds()
                return max(1, math.ceil(wait))
            posts.append(now)
            return None


def sanitize_client_name(name: object) -> str | None:
    if not isinstance(name, str):
        return None
    trimmed = name.strip()
    return trimmed if CLIENT_NAME_RE.fullmatch(trimmed) else None


def render_prefix(template_text: str | None, client_name: str) -> str:
    """Fill the `{cliente}` placeholder; any other brace stays literal. None means no prefix."""
    if template_text is None:
        return ""
    return template_text.replace("{cliente}", client_name)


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
