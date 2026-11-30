"""Settings tab "API local": the owner turns the local API on, picks which rooms are
exposed (per server) with read/post permissions, sets the limits and sees/revokes the
active sessions. It only edits the config and reports through callbacks; the app owns
the server and the sessions."""

import logging
import os
from datetime import datetime

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.api_approval_dialog import CHAIN_SEPARATOR, UNKNOWN_PROCESS
from mk96_app_debian_rocket_tool.config import (
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    add_exposure,
    remove_exposure,
    set_exposure_permissions,
)
from mk96_app_debian_rocket_tool.gtk_helpers import open_room_picker
from mk96_app_debian_rocket_tool.local_api_server import socket_path

logger = logging.getLogger(__name__)

SESSION_FIELD_SEPARATOR = " · "
ROOM_TYPE_DIRECT = "d"
STATUS_CONNECTED = "conectado"
STATUS_ERROR_MARKUP = '<span foreground="#c01c28">{}</span>'


def _expiry_text(expires_at: datetime, now: datetime) -> str:
    """`caduca HH:MM` in local time, with the date `dd/mm` when the expiry is not today."""
    expires_local = expires_at.astimezone()
    if expires_local.date() == now.astimezone().date():
        when = f"{expires_local:%H:%M}"
    else:
        when = f"{expires_local:%d/%m %H:%M}"
    return f"caduca {when}"


def describe_session(
    client_name: str, process_chain: list[str], expires_at: datetime, now: datetime
) -> str:
    """One-line session summary: `client · a ← b ← c · caduca HH:MM` (local time; the
    date `dd/mm` is added when the expiry is not today)."""
    chain = CHAIN_SEPARATOR.join(process_chain) if process_chain else UNKNOWN_PROCESS
    return SESSION_FIELD_SEPARATOR.join((client_name, chain, _expiry_text(expires_at, now)))


def describe_session_short(client_name: str, expires_at: datetime, now: datetime) -> str:
    """Tray label: `client · caduca HH:MM`, same expiry rules as describe_session."""
    return SESSION_FIELD_SEPARATOR.join((client_name, _expiry_text(expires_at, now)))


def describe_exposure_room(exposure: dict) -> str:
    """`#room` for channels/private groups, `@person (DM)` for direct messages."""
    if exposure["room_type"] == ROOM_TYPE_DIRECT:
        return f"@{exposure['nombre']} (DM)"
    return f"#{exposure['nombre']}"


class LocalApiWindow(Gtk.Box):
    def __init__(self, config: dict, callbacks: dict):
        """callbacks: on_config_changed(config), on_revoke(session_id), on_open_servers()."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._config = config
        self._callbacks = callbacks
        self._known_rooms_by_server: dict[str, list] = {}
        self._server_status: dict[str, str] = {}
        self._selected_server_id: str | None = None
        self._sessions: list[tuple[str, str]] = []

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.set_border_width(12)
        self.pack_start(content, True, True, 0)

        self._enable_check = Gtk.CheckButton(label="Activar API local")
        self._enable_check.set_active(config["api_local"]["activa"])
        self._enable_handler = self._enable_check.connect("toggled", self._on_enable_toggled)
        content.pack_start(self._enable_check, False, False, 0)

        path = socket_path(os.environ.get("XDG_RUNTIME_DIR"))
        socket_text = f"Socket: {path}" if path else "Socket: no disponible (falta XDG_RUNTIME_DIR)"
        socket_label = Gtk.Label(label=socket_text, xalign=0, selectable=True)
        socket_label.set_margin_start(24)
        socket_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        content.pack_start(socket_label, False, False, 0)

        self._status_label = Gtk.Label(xalign=0)
        self._status_label.set_margin_start(24)
        self._status_label.set_line_wrap(True)
        self._status_label.set_no_show_all(True)
        content.pack_start(self._status_label, False, False, 0)

        server_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        server_row.pack_start(Gtk.Label(label="Servidor:", xalign=0), False, False, 0)
        self._server_combo = Gtk.ComboBoxText()
        self._server_combo.set_hexpand(True)
        self._server_combo_handler = self._server_combo.connect(
            "changed", self._on_server_combo_changed
        )
        server_row.pack_start(self._server_combo, True, True, 0)
        content.pack_start(server_row, False, False, 0)

        content.pack_start(self._build_rooms_section(), True, True, 0)
        content.pack_start(self._build_limits_section(), False, False, 0)
        content.pack_start(self._build_sessions_section(), True, True, 0)

        self._refresh_server_combo()
        self._refresh_sessions()
        self.show_all()
        self._status_label.hide()

    # -- State pushed by the app ----------------------------------------------------------

    def set_config(self, config: dict) -> None:
        """Sync changes made outside this tab (servers added/removed) keeping the selection."""
        self._config = config
        self._enable_check.handler_block(self._enable_handler)
        self._enable_check.set_active(config["api_local"]["activa"])
        self._enable_check.handler_unblock(self._enable_handler)
        self._refresh_server_combo()
        self._refresh_rooms_list()

    def set_known_rooms(self, servidor_id: str, rooms: list) -> None:
        self._known_rooms_by_server[servidor_id] = rooms

    def set_server_status(self, servidor_id: str, status: str, detail: str | None = None) -> None:
        self._server_status[servidor_id] = status
        self._refresh_server_combo()
        if servidor_id == self._selected_server_id:
            self._refresh_add_button()

    def set_status(self, text: str | None) -> None:
        """Error line under the switch (no XDG_RUNTIME_DIR, socket owned by another
        instance...); None clears it."""
        if text:
            self._status_label.set_markup(STATUS_ERROR_MARKUP.format(GLib.markup_escape_text(text)))
            self._status_label.show()
        else:
            self._status_label.set_text("")
            self._status_label.hide()

    def set_sessions(self, rows: list[tuple[str, str]]) -> None:
        """rows: (session_id, label), see describe_session."""
        self._sessions = list(rows)
        self._refresh_sessions()

    # -- Enable switch and server selector ------------------------------------------------

    def _emit_config_changed(self) -> None:
        self._callbacks["on_config_changed"](self._config)

    def _on_enable_toggled(self, check) -> None:
        self._config["api_local"]["activa"] = check.get_active()
        self._emit_config_changed()

    def _server_label(self, server: dict) -> str:
        connected = self._server_status.get(server["id"]) == STATUS_CONNECTED
        return server["nombre"] if connected else f"{server['nombre']} (desconectado)"

    def _refresh_server_combo(self) -> None:
        servers = self._config["servidores"]
        self._server_combo.handler_block(self._server_combo_handler)
        self._server_combo.remove_all()
        for server in servers:
            self._server_combo.append(server["id"], self._server_label(server))
        ids = [s["id"] for s in servers]
        keep = self._selected_server_id if self._selected_server_id in ids else None
        if keep is None and ids:
            keep = ids[0]
        self._server_combo.set_active_id(keep)
        self._server_combo.handler_unblock(self._server_combo_handler)
        if keep != self._selected_server_id:
            self._selected_server_id = keep
            self._refresh_rooms_list()
        else:
            self._refresh_add_button()

    def _on_server_combo_changed(self, combo) -> None:
        servidor_id = combo.get_active_id()
        if servidor_id != self._selected_server_id:
            self._selected_server_id = servidor_id
            self._refresh_rooms_list()

    # -- Exposed rooms -------------------------------------------------------------------

    def _build_rooms_section(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.pack_start(Gtk.Label(label="Salas expuestas", xalign=0), True, True, 0)
        for text in ("Leer", "Publicar"):
            column = Gtk.Label(label=text)
            column.set_size_request(70, -1)
            header.pack_start(column, False, False, 0)
        spacer = Gtk.Box()
        spacer.set_size_request(70, -1)
        header.pack_start(spacer, False, False, 0)
        box.pack_start(header, False, False, 0)

        self._rooms_list = Gtk.ListBox()
        self._rooms_list.set_selection_mode(Gtk.SelectionMode.NONE)
        placeholder = Gtk.Label(label="Este servidor no tiene salas expuestas.")
        placeholder.set_margin_top(16)
        placeholder.set_margin_bottom(16)
        placeholder.show()
        self._rooms_list.set_placeholder(placeholder)
        scroller = Gtk.ScrolledWindow()
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        scroller.set_min_content_height(100)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self._rooms_list)
        box.pack_start(scroller, True, True, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._add_button = Gtk.Button(label="+ Añadir sala")
        self._add_button.connect("clicked", lambda _b: self._add_room())
        add_row.pack_start(self._add_button, False, False, 0)
        self._add_hint = Gtk.Label(
            label="Conecta este servidor para poder añadir salas.", xalign=0
        )
        add_row.pack_start(self._add_hint, False, False, 0)
        box.pack_start(add_row, False, False, 0)
        return box

    def _build_exposure_row(self, exposure: dict) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_border_width(6)
        label = Gtk.Label(label=describe_exposure_room(exposure), xalign=0)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        row.pack_start(label, True, True, 0)

        read_check = Gtk.CheckButton()
        read_check.set_active(exposure["leer"])
        read_check.set_size_request(70, -1)
        post_check = Gtk.CheckButton()
        post_check.set_active(exposure["publicar"])
        post_check.set_size_request(70, -1)

        def on_permissions_toggled(_widget) -> None:
            set_exposure_permissions(
                self._config, exposure["id"], read_check.get_active(), post_check.get_active()
            )
            self._emit_config_changed()

        read_check.connect("toggled", on_permissions_toggled)
        post_check.connect("toggled", on_permissions_toggled)
        row.pack_start(read_check, False, False, 0)
        row.pack_start(post_check, False, False, 0)

        remove_button = Gtk.Button(label="Quitar")
        remove_button.get_style_context().add_class("destructive-action")
        remove_button.connect("clicked", lambda _b: self._remove_room(exposure["id"]))
        row.pack_start(remove_button, False, False, 0)
        return row

    def _refresh_rooms_list(self) -> None:
        for child in self._rooms_list.get_children():
            self._rooms_list.remove(child)
        for exposure in self._config["api_local"]["salas"]:
            if exposure["servidor_id"] == self._selected_server_id:
                list_row = Gtk.ListBoxRow()
                list_row.set_activatable(False)
                list_row.add(self._build_exposure_row(exposure))
                self._rooms_list.add(list_row)
        self._rooms_list.show_all()
        self._refresh_add_button()

    def _refresh_add_button(self) -> None:
        """Picking a room needs the server's room list, so it requires a connection."""
        connected = (
            self._selected_server_id is not None
            and self._server_status.get(self._selected_server_id) == STATUS_CONNECTED
        )
        self._add_button.set_sensitive(connected)
        self._add_hint.set_visible(not connected)

    def _add_room(self) -> None:
        servidor_id = self._selected_server_id
        if servidor_id is None:
            return
        known_rooms = self._known_rooms_by_server.get(servidor_id, [])
        room = open_room_picker(self.get_toplevel(), known_rooms)
        if room is None:
            return
        add_exposure(self._config, servidor_id, room)
        self._emit_config_changed()
        self._refresh_rooms_list()

    def _remove_room(self, exposure_id: str) -> None:
        remove_exposure(self._config, exposure_id)
        self._emit_config_changed()
        self._refresh_rooms_list()

    # -- Limits ---------------------------------------------------------------------------

    def _build_limits_section(self) -> Gtk.Grid:
        api = self._config["api_local"]
        grid = Gtk.Grid(column_spacing=8, row_spacing=6)

        grid.attach(Gtk.Label(label="Lectura máxima por consulta:", xalign=0), 0, 0, 1, 1)
        limit_combo = self._make_option_combo(
            API_READ_LIMIT_OPTIONS, api["max_mensajes_lectura"], str, "max_mensajes_lectura"
        )
        grid.attach(limit_combo, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="mensajes", xalign=0), 2, 0, 1, 1)

        grid.attach(Gtk.Label(label="Duración del token:", xalign=0), 0, 1, 1, 1)
        ttl_combo = self._make_option_combo(
            API_TTL_HOURS_OPTIONS, api["ttl_horas"], lambda hours: f"{hours} h", "ttl_horas"
        )
        grid.attach(ttl_combo, 1, 1, 1, 1)

        grid.attach(Gtk.Label(label="Marca en los mensajes:", xalign=0), 0, 2, 1, 1)
        grid.attach(Gtk.Label(label='"🤖 [<cliente>]" (fija)', xalign=0), 1, 2, 2, 1)
        return grid

    def _make_option_combo(self, options, current, format_option, config_key: str) -> Gtk.ComboBoxText:
        combo = Gtk.ComboBoxText()
        for option in options:
            combo.append(str(option), format_option(option))
        combo.set_active_id(str(current))

        def on_changed(widget) -> None:
            self._config["api_local"][config_key] = int(widget.get_active_id())
            self._emit_config_changed()

        combo.connect("changed", on_changed)
        return combo

    # -- Sessions -------------------------------------------------------------------------

    def _build_sessions_section(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(Gtk.Label(label="Sesiones activas", xalign=0), False, False, 0)
        self._sessions_list = Gtk.ListBox()
        self._sessions_list.set_selection_mode(Gtk.SelectionMode.NONE)
        placeholder = Gtk.Label(label="No hay sesiones activas.")
        placeholder.set_margin_top(12)
        placeholder.set_margin_bottom(12)
        placeholder.show()
        self._sessions_list.set_placeholder(placeholder)
        scroller = Gtk.ScrolledWindow()
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        scroller.set_min_content_height(80)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self._sessions_list)
        box.pack_start(scroller, True, True, 0)
        return box

    def _refresh_sessions(self) -> None:
        for child in self._sessions_list.get_children():
            self._sessions_list.remove(child)
        for session_id, text in self._sessions:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_border_width(6)
            label = Gtk.Label(label=text, xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.pack_start(label, True, True, 0)
            revoke_button = Gtk.Button(label="Revocar")
            revoke_button.connect(
                "clicked", lambda _b, sid=session_id: self._callbacks["on_revoke"](sid)
            )
            row.pack_start(revoke_button, False, False, 0)
            list_row = Gtk.ListBoxRow()
            list_row.set_activatable(False)
            list_row.add(row)
            self._sessions_list.add(list_row)
        self._sessions_list.show_all()
