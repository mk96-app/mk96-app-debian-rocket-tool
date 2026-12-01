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

from mk96_app_debian_rocket_tool.api_approval_dialog import NO_PREFIX_LABEL, short_path
from mk96_app_debian_rocket_tool.config import (
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    add_exposure,
    add_template,
    all_templates,
    find_template,
    is_builtin_template,
    remove_exposure,
    remove_template,
    set_default_template,
    set_exposure_permissions,
    update_template,
)
from mk96_app_debian_rocket_tool.gtk_helpers import open_room_picker
from mk96_app_debian_rocket_tool.local_api_server import socket_path
from mk96_app_debian_rocket_tool.local_api_sessions import Session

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
    session: Session, exposures_by_id: dict[str, dict], home: str, now: datetime
) -> tuple[str, str]:
    """Two lines for the session list: `client   Program · Folder` and
    `#room (leer, publicar), ... · prefijo <text|sin prefijo> · caduca HH:MM`. A room that
    is no longer in the config is shown by its id."""
    first = f"{session.client_name}   {session.program}{SESSION_FIELD_SEPARATOR}" + short_path(
        session.cwd, home
    )
    rooms = []
    for room_id, grant in session.grants.items():
        exposure = exposures_by_id.get(room_id)
        name = describe_exposure_room(exposure) if exposure is not None else room_id
        permissions = ", ".join(
            label for label, allowed in (("leer", grant.read), ("publicar", grant.post)) if allowed
        )
        rooms.append(f"{name} ({permissions})")
    prefix = session.options.prefix_template
    second = SESSION_FIELD_SEPARATOR.join(
        (
            ", ".join(rooms),
            f"prefijo {prefix.strip()}" if prefix is not None else NO_PREFIX_LABEL.lower(),
            _expiry_text(session.expires_at, now),
        )
    )
    return first, second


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
        """callbacks: on_config_changed(config), on_revoke(session_id)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._config = config
        self._callbacks = callbacks
        self._known_rooms_by_server: dict[str, list] = {}
        self._server_status: dict[str, str] = {}
        self._selected_server_id: str | None = None
        self._sessions: list[tuple[str, tuple[str, str]]] = []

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
        content.pack_start(self._build_templates_section(), False, False, 0)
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
        self._refresh_templates()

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

    def set_sessions(self, rows: list[tuple[str, tuple[str, str]]]) -> None:
        """rows: (session_id, (line1, line2)), see describe_session."""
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

        grid.attach(Gtk.Label(label="Lectura máxima por defecto:", xalign=0), 0, 0, 1, 1)
        limit_combo = self._make_option_combo(
            API_READ_LIMIT_OPTIONS, api["max_mensajes_lectura"], str, "max_mensajes_lectura"
        )
        grid.attach(limit_combo, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="mensajes", xalign=0), 2, 0, 1, 1)

        grid.attach(Gtk.Label(label="Duración por defecto:", xalign=0), 0, 1, 1, 1)
        ttl_combo = self._make_option_combo(
            API_TTL_HOURS_OPTIONS, api["ttl_horas"], lambda hours: f"{hours} h", "ttl_horas"
        )
        grid.attach(ttl_combo, 1, 1, 1, 1)

        return grid

    # -- Prefix templates -----------------------------------------------------------------

    def _build_templates_section(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(Gtk.Label(label="Plantillas de prefijo", xalign=0), False, False, 0)
        self._templates_list = Gtk.ListBox()
        self._templates_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        placeholder = Gtk.Label(label="No hay plantillas: los mensajes no llevarán prefijo.")
        placeholder.set_margin_top(8)
        placeholder.set_margin_bottom(8)
        placeholder.show()
        self._templates_list.set_placeholder(placeholder)
        self._templates_list.connect("selected-rows-changed", lambda _l: self._refresh_template_buttons())
        scroller = Gtk.ScrolledWindow()
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        scroller.set_min_content_height(70)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self._templates_list)
        box.pack_start(scroller, True, True, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_button = Gtk.Button(label="+ Añadir")
        add_button.connect("clicked", lambda _b: self._add_template())
        self._edit_template_button = Gtk.Button(label="Editar")
        self._edit_template_button.connect("clicked", lambda _b: self._edit_template())
        self._delete_template_button = Gtk.Button(label="Borrar")
        self._delete_template_button.get_style_context().add_class("destructive-action")
        self._delete_template_button.connect("clicked", lambda _b: self._delete_template())
        for button in (add_button, self._edit_template_button, self._delete_template_button):
            buttons.pack_start(button, False, False, 0)
        box.pack_start(buttons, False, False, 0)

        default_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        default_row.pack_start(Gtk.Label(label="Plantilla por defecto:", xalign=0), False, False, 0)
        self._default_template_combo = Gtk.ComboBoxText()
        self._default_template_handler = self._default_template_combo.connect(
            "changed", self._on_default_template_changed
        )
        default_row.pack_start(self._default_template_combo, False, False, 0)
        box.pack_start(default_row, False, False, 0)

        self._template_row_ids: dict[Gtk.ListBoxRow, str] = {}
        self._refresh_templates()
        return box

    def _refresh_templates(self, select_id: str | None = None) -> None:
        """Rebuilds the list and the default combo from the current config."""
        templates = all_templates(self._config["api_local"])
        if select_id is None:
            select_id = self._selected_template_id()
        self._template_row_ids = {}
        for child in self._templates_list.get_children():
            self._templates_list.remove(child)
        for template in templates:
            label = Gtk.Label(label=f"{template['nombre']} — {template['texto']}", xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_margin_top(4)
            label.set_margin_bottom(4)
            label.set_margin_start(6)
            list_row = Gtk.ListBoxRow()
            list_row.add(label)
            self._templates_list.add(list_row)
            self._template_row_ids[list_row] = template["id"]
            if template["id"] == select_id:
                self._templates_list.select_row(list_row)
        self._templates_list.show_all()

        combo = self._default_template_combo
        combo.handler_block(self._default_template_handler)
        combo.remove_all()
        for template in templates:
            combo.append(template["id"], template["nombre"])
        combo.append("", NO_PREFIX_LABEL)
        current = self._config["api_local"]["plantilla_defecto"]
        combo.set_active_id(current if find_template(self._config, current) else "")
        combo.handler_unblock(self._default_template_handler)
        self._refresh_template_buttons()

    def _selected_template_id(self) -> str | None:
        row = self._templates_list.get_selected_row()
        return self._template_row_ids.get(row) if row is not None else None

    def _refresh_template_buttons(self) -> None:
        selected = self._selected_template_id()
        editable = selected is not None and not is_builtin_template(selected)
        self._edit_template_button.set_sensitive(editable)
        self._delete_template_button.set_sensitive(editable)

    def _ask_template(self, title: str, nombre: str = "", texto: str = "") -> tuple[str, str] | None:
        dialog = Gtk.Dialog(title=title, transient_for=self.get_toplevel(), modal=True)
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        accept = dialog.add_button("Guardar", Gtk.ResponseType.OK)
        accept.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        grid = Gtk.Grid(column_spacing=8, row_spacing=6)
        grid.set_border_width(12)
        name_entry = Gtk.Entry(text=nombre, activates_default=True, hexpand=True)
        text_entry = Gtk.Entry(text=texto, activates_default=True, hexpand=True)
        grid.attach(Gtk.Label(label="Nombre:", xalign=0), 0, 0, 1, 1)
        grid.attach(name_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Texto:", xalign=0), 0, 1, 1, 1)
        grid.attach(text_entry, 1, 1, 1, 1)
        hint = Gtk.Label(label="Usa {cliente} para el nombre del cliente", xalign=0)
        hint.get_style_context().add_class("dim-label")
        grid.attach(hint, 1, 2, 1, 1)
        dialog.get_content_area().add(grid)
        dialog.show_all()

        def validate(*_args) -> None:
            accept.set_sensitive(bool(name_entry.get_text().strip()) and bool(text_entry.get_text()))

        name_entry.connect("changed", validate)
        text_entry.connect("changed", validate)
        validate()
        response = dialog.run()
        result = (name_entry.get_text().strip(), text_entry.get_text())
        dialog.destroy()
        return result if response == Gtk.ResponseType.OK else None

    def _add_template(self) -> None:
        answer = self._ask_template("Añadir plantilla")
        if answer is None:
            return
        template = add_template(self._config, *answer)
        self._emit_config_changed()
        self._refresh_templates(select_id=template["id"])

    def _edit_template(self) -> None:
        template_id = self._selected_template_id()
        template = find_template(self._config, template_id) if template_id else None
        if template is None:
            return
        answer = self._ask_template("Editar plantilla", template["nombre"], template["texto"])
        if answer is None:
            return
        update_template(self._config, template_id, *answer)
        self._emit_config_changed()
        self._refresh_templates(select_id=template_id)

    def _delete_template(self) -> None:
        template_id = self._selected_template_id()
        if template_id is None:
            return
        remove_template(self._config, template_id)
        self._emit_config_changed()
        self._refresh_templates()

    def _on_default_template_changed(self, combo) -> None:
        set_default_template(self._config, combo.get_active_id() or None)
        self._emit_config_changed()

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
        for session_id, (line1, line2) in self._sessions:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_border_width(6)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            first = Gtk.Label(label=line1, xalign=0)
            first.set_ellipsize(Pango.EllipsizeMode.END)
            second = Gtk.Label(label=line2, xalign=0)
            second.set_ellipsize(Pango.EllipsizeMode.END)
            second.get_style_context().add_class("dim-label")
            texts.pack_start(first, False, False, 0)
            texts.pack_start(second, False, False, 0)
            row.pack_start(texts, True, True, 0)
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
