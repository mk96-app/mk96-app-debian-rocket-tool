"""Unix socket server of the local API: HTTP/1.1 over a private socket.

Thin I/O layer: checks the peer, parses the request and hands it to the injected handler
(`LocalApiRoutes.handle`). The handler runs on the server's worker threads, so it must not
touch GTK. Headers and bodies are never logged (they may carry tokens or messages).
"""

import json
import logging
import os
import socket
import socketserver
import stat
import struct
import sys
import threading
import time
import traceback
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from mk96_app_debian_rocket_tool.local_api_routes import (
    MAX_BODY_BYTES,
    PROBLEM_TYPE,
    ApiRequest,
    ApiResponse,
)

logger = logging.getLogger(__name__)

SOCKET_DIR_NAME = "mk96-rocket-tool"
SOCKET_FILE_NAME = "api.sock"
SOCKET_DIR_MODE = 0o700
SOCKET_FILE_MODE = 0o600
PREPARE_OK = "OK"
PREPARE_IN_USE = "IN_USE"
LIVE_CHECK_TIMEOUT_S = 1.0
CONNECTION_TIMEOUT_S = 30.0  # per socket read/write, so an idle client cannot hold a thread
STOP_JOIN_TIMEOUT_S = 5.0
PROCESS_CHAIN_MAX_DEPTH = 5
INIT_PID = 1
PEERCRED_FORMAT = "3i"  # struct ucred: pid, uid, gid
SERVER_THREAD_NAME = "local-api-server"

ReadProcFn = Callable[[int], tuple[str, int, str | None] | None]
HandlerFn = Callable[[ApiRequest], ApiResponse]


def socket_path(runtime_dir: str | None) -> str | None:
    """Socket path under `XDG_RUNTIME_DIR`; None when it is unset (no fallback)."""
    if not runtime_dir:
        return None
    return os.path.join(runtime_dir, SOCKET_DIR_NAME, SOCKET_FILE_NAME)


def prepare_socket_path(path: str) -> str:
    """Create the private directory and clear a stale socket file.

    Returns PREPARE_OK when the path is free, PREPARE_IN_USE when a live server answered.
    """
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=SOCKET_DIR_MODE, exist_ok=True)
    os.chmod(directory, SOCKET_DIR_MODE)  # makedirs does not change an existing directory
    if not os.path.lexists(path):
        return PREPARE_OK
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(LIVE_CHECK_TIMEOUT_S)
        try:
            probe.connect(path)
        except ConnectionRefusedError:
            logger.info("Removing stale local API socket file")
            os.unlink(path)
            return PREPARE_OK
    return PREPARE_IN_USE


DELETED_SUFFIX = " (deleted)"  # readlink on /proc/<pid>/exe after the binary was replaced
COMM_MAX_LEN = 15  # the kernel truncates /proc/<pid>/comm to 15 characters


def read_proc(pid: int, proc_root: str = "/proc") -> tuple[str, int, str | None] | None:
    """(executable path, parent pid, comm) of `pid` from /proc; None if it cannot be read.

    `comm` is the process name the kernel reports (None when unreadable)."""
    try:
        executable = os.readlink(f"{proc_root}/{pid}/exe")
        with open(f"{proc_root}/{pid}/stat", encoding="utf-8") as stat_file:
            stat_line = stat_file.read()
    except OSError:
        return None
    try:
        with open(f"{proc_root}/{pid}/comm", encoding="utf-8") as comm_file:
            comm = comm_file.read().strip() or None
    except OSError:
        comm = None
    # The command name (field 2) is in parentheses and may contain spaces or ')'.
    fields_after_name = stat_line.rpartition(")")[2].split()
    parent_pid = int(fields_after_name[1])
    return executable, parent_pid, comm


def describe_process(executable: str, comm: str | None) -> str:
    """Executable basename, followed by ` (comm)` when comm names it differently.

    Some programs (Claude Code) have a binary named after their version, so the
    basename alone would read like `2.1.332`."""
    name = os.path.basename(executable).removesuffix(DELETED_SUFFIX)
    if comm and comm not in (name, name[:COMM_MAX_LEN]):
        return f"{name} ({comm})"
    return name


def process_chain(
    pid: int, read_proc: ReadProcFn, max_depth: int = PROCESS_CHAIN_MAX_DEPTH
) -> list[str]:
    """Process descriptions from `pid` up its parents, stopping at pid 1 or an unreadable one."""
    chain: list[str] = []
    while pid > INIT_PID and len(chain) < max_depth:
        entry = read_proc(pid)
        if entry is None:
            break
        executable, pid, comm = entry
        chain.append(describe_process(executable, comm))
    return chain


KNOWN_PROGRAMS = {
    "claude": "Claude Code",
    "code": "VS Code",
    "codex": "Codex",
    "cursor": "Cursor",
}
SHELLS = frozenset({"bash", "sh", "zsh", "fish", "dash"})
UNKNOWN_PROGRAM = "desconocido"


def read_cwd(pid: int, proc_root: str = "/proc") -> str | None:
    """Working folder of `pid`; None if the process is gone or it cannot be read."""
    try:
        return os.readlink(f"{proc_root}/{pid}/cwd")
    except OSError:
        return None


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


def peer_credentials(sock: socket.socket) -> tuple[int, int]:
    """(pid, uid) of the process at the other end of a Unix socket (SO_PEERCRED)."""
    raw = sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(PEERCRED_FORMAT)
    )
    pid, uid, _gid = struct.unpack(PEERCRED_FORMAT, raw)
    return pid, uid


def _problem_body(status: int, detail: str) -> dict:
    return {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
    }


class _ThreadingUnixHttpServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    # Do not wait for requests on close: one may be blocked on the 60 s approval popup.
    block_on_close = False

    def __init__(self, path: str, handle: HandlerFn) -> None:
        self.api_handle = handle
        super().__init__(path, _RequestHandler)

    def handle_error(self, request: object, client_address: object) -> None:
        """Connection-level failures (timeouts, resets) go to the log instead of stderr."""
        error = sys.exc_info()[1]
        logger.warning("Local API connection failed: %s", type(error).__name__)


class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mk96-rocket-tool"
    timeout = CONNECTION_TIMEOUT_S
    server: _ThreadingUnixHttpServer

    def setup(self) -> None:
        super().setup()
        self._peer_pid, self._peer_uid = peer_credentials(self.connection)
        self._started = time.monotonic()

    def version_string(self) -> str:
        return self.server_version

    def address_string(self) -> str:
        # Unix peers have no address; the stdlib default would index an empty string.
        return f"pid {self._peer_pid}"

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def handle_expect_100(self) -> bool:
        # Refuse before the client sends the body (curl asks first for large bodies).
        if self._refuse_early() is not None:
            return False
        return super().handle_expect_100()

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Stdlib parse errors (400, 414, 431, 501...) as problem+json instead of HTML."""
        self._send_response(self._problem(code, message or explain or ""))

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Replaced by `_log_done`, which drops the query string."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (stdlib name)
        logger.debug("Local API connection: " + format, *args)

    def _dispatch(self) -> None:
        if self._refuse_early() is not None:
            return
        body = self.rfile.read(self._content_length)
        request = ApiRequest(
            method=self.command,
            path=self.path,
            headers={name.lower(): value for name, value in self.headers.items()},
            body=body,
            process_chain=process_chain(self._peer_pid, read_proc),
            peer_pid=self._peer_pid,
            process_cwd=read_cwd(self._peer_pid),
        )
        try:
            response = self.server.api_handle(request)
        except Exception as exc:
            # Type and frames only: the message could carry a token or a message body.
            logger.error(
                "Local API handler failed for %s %s with %s\n%s",
                self.command,
                self._path_only(),
                type(exc).__name__,
                "".join(traceback.format_tb(exc.__traceback__)),
            )
            response = self._problem(500, "Unexpected error in the app.")
        self._send_response(response)

    def _refuse_early(self) -> ApiResponse | None:
        """Checks the peer uid and Content-Length; sends the refusal (if any) and returns it."""
        refusal = self._refusal()
        if refusal is not None:
            self._send_response(refusal)
        return refusal

    def _refusal(self) -> ApiResponse | None:
        if self._peer_uid != os.getuid():
            logger.warning("Local API refused a connection from uid %s", self._peer_uid)
            return self._problem(403, "Only the user running the app may use this socket.")
        raw_length = self.headers.get("Content-Length", "0").strip()
        if not (raw_length.isascii() and raw_length.isdigit()):
            return self._problem(400, "Invalid Content-Length header.")
        self._content_length = int(raw_length)
        if self._content_length > MAX_BODY_BYTES:
            return self._problem(413, f"The body exceeds {MAX_BODY_BYTES} bytes.")
        return None

    @staticmethod
    def _problem(status: int, detail: str) -> ApiResponse:
        return ApiResponse(status, _problem_body(status, detail), {"content-type": PROBLEM_TYPE})

    def _send_response(self, response: ApiResponse) -> None:
        payload = b""
        if response.body is not None:
            payload = json.dumps(response.body, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        self.send_response(response.status)
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self._log_done(response.status)

    def _path_only(self) -> str:
        # `path` is unset when the request line itself could not be parsed.
        raw_path = getattr(self, "path", "")
        return urlsplit(raw_path).path if raw_path else "-"

    def _log_done(self, status: int) -> None:
        elapsed_ms = (time.monotonic() - self._started) * 1000
        logger.debug(
            "Local API %s %s -> %s in %.0f ms",
            getattr(self, "command", None) or "-",
            self._path_only(),
            int(status),
            elapsed_ms,
        )


class LocalApiServer:
    """Serves the local API on a Unix socket from a daemon thread."""

    def __init__(self, path: str, handle: HandlerFn) -> None:
        self._path = path
        self._handle = handle
        self._server: _ThreadingUnixHttpServer | None = None
        self._thread: threading.Thread | None = None
        self._socket_id: tuple[int, int] | None = None  # (st_dev, st_ino) of our socket file

    def start(self) -> None:
        """Bind the socket (chmod 0600 right after) and serve. Call `prepare_socket_path` first."""
        if self._server is not None:
            raise RuntimeError("Local API server already started")
        # No umask change (it is process-wide): the 0700 directory protects the socket
        # until the chmod below.
        server = _ThreadingUnixHttpServer(self._path, self._handle)
        try:
            os.chmod(self._path, SOCKET_FILE_MODE)
            file_stat = os.lstat(self._path)
        except OSError:
            server.server_close()
            os.unlink(self._path)
            raise
        self._socket_id = (file_stat.st_dev, file_stat.st_ino)
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, name=SERVER_THREAD_NAME, daemon=True
        )
        self._thread.start()
        logger.info("Local API listening on its Unix socket")

    def stop(self) -> None:
        """Stop serving and delete the socket file. Safe to call repeatedly or before start."""
        server, thread = self._server, self._thread
        self._server, self._thread = None, None
        if server is None:
            return
        server.shutdown()
        if thread is not None:
            thread.join(STOP_JOIN_TIMEOUT_S)
        server.server_close()
        self._unlink_own_socket()
        logger.info("Local API stopped")

    def _unlink_own_socket(self) -> None:
        socket_id, self._socket_id = self._socket_id, None
        try:
            file_stat = os.lstat(self._path)
        except FileNotFoundError:
            return
        is_ours = stat.S_ISSOCK(file_stat.st_mode) and (
            (file_stat.st_dev, file_stat.st_ino) == socket_id
        )
        if not is_ours:
            logger.warning("Local API socket path was replaced; leaving it in place")
            return
        os.unlink(self._path)
