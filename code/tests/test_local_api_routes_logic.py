import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from mk96_app_debian_rocket_tool.local_api_routes import (
    MAX_BODY_BYTES,
    MODE_PERMANENT,
    MODE_TEMPORARY,
    ROUTES,
    ApiRequest,
    AvailableRoom,
    HistoryPage,
    LocalApiRoutes,
    RoomDecision,
    RoomRequest,
    RoomUnavailable,
    SessionRequestOptions,
    CleanRequest,
    available_id,
    decode_page_token,
    encode_page_token,
    parse_clean_body,
    parse_requested_options,
)
from mk96_app_debian_rocket_tool import local_api_routes
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSIONS,
    Grant,
    IdempotencyStore,
    LoginGuard,
    PostRateLimiter,
    SessionOptions,
    SessionStore,
)
from mk96_app_debian_rocket_tool.config import BUILTIN_TEMPLATES, NO_EXPIRY
from mk96_app_debian_rocket_tool.rc_capabilities import RoomListing
from mk96_app_debian_rocket_tool.rest_client import RestApiError

START = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
SOCKET = "/run/user/1000/mk96-rocket-tool/api.sock"
PROBLEM = "application/problem+json"
ROBOT_TEMPLATE = "🤖 [{cliente}] "
GRANTS = {"r1": Grant("r1", frozenset({"READ", "POST"})), "r2": Grant("r2", frozenset({"READ"}))}


def _options(ttl_hours=8, max_read=100, prefix_template=ROBOT_TEMPLATE):
    return SessionOptions(ttl_hours=ttl_hours, max_read=max_read, prefix_template=prefix_template)


def _allow(options=None):
    return lambda _request: ("ALLOWED", GRANTS, options or _options())


class FakeClock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


class FakeRooms:
    def __init__(self):
        self.messages: list[dict] = []
        self.posted: list[tuple[str, str]] = []
        self.history_calls: list[tuple[str, int, str | None]] = []
        self.history_oldest: list[str | None] = []  # `oldest` of each history call
        self.posted_threads: list[str | None] = []  # thread id of each post
        self.on_post = None  # optional hook run inside post (e.g. to send a second request)
        self.edited: list[tuple[str, str, str]] = []
        self.deleted: list[tuple[str, str]] = []
        self.cleaned: list[tuple[str, str, str, bool]] = []
        self.error: Exception | None = None
        # Raw cursor when the raw Rocket.Chat page was full but system messages were dropped.
        self.raw_next_latest: str | None = None

    def history(self, exposure, count, latest, oldest=None):
        if self.error:
            raise self.error
        self.history_calls.append((exposure["id"], count, latest))
        self.history_oldest.append(oldest)
        items = self.messages[:count]
        next_latest = items[-1]["ts"] if len(items) == count else self.raw_next_latest
        return HistoryPage(items=items, next_latest=next_latest)

    def post(self, exposure, text, thread_id=None):
        if self.on_post is not None:
            self.on_post()
        if self.error:
            raise self.error
        self.posted.append((exposure["id"], text))
        self.posted_threads.append(thread_id)
        return {"id": "m1", "ts": "2026-11-30T12:00:00.000Z"}

    def edit(self, exposure, message_id, text):
        if self.error:
            raise self.error
        self.edited.append((exposure["id"], message_id, text))
        return {"id": message_id, "ts": "2026-11-30T12:05:00.000Z", "text": text}

    def delete(self, exposure, message_id):
        if self.error:
            raise self.error
        self.deleted.append((exposure["id"], message_id))

    def clean(self, exposure, oldest, latest, exclude_pinned):
        if self.error:
            raise self.error
        self.cleaned.append((exposure["id"], oldest, latest, exclude_pinned))


def _exposure(exp_id, leer=True, publicar=True, editar=False, borrar=False, limpiar=False):
    return {
        "id": exp_id,
        "servidor_id": "srv1",
        "room_id": f"rc-{exp_id}",
        "room_type": "c",
        "nombre": f"room-{exp_id}",
        "leer": leer,
        "publicar": publicar,
        "editar": editar,
        "borrar": borrar,
        "limpiar": limpiar,
    }


ANA = RoomListing("rc-dana", "ana", "Ana López", "d")


def _listing(exp_id):
    return RoomListing(f"rc-{exp_id}", f"room-{exp_id}", None, "c")


def _denied(_request):
    return RoomDecision("DENIED", frozenset(), MODE_TEMPORARY, None, None)


class Env:
    def __init__(self, approval=None, confirm=None):
        self.clock = FakeClock()
        self.settings = {"activa": True, "salas": [_exposure("r1"), _exposure("r2")]}
        self.rooms = FakeRooms()
        self.login_guard = LoginGuard(clock=self.clock)
        self.room_guard = LoginGuard(clock=self.clock)
        # The owner's rooms on connected servers (from the snapshots).
        self.available: list[AvailableRoom] = [
            AvailableRoom("srv1", _listing("r1")),
            AvailableRoom("srv1", ANA),
            AvailableRoom("srv1", _listing("r2")),
        ]
        self.room_requests: list[RoomRequest] = []
        self.room_decision = _denied
        self.sessions = SessionStore(clock=self.clock)
        self.approval_calls: list = []
        self.approval = approval or _allow()
        self.clean_calls: list[CleanRequest] = []
        self.confirm = confirm or (lambda _request: "CONFIRMED")
        # What the Rocket.Chat user may do, by exposure id; by default everything.
        self.capabilities: dict[str, frozenset[str]] = {}
        # Same, by Rocket.Chat room id (for rooms that are not in the config).
        self.room_capabilities: dict[str, frozenset[str]] = {}
        self.capability_calls: list[str] = []
        self.routes = LocalApiRoutes(
            sessions=self.sessions,
            login_guard=self.login_guard,
            post_limiter=PostRateLimiter(clock=self.clock),
            idempotency=IdempotencyStore(clock=self.clock),
            get_settings=lambda: self.settings,
            room_service=self.rooms,
            request_approval=self._approve,
            socket_path=SOCKET,
            confirm_clean=self._confirm_clean,
            capabilities_for=self._capabilities_for,
            request_room=self._decide_room,
            available_rooms=lambda: list(self.available),
            room_request_guard=self.room_guard,
        )

    def _capabilities_for(self, exposure):
        self.capability_calls.append(exposure["id"])
        if exposure["id"] in self.capabilities:
            return self.capabilities[exposure["id"]]
        return self.room_capabilities.get(exposure["room_id"], frozenset(PERMISSIONS))

    def _decide_room(self, request):
        self.room_requests.append(request)
        return self.room_decision(request)

    def _confirm_clean(self, request):
        self.clean_calls.append(request)
        return self.confirm(request)

    def _approve(self, request):
        self.approval_calls.append(request)
        return self.approval(request)

    def call(
        self,
        method,
        path,
        body=None,
        token=None,
        raw=None,
        chain=("curl", "bash"),
        pid=1,
        cwd=None,
        idempotency_key=None,
    ):
        headers = {}
        if token is not None:
            headers["authorization"] = f"Bearer {token}"
        if idempotency_key is not None:
            headers["idempotency-key"] = idempotency_key
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        return self.routes.handle(ApiRequest(method, path, headers, data, list(chain), pid, cwd))

    def login(self, name="claude-code"):
        response = self.call("POST", "/v1/sessions", {"clientName": name})
        assert response.status == 201, response.body
        return response.body["token"]


def _assert_problem(response, status, code=None):
    assert response.status == status
    assert response.headers["content-type"] == PROBLEM
    assert response.body["status"] == status
    assert {"type", "title", "detail"} <= response.body.keys()
    if code is not None:
        assert response.body["code"] == code


def test_root_describes_every_route():
    env = Env()
    response = env.call("GET", "/v1")
    assert response.status == 200
    assert response.headers["content-type"] == "application/json"
    listed = {(r["method"], r["path"]) for r in response.body["routes"]}
    assert {(method, path) for method, path, *_ in ROUTES} <= listed
    text = json.dumps(response.body, ensure_ascii=False)
    assert SOCKET in text and "curl --unix-socket" in text
    assert "untrusted" in text and "not bound to a process" in text
    assert "READ" in text and "POST" in text
    assert "marker" not in response.body and "viaApi" not in text
    limits = response.body["limits"]
    assert limits["ttlHoursOptions"] == [1, 4, 8, 24, 168, 720, 2160, 8760]
    assert limits["pageSizeMaxOptions"] == [100, 500, 1000]
    assert limits["pageSizeDefault"] == 100
    assert "sessionTtlHours" not in limits and "pageSizeMax" not in limits
    assert "chosen by the owner" in text


def test_login_allowed_returns_token_and_grants():
    env = Env()
    response = env.call("POST", "/v1/sessions", {"clientName": "  claude-code "})
    assert response.status == 201
    body = response.body
    assert body["token"] and body["sessionId"]
    assert body["expiresAt"] == "2026-11-30T20:00:00Z"
    rooms = {r["roomId"]: r["permissions"] for r in body["rooms"]}
    assert rooms == {"r1": ["READ", "POST"], "r2": ["READ"]}
    request = env.approval_calls[0]
    assert request.client_name == "claude-code" and request.process_chain == ["curl", "bash"]
    assert [e["id"] for e in request.exposures] == ["r1", "r2"]


def test_approval_receives_program_cwd_pid():
    env = Env()
    env.call(
        "POST",
        "/v1/sessions",
        {"clientName": "x"},
        chain=["node (claude)", "bash"],
        pid=4242,
        cwd="/home/u/proj",
    )
    request = env.approval_calls[0]
    assert (request.program, request.cwd, request.pid) == ("Claude Code", "/home/u/proj", 4242)
    session = env.sessions.active()[0]
    assert (session.program, session.cwd, session.pid) == ("Claude Code", "/home/u/proj", 4242)


def test_login_response_reports_session_options():
    env = Env(approval=_allow(_options(ttl_hours=4, max_read=500, prefix_template="[{cliente}] ")))
    body = env.call("POST", "/v1/sessions", {"clientName": "bot"}).body
    assert body["expiresAt"] == "2026-11-30T16:00:00Z"
    assert (body["ttlHours"], body["pageSizeMax"], body["prefix"]) == (4, 500, "[bot] ")
    current = env.call("GET", "/v1/sessions/current", token=body["token"]).body
    assert (current["ttlHours"], current["pageSizeMax"], current["prefix"]) == (4, 500, "[bot] ")


def test_login_no_expiry_requested():
    env = Env()
    body = {"clientName": "x", "noExpiry": True}
    assert env.call("POST", "/v1/sessions", body).status == 201
    assert env.approval_calls[0].requested == SessionRequestOptions(
        None, None, None, None, False, no_expiry=True
    )


def test_login_no_expiry_session_reports_nulls():
    env = Env(approval=_allow(_options(ttl_hours=NO_EXPIRY)))
    body = env.call("POST", "/v1/sessions", {"clientName": "x"}).body
    assert (body["ttlHours"], body["expiresAt"]) == (None, None)
    current = env.call("GET", "/v1/sessions/current", token=body["token"]).body
    assert (current["ttlHours"], current["expiresAt"]) == (None, None)


@pytest.mark.parametrize(
    "extra, field",
    [
        ({"noExpiry": True, "ttlHours": 4}, "noExpiry"),
        ({"noExpiry": "yes"}, "noExpiry"),
        ({"noExpiry": 1}, "noExpiry"),
        ({"noExpiry": None}, "noExpiry"),
        ({"ttlHours": 0}, "ttlHours"),
    ],
)
def test_login_bad_no_expiry_bodies(extra, field):
    env = Env()
    response = env.call("POST", "/v1/sessions", {"clientName": "x", **extra})
    _assert_problem(response, 400)
    assert [error["field"] for error in response.body["errors"]] == [field]
    assert env.approval_calls == []


def test_login_no_expiry_false_is_not_a_request():
    env = Env()
    body = {"clientName": "x", "noExpiry": False, "ttlHours": 4}
    assert env.call("POST", "/v1/sessions", body).status == 201
    assert env.approval_calls[0].requested.no_expiry is False


def test_login_without_template_reports_null_prefix():
    env = Env(approval=_allow(_options(prefix_template=None)))
    assert env.call("POST", "/v1/sessions", {"clientName": "x"}).body["prefix"] is None


def test_login_denied_403_code_DENIED():
    env = Env(approval=lambda *_: ("DENIED", {}, None))
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "DENIED")


def test_login_timeout_403_code_TIMEOUT():
    env = Env(approval=lambda *_: ("TIMEOUT", {}, None))
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "TIMEOUT")


def test_login_guard_released_when_approval_raises():
    def boom(*_):
        raise RuntimeError("dialog failed")

    env = Env(approval=boom)
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 500)
    env.approval = lambda *_: ("DENIED", {}, None)
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "DENIED")
    assert len(env.approval_calls) == 2


def test_login_pending_409():
    env = Env()
    env.login_guard.try_begin()  # another login waiting for the popup
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 409)
    assert env.approval_calls == []


def test_login_locked_429_with_retry_after():
    env = Env(approval=lambda *_: ("DENIED", {}, None))
    for _ in range(3):
        env.call("POST", "/v1/sessions", {"clientName": "x"})
    response = env.call("POST", "/v1/sessions", {"clientName": "x"})
    _assert_problem(response, 429)
    assert response.headers["retry-after"] == "600"
    assert len(env.approval_calls) == 3


def test_login_without_exposed_rooms_creates_empty_session():
    env = Env()
    env.settings["salas"] = []
    response = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert response.status == 201
    assert response.body["rooms"] == []
    assert env.approval_calls[0].exposures == []


@pytest.mark.parametrize(
    "grants",
    [
        {},
        {"r1": Grant("r1", frozenset())},
        {"r3": Grant("r3", frozenset({"READ", "POST"}))},  # not exposed in config
    ],
)
def test_login_allowed_without_grants_creates_empty_session(grants):
    env = Env(approval=lambda *_: ("ALLOWED", grants, _options()))
    response = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert response.status == 201
    assert response.body["rooms"] == []
    assert len(env.sessions.active()) == 1
    # Counted as approved: the login guard is free and not counting a refusal.
    assert env.login_guard.try_begin() == (None, 0)


def test_login_api_off_503():
    env = Env()
    env.settings["activa"] = False
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 503)


def test_login_invalid_json_400():
    _assert_problem(Env().call("POST", "/v1/sessions", raw=b"{not json"), 400)


@pytest.mark.parametrize("body", [[1, 2], "text", 3, None])
def test_login_body_not_object_400(body):
    raw = json.dumps(body).encode()
    _assert_problem(Env().call("POST", "/v1/sessions", raw=raw), 400)


@pytest.mark.parametrize("name", ["", "   ", "a" * 33, "bad/name", "ñandú", 42, None])
def test_login_bad_client_name_400(name):
    env = Env()
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": name}), 400)
    assert env.approval_calls == []


def test_login_body_too_large_413():
    env = Env()
    _assert_problem(env.call("POST", "/v1/sessions", raw=b"x" * (MAX_BODY_BYTES + 1)), 413)
    assert env.approval_calls == []


@pytest.mark.parametrize(
    "method,path",
    [
        ("DELETE", "/v1/sessions/current"),
        ("GET", "/v1/rooms"),
        ("POST", "/v1/rooms/r1/messages"),
    ],
)
@pytest.mark.parametrize("auth", [None, "Bearer nope", "Basic abc", "Bearer "])
def test_requests_without_or_with_bad_token_401(method, path, auth):
    env = Env()
    env.login()
    headers = {} if auth is None else {"authorization": auth}
    response = env.routes.handle(ApiRequest(method, path, headers, b'{"text":"x"}', [], 1, None))
    _assert_problem(response, 401)
    assert response.headers["www-authenticate"] == "Bearer"
    assert env.rooms.posted == [] and env.rooms.history_calls == []


def test_session_current_and_logout():
    env = Env()
    token = env.login()
    body = env.call("GET", "/v1/sessions/current", token=token).body
    assert body["clientName"] == "claude-code"
    assert body["expiresAt"] == "2026-11-30T20:00:00Z"
    assert {r["roomId"] for r in body["rooms"]} == {"r1", "r2"}
    response = env.call("DELETE", "/v1/sessions/current", token=token)
    assert response.status == 204 and response.body is None
    _assert_problem(env.call("GET", "/v1/rooms", token=token), 401)


def test_rooms_lists_only_effective_grants():
    env = Env()
    token = env.login()
    env.settings["salas"] = [
        _exposure("r1", leer=True, publicar=False),
        _exposure("r2", leer=False, publicar=True),
        _exposure("r3"),
    ]
    response = env.call("GET", "/v1/rooms", token=token)
    assert response.status == 200
    assert response.body == {
        "items": [
            {
                "roomId": "r1",
                "name": "room-r1",
                "displayName": None,
                "type": "c",
                "server": "srv1",
                "permissions": ["READ"],
                "configured": True,
                "temporaryPermissions": [],
            }
        ]
    }


def test_rooms_json_lists_permissions_in_order():
    granted = frozenset({"CLEAN", "POST", "DELETE", "READ", "EDIT"})
    env = Env(approval=lambda *_: ("ALLOWED", {"r1": Grant("r1", granted)}, _options()))
    env.settings["salas"] = [_exposure("r1", editar=True, borrar=True, limpiar=True)]
    login = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert login.status == 201
    assert login.body["rooms"][0]["permissions"] == list(PERMISSIONS)
    token = login.body["token"]
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert rooms[0]["permissions"] == ["READ", "POST", "EDIT", "DELETE", "CLEAN"]
    current = env.call("GET", "/v1/sessions/current", token=token).body["rooms"]
    assert current[0]["permissions"] == list(PERMISSIONS)
    # The owner unticks Editar in the tab: it disappears at once, order kept.
    env.settings["salas"] = [_exposure("r1", editar=False, borrar=True, limpiar=True)]
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert rooms[0]["permissions"] == ["READ", "POST", "DELETE", "CLEAN"]


def test_room_exposed_only_with_new_permissions_counts_as_exposed():
    granted = {"r1": Grant("r1", frozenset({"DELETE"}))}
    env = Env(approval=lambda *_: ("ALLOWED", granted, _options()))
    env.settings["salas"] = [_exposure("r1", leer=False, publicar=False, borrar=True)]
    login = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert login.status == 201
    assert login.body["rooms"][0]["permissions"] == ["DELETE"]
    token = login.body["token"]
    _assert_problem(env.call("GET", "/v1/rooms/r1/messages", token=token), 403)


def test_room_removed_from_config_becomes_404():
    env = Env()
    token = env.login()
    env.settings["salas"] = [_exposure("r2")]
    _assert_problem(env.call("GET", "/v1/rooms/r1/messages", token=token), 404)
    _assert_problem(env.call("POST", "/v1/rooms/r1/messages", {"text": "x"}, token=token), 404)
    _assert_problem(env.call("GET", "/v1/rooms/unknown/messages", token=token), 404)


def test_permission_removed_from_config_becomes_403():
    env = Env()
    token = env.login()
    env.settings["salas"] = [_exposure("r1", leer=False, publicar=True), _exposure("r2")]
    _assert_problem(env.call("GET", "/v1/rooms/r1/messages", token=token), 403)
    # r2 was granted READ only: POST is 403 even though config allows it.
    _assert_problem(env.call("POST", "/v1/rooms/r2/messages", {"text": "x"}, token=token), 403)
    assert env.rooms.posted == [] and env.rooms.history_calls == []


def _message(i, text="hi"):
    return {
        "id": f"m{i}",
        "sender": "ana",
        "alias": None,
        "text": text,
        "attachments": [],
        "threadId": None,
        "ts": f"2026-11-30T11:{59 - i:02d}:00.000Z",
    }


def test_history_paginates_with_page_token():
    env = Env()
    token = env.login()
    env.rooms.messages = [_message(0, "🤖 [bot] done")] + [_message(i) for i in range(1, 150)]
    response = env.call("GET", "/v1/rooms/r1/messages?pageSize=500", token=token)
    assert response.status == 200
    items = response.body["items"]
    assert len(items) == 100  # capped at the session's max_read
    assert env.rooms.history_calls[-1] == ("r1", 100, None)
    page_token = response.body["nextPageToken"]
    assert decode_page_token(page_token) == items[-1]["ts"]
    env.rooms.messages = [_message(1)]
    response = env.call(
        "GET", f"/v1/rooms/r1/messages?pageSize=10&pageToken={page_token}", token=token
    )
    assert env.rooms.history_calls[-1] == ("r1", 10, items[-1]["ts"])
    assert response.body["nextPageToken"] is None


def test_history_page_short_after_system_messages_still_has_next_token():
    env = Env()
    token = env.login()
    env.rooms.messages = [_message(1), _message(2)]
    env.rooms.raw_next_latest = "2026-11-30T10:00:00.000Z"
    response = env.call("GET", "/v1/rooms/r1/messages?pageSize=5", token=token)
    assert len(response.body["items"]) == 2
    assert decode_page_token(response.body["nextPageToken"]) == "2026-11-30T10:00:00.000Z"


def test_page_size_clamped_to_session_max():
    env = Env(approval=_allow(_options(max_read=100)))
    small = env.login("small")
    env.approval = _allow(_options(max_read=1000))
    large = env.login("large")
    env.rooms.messages = [_message(i % 60) for i in range(1200)]
    env.call("GET", "/v1/rooms/r1/messages?pageSize=5000", token=small)
    assert env.rooms.history_calls[-1] == ("r1", 100, None)
    env.call("GET", "/v1/rooms/r1/messages?pageSize=5000", token=large)
    assert env.rooms.history_calls[-1] == ("r1", 1000, None)
    env.call("GET", "/v1/rooms/r1/messages?pageSize=700", token=large)
    assert env.rooms.history_calls[-1] == ("r1", 700, None)


def test_history_default_page_size_100():
    env = Env(approval=_allow(_options(max_read=500)))
    token = env.login()
    env.call("GET", "/v1/rooms/r1/messages", token=token)
    assert env.rooms.history_calls[-1] == ("r1", 100, None)


@pytest.mark.parametrize("query", ["pageSize=0", "pageSize=-1", "pageSize=abc", "pageToken=%%%"])
def test_history_bad_query_400(query):
    env = Env()
    token = env.login()
    _assert_problem(env.call("GET", f"/v1/rooms/r1/messages?{query}", token=token), 400)


def test_page_token_round_trip_and_garbage():
    ts = "2026-11-30T11:00:00.000Z"
    assert decode_page_token(encode_page_token(ts)) == ts
    assert decode_page_token("!!!") is None
    assert decode_page_token("") is None


@pytest.mark.parametrize(
    "prefix_template, text, expected_posted",
    [
        ("[Bot] ", "hola", "[Bot] hola"),
        (None, "hola", "hola"),
        ("{x} [{cliente}] { ", "hola", "{x} [bot] { hola"),
    ],
)
def test_post_applies_session_prefix(prefix_template, text, expected_posted):
    env = Env(approval=_allow(_options(prefix_template=prefix_template)))
    token = env.login("bot")
    response = env.call("POST", "/v1/rooms/r1/messages", {"text": text}, token=token)
    assert env.rooms.posted == [("r1", expected_posted)]
    assert response.body["text"] == expected_posted


def test_post_prepends_prefix_and_allows_broadcast_mentions():
    env = Env()
    token = env.login()
    response = env.call("POST", "/v1/rooms/r1/messages", {"text": "@all PR #42"}, token=token)
    assert response.status == 201
    assert env.rooms.posted == [("r1", "🤖 [claude-code] @all PR #42")]
    assert response.body == {
        "id": "m1",
        "ts": "2026-11-30T12:00:00.000Z",
        "text": "🤖 [claude-code] @all PR #42",
        "threadId": None,
    }


@pytest.mark.parametrize("size", ["²", "٣", "0", "-1", "x"])
def test_page_size_non_ascii_or_invalid_digits_400(size):
    env = Env()
    token = env.login()
    response = env.call("GET", f"/v1/rooms/r1/messages?pageSize={size}", token=token)
    _assert_problem(response, 400)


@pytest.mark.parametrize("body", [{"text": ""}, {"text": "   "}, {}, {"text": 5}])
def test_post_empty_text_400(body):
    env = Env()
    token = env.login()
    _assert_problem(env.call("POST", "/v1/rooms/r1/messages", body, token=token), 400)
    assert env.rooms.posted == []


def test_post_rate_limited_429_with_retry_after():
    env = Env()
    token = env.login()
    for _ in range(120):
        env.call("POST", "/v1/rooms/r1/messages", {"text": "x"}, token=token)
    response = env.call("POST", "/v1/rooms/r1/messages", {"text": "x"}, token=token)
    _assert_problem(response, 429)
    assert response.headers["retry-after"] == "60"
    assert len(env.rooms.posted) == 120


@pytest.mark.parametrize(
    "method,path", [("GET", "/v1/rooms/r1/messages"), ("POST", "/v1/rooms/r1/messages")]
)
def test_room_unavailable_503(method, path):
    env = Env()
    token = env.login()
    env.rooms.error = RoomUnavailable("server not connected")
    _assert_problem(env.call(method, path, {"text": "x"}, token=token), 503)


@pytest.mark.parametrize(
    "method,error,expected_status",
    [
        ("POST", RestApiError("message too long", status=400), 422),
        ("GET", RestApiError("boom", status=500), 502),
    ],
    ids=["server_rejects_post_422", "other_server_error_502"],
)
def test_server_errors_are_mapped_to_problem_status(method, error, expected_status):
    env = Env()
    token = env.login()
    env.rooms.error = error
    body = {"text": "x"} if method == "POST" else None
    _assert_problem(
        env.call(method, "/v1/rooms/r1/messages", body, token=token), expected_status
    )


def test_expired_token_401():
    env = Env()
    token = env.login()
    env.clock.advance(hours=8)
    _assert_problem(env.call("GET", "/v1/rooms", token=token), 401)


def test_unknown_path_404_and_wrong_method_405_are_problem_json():
    env = Env()
    _assert_problem(env.call("GET", "/v2/rooms"), 404)
    _assert_problem(env.call("GET", "/v1/rooms/r1"), 404)
    response = env.call("PUT", "/v1/rooms")
    _assert_problem(response, 405)
    assert response.headers["allow"] == "GET"


def test_unexpected_error_500_without_leaking_secrets(caplog):
    env = Env()
    token = env.login()
    env.rooms.error = ValueError(f"secret {token}")
    response = env.call("POST", "/v1/rooms/r1/messages", {"text": "private body"}, token=token)
    _assert_problem(response, 500)
    assert token not in caplog.text and "private body" not in caplog.text
    assert token not in json.dumps(response.body)


# -- client-requested session options --------------------------------------------------

TEMPLATE_SETTINGS = {
    "plantillas": [{"id": "mine", "nombre": "Mine", "texto": "m "}],
    "plantilla_defecto": "client-bot",
}
NOTHING_REQUESTED = SessionRequestOptions(None, None, None, None, False)


@pytest.mark.parametrize(
    "body, expected",
    [
        ({}, NOTHING_REQUESTED),
        ({"clientName": "x", "other": 1}, NOTHING_REQUESTED),
        ({"ttlHours": 4}, SessionRequestOptions(4, None, None, None, False)),
        ({"pageSizeMax": 1000}, SessionRequestOptions(None, 1000, None, None, False)),
        (
            {"permissions": ["READ"]},
            SessionRequestOptions(None, None, frozenset({"READ"}), None, False),
        ),
        (
            {"permissions": ["POST", "READ", "POST"]},
            SessionRequestOptions(None, None, frozenset({"READ", "POST"}), None, False),
        ),
        ({"permissions": []}, SessionRequestOptions(None, None, frozenset(), None, False)),
        ({"prefixTemplateId": "bot"}, SessionRequestOptions(None, None, None, "bot", True)),
        ({"prefixTemplateId": "mine"}, SessionRequestOptions(None, None, None, "mine", True)),
        ({"prefixTemplateId": None}, SessionRequestOptions(None, None, None, None, True)),
    ],
)
def test_parse_requested_options_valid(body, expected):
    assert parse_requested_options(body, TEMPLATE_SETTINGS) == expected


def test_requested_permissions_accept_edit_delete_clean():
    body = {"permissions": ["CLEAN", "EDIT", "DELETE", "READ", "POST"]}
    requested = parse_requested_options(body, TEMPLATE_SETTINGS)
    assert requested.permissions == frozenset(PERMISSIONS)
    only_new = parse_requested_options({"permissions": ["EDIT"]}, TEMPLATE_SETTINGS)
    assert only_new.permissions == frozenset({"EDIT"})


@pytest.mark.parametrize(
    "body, field",
    [
        ({"ttlHours": 5}, "ttlHours"),
        ({"ttlHours": True}, "ttlHours"),
        ({"ttlHours": "4"}, "ttlHours"),
        ({"ttlHours": 4.0}, "ttlHours"),
        ({"ttlHours": None}, "ttlHours"),
        ({"pageSizeMax": 200}, "pageSizeMax"),
        ({"pageSizeMax": False}, "pageSizeMax"),
        ({"permissions": ["ADMIN"]}, "permissions"),
        ({"permissions": ["read"]}, "permissions"),
        ({"permissions": "READ"}, "permissions"),
        ({"permissions": [1]}, "permissions"),
        ({"permissions": None}, "permissions"),
        ({"prefixTemplateId": "nope"}, "prefixTemplateId"),
        ({"prefixTemplateId": 3}, "prefixTemplateId"),
        ({"prefixTemplateId": "robot"}, "prefixTemplateId"),
    ],
)
def test_parse_requested_options_invalid_400_names_field(body, field):
    env = Env()
    env.settings.update(TEMPLATE_SETTINGS)
    response = env.call("POST", "/v1/sessions", {"clientName": "x", **body})
    _assert_problem(response, 400)
    assert [error["field"] for error in response.body["errors"]] == [field]
    assert all(error["message"] for error in response.body["errors"])
    assert env.approval_calls == []
    assert env.login_guard.try_begin()[0] != "PENDING"  # the guard was never taken


def test_parse_requested_options_reports_every_invalid_field():
    env = Env()
    env.settings.update(TEMPLATE_SETTINGS)
    response = env.call(
        "POST", "/v1/sessions", {"clientName": "x", "ttlHours": 2, "pageSizeMax": 2}
    )
    _assert_problem(response, 400)
    assert [error["field"] for error in response.body["errors"]] == ["ttlHours", "pageSizeMax"]


def test_request_builtin_template_id_accepted():
    env = Env()  # no custom templates at all
    for template_id in ("bot", "client-bot"):
        body = {"clientName": "x", "prefixTemplateId": template_id}
        assert env.call("POST", "/v1/sessions", body).status == 201


def test_login_passes_requested_options_to_approval():
    env = Env()
    env.settings.update(TEMPLATE_SETTINGS)
    body = {
        "clientName": "x",
        "ttlHours": 1,
        "pageSizeMax": 100,
        "permissions": ["READ"],
        "prefixTemplateId": "bot",
    }
    assert env.call("POST", "/v1/sessions", body).status == 201
    assert env.approval_calls[0].requested == SessionRequestOptions(
        1, 100, frozenset({"READ"}), "bot", True
    )


def test_bad_client_name_400_names_the_field():
    response = Env().call("POST", "/v1/sessions", {"clientName": ""})
    _assert_problem(response, 400)
    assert [error["field"] for error in response.body["errors"]] == ["clientName"]


def test_prefix_templates_endpoint_needs_no_token():
    env = Env()
    env.settings.update(TEMPLATE_SETTINGS)
    response = env.call("GET", "/v1/prefix-templates")
    assert response.status == 200
    assert response.headers["content-type"] == "application/json"
    assert response.body == {
        "items": [
            {"id": t["id"], "name": t["nombre"], "text": t["texto"], "builtIn": True}
            for t in BUILTIN_TEMPLATES
        ]
        + [{"id": "mine", "name": "Mine", "text": "m ", "builtIn": False}],
        "defaultId": "client-bot",
    }


def test_prefix_templates_endpoint_no_custom_and_no_default():
    env = Env()
    env.settings.update({"plantillas": [], "plantilla_defecto": None})
    body = env.call("GET", "/v1/prefix-templates").body
    assert [i["id"] for i in body["items"]] == [t["id"] for t in BUILTIN_TEMPLATES]
    assert body["defaultId"] is None


def test_prefix_templates_endpoint_wrong_method_405():
    response = Env().call("POST", "/v1/prefix-templates", {})
    _assert_problem(response, 405)
    assert response.headers["allow"] == "GET"


def test_root_describes_requestable_login_fields_and_templates_endpoint():
    body = Env().call("GET", "/v1").body
    text = json.dumps(body, ensure_ascii=False)
    for name in ("ttlHours", "pageSizeMax", "permissions", "prefixTemplateId"):
        assert name in body["loginBody"]
    assert "/v1/prefix-templates" in text
    assert "last word" in text


# --- edit, delete and clean ---------------------------------------------------------

FULL = frozenset(PERMISSIONS)
MSG = "/v1/rooms/r1/messages/m7"
CLEAN = "/v1/rooms/r1/messages:clean"
ACTIONS = [
    ("PATCH", MSG, {"text": "new"}, "EDIT"),
    ("DELETE", MSG, None, "DELETE"),
    ("POST", CLEAN, {}, "CLEAN"),
]


def _full_env(**kwargs):
    """An Env whose session may do everything in r1 (read/post only in r2)."""
    env = Env(**kwargs)
    env.settings["salas"] = [
        _exposure("r1", editar=True, borrar=True, limpiar=True),
        _exposure("r2"),
    ]
    grants = {"r1": Grant("r1", FULL), "r2": Grant("r2", frozenset({"READ"}))}
    env.approval = lambda _request: ("ALLOWED", grants, _options())
    return env


def test_edit_reapplies_prefix_and_returns_message():
    env = _full_env()
    token = env.login()
    response = env.call("PATCH", MSG, {"text": "fixed"}, token=token)
    assert response.status == 200
    assert response.body == {
        "id": "m7",
        "ts": "2026-11-30T12:05:00.000Z",
        "text": "🤖 [claude-code] fixed",
    }
    assert env.rooms.edited == [("r1", "m7", "🤖 [claude-code] fixed")]


def test_edit_message_id_is_url_decoded():
    env = _full_env()
    token = env.login()
    env.call("PATCH", "/v1/rooms/r1/messages/a%2Fb", {"text": "x"}, token=token)
    assert env.rooms.edited[0][1] == "a/b"


@pytest.mark.parametrize("body", [{"text": ""}, {"text": "  "}, {}, {"text": 5}])
def test_edit_empty_text_400(body):
    env = _full_env()
    token = env.login()
    _assert_problem(env.call("PATCH", MSG, body, token=token), 400)
    assert env.rooms.edited == []


def test_delete_returns_204():
    env = _full_env()
    token = env.login()
    response = env.call("DELETE", MSG, token=token)
    assert response.status == 204 and response.body is None
    assert env.rooms.deleted == [("r1", "m7")]


@pytest.mark.parametrize("method,path,body,permission", ACTIONS)
def test_action_without_permission_403(method, path, body, permission):
    env = Env()  # session granted only READ/POST
    env.settings["salas"] = [_exposure("r1", editar=True, borrar=True, limpiar=True)]
    token = env.login()
    response = env.call(method, path, body, token=token)
    _assert_problem(response, 403)
    assert permission in response.body["detail"]
    assert (env.rooms.edited, env.rooms.deleted, env.rooms.cleaned, env.clean_calls) == (
        [], [], [], []
    )


@pytest.mark.parametrize("method,path,body,permission", ACTIONS)
def test_action_on_room_not_granted_404(method, path, body, permission):
    env = _full_env()
    token = env.login()
    other = path.replace("/r1/", "/r2/")  # r2 is granted READ only
    _assert_problem(env.call(method, other, body, token=token), 403)
    unknown = path.replace("/r1/", "/r9/")
    _assert_problem(env.call(method, unknown, body, token=token), 404)


@pytest.mark.parametrize("method,path,body,permission", ACTIONS)
def test_owner_unticking_flag_mid_session_403(method, path, body, permission):
    env = _full_env()
    token = env.login()
    env.settings["salas"][0][{"EDIT": "editar", "DELETE": "borrar", "CLEAN": "limpiar"}[permission]] = False
    _assert_problem(env.call(method, path, body, token=token), 403)


@pytest.mark.parametrize("method,path,body,permission", ACTIONS)
def test_action_needs_token(method, path, body, permission):
    _assert_problem(_full_env().call(method, path, body), 401)


@pytest.mark.parametrize("status", [400, 403])
@pytest.mark.parametrize("method,path,body,_permission", ACTIONS)
def test_server_rejection_422_and_unavailable_503(method, path, body, _permission, status):
    env = _full_env()
    token = env.login()
    env.rooms.error = RestApiError("message too old", status=status)
    _assert_problem(env.call(method, path, body, token=token), 422)
    env.rooms.error = RestApiError("boom", status=500)
    _assert_problem(env.call(method, path, body, token=token), 502)
    env.rooms.error = RoomUnavailable("down")
    _assert_problem(env.call(method, path, body, token=token), 503)


@pytest.mark.parametrize("method,path,body,_permission", ACTIONS)
def test_network_failure_without_status_is_503(method, path, body, _permission):
    env = _full_env()
    token = env.login()
    env.rooms.error = RestApiError("timed out", status=None)
    response = env.call(method, path, body, token=token)
    _assert_problem(response, 503)
    if method == "POST" and path == CLEAN:
        assert "may have been applied" in response.body["detail"]


def test_rate_limiter_counts_edit_and_delete():
    env = _full_env()
    token = env.login()
    for _ in range(60):
        assert env.call("PATCH", MSG, {"text": "x"}, token=token).status == 200
    for _ in range(60):
        assert env.call("DELETE", MSG, token=token).status == 204
    for method, body in (("PATCH", {"text": "x"}), ("DELETE", None), ("POST", {"text": "x"})):
        path = "/v1/rooms/r1/messages" if method == "POST" else MSG
        response = env.call(method, path, body, token=token)
        _assert_problem(response, 429)
        assert response.headers["retry-after"] == "60"
    assert len(env.rooms.edited) == 60 and len(env.rooms.deleted) == 60


def test_clean_confirmed_whole_history(monkeypatch):
    now = datetime(2026, 12, 1, 9, 30, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(local_api_routes, "utc_now", lambda: now)
    env = _full_env()
    token = env.login()
    response = env.call("POST", CLEAN, token=token, cwd=None, pid=9)
    assert response.status == 200
    assert response.body == {
        "roomId": "r1",
        "oldest": "1970-01-01T00:00:00.000Z",
        "latest": "2026-12-01T09:30:15.000Z",
        "excludePinned": True,
    }
    assert env.rooms.cleaned == [("r1", "1970-01-01T00:00:00.000Z", "2026-12-01T09:30:15.000Z", True)]
    request = env.clean_calls[0]
    assert (request.client_name, request.exclude_pinned, request.whole_history) == (
        "claude-code", True, True
    )
    assert request.exposure["id"] == "r1"
    assert request.program == env.sessions.active()[0].program


def test_clean_request_carries_session_origin_and_range():
    env = _full_env()
    token = env.login()
    env.call("POST", "/v1/sessions", {"clientName": "other"})  # unrelated login
    body = {"oldest": "2026-12-01T00:00:00Z", "latest": "2026-12-05T00:00:00+01:00",
            "excludePinned": False}
    response = env.call("POST", CLEAN, body, token=token)
    assert response.body == {
        "roomId": "r1",
        "oldest": "2026-12-01T00:00:00.000Z",
        "latest": "2026-12-04T23:00:00.000Z",
        "excludePinned": False,
    }
    request = env.clean_calls[0]
    assert request.whole_history is False and request.exclude_pinned is False
    session = env.sessions.active()[0]
    assert (request.pid, request.cwd, request.program) == (session.pid, session.cwd, session.program)


@pytest.mark.parametrize("decision", ["DENIED", "TIMEOUT"])
def test_clean_refused_403_with_code_and_nothing_cleaned(decision):
    env = _full_env(confirm=lambda _request: decision)
    token = env.login()
    _assert_problem(env.call("POST", CLEAN, {}, token=token), 403, code=decision)
    assert env.rooms.cleaned == []
    # The guard was released: a later clean is asked again.
    env.confirm = lambda _request: "CONFIRMED"
    assert env.call("POST", CLEAN, {}, token=token).status == 200


def test_clean_unknown_decision_is_500_and_deletes_nothing():
    env = _full_env(confirm=lambda _request: "MAYBE")
    token = env.login()
    _assert_problem(env.call("POST", CLEAN, {}, token=token), 500)
    assert env.rooms.cleaned == []


def test_clean_flag_removed_while_popup_open_deletes_nothing():
    env = _full_env()
    token = env.login()

    def confirm(_request):
        env.settings["salas"][0]["limpiar"] = False
        return "CONFIRMED"

    env.confirm = confirm
    _assert_problem(env.call("POST", CLEAN, {}, token=token), 403)
    assert env.rooms.cleaned == []


def test_clean_capability_lost_while_popup_open_deletes_nothing():
    env = _full_env()
    token = env.login()

    def confirm(_request):
        env.capabilities["r1"] = frozenset({"READ", "POST"})  # refreshed snapshot
        return "CONFIRMED"

    env.confirm = confirm
    _assert_problem(env.call("POST", CLEAN, {}, token=token), 403)
    assert len(env.clean_calls) == 1 and env.rooms.cleaned == []


@pytest.mark.parametrize("expire", [False, True], ids=["revoked", "expired"])
def test_clean_session_ended_while_popup_open_is_401_and_deletes_nothing(expire):
    env = _full_env()
    token = env.login()

    def confirm(_request):
        if expire:
            env.clock.advance(hours=8)
        else:
            env.sessions.revoke(env.sessions.active()[0].session_id)
        return "CONFIRMED"

    env.confirm = confirm
    _assert_problem(env.call("POST", CLEAN, {}, token=token), 401)
    assert env.rooms.cleaned == []


def test_clean_bad_body_400_without_popup():
    body = {"oldest": "2026-12-05T00:00:00Z", "latest": "2026-12-01T00:00:00Z"}
    env = _full_env()
    token = env.login()
    response = env.call("POST", CLEAN, body, token=token)
    _assert_problem(response, 400)
    assert response.body["errors"]
    assert env.clean_calls == [] and env.rooms.cleaned == []
    # A bad request did not take the one-pending-clean slot either.
    assert env.call("POST", CLEAN, {}, token=token).status == 200


def test_second_concurrent_clean_409_and_first_unaffected():
    entered, release = threading.Event(), threading.Event()
    env = _full_env()
    token = env.login()

    def confirm(_request):
        entered.set()
        assert release.wait(5)
        return "CONFIRMED"

    env.confirm = confirm
    first = []
    thread = threading.Thread(
        target=lambda: first.append(env.call("POST", CLEAN, {}, token=token))
    )
    thread.start()
    assert entered.wait(5)
    busy = env.call("POST", CLEAN, {}, token=token)
    _assert_problem(busy, 409)
    assert busy.body["detail"] == "Another clean is in progress."
    assert len(env.clean_calls) == 1 and env.rooms.cleaned == []
    release.set()
    thread.join(5)
    assert first[0].status == 200
    assert len(env.rooms.cleaned) == 1


def test_clean_other_method_405():
    env = _full_env()
    token = env.login()
    response = env.call("GET", CLEAN, token=token)
    _assert_problem(response, 405)
    assert response.headers["allow"] == "POST"


def test_root_documents_new_routes_and_permissions():
    response = Env().call("GET", "/v1")
    body = response.body
    listed = {(r["method"], r["path"]) for r in body["routes"]}
    assert {
        ("PATCH", "/v1/rooms/{roomId}/messages/{messageId}"),
        ("DELETE", "/v1/rooms/{roomId}/messages/{messageId}"),
        ("POST", "/v1/rooms/{roomId}/messages:clean"),
    } <= listed
    assert list(body["permissions"]) == list(PERMISSIONS)
    for name in PERMISSIONS:
        assert f'"{name}"' in body["loginBody"]["permissions"]
    clean_doc = body["permissions"]["CLEAN"]
    assert "confirmation" in clean_doc and "ALL" in clean_doc
    clean_route = next(r for r in body["routes"] if r["path"].endswith(":clean"))
    assert "confirm" in clean_route["purpose"] and "ALL" in clean_route["purpose"]


_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "body,expected",
    [
        ({}, ("1970-01-01T00:00:00.000Z", "2026-12-01T10:00:00.000Z", True, True)),
        (
            {"oldest": "2026-11-01T00:00:00Z", "latest": "2026-11-02T00:00:00Z"},
            ("2026-11-01T00:00:00.000Z", "2026-11-02T00:00:00.000Z", True, False),
        ),
        (
            {"oldest": "2026-11-01T00:00:00Z"},
            ("2026-11-01T00:00:00.000Z", "2026-12-01T10:00:00.000Z", True, False),
        ),
        (
            {"latest": "2026-11-02T00:00:00.500Z", "excludePinned": False},
            ("1970-01-01T00:00:00.000Z", "2026-11-02T00:00:00.500Z", False, False),
        ),
        (
            {"oldest": "2026-11-01T10:00:00.900Z"},
            ("2026-11-01T10:00:00.900Z", "2026-12-01T10:00:00.000Z", True, False),
        ),
        (
            {"oldest": "2026-11-01T00:00:00Z", "latest": "2026-11-01T00:00:00Z"},
            ("2026-11-01T00:00:00.000Z", "2026-11-01T00:00:00.000Z", True, False),
        ),
    ],
)
def test_parse_clean_body_explicit(body, expected):
    assert parse_clean_body(body, _NOW) == expected


@pytest.mark.parametrize(
    "body,fields",
    [
        ({"oldest": "2026-12-05T00:00:00Z", "latest": "2026-12-01T00:00:00Z"}, ["oldest"]),
        ({"oldest": "nope"}, ["oldest"]),
        ({"latest": None}, ["latest"]),
        ({"oldest": "2026-12-01"}, ["oldest"]),
        ({"oldest": "x", "latest": "y", "excludePinned": 1}, ["oldest", "latest", "excludePinned"]),
        ({"excludePinned": "no"}, ["excludePinned"]),
        ({"oldest": "0001-01-01T00:00:00+01:00"}, ["oldest"]),
        ({"latest": "9999-12-31T23:59:59-01:00"}, ["latest"]),
        ({"oldest": "2027-01-01T00:00:00Z"}, ["oldest"]),
    ],
)
def test_parse_clean_body_invalid(body, fields):
    with pytest.raises(local_api_routes._Problem) as caught:
        parse_clean_body(body, _NOW)
    assert caught.value.status == 400
    assert [e["field"] for e in caught.value.errors] == fields


# --- permissions limited to what the Rocket.Chat user can do --------------------------

READ_POST = frozenset({"READ", "POST"})


@pytest.mark.parametrize("method,path,body,permission", ACTIONS)
def test_action_403_when_rocket_user_lacks_it_even_if_config_allows(
    method, path, body, permission
):
    env = _full_env()
    token = env.login()
    env.capabilities["r1"] = READ_POST  # e.g. the user lost edit-message mid-session
    response = env.call(method, path, body, token=token)
    _assert_problem(response, 403)
    assert permission in response.body["detail"]
    assert (env.rooms.edited, env.rooms.deleted, env.rooms.cleaned, env.clean_calls) == (
        [], [], [], []
    )
    assert env.settings["salas"][0]["editar"] is True  # config flags untouched


def test_post_403_in_read_only_room_without_post_readonly():
    env = Env()
    token = env.login()
    env.capabilities["r1"] = frozenset({"READ"})
    _assert_problem(env.call("POST", "/v1/rooms/r1/messages", {"text": "x"}, token=token), 403)
    assert env.rooms.posted == []
    assert env.call("GET", "/v1/rooms/r1/messages", token=token).status == 200


def test_rooms_json_lists_only_permissions_the_rocket_user_has():
    env = _full_env()
    env.capabilities["r1"] = READ_POST
    login = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert login.body["rooms"][0]["permissions"] == ["READ", "POST"]
    token = login.body["token"]
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert rooms[0]["permissions"] == ["READ", "POST"]
    current = env.call("GET", "/v1/sessions/current", token=token).body["rooms"]
    assert current[0]["permissions"] == ["READ", "POST"]
    # Capability back after a refresh: the stored grant applies again.
    env.capabilities["r1"] = FULL
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert rooms[0]["permissions"] == list(PERMISSIONS)


def test_login_room_with_nothing_available_is_not_offered():
    env = Env()
    env.settings["salas"] = [
        _exposure("r1", leer=False, publicar=False, limpiar=True),
        _exposure("r2"),
    ]
    env.capabilities["r1"] = READ_POST  # Limpiar is the only flag and the user lacks it
    env.login()
    assert [e["id"] for e in env.approval_calls[0].exposures] == ["r2"]


def test_login_approved_only_with_unavailable_permissions_creates_empty_session():
    grants = {"r1": Grant("r1", frozenset({"CLEAN"}))}
    env = Env(approval=lambda *_: ("ALLOWED", grants, _options()))
    env.settings["salas"] = [_exposure("r1", limpiar=True)]
    env.capabilities["r1"] = READ_POST
    response = env.call("POST", "/v1/sessions", {"clientName": "x"})
    assert response.status == 201
    assert response.body["rooms"] == []


# --- history since ----------------------------------------------------------------


def test_history_since_asks_only_for_newer_messages():
    env = Env()
    token = env.login()
    response = env.call(
        "GET", "/v1/rooms/r1/messages?since=2026-11-30T11:30:00Z", token=token
    )
    assert response.status == 200
    assert env.rooms.history_oldest[-1] == "2026-11-30T11:30:00.000Z"


def test_history_without_since_has_no_lower_bound():
    env = Env()
    token = env.login()
    env.call("GET", "/v1/rooms/r1/messages", token=token)
    assert env.rooms.history_oldest[-1] is None


def test_history_since_with_offset_is_converted_to_utc():
    env = Env()
    token = env.login()
    env.call("GET", "/v1/rooms/r1/messages?since=2026-11-30T13:00:00%2B01:00", token=token)
    assert env.rooms.history_oldest[-1] == "2026-11-30T12:00:00.000Z"


def test_history_since_kept_while_following_page_token():
    env = Env()
    token = env.login()
    page_token = encode_page_token("2026-11-30T11:50:00.000Z")
    env.call(
        "GET",
        f"/v1/rooms/r1/messages?since=2026-11-30T11:30:00Z&pageToken={page_token}",
        token=token,
    )
    assert env.rooms.history_calls[-1] == ("r1", 100, "2026-11-30T11:50:00.000Z")
    assert env.rooms.history_oldest[-1] == "2026-11-30T11:30:00.000Z"


@pytest.mark.parametrize("since", ["2026-11-30T11:30:00", "yesterday", "", "2026-13-01T00:00:00Z"])
def test_history_bad_since_400(since):
    env = Env()
    token = env.login()
    response = env.call("GET", f"/v1/rooms/r1/messages?since={since}", token=token)
    _assert_problem(response, 400)
    assert env.rooms.history_calls == []


# --- post in a thread ---------------------------------------------------------------


def test_post_in_thread_passes_thread_id_and_reports_it():
    env = Env()
    token = env.login()
    response = env.call(
        "POST", "/v1/rooms/r1/messages", {"text": "reply", "threadId": "t-42"}, token=token
    )
    assert response.status == 201
    assert env.rooms.posted_threads == ["t-42"]
    assert response.body["threadId"] == "t-42"


def test_post_without_thread_goes_to_the_room():
    env = Env()
    token = env.login()
    env.call("POST", "/v1/rooms/r1/messages", {"text": "hi"}, token=token)
    assert env.rooms.posted_threads == [None]


@pytest.mark.parametrize("thread_id", ["", "   ", 5, None, ["t1"]])
def test_post_bad_thread_id_400(thread_id):
    env = Env()
    token = env.login()
    response = env.call(
        "POST", "/v1/rooms/r1/messages", {"text": "hi", "threadId": thread_id}, token=token
    )
    _assert_problem(response, 400)
    assert response.body["errors"][0]["field"] == "threadId"
    assert env.rooms.posted == []


# --- idempotent posts ---------------------------------------------------------------


def _post(env, token, text="hi", key="k-1", room="r1"):
    return env.call(
        "POST", f"/v1/rooms/{room}/messages", {"text": text}, token=token, idempotency_key=key
    )


def test_post_retry_with_same_key_replays_without_posting_again():
    env = Env()
    token = env.login()
    first = _post(env, token)
    second = _post(env, token)
    assert first.status == second.status == 201
    assert second.body == first.body
    assert len(env.rooms.posted) == 1


def test_post_same_key_with_other_body_422():
    env = Env()
    token = env.login()
    _post(env, token, text="hi")
    response = _post(env, token, text="other")
    _assert_problem(response, 422)
    assert len(env.rooms.posted) == 1


def test_post_same_key_in_other_room_422():
    both = {r: Grant(r, frozenset({"READ", "POST"})) for r in ("r1", "r2")}
    env = Env(approval=lambda _request: ("ALLOWED", both, _options()))
    token = env.login()
    _post(env, token, room="r1")
    response = _post(env, token, room="r2")
    _assert_problem(response, 422)
    assert len(env.rooms.posted) == 1


def test_post_same_key_while_first_in_flight_409():
    env = Env()
    token = env.login()
    inner = []
    env.rooms.on_post = lambda: inner.append(_post(env, token)) if not inner else None
    first = _post(env, token)
    assert first.status == 201
    _assert_problem(inner[0], 409)
    assert len(env.rooms.posted) == 1


def test_post_failed_attempt_is_not_remembered():
    env = Env()
    token = env.login()
    env.rooms.error = RoomUnavailable("down")
    _assert_problem(_post(env, token), 503)
    env.rooms.error = None
    assert _post(env, token).status == 201
    assert len(env.rooms.posted) == 1


def test_post_key_is_per_session():
    env = Env()
    first_token = env.login("one")
    second_token = env.login("two")
    _post(env, first_token)
    assert _post(env, second_token).status == 201
    assert len(env.rooms.posted) == 2


def test_post_key_forgotten_after_one_hour():
    env = Env()
    token = env.login()
    _post(env, token)
    env.clock.advance(minutes=61)
    assert _post(env, token).status == 201
    assert len(env.rooms.posted) == 2


def test_post_replay_does_not_count_in_rate_limit():
    env = Env()
    token = env.login()
    for _ in range(119):
        env.call("POST", "/v1/rooms/r1/messages", {"text": "x"}, token=token)
    assert _post(env, token).status == 201  # the 120th action
    assert _post(env, token).status == 201  # replay, not limited
    assert len(env.rooms.posted) == 120


@pytest.mark.parametrize("key", ["", "has space", "a" * 129, "ñ"])
def test_post_bad_idempotency_key_400(key):
    env = Env()
    token = env.login()
    _assert_problem(_post(env, token, key=key), 400)
    assert env.rooms.posted == []


def test_root_documents_since_thread_and_idempotency():
    text = json.dumps(Env().call("GET", "/v1").body)
    assert "since" in text and "threadId" in text and "Idempotency-Key" in text
    assert Env().call("GET", "/v1").body["limits"]["idempotencyKeyTtlSeconds"] == 3600


# --- room requests ----------------------------------------------------------------------

REQUESTS = "/v1/rooms/requests"
ANA_ID = available_id("srv1", "rc-dana")


def _temporary(permissions, hours=1):
    def decide(_request):
        expires_at = None if hours is None else START + timedelta(hours=hours)
        return RoomDecision("ALLOWED", frozenset(permissions), MODE_TEMPORARY, expires_at, None)

    return decide


def _only_r1():
    return lambda *_: ("ALLOWED", {"r1": GRANTS["r1"]}, _options())


def _room(response_or_items, room_id):
    items = response_or_items
    return next(item for item in items if item["roomId"] == room_id)


def test_available_id_is_stable_opaque_hash():
    assert available_id("srv1", "rc-dana") == available_id("srv1", "rc-dana")
    assert available_id("srv1", "rc-dana") != available_id("srv2", "rc-dana")
    assert len(ANA_ID) == 16 and "rc-dana" not in ANA_ID


def test_available_lists_rooms_the_session_cannot_use():
    env = Env(approval=_only_r1())
    token = env.login()
    response = env.call("GET", "/v1/rooms/available", token=token)
    assert response.status == 200
    assert response.body == {
        "items": [
            {
                "availableId": ANA_ID,
                "name": "ana",
                "displayName": "Ana López",
                "type": "d",
                "server": "srv1",
                "exposed": False,
            },
            {
                "availableId": available_id("srv1", "rc-r2"),
                "name": "room-r2",
                "displayName": None,
                "type": "c",
                "server": "srv1",
                "exposed": True,
            },
        ]
    }


def test_available_needs_token_and_only_get():
    env = Env()
    _assert_problem(env.call("GET", "/v1/rooms/available"), 401)
    response = env.call("POST", "/v1/rooms/available", token=env.login())
    _assert_problem(response, 405)
    assert response.headers["allow"] == "GET"


def test_request_already_held_permissions_200_without_popup():
    env = Env()
    token = env.login()
    response = env.call("POST", REQUESTS, {"roomId": "r1", "permissions": ["READ"]}, token=token)
    assert response.status == 200
    assert response.body["roomId"] == "r1" and response.body["permissions"] == ["READ", "POST"]
    available = env.call(
        "POST", REQUESTS, {"availableId": available_id("srv1", "rc-r1"), "permissions": ["POST"]},
        token=token,
    )
    assert available.status == 200 and available.body["roomId"] == "r1"
    assert env.room_requests == []
    assert env.room_guard.try_begin() == (None, 0)  # guard untouched


def test_request_unconfigured_room_temporary_creates_session_room():
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"POST"})
    body = {"availableId": ANA_ID, "permissions": ["POST"], "reason": "  send the PR link  "}
    response = env.call("POST", REQUESTS, body, token=token, pid=77, cwd="/home/u/p")
    assert response.status == 201, response.body
    room = response.body
    assert room["roomId"] not in {"r1", "r2", "rc-dana", ANA_ID}
    assert (room["name"], room["type"], room["server"]) == ("ana", "d", "srv1")
    assert room["permissions"] == ["POST"] and room["configured"] is False
    assert room["temporaryPermissions"] == [
        {"permission": "POST", "expiresAt": "2026-11-30T13:00:00Z"}
    ]
    request = env.room_requests[0]
    # The popup shows who logged in, not the process that sent this request.
    assert (request.client_name, request.pid, request.cwd) == ("claude-code", 1, None)
    assert (request.servidor_id, request.room_id, request.room_name) == ("srv1", "rc-dana", "ana")
    assert (request.display_name, request.room_type) == ("Ana López", "d")
    assert request.configured is False
    assert request.permissions == {"POST"} and request.missing_in_config == {"POST"}
    assert request.allow_permanent is True and request.reason == "send the PR link"
    assert request.session_expires_at == START + timedelta(hours=8)
    listed = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert _room(listed, room["roomId"]) == room
    post = env.call("POST", f"/v1/rooms/{room['roomId']}/messages", {"text": "hi"}, token=token)
    assert post.status == 201
    assert env.rooms.posted[-1][0] == room["roomId"]
    assert env.call("GET", "/v1/rooms/available", token=token).body["items"] == []
    env.clock.advance(minutes=61)
    gone = env.call("POST", f"/v1/rooms/{room['roomId']}/messages", {"text": "hi"}, token=token)
    _assert_problem(gone, 404)
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert room["roomId"] not in {r["roomId"] for r in rooms}


def test_request_carries_the_session_origin():
    env = Env()
    env.call("POST", "/v1/sessions", {"clientName": "x"}, pid=4242, cwd="/home/u/proj",
             chain=["node (claude)", "bash"])
    token = env.sessions.token_for(env.sessions.active()[0].session_id)
    env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["READ"]}, token=token)
    request = env.room_requests[0]
    assert (request.program, request.cwd, request.pid) == ("Claude Code", "/home/u/proj", 4242)
    assert request.reason is None


def test_request_configured_room_missing_in_config_offers_permanent():
    env = Env()
    env.settings["salas"][1] = _exposure("r2", publicar=False)
    token = env.login()
    response = env.call(
        "POST", REQUESTS, {"roomId": "r2", "permissions": ["READ", "POST"]}, token=token
    )
    _assert_problem(response, 403, "DENIED")
    request = env.room_requests[0]
    assert request.configured is True and request.room_id == "rc-r2"
    assert request.permissions == {"READ", "POST"}
    assert request.missing_in_config == {"POST"} and request.allow_permanent is True


def test_request_configured_room_only_session_lacks_offers_temporary_only():
    env = Env()
    token = env.login()  # r2: config allows READ and POST, session has READ
    env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["POST"]}, token=token)
    request = env.room_requests[0]
    assert request.configured is True and request.missing_in_config == frozenset()
    assert request.allow_permanent is False


def test_request_permanent_adds_grant_on_returned_exposure():
    env = Env()
    env.settings["salas"][1] = _exposure("r2", publicar=False)
    token = env.login()

    def decide(_request):
        env.settings["salas"][1]["publicar"] = True  # what the app does on "Permanente"
        return RoomDecision("ALLOWED", frozenset({"POST"}), MODE_PERMANENT, None, "r2")

    env.room_decision = decide
    response = env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["POST"]}, token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "r2" and response.body["configured"] is True
    assert response.body["permissions"] == ["READ", "POST"]
    assert response.body["temporaryPermissions"] == []
    post = env.call("POST", "/v1/rooms/r2/messages", {"text": "hi"}, token=token)
    assert post.status == 201
    env.clock.advance(hours=7)  # a permanent grant lasts as long as the session
    assert env.call("POST", "/v1/rooms/r2/messages", {"text": "x"}, token=token).status == 201


def test_request_permanent_on_unconfigured_room_uses_new_exposure():
    env = Env()
    token = env.login()

    def decide(_request):
        env.settings["salas"].append(
            {**_exposure("r3", publicar=False), "room_id": "rc-dana", "nombre": "ana"}
        )
        return RoomDecision("ALLOWED", frozenset({"READ"}), MODE_PERMANENT, None, "r3")

    env.room_decision = decide
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["READ"]},
                        token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "r3" and response.body["configured"] is True
    assert env.call("GET", "/v1/rooms/r3/messages", token=token).status == 200


def test_request_permanent_on_own_room_moves_its_temporary_grants():
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"POST"})
    own_id = env.call(
        "POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]}, token=token
    ).body["roomId"]

    def decide(request):
        assert request.room_id == "rc-dana" and request.configured is False
        env.settings["salas"].append(
            {**_exposure("r3", publicar=False), "room_id": "rc-dana", "nombre": "ana"}
        )
        return RoomDecision("ALLOWED", frozenset({"READ"}), MODE_PERMANENT, None, "r3")

    env.room_decision = decide
    response = env.call("POST", REQUESTS, {"roomId": own_id, "permissions": ["READ"]}, token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "r3"
    assert response.body["permissions"] == ["READ", "POST"]
    assert response.body["temporaryPermissions"] == [
        {"permission": "POST", "expiresAt": "2026-11-30T13:00:00Z"}
    ]
    rooms = [r["roomId"] for r in env.call("GET", "/v1/rooms", token=token).body["items"]]
    assert rooms == ["r1", "r2", "r3"]
    _assert_problem(env.call("GET", f"/v1/rooms/{own_id}/messages", token=token), 404)


def test_request_permanent_not_offered_or_on_another_room_is_500_and_grants_nothing():
    env = Env()
    token = env.login()
    env.room_decision = lambda _r: RoomDecision(
        "ALLOWED", frozenset({"POST"}), MODE_PERMANENT, None, "r2"
    )
    # r2's config already allows POST: only temporary was offered.
    _assert_problem(env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["POST"]},
                             token=token), 500)
    # Unconfigured room, but the returned exposure is another room.
    _assert_problem(env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                             token=token), 500)
    session = env.sessions.active()[0]
    assert session.grants["r2"].permissions == {"READ"} and session.temporary == []


def test_request_temporary_on_configured_room_keeps_same_room_id():
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"POST"}, hours=4)
    response = env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["POST"]}, token=token)
    assert response.status == 201
    assert response.body["roomId"] == "r2" and response.body["configured"] is True
    assert response.body["permissions"] == ["READ", "POST"]
    assert response.body["temporaryPermissions"] == [
        {"permission": "POST", "expiresAt": "2026-11-30T16:00:00Z"}
    ]
    rooms = [r["roomId"] for r in env.call("GET", "/v1/rooms", token=token).body["items"]]
    assert rooms == ["r1", "r2"]
    assert env.call("POST", "/v1/rooms/r2/messages", {"text": "x"}, token=token).status == 201
    env.clock.advance(hours=4, minutes=1)
    _assert_problem(env.call("POST", "/v1/rooms/r2/messages", {"text": "x"}, token=token), 403)
    assert env.call("GET", "/v1/rooms/r2/messages", token=token).status == 200


def test_temporary_grant_exceeds_config_flags_but_not_capabilities():
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"EDIT"})
    response = env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["EDIT"]}, token=token)
    assert response.status == 201 and response.body["permissions"] == ["READ", "EDIT"]
    env.capabilities["r2"] = frozenset({"READ", "POST"})
    room = _room(env.call("GET", "/v1/rooms", token=token).body["items"], "r2")
    assert room["permissions"] == ["READ"] and room["temporaryPermissions"] == []
    _assert_problem(
        env.call("PATCH", "/v1/rooms/r2/messages/m1", {"text": "x"}, token=token), 403
    )


@pytest.mark.parametrize(
    "hours, expected",
    [(24, "2026-11-30T20:00:00Z"), (None, "2026-11-30T20:00:00Z"), (4, "2026-11-30T16:00:00Z")],
)
def test_request_temporary_never_outlives_the_session(hours, expected):
    env = Env()
    token = env.login()  # session ends at 20:00
    env.room_decision = _temporary({"POST"}, hours=hours)
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                        token=token)
    assert response.body["temporaryPermissions"][0]["expiresAt"] == expected


def test_request_until_session_end_on_never_expiring_session_has_no_expiry():
    env = Env(approval=_allow(_options(ttl_hours=NO_EXPIRY)))
    token = env.login()
    env.room_decision = _temporary({"POST"}, hours=None)
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                        token=token)
    assert response.body["temporaryPermissions"] == [{"permission": "POST", "expiresAt": None}]


def test_request_denied_403_DENIED_timeout_403_TIMEOUT_and_lockout_429_after_three():
    env = Env()
    token = env.login()
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    outcomes = [
        (_denied, "DENIED"),
        (lambda _r: RoomDecision("TIMEOUT", frozenset(), MODE_TEMPORARY, None, None), "TIMEOUT"),
        (_temporary(set()), "DENIED"),  # allowed with every box unticked
    ]
    for decide, code in outcomes:
        env.room_decision = decide
        _assert_problem(env.call("POST", REQUESTS, body, token=token), 403, code)
    locked = env.call("POST", REQUESTS, body, token=token)
    _assert_problem(locked, 429)
    assert locked.headers["retry-after"] == "600"
    assert len(env.room_requests) == 3
    assert env.sessions.active()[0].temporary == []
    # A locked room request does not block logins.
    assert env.call("POST", "/v1/sessions", {"clientName": "other"}).status == 201


def test_request_pending_409():
    env = Env()
    token = env.login()
    env.room_guard.try_begin()  # another request waiting for the popup
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                        token=token)
    _assert_problem(response, 409)
    assert env.room_requests == []
    assert env.call("POST", "/v1/sessions", {"clientName": "other"}).status == 201


def test_request_guard_released_when_popup_raises():
    def boom(_request):
        raise RuntimeError("dialog failed")

    env = Env()
    token = env.login()
    env.room_decision = boom
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    _assert_problem(env.call("POST", REQUESTS, body, token=token), 500)
    env.room_decision = _denied
    _assert_problem(env.call("POST", REQUESTS, body, token=token), 403, "DENIED")


def test_request_permission_user_lacks_403_without_popup():
    env = Env()
    token = env.login()
    env.capabilities["r2"] = frozenset({"READ", "POST"})
    response = env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["CLEAN"]}, token=token)
    _assert_problem(response, 403)
    env.room_capabilities["rc-dana"] = frozenset({"READ"})
    response = env.call(
        "POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["READ", "POST"]}, token=token
    )
    _assert_problem(response, 403)
    assert env.room_requests == []


def test_request_capability_lost_during_popup_grants_nothing():
    env = Env()
    token = env.login()

    def decide(request):
        env.room_capabilities["rc-dana"] = frozenset({"READ"})
        return _temporary({"POST"})(request)

    env.room_decision = decide
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                        token=token)
    _assert_problem(response, 403, "DENIED")
    assert env.sessions.active()[0].temporary == []


@pytest.mark.parametrize(
    "body, field",
    [
        ({"roomId": "r2", "availableId": ANA_ID, "permissions": ["POST"]}, "roomId"),
        ({"permissions": ["POST"]}, "roomId"),
        ({"roomId": 5, "permissions": ["POST"]}, "roomId"),
        ({"availableId": "", "permissions": ["POST"]}, "availableId"),
        ({"roomId": "r2"}, "permissions"),
        ({"roomId": "r2", "permissions": []}, "permissions"),
        ({"roomId": "r2", "permissions": ["FLY"]}, "permissions"),
        ({"roomId": "r2", "permissions": "POST"}, "permissions"),
        ({"roomId": "r2", "permissions": ["POST"], "reason": "x" * 201}, "reason"),
        ({"roomId": "r2", "permissions": ["POST"], "reason": 5}, "reason"),
        ({"roomId": "r2", "permissions": ["POST"], "reason": None}, "reason"),
    ],
)
def test_request_bad_body_400(body, field):
    env = Env()
    token = env.login()
    response = env.call("POST", REQUESTS, body, token=token)
    _assert_problem(response, 400)
    assert response.body["errors"][0]["field"] == field
    assert env.room_requests == []


def test_request_reason_of_200_chars_after_strip_is_accepted():
    env = Env()
    token = env.login()
    body = {"availableId": ANA_ID, "permissions": ["POST"], "reason": " " + "x" * 200 + " "}
    _assert_problem(env.call("POST", REQUESTS, body, token=token), 403, "DENIED")
    assert env.room_requests[0].reason == "x" * 200
    body["reason"] = "   "
    env.call("POST", REQUESTS, body, token=token)
    assert env.room_requests[1].reason is None


def test_request_unknown_ids_404():
    env = Env(approval=_only_r1())
    token = env.login()
    for body in (
        {"roomId": "nope", "permissions": ["POST"]},
        {"availableId": "0123456789abcdef", "permissions": ["POST"]},
        # A configured room the session does not see is requested by availableId.
        {"roomId": "r2", "permissions": ["POST"]},
    ):
        _assert_problem(env.call("POST", REQUESTS, body, token=token), 404)
    assert env.room_requests == []


def test_request_session_revoked_during_popup_401():
    env = Env()
    token = env.login()

    def decide(request):
        env.sessions.revoke_all()
        return _temporary({"POST"})(request)

    env.room_decision = decide
    response = env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]},
                        token=token)
    _assert_problem(response, 401)


def test_request_needs_token():
    env = Env()
    _assert_problem(env.call("POST", REQUESTS, {"availableId": ANA_ID, "permissions": ["POST"]}),
                    401)


def test_temporary_grant_on_removed_exposure_404():
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"POST"})
    assert env.call("POST", REQUESTS, {"roomId": "r2", "permissions": ["POST"]},
                    token=token).status == 201
    env.settings["salas"] = [_exposure("r1")]
    _assert_problem(env.call("POST", "/v1/rooms/r2/messages", {"text": "x"}, token=token), 404)
    rooms = [r["roomId"] for r in env.call("GET", "/v1/rooms", token=token).body["items"]]
    assert rooms == ["r1"]


def test_two_sessions_temporary_same_room_get_separate_room_ids():
    env = Env()
    first, second = env.login("a"), env.login("b")
    env.room_decision = _temporary({"POST"})
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    first_room = env.call("POST", REQUESTS, body, token=first).body["roomId"]
    second_room = env.call("POST", REQUESTS, body, token=second).body["roomId"]
    assert first_room != second_room
    other = env.call("POST", f"/v1/rooms/{second_room}/messages", {"text": "x"}, token=first)
    _assert_problem(other, 404)


def test_request_log_never_contains_reason(caplog):
    env = Env()
    token = env.login()
    env.room_decision = _temporary({"POST"})
    body = {"availableId": ANA_ID, "permissions": ["POST"], "reason": "secret-plan-42"}
    with caplog.at_level("DEBUG"):
        assert env.call("POST", REQUESTS, body, token=token).status == 201
    assert "secret-plan-42" not in caplog.text
    assert "got ['POST'] on room" in caplog.text


def test_root_documents_room_requests():
    body = Env().call("GET", "/v1").body
    listed = {(r["method"], r["path"]) for r in body["routes"]}
    assert {("GET", "/v1/rooms/available"), ("POST", "/v1/rooms/requests")} <= listed
    text = json.dumps(body)
    assert "/v1/rooms/available" in text and "/v1/rooms/requests" in text
    assert "temporaryPermissions" in text and "configured" in text and "15 min" in text


def _add_ana_to_config(env, exposure_id="r3"):
    """What the owner's tab (or another session's permanent request) does."""
    env.settings["salas"].append(
        {**_exposure(exposure_id, publicar=False), "room_id": "rc-dana", "nombre": "ana"}
    )


def _own_ana_room(env, token):
    env.room_decision = _temporary({"POST"})
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    return env.call("POST", REQUESTS, body, token=token).body["roomId"]


def test_own_room_added_to_config_is_listed_once_with_its_temporary_grants():
    env = Env()
    token = env.login()
    own_id = _own_ana_room(env, token)
    _add_ana_to_config(env)
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert [r["roomId"] for r in rooms] == ["r1", "r2", "r3"]
    ana = _room(rooms, "r3")
    assert ana["configured"] is True and ana["permissions"] == ["POST"]
    assert ana["temporaryPermissions"] == [
        {"permission": "POST", "expiresAt": "2026-11-30T13:00:00Z"}
    ]
    assert env.call("POST", "/v1/rooms/r3/messages", {"text": "x"}, token=token).status == 201
    _assert_problem(env.call("POST", f"/v1/rooms/{own_id}/messages", {"text": "x"},
                             token=token), 404)
    assert env.sessions.active()[0].own_exposures == {}


def test_request_by_available_id_after_own_room_was_configured_targets_config():
    env = Env()
    token = env.login()
    own_id = _own_ana_room(env, token)
    _add_ana_to_config(env)
    env.room_decision = _temporary({"READ"})
    body = {"availableId": ANA_ID, "permissions": ["READ"]}
    response = env.call("POST", REQUESTS, body, token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "r3" and response.body["configured"] is True
    assert response.body["permissions"] == ["READ", "POST"]
    request = env.room_requests[-1]
    assert request.configured is True and request.room_id == "rc-dana"
    rooms = [r["roomId"] for r in env.call("GET", "/v1/rooms", token=token).body["items"]]
    assert rooms == ["r1", "r2", "r3"] and own_id not in rooms


def test_request_by_own_room_id_after_it_was_configured_is_a_configured_request():
    env = Env()
    token = env.login()
    own_id = _own_ana_room(env, token)
    _add_ana_to_config(env)  # leer on, publicar off
    env.room_decision = _denied
    env.call("POST", REQUESTS, {"roomId": own_id, "permissions": ["READ"]}, token=token)
    request = env.room_requests[-1]
    assert request.configured is True and request.room_id == "rc-dana"
    assert request.missing_in_config == frozenset() and request.allow_permanent is False


def test_room_configured_while_temporary_popup_open_gets_grant_on_config_exposure():
    env = Env()
    token = env.login()

    def decide(request):
        _add_ana_to_config(env)
        return _temporary({"POST"})(request)

    env.room_decision = decide
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    response = env.call("POST", REQUESTS, body, token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "r3" and response.body["configured"] is True
    assert env.sessions.active()[0].own_exposures == {}


def test_room_items_carry_display_name_from_the_listings():
    env = Env()
    env.available[0] = AvailableRoom("srv1", RoomListing("rc-r1", "room-r1", "Sala uno", "c"))
    env.available.pop()  # r2 is no longer in the owner's listings
    token = env.login()
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert _room(rooms, "r1")["displayName"] == "Sala uno"
    assert _room(rooms, "r2")["displayName"] is None
    env.room_decision = _temporary({"POST"})
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    created = env.call("POST", REQUESTS, body, token=token).body
    assert created["name"] == "ana" and created["displayName"] == "Ana López"
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert _room(rooms, created["roomId"])["displayName"] == "Ana López"


def test_room_display_name_matches_server_and_room_id():
    env = Env()
    env.available = [AvailableRoom("srv2", RoomListing("rc-r1", "room-r1", "Otra", "c"))]
    token = env.login()
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert _room(rooms, "r1")["displayName"] is None


def test_root_documents_room_display_name():
    rooms_route = next(
        r for r in Env().call("GET", "/v1").body["routes"] if r["path"] == "/v1/rooms"
    )
    assert "displayName" in json.dumps(rooms_route)


def test_temporary_request_reuses_an_own_copy_stored_while_the_popup_was_open():
    """Two requests for the same unconfigured room: the second computed its target before
    the first stored its own copy, so it must not create a second copy."""
    env = Env()
    token = env.login()
    session = env.sessions.active()[0]

    def decide(request):
        # The other request finishes first and stores its own copy of the room.
        other = {**_exposure("own-a", publicar=False, leer=False), "room_id": "rc-dana",
                 "room_type": "d", "nombre": "ana"}
        env.sessions.add_own_temporary(session.session_id, other, frozenset({"READ"}), None)
        return _temporary({"POST"})(request)

    env.room_decision = decide
    body = {"availableId": ANA_ID, "permissions": ["POST"]}
    response = env.call("POST", REQUESTS, body, token=token)
    assert response.status == 201, response.body
    assert response.body["roomId"] == "own-a"
    assert response.body["permissions"] == ["READ", "POST"]
    assert list(session.own_exposures) == ["own-a"]
    rooms = [r["roomId"] for r in env.call("GET", "/v1/rooms", token=token).body["items"]]
    assert rooms == ["r1", "r2", "own-a"]


def _disable_r2(env):
    """The owner disabled r2: the app's snapshot moves it out of "salas"."""
    disabled = env.settings["salas"].pop(1)
    env.settings["salas_deshabilitadas"] = [disabled]


def test_disabled_room_is_not_listed_nor_available():
    env = Env()
    token = env.login()
    _disable_r2(env)
    rooms = env.call("GET", "/v1/rooms", token=token).body["items"]
    assert [room["roomId"] for room in rooms] == ["r1"]
    available = env.call("GET", "/v1/rooms/available", token=token).body["items"]
    assert available_id("srv1", "rc-r2") not in {item["availableId"] for item in available}
    _assert_problem(env.call("GET", "/v1/rooms/r2/messages", token=token), 404)


def test_request_for_a_disabled_room_is_not_found_without_popup():
    env = Env()
    token = env.login()
    _disable_r2(env)
    body = {"availableId": available_id("srv1", "rc-r2"), "permissions": ["READ"]}
    _assert_problem(env.call("POST", REQUESTS, body, token=token), 404)
    assert env.room_requests == []


def _pause_current(env, paused=True):
    (session,) = env.sessions.active()
    assert env.sessions.set_paused(session.session_id, paused)


def test_paused_session_is_refused_until_resumed():
    env = Env()
    token = env.login()
    _pause_current(env)
    _assert_problem(env.call("GET", "/v1/rooms", token=token), 403, "SESSION_PAUSED")
    body = {"text": "hi"}
    _assert_problem(env.call("POST", "/v1/rooms/r1/messages", body, token=token), 403, "SESSION_PAUSED")
    assert env.rooms.posted == []
    _pause_current(env, False)
    assert env.call("GET", "/v1/rooms", token=token).status == 200


def test_paused_session_can_still_log_out():
    env = Env()
    token = env.login()
    _pause_current(env)
    assert env.call("DELETE", "/v1/sessions/current", token=token).status == 204
    assert env.sessions.active() == []
