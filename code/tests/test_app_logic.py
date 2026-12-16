import pytest

from mk96_app_debian_rocket_tool import app as app_module
from mk96_app_debian_rocket_tool.app import (
    Application,
    ConnectionRoomService,
    PendingApproval,
    PendingClean,
    PendingRoomRequest,
    apply_permanent,
    changes_sessions,
)
from mk96_app_debian_rocket_tool.config import BUILTIN_TEMPLATES, default_config
from mk96_app_debian_rocket_tool.local_api_routes import (
    ApiRequest,
    ApprovalRequest,
    AvailableRoom,
    CleanRequest,
    HistoryPage,
    RoomDecision,
    RoomRequest,
    RoomUnavailable,
    SessionRequestOptions,
)
from mk96_app_debian_rocket_tool.local_api_sessions import Grant, SessionOptions
from mk96_app_debian_rocket_tool.rc_capabilities import RoomListing, ServerAccess, ServerSnapshot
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

    def history_before(self, room_id, tipo, count, latest, oldest=None):
        self.calls.append(("history", room_id, tipo, count, latest, oldest))
        if self.error is not None:
            raise self.error
        return self.raw

    def send_message(self, room_id, text, thread_id=None):
        self.calls.append(("send", room_id, text, thread_id))
        if self.error is not None:
            raise self.error
        return {"id": "m1", "ts": "2026-11-30T10:00:00Z"}

    def update_message(self, room_id, message_id, text):
        self.calls.append(("update", room_id, message_id, text))
        if self.error is not None:
            raise self.error
        return {"id": message_id, "ts": "2026-11-30T11:00:00Z", "text": text}

    def delete_message(self, room_id, message_id):
        self.calls.append(("delete", room_id, message_id))
        if self.error is not None:
            raise self.error

    def clean_history(self, room_id, oldest, latest, exclude_pinned):
        self.calls.append(("clean", room_id, oldest, latest, exclude_pinned))
        if self.error is not None:
            raise self.error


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
    assert client.calls == [("history", "rc-room", "p", 3, "t9", None)]
    assert isinstance(page, HistoryPage)
    assert [item["id"] for item in page.items] == ["a", "b"]
    assert page.next_latest == "t1"


def test_room_service_history_short_page_still_has_cursor():
    # Rocket.Chat caps `count`, so fewer items than asked does not mean the end.
    page = _service(FakeClient(raw=[_raw("a", "t3")])).history(EXPOSURE, 5, None)
    assert page.next_latest == "t3"


def test_room_service_history_empty_page_has_no_cursor():
    page = _service(FakeClient(raw=[])).history(EXPOSURE, 5, None)
    assert page.next_latest is None


def test_room_service_post_sends_text_unchanged_to_rocket_room():
    client = FakeClient()
    result = _service(client).post(EXPOSURE, "🤖 [cli] hola")
    assert client.calls == [("send", "rc-room", "🤖 [cli] hola", None)]
    assert result == {"id": "m1", "ts": "2026-11-30T10:00:00Z"}


def test_room_service_history_forwards_oldest():
    client = FakeClient(raw=[])
    _service(client).history(EXPOSURE, 5, None, "2026-11-30T09:00:00.000Z")
    assert client.calls == [("history", "rc-room", "p", 5, None, "2026-11-30T09:00:00.000Z")]


def test_room_service_post_forwards_thread_id():
    client = FakeClient()
    _service(client).post(EXPOSURE, "hola", "t-42")
    assert client.calls == [("send", "rc-room", "hola", "t-42")]


_ROOM_CALLS = (
    lambda service: service.history(EXPOSURE, 10, None),
    lambda service: service.post(EXPOSURE, "hola"),
    lambda service: service.edit(EXPOSURE, "m7", "hola"),
    lambda service: service.delete(EXPOSURE, "m7"),
    lambda service: service.clean(EXPOSURE, "1970-01-01T00:00:00Z", "2026-12-01T10:00:00Z", True),
)


@pytest.mark.parametrize(
    "connections", [{}, {"srv-1": {"rest_client": FakeClient(), "connected": False}}]
)
def test_room_service_without_connected_server_raises_room_unavailable(connections):
    service = ConnectionRoomService(connections.get)
    for call in _ROOM_CALLS:
        with pytest.raises(RoomUnavailable):
            call(service)


def test_room_service_auth_error_becomes_room_unavailable():
    service = _service(FakeClient(error=AuthError("401", status=401)))
    for call in _ROOM_CALLS:
        with pytest.raises(RoomUnavailable):
            call(service)


def test_room_service_other_rest_errors_propagate():
    service = _service(FakeClient(error=RestApiError("bad", status=400)))
    for call in _ROOM_CALLS[1:]:  # every write; history maps no differently
        with pytest.raises(RestApiError) as info:
            call(service)
        assert info.type is RestApiError and info.value.status == 400


def test_room_service_edit_updates_message_in_rocket_room():
    client = FakeClient()
    result = _service(client).edit(EXPOSURE, "m7", "🤖 [cli] corregido")
    assert client.calls == [("update", "rc-room", "m7", "🤖 [cli] corregido")]
    assert result == {"id": "m7", "ts": "2026-11-30T11:00:00Z", "text": "🤖 [cli] corregido"}


def test_room_service_delete_deletes_message_in_rocket_room():
    client = FakeClient()
    assert _service(client).delete(EXPOSURE, "m7") is None
    assert client.calls == [("delete", "rc-room", "m7")]


def test_room_service_clean_passes_range_and_pinned_flag():
    client = FakeClient()
    oldest, latest = "1970-01-01T00:00:00Z", "2026-12-01T10:00:00Z"
    assert _service(client).clean(EXPOSURE, oldest, latest, False) is None
    assert client.calls == [("clean", "rc-room", oldest, latest, False)]


def _request(method, path):
    return ApiRequest(method=method, path=path, headers={}, body=b"", process_chain=[], peer_pid=1, process_cwd=None)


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


# -- approval dialog opening (main-thread side, without GTK) ------------------------------

GRANTS = {"exp-1": "grant"}
OPTIONS = SessionOptions(ttl_hours=4, max_read=500, prefix_template="R ")


class RecordingDialog:
    def __init__(
        self, request, templates, default_template_id, ttl, max_read, on_done, capabilities_for
    ):
        self.capabilities_for = capabilities_for
        self.request = request
        self.templates = templates
        self.default_template_id = default_template_id
        self.ttl = ttl
        self.max_read = max_read
        self.on_done = on_done
        RecordingDialog.created.append(self)


REQUESTED = SessionRequestOptions(1, 1000, frozenset({"READ"}), "robot", True)
API_SETTINGS = {
    "activa": True,
    "ttl_horas": 24,
    "max_mensajes_lectura": 100,
    "salas": [EXPOSURE],
    "plantillas": [{"id": "robot", "nombre": "Robot", "texto": "R "}],
    "plantilla_defecto": "robot",
}


def _pending(generation=1, api_settings=None, requested=None):
    request = ApprovalRequest(
        "cli",
        ["curl"],
        "curl",
        "/home/u/p",
        42,
        [EXPOSURE],
        requested or SessionRequestOptions(None, None, None, None, False),
    )
    return PendingApproval(request, generation, api_settings or {})


def _app(generation=1):
    application = Application.__new__(Application)  # no GTK: only the approval state
    application._api_generation = generation
    application._pending_approval = None
    application._pending_room_request = None
    application._pending_clean = None
    return application


@pytest.fixture
def recording_dialog(monkeypatch):
    RecordingDialog.created = []
    monkeypatch.setattr(app_module, "ApprovalDialog", RecordingDialog)
    return RecordingDialog


def test_open_approval_dialog_current_generation_opens_and_resolves_with_decision(
    recording_dialog,
):
    application, pending = _app(), _pending()
    application._open_approval_dialog(pending)
    assert len(recording_dialog.created) == 1
    assert application._pending_approval is pending
    recording_dialog.created[0].on_done("ALLOWED", GRANTS, OPTIONS)
    assert pending.decided.is_set() and pending.result == ("ALLOWED", GRANTS, OPTIONS)
    assert application._pending_approval is None


def test_open_approval_dialog_passes_snapshot_defaults_and_requested_options(
    recording_dialog,
):
    application = _app()
    pending = _pending(api_settings=API_SETTINGS, requested=REQUESTED)
    application._open_approval_dialog(pending)
    dialog = recording_dialog.created[0]
    # built-ins first, then the snapshot's custom templates
    builtin_ids = [t["id"] for t in BUILTIN_TEMPLATES]
    assert [t["id"] for t in dialog.templates] == builtin_ids + ["robot"]
    assert dialog.templates[len(builtin_ids)] == API_SETTINGS["plantillas"][0]
    assert dialog.default_template_id == "robot"
    assert (dialog.ttl, dialog.max_read) == (24, 100)
    assert dialog.request.requested == REQUESTED
    assert dialog.capabilities_for == application._capabilities_for


def test_open_approval_dialog_after_api_stopped_denies_without_opening(recording_dialog):
    application, pending = _app(generation=2), _pending(generation=1)
    application._open_approval_dialog(pending)
    assert recording_dialog.created == []
    assert application._pending_approval is None
    assert pending.decided.is_set() and pending.result == ("DENIED", {}, None)


def test_open_approval_dialog_constructor_error_denies_immediately(monkeypatch, caplog):
    def broken_dialog(*_args):
        raise RuntimeError("no display")

    monkeypatch.setattr(app_module, "ApprovalDialog", broken_dialog)
    application, pending = _app(), _pending()
    application._open_approval_dialog(pending)
    assert pending.decided.is_set() and pending.result == ("DENIED", {}, None)
    assert application._pending_approval is None
    assert "approval dialog could not be opened" in caplog.text


def test_pending_approval_decision_after_abandon_is_ignored():
    pending = _pending()
    assert pending.abandon() is True
    pending.resolve("ALLOWED", GRANTS)
    assert not pending.decided.is_set()
    assert pending.result == ("TIMEOUT", {}, None)


def test_pending_approval_abandon_after_decision_keeps_the_decision():
    pending = _pending()
    pending.resolve("ALLOWED", GRANTS, OPTIONS)
    assert pending.abandon() is False
    assert pending.result == ("ALLOWED", GRANTS, OPTIONS)


def test_pending_approval_timeout_returns_no_options_and_schedules_close(monkeypatch):
    scheduled = []
    monkeypatch.setattr(app_module, "APPROVAL_WAIT_S", 0)
    monkeypatch.setattr(app_module.GLib, "idle_add", lambda *args: scheduled.append(args))
    application = _app()
    application._api_settings = lambda: {}
    request = _pending().request
    assert application._request_approval(request, 1) == ("TIMEOUT", {}, None)
    callbacks = [args[0] for args in scheduled]
    assert callbacks == [application._open_approval_dialog, application._close_abandoned_approval]
    pending = scheduled[1][1]
    assert isinstance(pending, PendingApproval) and pending.abandoned
    assert pending.request is request


# -- clean confirmation (request thread and main-thread side, without GTK) ----------------

CLEAN_REQUEST = CleanRequest(
    client_name="cli",
    program="curl",
    cwd="/home/u/p",
    pid=42,
    exposure=EXPOSURE,
    oldest="1970-01-01T00:00:00Z",
    latest="2026-12-01T10:00:00Z",
    exclude_pinned=True,
    whole_history=True,
)


class RecordingCleanDialog:
    def __init__(self, request, on_done):
        self.request = request
        self.on_done = on_done
        self.closed = 0
        RecordingCleanDialog.created.append(self)

    def close_without_result(self):
        self.closed += 1


@pytest.fixture
def recording_clean_dialog(monkeypatch):
    RecordingCleanDialog.created = []
    monkeypatch.setattr(app_module, "CleanConfirmDialog", RecordingCleanDialog)
    return RecordingCleanDialog


def test_confirm_clean_timeout_returns_timeout_and_schedules_close(monkeypatch):
    scheduled = []
    monkeypatch.setattr(app_module, "CLEAN_WAIT_S", 0)
    monkeypatch.setattr(app_module.GLib, "idle_add", lambda *args: scheduled.append(args))
    application = _app()
    assert application._confirm_clean(CLEAN_REQUEST, 1) == "TIMEOUT"
    callbacks = [args[0] for args in scheduled]
    assert callbacks == [application._open_clean_dialog, application._close_abandoned_clean]
    pending = scheduled[1][1]
    assert isinstance(pending, PendingClean) and pending.abandoned
    assert pending.request is CLEAN_REQUEST and pending.generation == 1


def test_confirm_clean_returns_the_dialog_decision(monkeypatch, recording_clean_dialog):
    application = _app()

    def open_now(callback, pending):
        callback(pending)
        recording_clean_dialog.created[0].on_done("CONFIRMED")

    monkeypatch.setattr(app_module.GLib, "idle_add", open_now)
    assert application._confirm_clean(CLEAN_REQUEST, 1) == "CONFIRMED"
    assert application._pending_clean is None


def test_open_clean_dialog_current_generation_opens_and_resolves(recording_clean_dialog):
    application, pending = _app(), PendingClean(CLEAN_REQUEST, 1)
    application._open_clean_dialog(pending)
    (dialog,) = recording_clean_dialog.created
    assert dialog.request is CLEAN_REQUEST
    assert application._pending_clean is pending
    dialog.on_done("DENIED")
    assert pending.decided.is_set() and pending.result == "DENIED"
    assert application._pending_clean is None


def test_open_clean_dialog_after_api_stopped_denies_without_opening(recording_clean_dialog):
    application, pending = _app(generation=2), PendingClean(CLEAN_REQUEST, 1)
    application._open_clean_dialog(pending)
    assert recording_clean_dialog.created == []
    assert application._pending_clean is None
    assert pending.decided.is_set() and pending.result == "DENIED"


def test_open_clean_dialog_after_abandon_opens_nothing(recording_clean_dialog):
    application, pending = _app(), PendingClean(CLEAN_REQUEST, 1)
    pending.abandon()
    application._open_clean_dialog(pending)
    assert recording_clean_dialog.created == []
    assert application._pending_clean is None


def test_open_clean_dialog_constructor_error_denies(monkeypatch, caplog):
    def broken_dialog(*_args):
        raise RuntimeError("no display")

    monkeypatch.setattr(app_module, "CleanConfirmDialog", broken_dialog)
    application, pending = _app(), PendingClean(CLEAN_REQUEST, 1)
    application._open_clean_dialog(pending)
    assert pending.decided.is_set() and pending.result == "DENIED"
    assert application._pending_clean is None
    assert "clean dialog could not be opened" in caplog.text


def test_pending_clean_confirmation_after_abandon_confirms_nothing():
    pending = PendingClean(CLEAN_REQUEST, 1)
    assert pending.abandon() is True
    pending.resolve("CONFIRMED")
    assert not pending.decided.is_set() and pending.result == "TIMEOUT"


def test_pending_clean_abandon_after_decision_keeps_the_decision():
    pending = PendingClean(CLEAN_REQUEST, 1)
    pending.resolve("CONFIRMED")
    assert pending.abandon() is False and pending.result == "CONFIRMED"


def test_close_abandoned_clean_closes_open_dialog_without_result(recording_clean_dialog):
    application, pending = _app(), PendingClean(CLEAN_REQUEST, 1)
    application._open_clean_dialog(pending)
    pending.abandon()
    application._close_abandoned_clean(pending)
    assert recording_clean_dialog.created[0].closed == 1
    assert application._pending_clean is None


def _stoppable_app():
    application = _app()
    application._new_session_dialog = None
    application._api_server = None
    application._api_sessions = None
    application._set_api_status = lambda _text: None
    application._refresh_api_sessions = lambda: None
    return application


def test_stop_local_api_closes_open_clean_dialog_and_wakes_the_request(recording_clean_dialog):
    application, pending = _stoppable_app(), PendingClean(CLEAN_REQUEST, 1)
    application._open_clean_dialog(pending)
    application._stop_local_api()
    assert recording_clean_dialog.created[0].closed == 1
    assert application._pending_clean is None
    assert pending.decided.is_set() and pending.result == "TIMEOUT"
    # a late click on the closed popup confirms nothing
    recording_clean_dialog.created[0].on_done("CONFIRMED")
    assert pending.result != "CONFIRMED"


def test_start_local_api_wires_clean_confirmation_with_its_generation(monkeypatch):
    built = {}

    class FakeRoutes:
        def __init__(self, *args, **kwargs):
            built["kwargs"] = kwargs

    class FakeServer:
        def __init__(self, path, handler):
            pass

        def start(self):
            pass

    monkeypatch.setattr(app_module, "socket_path", lambda _runtime: "/run/x.sock")
    monkeypatch.setattr(app_module, "prepare_socket_path", lambda _path: "free")
    monkeypatch.setattr(app_module, "LocalApiRoutes", FakeRoutes)
    monkeypatch.setattr(app_module, "LocalApiServer", FakeServer)
    application = _stoppable_app()
    application._api_generation = 3
    application._connections = {}
    application._api_settings = lambda: {}
    calls = []
    application._confirm_clean = lambda request, generation: calls.append(
        (request, generation)
    ) or "CONFIRMED"
    application._start_local_api()
    assert built["kwargs"]["confirm_clean"](CLEAN_REQUEST) == "CONFIRMED"
    assert calls == [(CLEAN_REQUEST, 3)]
    assert built["kwargs"]["capabilities_for"] == application._capabilities_for


class FakeClipboard:
    def __init__(self):
        self.text = None
        self.stored = False

    def set_text(self, text, length):
        self.text = text

    def store(self):
        self.stored = True


REAL_GRANTS = {"exp-1": Grant("exp-1", frozenset({"READ"}))}


def _app_with_store():
    from mk96_app_debian_rocket_tool.config import default_config
    from mk96_app_debian_rocket_tool.local_api_sessions import SessionStore

    application = Application.__new__(Application)
    application._config = default_config()
    application._api_sessions = SessionStore()
    application._refreshed = 0
    application._refresh_api_sessions = lambda: setattr(
        application, "_refreshed", application._refreshed + 1
    )
    return application


def test_create_manual_session_returns_token_and_lists_it():
    from mk96_app_debian_rocket_tool.local_api_sessions import MANUAL_PROGRAM

    application = _app_with_store()
    token = application._create_manual_session("tool", REAL_GRANTS, OPTIONS)
    assert token
    (session,) = application._api_sessions.active()
    assert session.program == MANUAL_PROGRAM == "Manual"
    assert session.client_name == "tool"
    assert application._api_sessions.token_for(session.session_id) == token
    assert application._refreshed == 1


def test_create_manual_session_without_api_raises_without_creating():
    application = _app_with_store()
    application._api_sessions = None
    with pytest.raises(RuntimeError):
        application._create_manual_session("tool", REAL_GRANTS, OPTIONS)


def test_copy_token_of_manual_session_puts_it_on_the_clipboard(monkeypatch):
    application = _app_with_store()
    clipboard = FakeClipboard()
    monkeypatch.setattr(app_module, "_get_clipboard", lambda: clipboard)
    token = application._create_manual_session("tool", REAL_GRANTS, OPTIONS)
    application._copy_session_token(application._api_sessions.active()[0].session_id)
    assert clipboard.text == token and clipboard.stored


def test_copy_token_of_requested_session_too_but_not_of_a_revoked_one(monkeypatch):
    application = _app_with_store()
    clipboard = FakeClipboard()
    monkeypatch.setattr(app_module, "_get_clipboard", lambda: clipboard)
    session, token = application._api_sessions.create(
        "cli", ["curl"], "curl", "/home/u", 42, REAL_GRANTS, OPTIONS
    )
    application._copy_session_token(session.session_id)
    assert clipboard.text == token
    clipboard.text, clipboard.stored = None, False
    application._api_sessions.revoke(session.session_id)
    application._copy_session_token(session.session_id)
    application._copy_session_token("unknown")
    assert clipboard.text is None and not clipboard.stored


def test_renew_api_session_refreshes_lists():
    application = _app_with_store()
    session, _token = application._api_sessions.create(
        "cli", ["curl"], "curl", "/home/u", 42, REAL_GRANTS, OPTIONS
    )
    before = session.expires_at
    application._renew_api_session(session.session_id)
    assert session.expires_at >= before
    assert application._refreshed == 1
    application._api_sessions.revoke(session.session_id)
    application._renew_api_session(session.session_id)
    application._api_sessions = None
    application._renew_api_session("x")
    assert application._refreshed == 3


def test_new_session_dialog_when_api_stopped_shows_reason_and_opens_nothing(monkeypatch):
    application = _app_with_store()
    application._api_sessions = None
    application._api_server = None
    application._api_status = None
    application._new_session_dialog = None
    shown = []
    application._set_api_status = shown.append
    monkeypatch.setattr(app_module, "notify_error", lambda *a: shown.append(a))
    application._open_new_session_dialog()
    assert application._new_session_dialog is None
    assert shown == [app_module.API_STATUS_NOT_RUNNING, ("No se puede crear la sesión", app_module.API_STATUS_NOT_RUNNING)]


def test_manual_session_dialog_from_previous_run_creates_nothing():
    application = _app_with_store()
    application._api_generation = 1
    callback = application._create_callback_for(application._api_generation)
    application._api_generation = 2  # API stopped and started again: new store
    with pytest.raises(RuntimeError) as error:
        callback("tool", REAL_GRANTS, OPTIONS)
    assert str(error.value) == app_module.API_STATUS_NOT_RUNNING
    assert application._api_sessions.active() == []
    current = application._create_callback_for(2)
    assert current("tool", REAL_GRANTS, OPTIONS)


# -- Rocket.Chat user capabilities (snapshot per server, fetched off the main thread) -----

CLEANER = ServerSnapshot(
    ServerAccess(frozenset({"admin"}), {"clean-channel-history": frozenset({"admin"})}, None, None),
    {"rc-room": (frozenset(), False)},
)


class Rerenders:
    """Records what the app asks to re-render when a snapshot changes."""

    def __init__(self):
        self.count = 0

    def refresh_api_capabilities(self):
        self.count += 1

    refresh_capabilities = refresh_api_capabilities


def _capabilities_app(connected=True):
    application = Application.__new__(Application)  # no GTK
    application._connections = {"srv-1": {"rest_client": "client-1", "connected": connected}}
    application._rc_snapshots = {}
    application._rc_fetching = set()
    application._settings_window = None
    application._new_session_dialog = None
    application._pending_approval = None
    return application


class Jobs:
    """Stands in for run_in_thread: keeps each job until the test runs it."""

    def __init__(self):
        self.pending = []

    def __call__(self, work, on_done):
        self.pending.append((work, on_done))

    def run_all(self):
        jobs, self.pending = self.pending, []
        for work, on_done in jobs:
            try:
                result, error = work(), None
            except Exception as exc:  # noqa: BLE001 - mirrors run_in_thread
                result, error = None, exc
            on_done(result, error)


@pytest.fixture
def jobs(monkeypatch):
    runner = Jobs()
    monkeypatch.setattr(app_module, "run_in_thread", runner)
    return runner


def test_capabilities_without_snapshot_are_read_and_post():
    application = _capabilities_app()
    assert application._capabilities_for(EXPOSURE) == {"READ", "POST"}


def test_capability_refresh_runs_off_the_main_thread_and_publishes_snapshot(
    monkeypatch, jobs
):
    fetched = []
    monkeypatch.setattr(
        app_module, "fetch_server_snapshot", lambda client: fetched.append(client) or CLEANER
    )
    application = _capabilities_app()
    window, dialog = Rerenders(), Rerenders()
    application._settings_window = window
    application._new_session_dialog = dialog
    application._refresh_capabilities("srv-1")
    assert fetched == []  # nothing on the calling (main) thread
    jobs.run_all()
    assert fetched == ["client-1"]
    assert application._capabilities_for(EXPOSURE) == {"READ", "POST", "CLEAN"}
    assert (window.count, dialog.count) == (1, 1)
    # Same answer again: nothing to re-render.
    application._refresh_capabilities("srv-1")
    jobs.run_all()
    assert (window.count, dialog.count) == (1, 1)


def test_failed_capability_refresh_keeps_last_snapshot(monkeypatch, jobs, caplog):
    application = _capabilities_app()
    application._rc_snapshots = {"srv-1": CLEANER}
    before = application._rc_snapshots

    def fail(_client):
        raise RestApiError("GET https://chat/api?token=SECRET failed", status=500)

    monkeypatch.setattr(app_module, "fetch_server_snapshot", fail)
    application._settings_window = window = Rerenders()
    application._refresh_capabilities("srv-1")
    jobs.run_all()
    assert application._rc_snapshots is before
    assert application._capabilities_for(EXPOSURE) == {"READ", "POST", "CLEAN"}
    assert window.count == 0
    assert "srv-1" in caplog.text and "SECRET" not in caplog.text
    # The failure released the slot: the next refresh runs.
    application._refresh_capabilities("srv-1")
    assert len(jobs.pending) == 1


def test_capability_refresh_skipped_while_one_is_running(monkeypatch, jobs):
    monkeypatch.setattr(app_module, "fetch_server_snapshot", lambda _client: CLEANER)
    application = _capabilities_app()
    application._refresh_capabilities("srv-1")
    application._refresh_capabilities("srv-1")
    assert len(jobs.pending) == 1
    application._refresh_capabilities("unknown-server")
    assert len(jobs.pending) == 1


def test_capability_refresh_triggers(monkeypatch):
    application = _capabilities_app()
    application._connections["srv-2"] = {"rest_client": "client-2", "connected": False}
    refreshed = []
    application._refresh_capabilities = refreshed.append
    assert application._on_capabilities_timer() is app_module.GLib.SOURCE_CONTINUE
    assert refreshed == ["srv-1"]  # only connected servers
    refreshed.clear()
    application._refresh_all_capabilities()
    assert refreshed == ["srv-1"]


@pytest.mark.parametrize(("answer", "left"), [(False, 2), (True, 0)])
def test_revoke_all_asks_first_and_cancel_keeps_sessions(answer, left):
    application = _app_with_store()
    for _ in range(2):
        application._api_sessions.create("cli", ["curl"], "curl", "/home/u", 42, REAL_GRANTS, OPTIONS)
    asked = []
    application._confirm_revoke_all = lambda count: asked.append(count) or answer
    application._revoke_all_api_sessions()
    assert asked == [2]
    assert len(application._api_sessions.active()) == left


def test_revoke_all_without_sessions_asks_nothing():
    application = _app_with_store()
    application._confirm_revoke_all = lambda count: pytest.fail("must not ask")
    application._revoke_all_api_sessions()


# -- room requests (request thread and main-thread side, without GTK) ---------------------

ROOM_REQUEST = RoomRequest(
    client_name="cli",
    program="curl",
    cwd="/home/u/p",
    pid=42,
    session_expires_at=None,
    servidor_id="srv-1",
    room_id="rc-new",
    room_name="ops",
    display_name=None,
    room_type="c",
    configured=False,
    permissions=frozenset({"READ", "POST"}),
    missing_in_config=frozenset({"READ", "POST"}),
    allow_permanent=True,
    reason="send the link",
)


def _config_with_server():
    config = default_config()
    config["servidores"] = [{"id": "srv-1", "nombre": "Trabajo", "activo": True}]
    return config


def test_apply_permanent_adds_exposure_with_only_requested_flags():
    config = default_config()
    exposure_id = apply_permanent(config, ROOM_REQUEST, frozenset({"POST"}))
    [exposure] = config["api_local"]["salas"]
    assert exposure["id"] == exposure_id
    assert (exposure["servidor_id"], exposure["room_id"]) == ("srv-1", "rc-new")
    assert (exposure["room_type"], exposure["nombre"]) == ("c", "ops")
    assert exposure["publicar"] is True
    assert not any(exposure[key] for key in ("leer", "editar", "borrar", "limpiar"))


def test_apply_permanent_reuses_existing_exposure():
    config = default_config()
    config["api_local"]["salas"] = [
        {
            "id": "exp-9",
            "servidor_id": "srv-1",
            "room_id": "rc-new",
            "room_type": "c",
            "nombre": "ops",
            "leer": True,
            "publicar": False,
            "editar": False,
            "borrar": True,
            "limpiar": False,
        }
    ]
    assert apply_permanent(config, ROOM_REQUEST, frozenset({"POST", "EDIT"})) == "exp-9"
    [exposure] = config["api_local"]["salas"]
    # switched on what was asked, never off what was already on
    assert exposure["leer"] and exposure["publicar"] and exposure["editar"]
    assert exposure["borrar"] is True and exposure["limpiar"] is False


def _listing(room_id):
    return RoomListing(room_id, f"name-{room_id}", None, "c")


def test_available_rooms_skips_disconnected_servers():
    application = Application.__new__(Application)  # no GTK
    application._connections = {
        "srv-1": {"connected": True},
        "srv-2": {"connected": False},
    }
    application._rc_snapshots = {
        "srv-1": ServerSnapshot(None, {}, (_listing("a"), _listing("b"))),
        "srv-2": ServerSnapshot(None, {}, (_listing("c"),)),
        "srv-gone": ServerSnapshot(None, {}, (_listing("d"),)),
    }
    assert application._available_rooms() == [
        AvailableRoom("srv-1", _listing("a")),
        AvailableRoom("srv-1", _listing("b")),
    ]


class RecordingRoomDialog:
    def __init__(self, request, now, on_done, capabilities, *, server_name):
        self.request = request
        self.now = now
        self.on_done = on_done
        self.capabilities = capabilities
        self.server_name = server_name
        self.responses = []
        RecordingRoomDialog.created.append(self)

    def response(self, response_id):
        self.responses.append(response_id)
        self.on_done(RoomDecision("DENIED", frozenset(), "TEMPORARY", None, None))


@pytest.fixture
def recording_room_dialog(monkeypatch):
    RecordingRoomDialog.created = []
    monkeypatch.setattr(app_module, "RoomRequestDialog", RecordingRoomDialog)
    return RecordingRoomDialog


def _room_app(generation=1):
    application = _app(generation)
    application._config = _config_with_server()
    application._rc_snapshots = {}
    application._settings_window = None
    return application


def test_room_request_after_api_stop_is_denied(recording_room_dialog):
    application = _room_app(generation=2)
    pending = PendingRoomRequest(ROOM_REQUEST, 1)
    application._open_room_request_dialog(pending)
    assert recording_room_dialog.created == []
    assert application._pending_room_request is None
    assert pending.decided.is_set() and pending.result.decision == "DENIED"


def test_open_room_request_dialog_passes_server_name_and_resolves(recording_room_dialog):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    application._open_room_request_dialog(pending)
    dialog = recording_room_dialog.created[0]
    assert application._pending_room_request is pending
    assert dialog.server_name == "Trabajo"
    assert dialog.capabilities == {"READ", "POST"}  # no snapshot yet
    temporary = RoomDecision("ALLOWED", frozenset({"READ"}), "TEMPORARY", None, None)
    dialog.on_done(temporary)
    assert pending.decided.is_set() and pending.result == temporary
    assert application._pending_room_request is None


def test_room_request_dialog_server_name_falls_back_to_id(recording_room_dialog):
    application = _room_app()
    application._config["servidores"] = []
    application._open_room_request_dialog(PendingRoomRequest(ROOM_REQUEST, 1))
    assert recording_room_dialog.created[0].server_name == "srv-1"


def test_permanent_decision_writes_config_and_returns_exposure(recording_room_dialog):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    saved = []
    application._on_config_changed = lambda config: saved.append(config) or setattr(
        application, "_config", config
    )
    original = application._config
    application._open_room_request_dialog(pending)
    recording_room_dialog.created[0].on_done(
        RoomDecision("ALLOWED", frozenset({"POST"}), "PERMANENT", None, None)
    )
    [config] = saved
    assert config is not original and original["api_local"]["salas"] == []
    [exposure] = config["api_local"]["salas"]
    assert exposure["publicar"] is True and exposure["leer"] is False
    assert pending.result == RoomDecision(
        "ALLOWED", frozenset({"POST"}), "PERMANENT", None, exposure["id"]
    )


def test_permanent_decision_refreshes_open_settings_window(recording_room_dialog):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    synced = []

    class Window:
        def set_config(self, config):
            synced.append(config)

    application._settings_window = Window()
    application._on_config_changed = lambda config: setattr(application, "_config", config)
    application._open_room_request_dialog(pending)
    recording_room_dialog.created[0].on_done(
        RoomDecision("ALLOWED", frozenset({"POST"}), "PERMANENT", None, None)
    )
    assert synced == [application._config]


def test_permanent_decision_save_error_denies_and_keeps_config(
    recording_room_dialog, caplog
):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    original = application._config

    def failing_save(config):
        application._config = config
        raise OSError("disk full")

    application._on_config_changed = failing_save
    application._open_room_request_dialog(pending)
    recording_room_dialog.created[0].on_done(
        RoomDecision("ALLOWED", frozenset({"POST"}), "PERMANENT", None, None)
    )
    assert pending.result.decision == "DENIED"
    assert application._config is original
    assert "OSError" in caplog.text and "disk full" not in caplog.text


def test_permanent_decision_without_permissions_passes_through(recording_room_dialog):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    application._on_config_changed = lambda _config: pytest.fail("config must not change")
    application._open_room_request_dialog(pending)
    empty = RoomDecision("ALLOWED", frozenset(), "PERMANENT", None, None)
    recording_room_dialog.created[0].on_done(empty)
    assert pending.result == empty


def test_room_request_timeout_returns_timeout_and_schedules_close(monkeypatch):
    scheduled = []
    monkeypatch.setattr(app_module, "APPROVAL_WAIT_S", 0)
    monkeypatch.setattr(app_module.GLib, "idle_add", lambda *args: scheduled.append(args))
    application = _room_app()
    decision = application._request_room(ROOM_REQUEST, 1)
    assert decision == RoomDecision("TIMEOUT", frozenset(), "TEMPORARY", None, None)
    callbacks = [args[0] for args in scheduled]
    assert callbacks == [
        application._open_room_request_dialog,
        application._close_abandoned_room_request,
    ]
    pending = scheduled[1][1]
    assert isinstance(pending, PendingRoomRequest) and pending.abandoned
    assert pending.request is ROOM_REQUEST


def test_room_decision_after_abandon_changes_no_config(recording_room_dialog):
    application, pending = _room_app(), PendingRoomRequest(ROOM_REQUEST, 1)
    application._on_config_changed = lambda _config: pytest.fail("config must not change")
    application._open_room_request_dialog(pending)
    assert pending.abandon() is True
    recording_room_dialog.created[0].on_done(
        RoomDecision("ALLOWED", frozenset({"POST"}), "PERMANENT", None, None)
    )
    assert not pending.decided.is_set()


def test_stop_local_api_denies_open_room_request(recording_room_dialog):
    application = _stoppable_app()
    application._config = _config_with_server()
    application._rc_snapshots = {}
    pending = PendingRoomRequest(ROOM_REQUEST, 1)
    application._open_room_request_dialog(pending)
    application._stop_local_api()
    assert len(recording_room_dialog.created[0].responses) == 1
    assert application._pending_room_request is None
    assert pending.decided.is_set() and pending.result.decision == "DENIED"


def test_start_local_api_wires_room_requests_with_its_generation(monkeypatch):
    built = {}

    class FakeRoutes:
        def __init__(self, *args, **kwargs):
            built["kwargs"] = kwargs

    class FakeServer:
        def __init__(self, path, handler):
            pass

        def start(self):
            pass

    monkeypatch.setattr(app_module, "socket_path", lambda _runtime: "/run/x.sock")
    monkeypatch.setattr(app_module, "prepare_socket_path", lambda _path: "free")
    monkeypatch.setattr(app_module, "LocalApiRoutes", FakeRoutes)
    monkeypatch.setattr(app_module, "LocalApiServer", FakeServer)
    application = _stoppable_app()
    application._api_generation = 5
    application._connections = {}
    application._api_settings = lambda: {}
    calls = []
    allowed = RoomDecision("ALLOWED", frozenset({"READ"}), "TEMPORARY", None, None)
    application._request_room = lambda request, generation: calls.append(
        (request, generation)
    ) or allowed
    application._start_local_api()
    kwargs = built["kwargs"]
    assert kwargs["request_room"](ROOM_REQUEST) is allowed
    assert calls == [(ROOM_REQUEST, 5)]
    assert kwargs["available_rooms"] == application._available_rooms
    assert isinstance(kwargs["room_request_guard"], app_module.LoginGuard)


def test_room_requests_refresh_the_session_lists():
    assert changes_sessions(_request("POST", "/v1/rooms/requests")) is True
    assert changes_sessions(_request("GET", "/v1/rooms/available")) is False
