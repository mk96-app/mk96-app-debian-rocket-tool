"""Punto de entrada: carga config/credenciales, arranca la bandeja y gestiona las
conexiones a Rocket.Chat (puede haber varios servidores conectados a la vez, cada uno con
su propio polling), conectando el motor de reglas con el sonido y las notificaciones.
También arranca el planificador de avisos de reuniones, independiente de la conexión a
Rocket.Chat. Si está activada, sirve además la API local (socket Unix) y pide con un
diálogo la aprobación de cada sesión, de cada petición de permisos en una sala y la
confirmación de cada limpieza de sala.

Las peticiones de red nunca se hacen en el hilo de GTK: el polling usa su propio hilo
(ver poller.py) y el resto de acciones pasan por async_utils.run_in_thread."""

import copy
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from mk96_app_debian_rocket_tool import config as config_module
from mk96_app_debian_rocket_tool import gtk_helpers, secret_store
from mk96_app_debian_rocket_tool import skill_installer
from mk96_app_debian_rocket_tool import meetings as meetings_module
from mk96_app_debian_rocket_tool.api_approval_dialog import (
    DECISION_TIMEOUT,
    ApprovalDialog,
)
from mk96_app_debian_rocket_tool.async_utils import run_in_thread
from mk96_app_debian_rocket_tool.chat_window import ChatWindow
from mk96_app_debian_rocket_tool.clean_confirm_dialog import (
    DECISION_DENIED as CLEAN_DENIED,
    DECISION_TIMEOUT as CLEAN_TIMEOUT,
    CleanConfirmDialog,
)
from mk96_app_debian_rocket_tool.gtk_helpers import (
    copy_secret_to_clipboard,
    notify_error,
    notify_message,
)
from mk96_app_debian_rocket_tool.local_api_routes import (
    DECISION_ALLOWED,
    DECISION_DENIED,
    MODE_PERMANENT,
    MODE_TEMPORARY,
    REQUESTS_PATH,
    ApiRequest,
    ApiResponse,
    ApprovalRequest,
    AvailableRoom,
    CleanRequest,
    HistoryPage,
    LocalApiRoutes,
    RoomDecision,
    RoomRequest,
    RoomUnavailable,
)
from mk96_app_debian_rocket_tool.local_api_server import (
    PREPARE_IN_USE,
    LocalApiServer,
    prepare_socket_path,
    socket_path,
)
from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    MANUAL_PROGRAM,
    PERMISSION_CONFIG_KEYS,
    PERMISSIONS,
    IdempotencyStore,
    LoginGuard,
    PostRateLimiter,
    Session,
    SessionOptions,
    SessionStore,
    TemporaryGrant,
    available_permissions,
    utc_now,
)
from mk96_app_debian_rocket_tool.local_api_window import describe_session, describe_session_short
from mk96_app_debian_rocket_tool.manual_session_dialog import NewSessionDialog
from mk96_app_debian_rocket_tool.meeting_scheduler import MeetingScheduler
from mk96_app_debian_rocket_tool.notifier import notify_meeting_reminder, notify_special_message
from mk96_app_debian_rocket_tool.poller import Poller
from mk96_app_debian_rocket_tool.quiet_hours import (
    has_manual_silence,
    is_quiet,
    quiet_status_text,
    silence_until,
)
from mk96_app_debian_rocket_tool.rc_capabilities import (
    ServerSnapshot,
    exposure_capabilities,
    fetch_server_snapshot,
)
from mk96_app_debian_rocket_tool.rest_client import (
    PRESENCE_STATUSES,
    AuthError,
    RestApiError,
    RestClient,
    is_insecure_url,
    parse_api_messages,
)
from mk96_app_debian_rocket_tool.room_request_dialog import RoomRequestDialog
from mk96_app_debian_rocket_tool.rules import match_rule, rooms_to_mark_read
from mk96_app_debian_rocket_tool.session_manage_dialog import (
    ManageActions,
    SessionManageDialog,
    TemporaryTarget,
)
from mk96_app_debian_rocket_tool.settings_window import SettingsWindow
from mk96_app_debian_rocket_tool.skill_dialog import SkillDialog
from mk96_app_debian_rocket_tool.sound_manager import (
    USER_SOUNDS_DIR,
    SoundPlaybackError,
    play_sound,
)
from mk96_app_debian_rocket_tool.tray import Tray, build_status_lines

log = logging.getLogger(__name__)

# A bit longer than the dialog's own 60 s auto-deny, so the dialog normally decides.
APPROVAL_WAIT_S = 65
# Same margin over the clean popup's own 60 s auto-cancel.
CLEAN_WAIT_S = 65
SESSIONS_PATH = "/v1/sessions"
SESSION_WRITE_METHODS = ("POST", "DELETE")
API_STATUS_NO_RUNTIME_DIR = "No se puede iniciar: falta XDG_RUNTIME_DIR."
API_STATUS_NOT_RUNNING = "La API local no está en marcha."
API_STATUS_IN_USE = "No se puede iniciar: otra instancia de la aplicación ya usa el socket."
API_STATUS_SOCKET_ERROR = "No se puede iniciar el socket: {}"
# How often what the Rocket.Chat user may do (roles, permissions, settings) is re-read.
CAPABILITIES_REFRESH_S = 15 * 60
# How often the installed AI skill is compared with the one shipped (also at startup).
SKILL_CHECK_S = 24 * 60 * 60


def _get_clipboard() -> Gtk.Clipboard:
    return Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)


def changes_sessions(request: ApiRequest) -> bool:
    """True for requests that may create or end a session (login and logout) or change
    its temporary grants (room requests), after which the session lists in the tray and
    the settings tab must be refreshed."""
    path = urlsplit(request.path).path
    if request.method == "POST" and path == REQUESTS_PATH:
        return True
    is_sessions_path = path == SESSIONS_PATH or path.startswith(SESSIONS_PATH + "/")
    return request.method in SESSION_WRITE_METHODS and is_sessions_path


def apply_permanent(config: dict, request: RoomRequest, permissions: frozenset[str]) -> str:
    """Permanent answer to a room request, on `config` (changed in place, not saved):
    exposes the room if it was not yet and switches ON the flags of `permissions` (never
    off any other). Returns the exposure id."""
    exposure = config_module.add_exposure(
        config,
        request.servidor_id,
        {"room_id": request.room_id, "tipo": request.room_type, "nombre": request.room_name},
    )
    flags = {PERMISSION_CONFIG_KEYS[p]: True for p in PERMISSIONS if p in permissions}
    config_module.set_exposure_permissions(config, exposure["id"], flags)
    return exposure["id"]


class ConnectionRoomService:
    """`RoomService` of the local API backed by the app's Rocket.Chat connections.

    Runs on request threads: `get_connection(servidor_id)` returns the connection dict
    ({"rest_client", "connected", ...}) or None. A missing or disconnected server, or
    rejected credentials, raise `RoomUnavailable`; other `RestApiError`s propagate."""

    def __init__(self, get_connection: Callable[[str], dict | None]) -> None:
        self._get_connection = get_connection

    def _client(self, exposure: dict) -> RestClient:
        connection = self._get_connection(exposure["servidor_id"])
        if connection is None or not connection["connected"]:
            raise RoomUnavailable(f"server {exposure['servidor_id']} is not connected")
        return connection["rest_client"]

    def history(
        self, exposure: dict, count: int, latest: str | None, oldest: str | None = None
    ) -> HistoryPage:
        client = self._client(exposure)
        try:
            raw = client.history_before(
                exposure["room_id"], exposure["room_type"], count, latest, oldest
            )
        except AuthError as err:
            raise RoomUnavailable("Rocket.Chat rejected the credentials") from err
        # The cursor comes from the raw page, before system messages are dropped. Rocket.Chat
        # caps `count` (Max Record Amount), so a short page does not mean the end: only an
        # empty page does.
        next_latest = raw[-1]["ts"] if raw else None
        return HistoryPage(items=parse_api_messages(raw), next_latest=next_latest)

    def post(self, exposure: dict, text: str, thread_id: str | None = None) -> dict:
        client = self._client(exposure)
        try:
            return client.send_message(exposure["room_id"], text, thread_id)
        except AuthError as err:
            raise RoomUnavailable("Rocket.Chat rejected the credentials") from err

    def edit(self, exposure: dict, message_id: str, text: str) -> dict:
        client = self._client(exposure)
        try:
            return client.update_message(exposure["room_id"], message_id, text)
        except AuthError as err:
            raise RoomUnavailable("Rocket.Chat rejected the credentials") from err

    def delete(self, exposure: dict, message_id: str) -> None:
        client = self._client(exposure)
        try:
            client.delete_message(exposure["room_id"], message_id)
        except AuthError as err:
            raise RoomUnavailable("Rocket.Chat rejected the credentials") from err

    def clean(self, exposure: dict, oldest: str, latest: str, exclude_pinned: bool) -> None:
        client = self._client(exposure)
        try:
            client.clean_history(exposure["room_id"], oldest, latest, exclude_pinned)
        except AuthError as err:
            raise RoomUnavailable("Rocket.Chat rejected the credentials") from err


@dataclass
class PendingApproval:
    """One login waiting for the owner, shared by the request thread that waits and the
    main thread that shows the dialog. The first of `resolve` (a decision) and `abandon`
    (the waiter gave up) wins; a decision after giving up grants nothing.

    `generation` is the API run the request belongs to: a dialog queued before the API
    was stopped must not open afterwards."""

    request: ApprovalRequest
    generation: int
    api_settings: dict  # `api_local` snapshot (deep copy) taken on the request thread
    lock: threading.Lock = field(default_factory=threading.Lock)
    decided: threading.Event = field(default_factory=threading.Event)
    result: tuple[str, dict[str, Grant], SessionOptions | None] = (DECISION_TIMEOUT, {}, None)
    abandoned: bool = False
    dialog: ApprovalDialog | None = None  # main thread only
    dialog_done: bool = False  # main thread only: the dialog already called on_done

    def resolve(
        self,
        decision: str,
        grants: dict[str, Grant],
        options: SessionOptions | None = None,
    ) -> None:
        with self.lock:
            if self.abandoned or self.decided.is_set():
                return
            self.result = (decision, grants, options)
            self.decided.set()

    def abandon(self) -> bool:
        """Gives up waiting; False when a decision had already arrived."""
        with self.lock:
            if self.decided.is_set():
                return False
            self.abandoned = True
            return True


# What a room request gets when the owner gave no answer / it was refused without a popup.
ROOM_TIMEOUT = RoomDecision(DECISION_TIMEOUT, frozenset(), MODE_TEMPORARY, None, None)
ROOM_DENIED = RoomDecision(DECISION_DENIED, frozenset(), MODE_TEMPORARY, None, None)


@dataclass
class PendingRoomRequest:
    """One room request waiting for the owner, shared like `PendingApproval` by the
    request thread that waits and the main thread that shows the popup. The first of
    `resolve` and `abandon` wins; a decision after giving up grants nothing."""

    request: RoomRequest
    generation: int  # API run of the request; a stopped run never opens the popup
    lock: threading.Lock = field(default_factory=threading.Lock)
    decided: threading.Event = field(default_factory=threading.Event)
    result: RoomDecision = ROOM_TIMEOUT
    abandoned: bool = False
    dialog: RoomRequestDialog | None = None  # main thread only
    dialog_done: bool = False  # main thread only: the popup already called on_done

    def resolve(self, decision: RoomDecision) -> None:
        with self.lock:
            if self.abandoned or self.decided.is_set():
                return
            self.result = decision
            self.decided.set()

    def abandon(self) -> bool:
        """Gives up waiting; False when a decision had already arrived."""
        with self.lock:
            if self.decided.is_set():
                return False
            self.abandoned = True
            return True


@dataclass
class PendingClean:
    """One clean waiting for the owner's confirmation, shared like `PendingApproval` by
    the request thread that waits and the main thread that shows the popup. The first of
    `resolve` and `abandon` wins, so a confirmation after giving up deletes nothing."""

    request: CleanRequest
    generation: int  # API run of the request; a stopped run never opens the popup
    lock: threading.Lock = field(default_factory=threading.Lock)
    decided: threading.Event = field(default_factory=threading.Event)
    result: str = CLEAN_TIMEOUT
    abandoned: bool = False
    dialog: CleanConfirmDialog | None = None  # main thread only
    dialog_done: bool = False  # main thread only: the popup already called on_done

    def resolve(self, decision: str) -> None:
        with self.lock:
            if self.abandoned or self.decided.is_set():
                return
            self.result = decision
            self.decided.set()

    def abandon(self) -> bool:
        """Gives up waiting; False when a decision had already arrived."""
        with self.lock:
            if self.decided.is_set():
                return False
            self.abandoned = True
            return True


class Application:
    def __init__(self):
        self._config = config_module.load_config()
        # servidor_id -> {"rest_client", "poller", "connected"}
        self._connections = {}
        # rid -> (servidor_id, room_type): de qué servidor es cada sala que ha avisado
        self._room_origin = {}
        self._settings_window = None
        self._chat_windows = {}

        # Local API. Request threads only read the `api_local` snapshot (under the lock),
        # the session store and `_connections`; they never touch GTK or `_config`.
        self._api_lock = threading.Lock()
        self._api_snapshot = config_module.api_snapshot(self._config["api_local"])
        self._api_enabled = False  # last seen value of api_local.activa
        self._api_server: LocalApiServer | None = None
        # Fresh store per start, so a login approved while stopping cannot survive.
        self._api_sessions: SessionStore | None = None
        self._new_session_dialog: NewSessionDialog | None = None
        self._manage_dialogs: dict[str, SessionManageDialog] = {}  # by session id
        self._skill_dialog: SkillDialog | None = None  # "Skill de IA" while it is open
        self._api_status: str | None = None  # error shown in the tab, None when fine
        self._api_rows: list[tuple[str, tuple[str, str]]] = []
        self._pending_approval: PendingApproval | None = None
        self._pending_room_request: PendingRoomRequest | None = None  # room popup on screen
        self._pending_clean: PendingClean | None = None  # clean popup on screen
        # Bumped on every stop, so approvals queued by a stopped run are refused.
        self._api_generation = 0
        # What the Rocket.Chat user may do, per server. Request threads only read it:
        # the main thread never mutates the dict, it assigns a new one (see
        # _refresh_capabilities), so a reader always sees one complete snapshot.
        self._rc_snapshots: dict[str, ServerSnapshot] = {}
        self._rc_fetching: set[str] = set()  # main thread only: fetches in flight
        GLib.timeout_add_seconds(CAPABILITIES_REFRESH_S, self._on_capabilities_timer)

        self._tray = Tray(
            self._open_settings,
            self._open_chat,
            gtk_helpers.open_url,
            self._ask_mark_read,
            self._set_presence,
            self._open_sounds_folder,
            self._set_quiet,
        )
        if self._config["api_local"]["activa"]:
            self._api_enabled = True
            self._start_local_api()

        self._meeting_scheduler = MeetingScheduler(
            lambda: self._config["reuniones"], self._on_meeting_due, self._on_scheduler_tick
        )
        self._meeting_scheduler.start()
        self._on_scheduler_tick()
        self._refresh_skill_item()
        GLib.timeout_add_seconds(SKILL_CHECK_S, self._on_skill_check_timer)

        active_servers = config_module.get_active_servers(self._config)
        for server in active_servers:
            self._connect(server["id"])
        if not active_servers:
            self._open_settings()

    # -- Conexión ------------------------------------------------------------------

    def _server_name(self, servidor_id: str) -> str:
        server = next((s for s in self._config["servidores"] if s["id"] == servidor_id), None)
        return server["nombre"] if server else servidor_id

    def _connect(self, servidor_id: str) -> None:
        server_config = next(
            (s for s in self._config["servidores"] if s["id"] == servidor_id), None
        )
        if server_config is None:
            return
        try:
            credentials = secret_store.load_server_credentials(servidor_id)
        except secret_store.SecretStoreUnavailable as exc:
            notify_error("Secret Service no disponible", str(exc))
            return
        if credentials is None:
            notify_error("Falta la credencial", "Este servidor no tiene credenciales guardadas.")
            return

        previous = self._connections.pop(servidor_id, None)
        if previous is not None:
            previous["poller"].stop()

        if is_insecure_url(credentials["server_url"]):
            notify_message(
                "Conexión sin cifrar",
                f"{server_config['nombre']} usa http://: el token viajaría en claro. "
                "Usa https:// si el servidor lo permite.",
                icon="dialog-warning",
            )

        config_module.set_server_active(self._config, servidor_id, True)
        config_module.save_config(self._config)

        rest_client = RestClient(
            credentials["server_url"], credentials["user_id"], credentials["token"]
        )
        poller = Poller(
            rest_client,
            server_config.get("poll_interval_s", 30),
            lambda: config_module.rules_for_server(self._config, servidor_id),
            lambda event: self._on_event(servidor_id, event),
            lambda connected: self._on_connection_status_changed(servidor_id, connected),
            self._tray.remove_recent_notification,
            lambda: self._on_auth_error(servidor_id),
        )
        self._connections[servidor_id] = {
            "rest_client": rest_client,
            "poller": poller,
            "connected": True,
            "username": None,
            "error": None,
        }
        poller.start()
        self._refresh_known_rooms(servidor_id)
        self._set_server_status(servidor_id, "conectado")
        self._update_tray_connection()
        self._refresh_tray_rules()

    def _disconnect(self, servidor_id: str) -> None:
        connection = self._connections.pop(servidor_id, None)
        if connection is not None:
            connection["poller"].stop()
        config_module.set_server_active(self._config, servidor_id, False)
        config_module.save_config(self._config)
        self._set_server_status(servidor_id, "desconectado")
        self._update_tray_connection()
        self._refresh_tray_rules()

    def _delete_server(self, servidor_id: str) -> None:
        try:
            secret_store.clear_server_credentials(servidor_id)
        except secret_store.SecretStoreUnavailable as exc:
            notify_error("No se pudo borrar la credencial", str(exc))

    def _on_connection_status_changed(self, servidor_id: str, connected: bool) -> None:
        connection = self._connections.get(servidor_id)
        if connection is None:
            return
        poller = connection["poller"]
        connection["connected"] = connected
        connection["username"] = poller.username if connected else None
        connection["error"] = None if connected else poller.last_error
        self._set_server_status(
            servidor_id,
            "conectado" if connected else "error",
            connection["username"] if connected else connection["error"],
        )
        self._update_tray_connection()
        if connected:
            self._refresh_capabilities(servidor_id)
        if not connected:
            notify_error(
                f"Sin conexión con {self._server_name(servidor_id)}",
                "Se reintentará automáticamente.",
            )

    def _on_auth_error(self, servidor_id: str) -> None:
        connection = self._connections.get(servidor_id)
        error = connection["poller"].last_error if connection is not None else None
        if connection is not None:
            connection["connected"] = False
            connection["username"] = None
            connection["error"] = error
        self._set_server_status(servidor_id, "error", error)
        self._update_tray_connection()
        notify_error(
            f"Token no válido en {self._server_name(servidor_id)}",
            "El servidor rechazó las credenciales (puede que el token se haya revocado). "
            "Actualízalas en Configuración y pulsa Conectar.",
        )

    def _update_tray_connection(self) -> None:
        lines = build_status_lines(
            [
                {"nombre": self._server_name(servidor_id), **{k: c[k] for k in ("connected", "username", "error")}}
                for servidor_id, c in self._connections.items()
            ]
        )
        self._tray.set_connection_status(
            any(c["connected"] for c in self._connections.values()), lines
        )

    def _set_server_status(self, servidor_id: str, status: str, detail: str | None = None) -> None:
        if self._settings_window is not None:
            self._settings_window.set_server_status(servidor_id, status, detail)

    def _refresh_tray_rules(self) -> None:
        varios = len(self._connections) > 1
        reglas = []
        for servidor_id in self._connections:
            for rule in config_module.rules_for_server(self._config, servidor_id):
                if varios:
                    etiqueta = rule["etiqueta"] or rule.get("room_id") or "Mención"
                    rule = {**rule, "etiqueta": f"{self._server_name(servidor_id)} · {etiqueta}"}
                reglas.append(rule)
        self._tray.set_rules(reglas, self._on_toggle_rule)

    def _on_toggle_rule(self, rule_id: str, activa: bool) -> None:
        for rule in self._config["reglas"]:
            if rule["id"] == rule_id:
                rule["activa"] = activa
        config_module.save_config(self._config)
        self._refresh_tray_rules()
        if self._settings_window is not None:
            self._settings_window.set_config(self._config)

    def _refresh_known_rooms(self, servidor_id: str) -> None:
        connection = self._connections.get(servidor_id)
        if connection is None:
            return

        def done(rooms, error):
            if error is not None:
                notify_error("No se pudieron listar las salas", str(error))
            elif self._settings_window is not None:
                self._settings_window.set_known_rooms(servidor_id, rooms)

        run_in_thread(connection["rest_client"].list_rooms, done)

    # -- What the Rocket.Chat user may do (local API permissions) ----------------------

    def _capabilities_for(self, exposure: dict) -> frozenset[str]:
        """`CapabilitiesFn` of the local API. Any thread (request threads included): it
        only reads the current snapshot, never the network, GTK or the config."""
        snapshot = self._rc_snapshots.get(exposure["servidor_id"])
        return exposure_capabilities(snapshot, exposure["room_id"])

    def _available_rooms(self) -> list[AvailableRoom]:
        """`AvailableRoomsFn` of the local API: the owner's rooms on connected servers.
        Runs on request threads: only reads the current snapshots (never mutated, see
        __init__) and each server's `connected` flag; no network, GTK or config."""
        rooms = []
        for servidor_id, snapshot in self._rc_snapshots.items():
            connection = self._connections.get(servidor_id)
            if connection is None or not connection["connected"]:
                continue
            rooms.extend(AvailableRoom(servidor_id, listing) for listing in snapshot.listings)
        return rooms

    def _refresh_capabilities(self, servidor_id: str) -> None:
        """Main thread: re-reads the server's roles, permissions and subscriptions on a
        worker thread. Skipped while a fetch for that server is in flight. A failure keeps
        the last snapshot (or none: then READ and POST only)."""
        connection = self._connections.get(servidor_id)
        if connection is None or servidor_id in self._rc_fetching:
            return
        self._rc_fetching.add(servidor_id)
        client = connection["rest_client"]

        def done(snapshot: ServerSnapshot | None, error: Exception | None) -> None:
            # Main thread (run_in_thread delivers through GLib.idle_add).
            self._rc_fetching.discard(servidor_id)
            if error is not None:
                # Type only: the message may carry the server URL or response text.
                log.warning(
                    "Rocket.Chat permissions of server %s not refreshed (%s); keeping the "
                    "last known",
                    servidor_id,
                    type(error).__name__,
                )
                return
            if self._rc_snapshots.get(servidor_id) == snapshot:
                return
            self._rc_snapshots = {**self._rc_snapshots, servidor_id: snapshot}
            log.info("Rocket.Chat permissions of server %s updated", servidor_id)
            self._on_capabilities_changed()

        run_in_thread(lambda: fetch_server_snapshot(client), done)

    def _refresh_all_capabilities(self) -> None:
        for servidor_id, connection in self._connections.items():
            if connection["connected"]:
                self._refresh_capabilities(servidor_id)

    def _on_capabilities_timer(self) -> bool:
        self._refresh_all_capabilities()
        return GLib.SOURCE_CONTINUE

    def _on_capabilities_changed(self) -> None:
        """Main thread: redraws every rooms grid on screen with the new snapshot."""
        if self._settings_window is not None:
            self._settings_window.refresh_api_capabilities()
        if self._new_session_dialog is not None:
            self._new_session_dialog.refresh_capabilities()
        pending = self._pending_approval
        if pending is not None and pending.dialog is not None and not pending.dialog_done:
            pending.dialog.refresh_capabilities()

    # -- Eventos de Rocket.Chat ------------------------------------------------------

    def _on_event(self, servidor_id: str, event: dict) -> None:
        reglas_activas = config_module.rules_for_server(self._config, servidor_id)
        rule = match_rule(event, reglas_activas)
        if rule is None:
            return

        self._room_origin[event["rid"]] = (servidor_id, event.get("room_type") or "c")
        etiqueta = rule["etiqueta"] or event.get("sender") or "Rocket.Chat"

        # En silencio el chat sigue apareciendo en la bandeja, pero sin sonido ni aviso.
        if not is_quiet(self._config["no_molestar"], datetime.now()):
            try:
                play_sound(rule["sonido_id"])
            except SoundPlaybackError as exc:
                notify_error("No se pudo reproducir el sonido", str(exc))
            notify_special_message(etiqueta, event.get("sender"), event.get("text"))
        self._tray.add_recent_notification(etiqueta, event.get("rid"))

    def _ask_mark_read(self) -> None:
        dialog = Gtk.MessageDialog(
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            text="¿Marcar como leído?",
        )
        dialog.format_secondary_text(
            "Todos: todas las salas con mensajes sin leer. No configurados: solo las que no tienen una alerta de sala activa."
        )
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        dialog.add_button("No configurados", Gtk.ResponseType.NO)
        dialog.add_button("Todos", Gtk.ResponseType.YES)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.YES:
            self._mark_rooms_read(solo_no_configuradas=False)
        elif response == Gtk.ResponseType.NO:
            self._mark_rooms_read(solo_no_configuradas=True)

    def _mark_rooms_read(self, solo_no_configuradas: bool) -> None:
        jobs = [
            (
                connection["rest_client"],
                list(config_module.rules_for_server(self._config, servidor_id)),
            )
            for servidor_id, connection in self._connections.items()
            if connection["connected"]
        ]
        if not jobs:
            return

        def work():
            marcados, total, errores = 0, 0, []
            for client, reglas in jobs:
                try:
                    rids = rooms_to_mark_read(
                        client.list_subscriptions(), reglas, solo_no_configuradas
                    )
                except RestApiError as exc:
                    errores.append(f"No se pudieron leer los chats: {exc}")
                    continue
                total += len(rids)
                for rid in rids:
                    try:
                        client.mark_room_read(rid)
                        marcados += 1
                    except RestApiError as exc:
                        errores.append(str(exc))
            return marcados, total, errores

        def done(result, error):
            if error is not None:
                notify_error("Error al marcar leídos", str(error))
                return
            marcados, total, errores = result
            if errores:
                notify_error(
                    "Error al marcar leídos",
                    f"{marcados}/{total} marcados. Error: {errores[0]}",
                )
            else:
                notify_message(
                    "Chats leídos",
                    f"{marcados} chat(s) marcados." if marcados else "Nada sin leer.",
                    icon="mail-read",
                )

        run_in_thread(work, done)

    def _set_presence(self, status: str) -> None:
        clients = [
            connection["rest_client"]
            for connection in self._connections.values()
            if connection["connected"]
        ]
        if not clients:
            return

        def work():
            errores = []
            for client in clients:
                try:
                    client.set_presence(status)
                except RestApiError as exc:
                    errores.append(str(exc))
            return errores

        def done(errores, error):
            if error is not None:
                errores = [str(error)]
            if errores:
                notify_error("Error al cambiar estado", errores[0])
            else:
                notify_message("Estado", PRESENCE_STATUSES[status], icon="user-available")

        run_in_thread(work, done)

    def _open_sounds_folder(self) -> None:
        # El directorio solo existe tras añadir el primer sonido propio.
        os.makedirs(USER_SOUNDS_DIR, exist_ok=True)
        gtk_helpers.open_url(USER_SOUNDS_DIR)

    # -- No molestar -------------------------------------------------------------------

    def _set_quiet(self, duracion: str) -> None:
        """duracion: "1h", "4h", "indefinido" u "off" (ver quiet_hours.silence_until)."""
        self._config["no_molestar"]["silenciado_hasta"] = silence_until(
            datetime.now(), duracion
        )
        config_module.save_config(self._config)
        self._refresh_quiet_state()

    def _refresh_quiet_state(self) -> None:
        ahora = datetime.now()
        self._tray.set_quiet(
            quiet_status_text(self._config["no_molestar"], ahora),
            has_manual_silence(self._config["no_molestar"], ahora),
        )

    # -- Reuniones -------------------------------------------------------------------

    def _on_meeting_due(self, meeting: dict, ocurrencia: datetime, momento: str) -> None:
        sonido_id = meeting.get("sonido_id") or meetings_module.DEFAULT_MEETING_SONIDO_ID
        try:
            play_sound(sonido_id)
        except SoundPlaybackError as exc:
            notify_error("No se pudo reproducir el sonido", str(exc))

        notify_meeting_reminder(
            meeting["titulo"], ocurrencia.strftime("%H:%M"), meeting.get("enlace"), momento
        )
        self._tray.add_pending_meeting(meeting["id"], meeting["titulo"], meeting.get("enlace"))

    def _on_scheduler_tick(self) -> None:
        self._refresh_upcoming_meetings()
        self._refresh_quiet_state()
        if self._api_sessions is not None:
            self._api_sessions.prune_expired()
        # Refreshed even when nothing was pruned: a request with an expired token also
        # drops its session; unchanged lists are not redrawn.
        self._refresh_api_sessions()

    def _on_skill_check_timer(self) -> bool:
        self._refresh_skill_item()
        return GLib.SOURCE_CONTINUE

    def _refresh_skill_item(self) -> None:
        """Recomputes the "Herramientas" skill item (small files, main thread)."""
        source = skill_installer.find_skill_source()
        targets = skill_installer.skill_targets(Path.home())
        label, sensitive = skill_installer.menu_label(skill_installer.skill_state(source, targets))
        self._tray.set_skill_item(label, sensitive, self._install_skill)

    def _install_skill(self) -> None:
        """Main thread ("Herramientas" item): opens the skill dialog, one at a time."""
        if self._skill_dialog is not None:
            self._skill_dialog.present()
            return
        source = skill_installer.find_skill_source()
        if source is None:
            self._refresh_skill_item()
            return
        try:
            rows = skill_installer.tool_rows(source, Path.home())
        except OSError as exc:
            log.error("AI skill source unreadable: %s", type(exc).__name__)
            self._refresh_skill_item()
            return

        def install(targets: list[skill_installer.SkillTarget]) -> None:
            try:
                written = skill_installer.install_skill(source, targets)
            except OSError as exc:
                log.error("AI skill install failed: %s", type(exc).__name__)
                raise
            finally:
                self._refresh_skill_item()
            log.info("AI skill installed for %s", ", ".join(t.tool for t in written))

        self._skill_dialog = SkillDialog(None, rows, install)
        self._skill_dialog.connect("destroy", self._on_skill_dialog_closed)

    def _on_skill_dialog_closed(self, _widget) -> None:
        self._skill_dialog = None

    def _refresh_upcoming_meetings(self) -> None:
        ahora = datetime.now()
        con_ocurrencia = []
        for meeting in self._config["reuniones"]:
            ocurrencia = meetings_module.next_occurrence(meeting, ahora)
            if ocurrencia is not None:
                con_ocurrencia.append((ocurrencia, meeting))
        con_ocurrencia.sort(key=lambda par: par[0])

        upcoming = [
            {
                "id": meeting["id"],
                "titulo": meeting["titulo"],
                "hora_texto": ocurrencia.strftime("%d/%m %H:%M"),
            }
            for ocurrencia, meeting in con_ocurrencia[:3]
        ]
        self._tray.set_upcoming_meetings(upcoming)

    def _on_meetings_changed(self, config: dict) -> None:
        self._config = config
        config_module.save_config(config)
        self._refresh_upcoming_meetings()

    # -- Ventana de configuración ------------------------------------------------------

    def _open_settings(self, pagina: str | None = None) -> None:
        """pagina: pestaña a mostrar ("servidores", "alertas", "reuniones" o "api_local"); sin ella, la
        ventana se abre en Servidores y, si ya estaba abierta, se deja como está."""
        if self._settings_window is None:
            server_callbacks = {
                "on_config_changed": self._on_servers_config_changed,
                "on_connect": self._connect,
                "on_disconnect": self._disconnect,
                "on_delete_server": self._delete_server,
            }
            alert_callbacks = {"on_config_changed": self._on_config_changed}
            api_callbacks = {
                "on_config_changed": self._on_config_changed,
                "on_revoke": self._revoke_api_session,
                "on_pause": self._pause_api_session,
                "on_new_session": self._open_new_session_dialog,
                "on_copy_token": self._copy_session_token,
                "on_manage": self._open_manage_dialog,
                "capabilities_for": self._capabilities_for,
                "on_opened": self._refresh_all_capabilities,
            }
            self._settings_window = SettingsWindow(
                self._config,
                server_callbacks,
                alert_callbacks,
                self._on_meetings_changed,
                api_callbacks,
            )
            self._settings_window.connect("destroy", self._on_settings_closed)
            self._sync_window_statuses(self._settings_window)
            self._settings_window.set_api_sessions(self._api_rows)
            self._settings_window.set_api_status(self._api_status, self._api_server is not None)
            for servidor_id in self._connections:
                self._refresh_known_rooms(servidor_id)
        if pagina is not None:
            self._settings_window.show_page(pagina)
        self._settings_window.present()

    def _on_settings_closed(self, _widget) -> None:
        self._settings_window = None

    def _sync_window_statuses(self, window) -> None:
        for servidor_id, connection in self._connections.items():
            if connection["connected"]:
                window.set_server_status(servidor_id, "conectado", connection["username"])
            else:
                window.set_server_status(servidor_id, "error", connection["error"])

    def _on_servers_config_changed(self, config: dict) -> None:
        """Alta/baja/edición de servidores: además de guardar, la ventana de alertas
        (si está abierta) debe ver la lista de servidores nueva."""
        self._on_config_changed(config)
        if self._settings_window is not None:
            self._settings_window.set_config(self._config)

    def _on_config_changed(self, config: dict) -> None:
        self._config = config
        config_module.save_config(config)
        self._refresh_tray_rules()
        self._refresh_quiet_state()
        with self._api_lock:
            self._api_snapshot = config_module.api_snapshot(config["api_local"])
        activa = config["api_local"]["activa"]
        if activa != self._api_enabled:
            self._api_enabled = activa
            if activa:
                self._start_local_api()
            else:
                self._stop_local_api()

    # -- Ventana de chat ---------------------------------------------------------------

    def _open_chat(self, room_id: str) -> None:
        if room_id is None:
            return
        if room_id in self._chat_windows:
            self._chat_windows[room_id].present()
            return

        origin = self._room_origin.get(room_id)
        if origin is None:
            rule = next(
                (
                    r
                    for r in self._config["reglas"]
                    if r.get("room_id") == room_id and r["servidor_id"] in self._connections
                ),
                None,
            )
            if rule is not None:
                origin = (rule["servidor_id"], rule.get("room_type") or "c")
        if origin is None or origin[0] not in self._connections:
            return

        servidor_id, room_type = origin
        titulo = self._config["salas_cache"].get(room_id, room_id)
        window = ChatWindow(
            self._connections[servidor_id]["rest_client"], room_id, room_type, titulo
        )
        window.connect("destroy", lambda _w: self._chat_windows.pop(room_id, None))
        self._chat_windows[room_id] = window

    # -- API local ---------------------------------------------------------------------

    def _api_settings(self) -> dict:
        """Copy of the `api_local` section for the request threads."""
        with self._api_lock:
            return copy.deepcopy(self._api_snapshot)

    def _set_api_status(self, text: str | None) -> None:
        self._api_status = text
        if self._settings_window is not None:
            self._settings_window.set_api_status(text, self._api_server is not None)

    def _start_local_api(self) -> None:
        if self._api_server is not None:
            return
        path = socket_path(os.environ.get("XDG_RUNTIME_DIR"))
        if path is None:
            log.warning("Local API not started: XDG_RUNTIME_DIR is unset")
            self._set_api_status(API_STATUS_NO_RUNTIME_DIR)
            return
        try:
            prepared = prepare_socket_path(path)
        except OSError as exc:
            log.warning("Local API not started: socket path not usable (%s)", type(exc).__name__)
            self._set_api_status(API_STATUS_SOCKET_ERROR.format(exc))
            return
        if prepared == PREPARE_IN_USE:
            log.warning("Local API not started: another instance owns the socket")
            self._set_api_status(API_STATUS_IN_USE)
            return

        sessions = SessionStore()
        generation = self._api_generation

        routes = LocalApiRoutes(
            sessions,
            LoginGuard(),
            PostRateLimiter(),
            IdempotencyStore(),
            self._api_settings,
            ConnectionRoomService(self._connections.get),
            lambda request: self._request_approval(request, generation),
            path,
            confirm_clean=lambda request: self._confirm_clean(request, generation),
            capabilities_for=self._capabilities_for,
            request_room=lambda request: self._request_room(request, generation),
            available_rooms=self._available_rooms,
            room_request_guard=LoginGuard(),
        )
        server = LocalApiServer(path, lambda request: self._handle_api_request(routes, request))
        try:
            server.start()
        except OSError as exc:
            log.warning("Local API not started: could not bind the socket (%s)", type(exc).__name__)
            self._set_api_status(API_STATUS_SOCKET_ERROR.format(exc))
            return
        self._api_server = server
        self._api_sessions = sessions
        self._set_api_status(None)
        self._refresh_api_sessions()

    def _stop_local_api(self) -> None:
        """Stops the server, drops every session, denies a pending approval and a pending
        room request, and cancels a pending clean."""
        self._api_generation += 1
        self._deny_pending_approval()
        self._deny_pending_room_request()
        self._cancel_pending_clean()
        dialog, self._new_session_dialog = self._new_session_dialog, None
        if dialog is not None:
            dialog.destroy()
        server, self._api_server = self._api_server, None
        sessions, self._api_sessions = self._api_sessions, None
        if server is not None:
            server.stop()
        if sessions is not None:
            sessions.revoke_all()
        self._set_api_status(None)
        self._refresh_api_sessions()

    def _handle_api_request(self, routes: LocalApiRoutes, request: ApiRequest) -> ApiResponse:
        """Request thread: routes the request and, after a login or logout, schedules the
        session lists refresh on the main thread."""
        response = routes.handle(request)
        if changes_sessions(request):
            GLib.idle_add(self._refresh_api_sessions_idle)
        return response

    def _refresh_api_sessions_idle(self) -> bool:
        self._refresh_api_sessions()
        return GLib.SOURCE_REMOVE

    def _refresh_api_sessions(self) -> None:
        """Pushes the active sessions to the tray submenu and the settings tab."""
        sessions = self._api_sessions.active() if self._api_sessions is not None else []
        # Never-expiring sessions go last.
        sessions.sort(key=lambda session: (session.expires_at is None, session.expires_at or utc_now()))
        now = utc_now()
        rows = [
            (session.session_id, describe_session(session, now), session.paused)
            for session in sessions
        ]
        tray_rows = [
            (
                session.session_id,
                describe_session_short(
                    session.client_name,
                    session.expires_at,
                    now,
                    list(session.temporary),
                    session.paused,
                ),
                session.expires_at is not None,
            )
            for session in sessions
        ]
        self._tray.set_api_sessions(
            tray_rows,
            self._revoke_api_session,
            self._revoke_all_api_sessions,
            self._copy_session_token,
            self._renew_api_session,
            self._open_new_session_dialog,
            visible=self._api_server is not None,
        )
        for dialog in list(self._manage_dialogs.values()):
            dialog.refresh()
        if rows == self._api_rows:
            return
        self._api_rows = rows
        if self._settings_window is not None:
            self._settings_window.set_api_sessions(rows)

    def _create_manual_session(
        self, client_name: str, grants: dict[str, Grant], options: SessionOptions
    ) -> str:
        """Main thread: creates a session by hand and returns its token. Raises
        RuntimeError (never with the token) when the API is not running."""
        sessions = self._api_sessions
        if sessions is None:
            raise RuntimeError(API_STATUS_NOT_RUNNING)
        session, token = sessions.create(
            client_name, [], MANUAL_PROGRAM, None, 0, grants, options
        )
        log.info("Local API session %s created by the owner", session.session_id)
        self._refresh_api_sessions()
        return token

    def _create_callback_for(
        self, generation: int
    ) -> Callable[[str, dict[str, Grant], SessionOptions], str]:
        """`on_create` of a dialog opened in API run `generation`: refuses once the API was
        stopped (even if started again), so it never creates in a newer store."""

        def create(client_name: str, grants: dict[str, Grant], options: SessionOptions) -> str:
            if generation != self._api_generation:
                raise RuntimeError(API_STATUS_NOT_RUNNING)
            return self._create_manual_session(client_name, grants, options)

        return create

    def _copy_session_token(self, session_id: str) -> None:
        """Main thread: puts a session's token on the clipboard (emptied again after the
        configured `portapapeles_segundos`, see copy_secret_to_clipboard). Does nothing for a session that is gone or
        expired."""
        sessions = self._api_sessions
        token = sessions.token_for(session_id) if sessions is not None else None
        if token is None:
            return
        clear_after_seconds = self._config["api_local"]["portapapeles_segundos"]
        copy_secret_to_clipboard(token, clear_after_seconds, _get_clipboard())
        log.info("Token of local API session %s copied to the clipboard", session_id)

    def _open_new_session_dialog(self) -> None:
        """Main thread (tab button or tray item). Without a running API nothing is created:
        the reason goes to the tab status and to a desktop notification."""
        if self._api_sessions is None or self._api_server is None:
            reason = self._api_status or API_STATUS_NOT_RUNNING
            self._set_api_status(reason)
            notify_error("No se puede crear la sesión", reason)
            return
        if self._new_session_dialog is not None:
            self._new_session_dialog.present()
            return
        api = self._api_settings()
        exposures = [
            e for e in api["salas"] if available_permissions(e, self._capabilities_for(e))
        ]
        if not exposures:
            notify_error("No se puede crear la sesión", "No hay salas expuestas en la API local.")
            return
        dialog = NewSessionDialog(
            self._settings_window,
            exposures,
            config_module.all_templates(api),
            api.get("plantilla_defecto"),
            api.get("ttl_horas"),
            api.get("max_mensajes_lectura"),
            api["portapapeles_segundos"],
            self._create_callback_for(self._api_generation),
            self._capabilities_for,
        )
        dialog.connect("destroy", self._on_new_session_dialog_closed)
        self._new_session_dialog = dialog

    def _on_new_session_dialog_closed(self, _widget) -> None:
        self._new_session_dialog = None

    def _open_manage_dialog(self, session_id: str) -> None:
        """Main thread (tab "Gestionar"): the session's edit window, one per session."""
        dialog = self._manage_dialogs.get(session_id)
        if dialog is not None:
            dialog.present()
            return
        actions = ManageActions(
            get_session=lambda: self._live_session(session_id),
            # All of them: the window shows only the enabled ones, and also needs the
            # disabled ones to keep them out of "+ Añadir temporal".
            exposures=lambda: self._config["api_local"]["salas"],
            capabilities_for=self._capabilities_for,
            available_rooms=self._available_rooms,
            templates=lambda: config_module.all_templates(self._config["api_local"]),
            set_options=lambda options: self._set_session_options(session_id, options),
            set_grant=lambda exposure_id, permissions: self._set_session_grant(
                session_id, exposure_id, permissions
            ),
            set_temporary=lambda grant, permissions: self._set_session_temporary(
                session_id, grant, permissions
            ),
            remove_temporary=lambda grant: self._remove_session_temporary(session_id, grant),
            add_temporary=lambda target, permissions, expires_at: self._add_session_temporary(
                session_id, target, permissions, expires_at
            ),
            renew=lambda: self._renew_api_session(session_id),
            copy_token=lambda: self._copy_session_token(session_id),
        )
        dialog = SessionManageDialog(self._settings_window, actions)
        dialog.connect("destroy", lambda _w: self._manage_dialogs.pop(session_id, None))
        self._manage_dialogs[session_id] = dialog

    def _live_session(self, session_id: str) -> Session | None:
        """The session if it is still active (not revoked, not expired), else None."""
        sessions = self._api_sessions
        if sessions is None:
            return None
        now = utc_now()
        return next(
            (
                s
                for s in sessions.active()
                if s.session_id == session_id and (s.expires_at is None or s.expires_at > now)
            ),
            None,
        )

    def _set_session_grant(
        self, session_id: str, exposure_id: str, permissions: frozenset[str]
    ) -> None:
        """Main thread (Gestionar): the owner sets a room's fixed permissions (empty: drops
        the room from the session)."""
        if self._api_sessions is not None and self._api_sessions.set_grant(
            session_id, exposure_id, permissions
        ):
            log.info(
                "Local API session %s: owner set room %s to %s",
                session_id,
                exposure_id,
                sorted(permissions),
            )
        self._refresh_api_sessions()

    def _set_session_options(self, session_id: str, options: SessionOptions) -> None:
        """Main thread (Gestionar): duration, read limit and prefix edited by the owner."""
        if self._api_sessions is not None and self._api_sessions.set_options(session_id, options):
            log.info(
                "Local API session %s: owner set duration %s h, read limit %s, prefix %s",
                session_id,
                options.ttl_hours,
                options.max_read,
                "on" if options.prefix_template is not None else "off",
            )
        self._refresh_api_sessions()

    def _set_session_temporary(
        self, session_id: str, grant: TemporaryGrant, permissions: frozenset[str]
    ) -> None:
        """Main thread (Gestionar): a temporary grant's permissions edited by the owner
        (empty removes it)."""
        if self._api_sessions is not None and self._api_sessions.set_temporary_permissions(
            session_id, grant, permissions
        ):
            log.info(
                "Local API session %s: owner set temporary on room %s to %s",
                session_id,
                grant.exposure_id,
                sorted(permissions),
            )
        self._refresh_api_sessions()

    def _remove_session_temporary(self, session_id: str, grant: TemporaryGrant) -> None:
        if self._api_sessions is not None and self._api_sessions.remove_temporary(
            session_id, grant
        ):
            log.info(
                "Local API session %s: owner removed a temporary grant on room %s",
                session_id,
                grant.exposure_id,
            )
        self._refresh_api_sessions()

    def _add_session_temporary(
        self,
        session_id: str,
        target: TemporaryTarget,
        permissions: frozenset[str],
        expires_at: datetime | None,
    ) -> None:
        """Main thread (Gestionar): a temporary grant added by hand, on a config exposure or
        on the session's own copy of an unconfigured room (as a room request would)."""
        sessions = self._api_sessions
        if sessions is None:
            return
        if target.configured:
            grant = TemporaryGrant(target.exposure["id"], permissions, expires_at)
            added = sessions.add_temporary(session_id, grant)
        else:
            added = sessions.add_own_temporary(session_id, target.exposure, permissions, expires_at)
        if added:
            log.info(
                "Local API session %s: owner added temporary %s on room %s",
                session_id,
                sorted(permissions),
                target.exposure["id"],
            )
        self._refresh_api_sessions()

    def _revoke_api_session(self, session_id: str) -> None:
        if self._api_sessions is not None and self._api_sessions.revoke(session_id):
            log.info("Local API session %s revoked by the owner", session_id)
        self._refresh_api_sessions()

    def _pause_api_session(self, session_id: str, paused: bool) -> None:
        """Main thread (tab): pause or resume a session; the token stays valid."""
        if self._api_sessions is not None and self._api_sessions.set_paused(session_id, paused):
            log.info(
                "Local API session %s %s by the owner", session_id, "paused" if paused else "resumed"
            )
        self._refresh_api_sessions()

    def _renew_api_session(self, session_id: str) -> None:
        """Main thread ("Gestionar" window or tray item): restarts the session's clock. Does
        nothing for a session that is gone, expired or never expires."""
        if self._api_sessions is not None and self._api_sessions.renew(session_id):
            log.info("Local API session %s renewed by the owner", session_id)
        self._refresh_api_sessions()

    def _revoke_all_api_sessions(self) -> None:
        """Main thread (tray): revokes every session after the owner confirms it."""
        sessions = self._api_sessions
        count = len(sessions.active()) if sessions is not None else 0
        if count and self._confirm_revoke_all(count):
            sessions.revoke_all()
            log.info("Local API sessions revoked by the owner")
        self._refresh_api_sessions()

    def _confirm_revoke_all(self, count: int) -> bool:
        dialog = Gtk.MessageDialog(
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            text=f"¿Revocar las {count} sesiones de la API?" if count > 1 else "¿Revocar la sesión de la API?",
        )
        dialog.format_secondary_text("Los programas que las usan perderán el acceso.")
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        revoke_button = dialog.add_button("Revocar todas", Gtk.ResponseType.OK)
        revoke_button.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def _request_approval(
        self, request: ApprovalRequest, generation: int
    ) -> tuple[str, dict[str, Grant], SessionOptions | None]:
        """`ApprovalFn` of the routes. Runs on a request thread: shows the dialog on the
        main thread and waits for its decision, at most APPROVAL_WAIT_S. Only a decision
        taken in the dialog carries options; a timeout or abandon returns none."""
        pending = PendingApproval(request, generation, self._api_settings())
        GLib.idle_add(self._open_approval_dialog, pending)
        if pending.decided.wait(APPROVAL_WAIT_S) or not pending.abandon():
            return pending.result
        log.warning("Local API approval got no answer in %d s; closing the dialog", APPROVAL_WAIT_S)
        GLib.idle_add(self._close_abandoned_approval, pending)
        return DECISION_TIMEOUT, {}, None

    def _open_approval_dialog(self, pending: PendingApproval) -> bool:
        """Main thread (idle callback)."""
        if pending.abandoned:
            return GLib.SOURCE_REMOVE
        if pending.generation != self._api_generation:
            log.info("Local API approval refused: the API was stopped before it was shown")
            pending.resolve(DECISION_DENIED, {}, None)
            return GLib.SOURCE_REMOVE

        def on_done(
            decision: str, grants: dict[str, Grant], options: SessionOptions | None = None
        ) -> None:
            pending.dialog_done = True
            if self._pending_approval is pending:
                self._pending_approval = None
            pending.resolve(decision, grants, options)

        try:
            api = pending.api_settings
            pending.dialog = ApprovalDialog(
                pending.request,
                config_module.all_templates(api),
                api.get("plantilla_defecto"),
                api.get("ttl_horas"),
                api.get("max_mensajes_lectura"),
                on_done,
                capabilities_for=self._capabilities_for,
            )
        except Exception:  # noqa: BLE001 - idle callback: nobody else would see it
            log.exception("Local API approval dialog could not be opened; denying the login")
            pending.resolve(DECISION_DENIED, {}, None)
            return GLib.SOURCE_REMOVE
        self._pending_approval = pending
        return GLib.SOURCE_REMOVE

    def _close_abandoned_approval(self, pending: PendingApproval) -> bool:
        # `abandoned` is set, so the decision this produces is ignored.
        if pending.dialog is not None and not pending.dialog_done:
            pending.dialog.response(Gtk.ResponseType.CANCEL)
        return GLib.SOURCE_REMOVE

    def _deny_pending_approval(self) -> None:
        pending, self._pending_approval = self._pending_approval, None
        if pending is not None and pending.dialog is not None and not pending.dialog_done:
            pending.dialog.response(Gtk.ResponseType.CANCEL)

    def _request_room(self, request: RoomRequest, generation: int) -> RoomDecision:
        """`RoomRequestFn` of the routes. Runs on a request thread: shows the popup on the
        main thread and waits for its decision, at most APPROVAL_WAIT_S. A permanent grant
        is already in the config when this returns (see _apply_room_decision)."""
        pending = PendingRoomRequest(request, generation)
        GLib.idle_add(self._open_room_request_dialog, pending)
        if pending.decided.wait(APPROVAL_WAIT_S) or not pending.abandon():
            return pending.result
        log.warning(
            "Local API room request got no answer in %d s; closing the popup", APPROVAL_WAIT_S
        )
        GLib.idle_add(self._close_abandoned_room_request, pending)
        return ROOM_TIMEOUT

    def _open_room_request_dialog(self, pending: PendingRoomRequest) -> bool:
        """Main thread (idle callback)."""
        if pending.abandoned:
            return GLib.SOURCE_REMOVE
        if pending.generation != self._api_generation:
            log.info("Local API room request refused: the API was stopped before it was shown")
            pending.resolve(ROOM_DENIED)
            return GLib.SOURCE_REMOVE

        def on_done(decision: RoomDecision) -> None:
            pending.dialog_done = True
            if self._pending_room_request is pending:
                self._pending_room_request = None
            if pending.abandoned:  # the request already answered TIMEOUT: change nothing
                return
            pending.resolve(self._apply_room_decision(pending.request, decision))

        request = pending.request
        try:
            capabilities = self._capabilities_for(
                {"servidor_id": request.servidor_id, "room_id": request.room_id}
            )
            pending.dialog = RoomRequestDialog(
                request,
                utc_now(),
                on_done,
                capabilities,
                server_name=self._server_name(request.servidor_id),
            )
        except Exception:  # noqa: BLE001 - idle callback: nobody else would see it
            log.exception("Local API room request popup could not be opened; denying it")
            pending.resolve(ROOM_DENIED)
            return GLib.SOURCE_REMOVE
        self._pending_room_request = pending
        return GLib.SOURCE_REMOVE

    def _apply_room_decision(self, request: RoomRequest, decision: RoomDecision) -> RoomDecision:
        """Main thread: writes a permanent grant to the config (saved, API snapshot and
        settings window refreshed) and returns the decision with its exposure id. Any other
        decision, or a permanent one with nothing ticked, is returned unchanged. A config
        that cannot be written denies the request."""
        if (
            decision.decision != DECISION_ALLOWED
            or decision.mode != MODE_PERMANENT
            or not decision.permissions
        ):
            return decision
        previous = self._config
        config = copy.deepcopy(previous)
        try:
            exposure_id = apply_permanent(config, request, decision.permissions)
            self._on_config_changed(config)
        except Exception as exc:  # noqa: BLE001 - the request must get an answer
            # Type only: the message may carry paths.
            log.error(
                "Local API room request: the configuration could not be saved (%s); denying",
                type(exc).__name__,
            )
            self._config = previous
            return ROOM_DENIED
        if self._settings_window is not None:
            self._settings_window.set_config(self._config)
        return RoomDecision(
            DECISION_ALLOWED, decision.permissions, MODE_PERMANENT, None, exposure_id
        )

    def _close_abandoned_room_request(self, pending: PendingRoomRequest) -> bool:
        # `abandoned` is set, so the decision this produces is ignored.
        if pending.dialog is not None and not pending.dialog_done:
            pending.dialog.response(Gtk.ResponseType.CANCEL)
        return GLib.SOURCE_REMOVE

    def _deny_pending_room_request(self) -> None:
        pending, self._pending_room_request = self._pending_room_request, None
        if pending is not None and pending.dialog is not None and not pending.dialog_done:
            pending.dialog.response(Gtk.ResponseType.CANCEL)

    def _confirm_clean(self, request: CleanRequest, generation: int) -> str:
        """`CleanConfirmFn` of the routes. Runs on a request thread: shows the popup on the
        main thread and waits for its decision, at most CLEAN_WAIT_S. Only "CONFIRMED"
        lets the routes delete anything."""
        pending = PendingClean(request, generation)
        GLib.idle_add(self._open_clean_dialog, pending)
        if pending.decided.wait(CLEAN_WAIT_S) or not pending.abandon():
            return pending.result
        log.warning("Local API clean got no answer in %d s; closing the popup", CLEAN_WAIT_S)
        GLib.idle_add(self._close_abandoned_clean, pending)
        return CLEAN_TIMEOUT

    def _open_clean_dialog(self, pending: PendingClean) -> bool:
        """Main thread (idle callback)."""
        if pending.abandoned:
            return GLib.SOURCE_REMOVE
        if pending.generation != self._api_generation:
            log.info("Local API clean refused: the API was stopped before it was shown")
            pending.resolve(CLEAN_DENIED)
            return GLib.SOURCE_REMOVE

        def on_done(decision: str) -> None:
            pending.dialog_done = True
            if self._pending_clean is pending:
                self._pending_clean = None
            pending.resolve(decision)

        try:
            pending.dialog = CleanConfirmDialog(pending.request, on_done)
        except Exception:  # noqa: BLE001 - idle callback: nobody else would see it
            log.exception("Local API clean dialog could not be opened; refusing the clean")
            pending.resolve(CLEAN_DENIED)
            return GLib.SOURCE_REMOVE
        self._pending_clean = pending
        return GLib.SOURCE_REMOVE

    def _close_abandoned_clean(self, pending: PendingClean) -> bool:
        # `abandoned` is set, so nothing the popup could still decide would count.
        if self._pending_clean is pending:
            self._pending_clean = None
        if pending.dialog is not None and not pending.dialog_done:
            pending.dialog.close_without_result()
        return GLib.SOURCE_REMOVE

    def _cancel_pending_clean(self) -> None:
        """API switched off: closes the popup and wakes the waiting request with
        "TIMEOUT" (the owner gave no answer), so nothing is deleted."""
        pending, self._pending_clean = self._pending_clean, None
        if pending is None:
            return
        pending.resolve(CLEAN_TIMEOUT)
        if pending.dialog is not None and not pending.dialog_done:
            pending.dialog.close_without_result()

    def shutdown(self) -> None:
        self._stop_local_api()
        for connection in self._connections.values():
            connection["poller"].stop()
        self._meeting_scheduler.stop()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = Application()
    try:
        Gtk.main()
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
