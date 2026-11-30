import pytest

from mk96_app_debian_rocket_tool.app import ConnectionRoomService, changes_sessions
from mk96_app_debian_rocket_tool.local_api_routes import ApiRequest, HistoryPage, RoomUnavailable
from mk96_app_debian_rocket_tool.rest_client import AuthError, RestApiError

EXPOSURE = {
    "id": "exp-1",
    "servidor_id": "srv-1",
    "room_id": "rc-room",
    "room_type": "p",
    "nombre": "dev",
    "leer": True,
    "publicar": True,
}


class FakeClient:
    def __init__(self, raw=None, error=None):
        self.raw = raw or []
        self.error = error
        self.calls = []

    def history_before(self, room_id, tipo, count, latest):
        self.calls.append(("history", room_id, tipo, count, latest))
        if self.error is not None:
            raise self.error
        return self.raw

    def send_message(self, room_id, text):
        self.calls.append(("send", room_id, text))
        if self.error is not None:
            raise self.error
        return {"id": "m1", "ts": "2026-11-30T10:00:00Z"}


def _service(client, connected=True):
    connections = {"srv-1": {"rest_client": client, "connected": connected}}
    return ConnectionRoomService(connections.get)


def _raw(msg_id, ts, system=False):
    message = {"_id": msg_id, "msg": "x", "ts": ts, "u": {"username": "ana"}}
    if system:
        message["t"] = "uj"
    return message


def test_room_service_history_full_page_returns_oldest_raw_ts_as_cursor():
    raw = [_raw("a", "t3"), _raw("b", "t2"), _raw("c", "t1", system=True)]
    client = FakeClient(raw=raw)
    page = _service(client).history(EXPOSURE, 3, "t9")
    assert client.calls == [("history", "rc-room", "p", 3, "t9")]
    assert isinstance(page, HistoryPage)
    assert [item["id"] for item in page.items] == ["a", "b"]
    assert page.next_latest == "t1"


def test_room_service_history_short_page_has_no_cursor():
    page = _service(FakeClient(raw=[_raw("a", "t3")])).history(EXPOSURE, 5, None)
    assert page.next_latest is None


def test_room_service_post_sends_text_unchanged_to_rocket_room():
    client = FakeClient()
    result = _service(client).post(EXPOSURE, "🤖 [cli] hola")
    assert client.calls == [("send", "rc-room", "🤖 [cli] hola")]
    assert result == {"id": "m1", "ts": "2026-11-30T10:00:00Z"}


@pytest.mark.parametrize(
    "connections", [{}, {"srv-1": {"rest_client": FakeClient(), "connected": False}}]
)
def test_room_service_without_connected_server_raises_room_unavailable(connections):
    service = ConnectionRoomService(connections.get)
    with pytest.raises(RoomUnavailable):
        service.history(EXPOSURE, 10, None)
    with pytest.raises(RoomUnavailable):
        service.post(EXPOSURE, "hola")


def test_room_service_auth_error_becomes_room_unavailable():
    service = _service(FakeClient(error=AuthError("401", status=401)))
    with pytest.raises(RoomUnavailable):
        service.history(EXPOSURE, 10, None)
    with pytest.raises(RoomUnavailable):
        service.post(EXPOSURE, "hola")


def test_room_service_other_rest_errors_propagate():
    service = _service(FakeClient(error=RestApiError("bad", status=400)))
    with pytest.raises(RestApiError) as info:
        service.post(EXPOSURE, "hola")
    assert info.type is RestApiError and info.value.status == 400


def _request(method, path):
    return ApiRequest(method=method, path=path, headers={}, body=b"", process_chain=[])


@pytest.mark.parametrize(
    "method, path, expected",
    [
        ("POST", "/v1/sessions", True),
        ("DELETE", "/v1/sessions/current", True),
        ("POST", "/v1/sessions?x=1", True),
        ("GET", "/v1/sessions/current", False),
        ("POST", "/v1/rooms/r1/messages", False),
        ("GET", "/v1", False),
        ("POST", "/v1/sessionsx", False),
    ],
)
def test_changes_sessions_only_for_session_writes(method, path, expected):
    assert changes_sessions(_request(method, path)) is expected
