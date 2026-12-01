import json
from datetime import datetime, timedelta, timezone

import pytest

from mk96_app_debian_rocket_tool.local_api_routes import (
    MAX_BODY_BYTES,
    ROUTES,
    ApiRequest,
    HistoryPage,
    LocalApiRoutes,
    RoomUnavailable,
    decode_page_token,
    encode_page_token,
    is_api_message,
)
from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    LoginGuard,
    PostRateLimiter,
    SessionStore,
)
from mk96_app_debian_rocket_tool.rest_client import RestApiError

START = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
SOCKET = "/run/user/1000/mk96-rocket-tool/api.sock"
PROBLEM = "application/problem+json"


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
        self.error: Exception | None = None
        # Raw cursor when the raw Rocket.Chat page was full but system messages were dropped.
        self.raw_next_latest: str | None = None

    def history(self, exposure, count, latest):
        if self.error:
            raise self.error
        self.history_calls.append((exposure["id"], count, latest))
        items = self.messages[:count]
        next_latest = items[-1]["ts"] if len(items) == count else self.raw_next_latest
        return HistoryPage(items=items, next_latest=next_latest)

    def post(self, exposure, text):
        if self.error:
            raise self.error
        self.posted.append((exposure["id"], text))
        return {"id": "m1", "ts": "2026-11-30T12:00:00.000Z"}


def _exposure(exp_id, leer=True, publicar=True):
    return {
        "id": exp_id,
        "servidor_id": "srv1",
        "room_id": f"rc-{exp_id}",
        "room_type": "c",
        "nombre": f"room-{exp_id}",
        "leer": leer,
        "publicar": publicar,
    }


class Env:
    def __init__(self, approval=None):
        self.clock = FakeClock()
        self.settings = {
            "activa": True,
            "ttl_horas": 8,
            "max_mensajes_lectura": 100,
            "salas": [_exposure("r1"), _exposure("r2")],
        }
        self.rooms = FakeRooms()
        self.login_guard = LoginGuard(clock=self.clock)
        self.sessions = SessionStore(clock=self.clock)
        self.approval_calls: list[tuple] = []
        self.approval = approval or (
            lambda name, chain, exps: (
                "ALLOWED",
                {"r1": Grant("r1", True, True), "r2": Grant("r2", True, False)},
            )
        )
        self.routes = LocalApiRoutes(
            sessions=self.sessions,
            login_guard=self.login_guard,
            post_limiter=PostRateLimiter(clock=self.clock),
            get_settings=lambda: self.settings,
            room_service=self.rooms,
            request_approval=self._approve,
            socket_path=SOCKET,
        )

    def _approve(self, name, chain, exposures):
        self.approval_calls.append((name, chain, exposures))
        return self.approval(name, chain, exposures)

    def call(self, method, path, body=None, token=None, raw=None):
        headers = {}
        if token is not None:
            headers["authorization"] = f"Bearer {token}"
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        return self.routes.handle(ApiRequest(method, path, headers, data, ["curl", "bash"], 1, None))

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
    assert "🤖 [" in text and "READ" in text and "POST" in text


def test_login_allowed_returns_token_and_grants():
    env = Env()
    response = env.call("POST", "/v1/sessions", {"clientName": "  claude-code "})
    assert response.status == 201
    body = response.body
    assert body["token"] and body["sessionId"]
    assert body["expiresAt"] == "2026-11-30T20:00:00Z"
    rooms = {r["roomId"]: r["permissions"] for r in body["rooms"]}
    assert rooms == {"r1": ["READ", "POST"], "r2": ["READ"]}
    name, chain, exposures = env.approval_calls[0]
    assert name == "claude-code" and chain == ["curl", "bash"]
    assert [e["id"] for e in exposures] == ["r1", "r2"]


def test_login_denied_403_code_DENIED():
    env = Env(approval=lambda *_: ("DENIED", {}))
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "DENIED")


def test_login_timeout_403_code_TIMEOUT():
    env = Env(approval=lambda *_: ("TIMEOUT", {}))
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "TIMEOUT")


def test_login_guard_released_when_approval_raises():
    def boom(*_):
        raise RuntimeError("dialog failed")

    env = Env(approval=boom)
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 500)
    env.approval = lambda *_: ("DENIED", {})
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "DENIED")
    assert len(env.approval_calls) == 2


def test_login_pending_409():
    env = Env()
    env.login_guard.try_begin()  # another login waiting for the popup
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 409)
    assert env.approval_calls == []


def test_login_locked_429_with_retry_after():
    env = Env(approval=lambda *_: ("DENIED", {}))
    for _ in range(3):
        env.call("POST", "/v1/sessions", {"clientName": "x"})
    response = env.call("POST", "/v1/sessions", {"clientName": "x"})
    _assert_problem(response, 429)
    assert response.headers["retry-after"] == "600"
    assert len(env.approval_calls) == 3


def test_login_without_exposed_rooms_403_NO_ROOMS_and_guard_free():
    env = Env()
    env.settings["salas"] = [_exposure("r1", leer=False, publicar=False)]
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "NO_ROOMS")
    assert env.approval_calls == []
    env.settings["salas"] = [_exposure("r1")]
    assert env.call("POST", "/v1/sessions", {"clientName": "x"}).status == 201


@pytest.mark.parametrize(
    "grants",
    [
        {},
        {"r1": Grant("r1", False, False)},
        {"r3": Grant("r3", True, True)},  # not exposed in config
    ],
)
def test_login_allowed_without_effective_grants_403_DENIED(grants):
    env = Env(approval=lambda *_: ("ALLOWED", grants))
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 403, "DENIED")
    assert env.sessions.active() == []
    # Counted as a refusal: two more refusals lock logins.
    env.approval = lambda *_: ("DENIED", {})
    for _ in range(2):
        env.call("POST", "/v1/sessions", {"clientName": "x"})
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 429)


def test_login_api_off_503():
    env = Env()
    env.settings["activa"] = False
    _assert_problem(env.call("POST", "/v1/sessions", {"clientName": "x"}), 503)


def test_login_ttl_from_settings():
    env = Env()
    env.settings["ttl_horas"] = 1
    body = env.call("POST", "/v1/sessions", {"clientName": "x"}).body
    assert body["expiresAt"] == "2026-11-30T13:00:00Z"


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
                "type": "c",
                "server": "srv1",
                "permissions": ["READ"],
            }
        ]
    }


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
    assert len(items) == 100  # capped at max_mensajes_lectura
    assert env.rooms.history_calls[-1] == ("r1", 100, None)
    assert items[0]["viaApi"] is True and items[1]["viaApi"] is False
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


def test_history_does_not_mutate_service_items():
    env = Env()
    token = env.login()
    env.rooms.messages = [_message(1)]
    env.call("GET", "/v1/rooms/r1/messages", token=token)
    assert "viaApi" not in env.rooms.messages[0]


def test_history_default_page_size_100():
    env = Env()
    env.settings["max_mensajes_lectura"] = 500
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


def test_is_api_message():
    assert is_api_message("🤖 [claude-code] hi")
    assert not is_api_message("hi 🤖 [claude-code] ")
    assert not is_api_message("🤖 [bad/name] hi")


def test_post_prepends_marker_and_allows_broadcast_mentions():
    env = Env()
    token = env.login()
    response = env.call("POST", "/v1/rooms/r1/messages", {"text": "@all PR #42"}, token=token)
    assert response.status == 201
    assert env.rooms.posted == [("r1", "🤖 [claude-code] @all PR #42")]
    assert response.body == {
        "id": "m1",
        "ts": "2026-11-30T12:00:00.000Z",
        "text": "🤖 [claude-code] @all PR #42",
    }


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
