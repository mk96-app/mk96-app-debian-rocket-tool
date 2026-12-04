import http.client
import json
import os
import socket
import stat
import sys
import threading

import pytest

from mk96_app_debian_rocket_tool import local_api_server
from mk96_app_debian_rocket_tool.local_api_routes import MAX_BODY_BYTES, ApiRequest, ApiResponse
from mk96_app_debian_rocket_tool.local_api_server import (
    LocalApiServer,
    describe_process,
    describe_program,
    prepare_socket_path,
    process_chain,
    read_cwd,
    read_proc,
    socket_path,
)

PROBLEM = "application/problem+json"
TIMEOUT_S = 5


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=TIMEOUT_S)
        self._unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


def request(path, method="GET", url="/v1", body=None, headers=None):
    conn = UnixHTTPConnection(path)
    try:
        conn.request(method, url, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.headers, response.read()  # case-insensitive
    finally:
        conn.close()


def raw_exchange(path, data):
    """Sends raw bytes and reads until the server closes the connection."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(TIMEOUT_S)
        sock.connect(path)
        sock.sendall(data)
        chunks = []
        while chunk := sock.recv(65536):
            chunks.append(chunk)
    head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
    return head.decode("latin-1"), body


class RecordingHandler:
    def __init__(self, response=None):
        self.requests = []
        self.response = response

    def __call__(self, request: ApiRequest) -> ApiResponse:
        self.requests.append(request)
        if self.response is not None:
            return self.response
        return ApiResponse(
            200, {"chain": request.process_chain}, {"content-type": "application/json"}
        )


@pytest.fixture
def start_server(tmp_path):
    servers = []

    def start(handler, path=None):
        server = LocalApiServer(str(path or tmp_path / "api.sock"), handler)
        servers.append(server)
        server.start()
        return server

    yield start
    for server in servers:
        server.stop()


def test_socket_path_is_none_without_runtime_dir_and_under_it_otherwise():
    assert socket_path(None) is None
    assert socket_path("") is None
    assert socket_path("/run/user/1000") == "/run/user/1000/mk96-rocket-tool/api.sock"


@pytest.mark.parametrize("existing_mode", [None, 0o755], ids=["new_dir", "existing_dir"])
def test_prepare_makes_socket_directory_private(tmp_path, existing_mode):
    path = socket_path(str(tmp_path))
    if existing_mode is not None:
        os.makedirs(os.path.dirname(path), mode=existing_mode)

    assert prepare_socket_path(path) == "OK"

    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700


def test_prepare_removes_stale_socket_file(tmp_path):
    path = socket_path(str(tmp_path))
    os.makedirs(os.path.dirname(path), mode=0o700)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(path)  # closed without unlinking, like after a crash

    assert prepare_socket_path(path) == "OK"

    assert not os.path.lexists(path)


def test_prepare_detects_live_server(tmp_path):
    path = socket_path(str(tmp_path))
    os.makedirs(os.path.dirname(path), mode=0o700)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as live:
        live.bind(path)
        live.listen()

        assert prepare_socket_path(path) == "IN_USE"

    assert os.path.lexists(path)


@pytest.mark.parametrize(
    ("table", "max_depth", "expected"),
    [
        ({300: ("/usr/bin/curl", 200, "curl")}, 5, ["curl"]),  # parent unreadable
        ({}, 5, []),
        ({3: ("/a", 2, "a"), 2: ("/b", 4, "b"), 4: ("/c", 5, "c"), 5: ("/d", 6, "d")}, 2, ["a", "b"]),
    ],
)
def test_process_chain_stops_at_unreadable_or_depth(table, max_depth, expected):
    start = next(iter(table), 300)

    assert process_chain(start, table.get, max_depth=max_depth) == expected


def test_process_chain_ignores_pid_1():
    assert process_chain(1, {1: ("/sbin/init", 0, "init")}.get) == []


def test_read_proc_current_process():
    executable, parent_pid, comm = read_proc(os.getpid())
    assert (executable, parent_pid) == (os.path.realpath(sys.executable), os.getppid())
    assert comm


def _fake_proc(tmp_path, pid, exe, comm, ppid=7):
    proc_dir = tmp_path / str(pid)
    proc_dir.mkdir()
    (proc_dir / "exe").symlink_to(exe)
    (proc_dir / "stat").write_text(f"{pid} (a b) S {ppid} 0\n", encoding="utf-8")
    if comm is not None:
        (proc_dir / "comm").write_text(comm + "\n", encoding="utf-8")


def test_read_cwd_from_fake_proc(tmp_path):
    _fake_proc(tmp_path, 5, "/usr/bin/curl", "curl")
    (tmp_path / "5" / "cwd").symlink_to("/home/user/project")
    assert read_cwd(5, str(tmp_path)) == "/home/user/project"


def test_read_cwd_missing_process_is_none(tmp_path):
    assert read_cwd(999999, str(tmp_path)) is None


@pytest.mark.parametrize(
    ("chain", "expected"),
    [
        (["curl", "bash", "2.1.332 (claude)", "bash"], "Claude Code"),
        (["python3.10", "bash", "code"], "VS Code"),
        (["bash", "mytool", "bash"], "mytool"),
        (["bash"], "desconocido"),
        ([], "desconocido"),
    ],
)
def test_describe_program(chain, expected):
    assert describe_program(chain) == expected


def test_deleted_exe_suffix_is_dropped_and_comm_still_matches(tmp_path):
    _fake_proc(tmp_path, 5, "/opt/claude/2.1.332 (deleted)", "claude")
    exe, _, comm = read_proc(5, str(tmp_path))
    chain = [describe_process(exe, comm)]
    assert chain == ["2.1.332 (claude)"]
    assert describe_program(chain) == "Claude Code"
    assert describe_program(["2.1.332 (deleted) (claude)"]) == "Claude Code"


@pytest.mark.parametrize(
    ("chain", "expected"),
    [
        (["x (code)"], "VS Code"),
        (["mytool", "bash", "claude"], "Claude Code"),
    ],
)
def test_describe_program_comm_only_and_not_first(chain, expected):
    assert describe_program(chain) == expected


def test_read_proc_reads_comm_from_proc_root(tmp_path):
    _fake_proc(tmp_path, 5, "/opt/claude/2.1.332", "claude")

    assert read_proc(5, proc_root=str(tmp_path)) == ("/opt/claude/2.1.332", 7, "claude")


def test_read_proc_missing_comm_is_none(tmp_path):
    _fake_proc(tmp_path, 5, "/usr/bin/curl", None)

    assert read_proc(5, proc_root=str(tmp_path)) == ("/usr/bin/curl", 7, None)


def test_process_chain_shows_comm_when_it_differs_from_executable_name():
    table = {
        300: ("/opt/claude/2.1.332", 200, "claude"),
        200: ("/usr/bin/bash", 100, "bash"),
        100: ("/usr/bin/a-very-long-binary-name", 1, "a-very-long-bin"),  # comm cut at 15
    }

    assert process_chain(300, table.get) == ["2.1.332 (claude)", "bash", "a-very-long-binary-name"]


def test_process_chain_tolerates_missing_comm():
    assert process_chain(3, {3: ("/opt/x/1.0", 1, None)}.get) == ["1.0"]


def test_read_proc_missing_pid_none():
    assert read_proc(2**22 + 1) is None  # above the kernel's pid_max ceiling


def test_server_round_trip_and_permissions(start_server, tmp_path):
    path = str(tmp_path / "api.sock")
    server = start_server(RecordingHandler())

    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    status, headers, body = request(path)

    assert status == 200
    assert headers["Content-Length"] == str(len(body))
    assert headers["Connection"] == "close"
    assert json.loads(body)["chain"][0].startswith(
        os.path.basename(os.path.realpath(sys.executable))
    )
    server.stop()
    assert not os.path.lexists(path)


def test_server_passes_request_fields(start_server, tmp_path):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler()
    start_server(handler)

    request(path, "POST", "/v1/sessions?x=1", body=b'{"a": 1}', headers={"X-Thing": "v"})

    [received] = handler.requests
    assert (received.method, received.path, received.body) == (
        "POST",
        "/v1/sessions?x=1",
        b'{"a": 1}',
    )
    assert received.headers["x-thing"] == "v"
    assert received.peer_pid == os.getpid()  # the client runs in this process
    assert received.process_cwd == os.getcwd()


def test_server_serializes_utf8_and_empty_body(start_server, tmp_path):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler(ApiResponse(201, {"text": "🤖 ñ"}, {"content-type": "x/y"}))
    start_server(handler)

    status, headers, body = request(path)
    assert (status, headers["Content-Type"], json.loads(body.decode("utf-8"))) == (
        201,
        "x/y",
        {"text": "🤖 ñ"},
    )

    handler.response = ApiResponse(204, None, {})
    status, headers, body = request(path)
    assert (status, headers["Content-Length"], body) == (204, "0", b"")


@pytest.mark.parametrize("expect", ["", "Expect: 100-continue\r\n"])  # curl sends Expect
def test_server_rejects_oversized_body_413(start_server, tmp_path, expect):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler()
    start_server(handler)

    head, body = raw_exchange(
        path,
        f"POST /v1/sessions HTTP/1.1\r\nHost: x\r\n{expect}"
        f"Content-Length: {MAX_BODY_BYTES + 1}\r\n\r\n".encode(),
    )

    assert head.startswith("HTTP/1.1 413 ")
    assert f"content-type: {PROBLEM}" in head.lower()
    assert json.loads(body)["status"] == 413
    assert handler.requests == []


def test_server_accepts_body_at_limit(start_server, tmp_path):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler()
    start_server(handler)

    status, _, _ = request(path, "POST", "/v1/sessions", body=b"x" * MAX_BODY_BYTES)

    assert status == 200
    assert len(handler.requests[0].body) == MAX_BODY_BYTES


@pytest.mark.parametrize("length", ["abc", "-1", "5_0", "+5"])
def test_server_rejects_invalid_content_length_400(start_server, tmp_path, length):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler()
    start_server(handler)

    head, body = raw_exchange(
        path, f"POST /v1 HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode()
    )

    assert head.startswith("HTTP/1.1 400 ")
    assert json.loads(body)["status"] == 400
    assert handler.requests == []


def test_server_rejects_foreign_uid_403(start_server, tmp_path, monkeypatch):
    path = str(tmp_path / "api.sock")
    handler = RecordingHandler()
    monkeypatch.setattr(
        local_api_server, "peer_credentials", lambda sock: (os.getpid(), os.getuid() + 1)
    )
    start_server(handler)

    status, headers, body = request(path)

    assert status == 403
    assert headers["Content-Type"] == PROBLEM
    assert headers["Connection"] == "close"
    assert json.loads(body)["status"] == 403
    assert handler.requests == []


def test_server_handler_error_becomes_500(start_server, tmp_path):
    path = str(tmp_path / "api.sock")

    def failing(request):
        raise RuntimeError("boom")

    start_server(failing)

    status, headers, body = request(path)

    assert (status, headers["Content-Type"], json.loads(body)["status"]) == (500, PROBLEM, 500)


def test_server_stop_is_idempotent_safe_without_start_and_ends_thread(start_server, tmp_path):
    unstarted = LocalApiServer(str(tmp_path / "unstarted.sock"), RecordingHandler())
    unstarted.stop()
    unstarted.stop()

    server = start_server(RecordingHandler())
    before = {t.name for t in threading.enumerate()}

    server.stop()
    server.stop()

    assert not os.path.lexists(tmp_path / "api.sock")
    assert "local-api-server" in before
    assert "local-api-server" not in {t.name for t in threading.enumerate()}


def test_server_stop_keeps_file_it_did_not_create(start_server, tmp_path):
    path = tmp_path / "api.sock"
    server = start_server(RecordingHandler())
    path.unlink()
    path.write_text("someone else's file")

    server.stop()

    assert path.read_text() == "someone else's file"
