"""Settings tab "API local": the owner turns the local API on, picks which rooms are
exposed (per server) with per-room permissions (read, post, edit, delete, clean), sets the limits and sees/revokes the
active sessions. It only edits the config and reports through callbacks; the app owns
the server and the sessions. A permission the owner's Rocket.Chat user lacks in a room is
shown unticked and disabled, and its stored flag is left as it is."""

import logging
import os
from datetime import datetime

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    GRID_PERMISSIONS,
    NO_PREFIX_LABEL,
    build_prefix_combo,
    check_state,
    prefix_combo_template_id,
    short_path,
)
from mk96_app_debian_rocket_tool.config import (
    API_CLIPBOARD_SECONDS_OPTIONS,
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    describe_clipboard_seconds,
    describe_ttl,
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
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CONFIG_KEYS,
    PERMISSIONS,
    Session,
    render_prefix,
)

logger = logging.getLogger(__name__)

SESSION_FIELD_SEPARATOR = " · "
ROOM_TYPE_DIRECT = "d"
ROOM_ROW_BORDER = 6  # px around each exposed-room row; the column header repeats it
ROOM_ROW_SPACING = 8
PERMISSION_COLUMN_WIDTH = 36  # px; fits a short header and a checkbox
TABLES_GAP = 14  # px of extra room above and below the lines between the tab's sections
DEFAULTS_SECTION_TITLE = "Valores por defecto"
DEFAULTS_WINDOW_TITLE = "Valores por defecto de sesión"
MAX_READ_TOOLTIP = "Cuántos mensajes hacia atrás puede leer una sesión, como máximo"
CLIPBOARD_TOOLTIP = "Tras copiar un token, se borra del portapapeles pasado este tiempo si sigue ahí"
STATUS_CONNECTED = "conectado"
STATUS_ERROR_MARKUP = '<span foreground="#c01c28">{}</span>'


def _expiry_text(expires_at: datetime | None, now: datetime) -> str:
    """`caduca HH:MM` in local time, with the date `dd/mm` when the expiry is not today
    (`dd/mm/yyyy` when it falls in another year); `sin caducidad` for a session that never
    expires."""
    if expires_at is None:
        return "sin caducidad"
    expires_local = expires_at.astimezone()
    if expires_local.date() == now.astimezone().date():
        when = f"{expires_local:%H:%M}"
    elif expires_local.year == now.astimezone().year:
        when = f"{expires_local:%d/%m %H:%M}"
    else:
        when = f"{expires_local:%d/%m/%Y %H:%M}"
    return f"caduca {when}"


def describe_session(
    session: Session, exposures_by_id: dict[str, dict], home: str, now: datetime
) -> tuple[str, str]:
    """Two lines for the session list: `client   Program · Folder` and
    `#room (leer, publicar), ... · prefijo <text|sin prefijo> · caduca HH:MM`, each room
    with its granted permissions in PERMISSIONS order (leer, publicar, editar, borrar,
    limpiar). A room that is no longer in the config is shown by its id."""
    first = f"{session.client_name}   {session.program}{SESSION_FIELD_SEPARATOR}" + short_path(
        session.cwd, home
    )
    rooms = []
    for room_id, grant in session.grants.items():
        exposure = exposures_by_id.get(room_id)
        name = describe_exposure_room(exposure) if exposure is not None else room_id
        permissions = ", ".join(
            PERMISSION_CONFIG_KEYS[p] for p in PERMISSIONS if grant.allows(p)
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


def describe_session_short(client_name: str, expires_at: datetime | None, now: datetime) -> str:
    """Tray label: `client · caduca HH:MM`, same expiry rules as describe_session."""
    return SESSION_FIELD_SEPARATOR.join((client_name, _expiry_text(expires_at, now)))


def describe_exposure_room(exposure: dict) -> str:
    """`#room` for channels/private groups, `@person (DM)` for direct messages."""
    if exposure["room_type"] == ROOM_TYPE_DIRECT:
        return f"@{exposure['nombre']} (DM)"
    return f"#{exposure['nombre']}"


LOCK_SUFFIX = " 🔒"
EXAMPLE_CLIENT_NAME = "claude-code"
EXAMPLE_MESSAGE = "este es tu mensaje"


def _default_template(api_local: dict) -> dict | None:
    """The default prefix template, or None for "Sin prefijo" (also when the stored id is
    unknown)."""
    default_id = api_local.get("plantilla_defecto")
    return next((t for t in all_templates(api_local) if t["id"] == default_id), None)


def describe_defaults(api_local: dict) -> str:
    """One short line with the session defaults, shown in the tab under the rooms."""
    template = _default_template(api_local)
    prefix = template["nombre"] if template else NO_PREFIX_LABEL
    return SESSION_FIELD_SEPARATOR.join(
        (
            f"Duración: {describe_ttl(api_local['ttl_horas'])}",
            f"Máx. mensajes: {api_local['max_mensajes_lectura']}",
            f"Prefijo: {prefix}",
            f"Portapapeles: {describe_clipboard_seconds(api_local['portapapeles_segundos'])}",
        )
    )


def prefix_example(template_text: str | None) -> str:
    """How a message looks with that prefix template (None = no prefix)."""
    return f'Ejemplo: "{render_prefix(template_text, EXAMPLE_CLIENT_NAME)}{EXAMPLE_MESSAGE}"'


def flags_from_checks(active: dict[str, bool], capabilities: frozenset[str]) -> dict[str, bool]:
    """Config flags to save from a row of the exposed-rooms table ({permission: ticked}).
    Permissions the Rocket.Chat user lacks are left out, so their stored flag is never
    rewritten by the unticked checkbox that stands for them."""
    return {
        PERMISSION_CONFIG_KEYS[permission]: ticked
        for permission, ticked in active.items()
        if permission in capabilities
    }


def _section_separator() -> Gtk.Separator:
    separator = Gtk.Separator()
    separator.set_margin_top(TABLES_GAP)
    separator.set_margin_bottom(TABLES_GAP)
    return separator


def _icon_button(icon_name: str, tooltip: str) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
    button.set_tooltip_text(tooltip)
    return button


def _section_title(text: str) -> Gtk.Label:
    label = Gtk.Label(xalign=0)
    label.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
    return label


class LocalApiWindow(Gtk.Box):
    def __init__(self, config: dict, callbacks: dict):
        """callbacks: on_config_changed(config), on_revoke(session_id),
        capabilities_for(exposure) -> frozenset of permissions the Rocket.Chat user has
        there; optional (absent-safe): on_new_session(), on_copy_token(session_id),
        on_renew(session_id), on_opened() (the tab was shown)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._config = config
        self._callbacks = callbacks
        self._capabilities_for = callbacks["capabilities_for"]
        self._known_rooms_by_server: dict[str, list] = {}
        self._server_status: dict[str, str] = {}
        self._selected_server_id: str | None = None
        self._sessions: list[tuple[str, tuple[str, str], bool]] = []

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

        # The defaults window (and the template dialog it opens) while it is open.
        self._defaults_dialog: Gtk.Dialog | None = None
        content.pack_start(self._build_rooms_section(), True, True, 0)
        content.pack_start(_section_separator(), False, False, 0)
        content.pack_start(self._build_defaults_section(), False, False, 0)
        content.pack_start(_section_separator(), False, False, 0)
        content.pack_start(self._build_sessions_section(), True, True, 0)

        self._refresh_server_combo()
        self._refresh_sessions()
        self.show_all()
        self._status_label.hide()
        # A notebook page is mapped when it becomes the visible tab.
        self.connect("map", lambda _widget: self._call_optional("on_opened"))

    # -- State pushed by the app ----------------------------------------------------------

    def set_config(self, config: dict) -> None:
        """Sync changes made outside this tab (servers added/removed) keeping the selection."""
        self._config = config
        self._enable_check.handler_block(self._enable_handler)
        self._enable_check.set_active(config["api_local"]["activa"])
        self._enable_check.handler_unblock(self._enable_handler)
        self._refresh_server_combo()
        self._refresh_rooms_list()
        self._refresh_defaults_summary()

    def set_known_rooms(self, servidor_id: str, rooms: list) -> None:
        self._known_rooms_by_server[servidor_id] = rooms

    def refresh_capabilities(self) -> None:
        """A new Rocket.Chat capabilities snapshot arrived: redraw the exposed rooms."""
        self._refresh_rooms_list()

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

    def set_sessions(self, rows: list[tuple[str, tuple[str, str], bool]]) -> None:
        """rows: (session_id, (line1, line2), can_renew), see describe_session; can_renew
        for sessions that have an expiry. Every session's token can be copied."""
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
        # The header and every room row share one width per column (size groups), so each
        # abbreviation sits centred over its checkboxes; the header gets the rows' border.
        self._permission_columns = [
            Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in GRID_PERMISSIONS
        ]
        self._remove_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=ROOM_ROW_SPACING)
        header.set_margin_start(ROOM_ROW_BORDER)
        header.set_margin_end(ROOM_ROW_BORDER)
        header.pack_start(_section_title("Salas expuestas"), True, True, 0)
        for (_permission, abbreviation, full_name), column in zip(
            GRID_PERMISSIONS, self._permission_columns
        ):
            title = Gtk.Label(label=abbreviation)
            title.set_tooltip_text(full_name)
            title.set_size_request(PERMISSION_COLUMN_WIDTH, -1)
            title.set_xalign(0.5)
            column.add_widget(title)
            header.pack_start(title, False, False, 0)
        spacer = Gtk.Box()
        self._remove_column.add_widget(spacer)
        header.pack_start(spacer, False, False, 0)
        box.pack_start(header, False, False, 0)
        self._rooms_header = header
        self._rooms_header_spacer = spacer

        self._rooms_list = Gtk.ListBox()
        self._rooms_list.connect("size-allocate", lambda *_args: self._align_rooms_header())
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

    def _align_rooms_header(self) -> None:
        """Line the header's right edge up with the rows' "Quitar" buttons. The list's
        frame and row padding come from the desktop theme, so the header's end margin is
        corrected from the real positions instead of a fixed number of pixels."""
        buttons = [w for w in self._remove_column.get_widgets() if isinstance(w, Gtk.Button)]
        if not buttons or not buttons[0].get_mapped():
            return
        container = self._rooms_header.get_parent()
        button = buttons[0]
        button_x, _y = button.translate_coordinates(container, 0, 0)
        button_right = button_x + button.get_allocated_width()
        margin = max(0, container.get_allocated_width() - button_right)
        if margin == self._rooms_header.get_margin_end():
            return
        # Deferred: changing a margin while the list is being allocated would re-enter layout.
        GLib.idle_add(lambda: self._rooms_header.set_margin_end(margin) and False)

    def _build_exposure_row(self, exposure: dict) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=ROOM_ROW_SPACING)
        row.set_border_width(ROOM_ROW_BORDER)
        label = Gtk.Label(label=describe_exposure_room(exposure), xalign=0)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        row.pack_start(label, True, True, 0)

        capabilities = self._capabilities_for(exposure)
        checks: dict[str, Gtk.CheckButton] = {}
        cells: list[Gtk.Box] = []
        for (permission, _abbreviation, _full_name), column in zip(
            GRID_PERMISSIONS, self._permission_columns
        ):
            stored = exposure[PERMISSION_CONFIG_KEYS[permission]]
            active, sensitive, tooltip = check_state(permission, stored, True, capabilities)
            check = Gtk.CheckButton()
            check.set_active(active)
            check.set_sensitive(sensitive)
            check.set_tooltip_text(tooltip)
            # A check button draws its box at its left edge, so it is centred inside a
            # column-wide cell instead of being stretched to the column width.
            check.set_halign(Gtk.Align.CENTER)
            # Natural height only: stretched to the row, its focus ring became a tall
            # outline that the row clipped at the top.
            check.set_valign(Gtk.Align.CENTER)
            cell = Gtk.Box()
            cell.pack_start(check, True, False, 0)
            column.add_widget(cell)
            cells.append(cell)
            checks[permission] = check

        def on_permissions_toggled(_widget) -> None:
            active = {permission: check.get_active() for permission, check in checks.items()}
            set_exposure_permissions(
                self._config, exposure["id"], flags_from_checks(active, capabilities)
            )
            self._emit_config_changed()

        for check in checks.values():
            check.connect("toggled", on_permissions_toggled)
        for cell in cells:
            row.pack_start(cell, False, False, 0)

        remove_button = Gtk.Button(label="Quitar")
        remove_button.get_style_context().add_class("destructive-action")
        remove_button.connect("clicked", lambda _b: self._remove_room(exposure["id"]))
        self._remove_column.add_widget(remove_button)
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

    # -- Session defaults -----------------------------------------------------------------

    def _build_defaults_section(self) -> Gtk.Box:
        """Small section under the rooms: the defaults in one line and an "Editar" button
        that opens the defaults window."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.pack_start(_section_title(DEFAULTS_SECTION_TITLE), True, True, 0)
        edit_button = Gtk.Button(label="Editar")
        edit_button.connect("clicked", lambda _b: self._open_defaults_window())
        header.pack_end(edit_button, False, False, 0)
        box.pack_start(header, False, False, 0)
        self._defaults_summary = Gtk.Label(xalign=0)
        self._defaults_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self._defaults_summary.get_style_context().add_class("dim-label")
        box.pack_start(self._defaults_summary, False, False, 0)
        self._refresh_defaults_summary()
        return box

    def _refresh_defaults_summary(self) -> None:
        summary = describe_defaults(self._config["api_local"])
        self._defaults_summary.set_text(summary)
        self._defaults_summary.set_tooltip_text(summary)

    def _open_defaults_window(self) -> None:
        """Modal window: duration, read limit, clipboard clearing time and prefix. Built from the current config on
        every opening; every change is saved at once, as in the tab."""
        api = self._config["api_local"]
        dialog = Gtk.Dialog(
            title=DEFAULTS_WINDOW_TITLE, transient_for=self.get_toplevel(), modal=True
        )
        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        self._defaults_dialog = dialog
        grid = Gtk.Grid(column_spacing=8, row_spacing=8)
        grid.set_border_width(12)

        grid.attach(Gtk.Label(label="Duración:", xalign=0), 0, 0, 1, 1)
        ttl_combo = self._make_option_combo(
            API_TTL_HOURS_OPTIONS, api["ttl_horas"], describe_ttl, "ttl_horas"
        )
        ttl_combo.set_halign(Gtk.Align.START)
        grid.attach(ttl_combo, 1, 0, 1, 1)

        read_label = Gtk.Label(label="Máx. mensajes:", xalign=0)
        read_label.set_tooltip_text(MAX_READ_TOOLTIP)
        grid.attach(read_label, 0, 1, 1, 1)
        read_combo = self._make_option_combo(
            API_READ_LIMIT_OPTIONS, api["max_mensajes_lectura"], str, "max_mensajes_lectura"
        )
        read_combo.set_tooltip_text(MAX_READ_TOOLTIP)
        read_combo.set_halign(Gtk.Align.START)
        grid.attach(read_combo, 1, 1, 1, 1)

        clipboard_label = Gtk.Label(label="Borrar portapapeles:", xalign=0)
        clipboard_label.set_tooltip_text(CLIPBOARD_TOOLTIP)
        grid.attach(clipboard_label, 0, 2, 1, 1)
        clipboard_combo = self._make_option_combo(
            API_CLIPBOARD_SECONDS_OPTIONS,
            api["portapapeles_segundos"],
            describe_clipboard_seconds,
            "portapapeles_segundos",
        )
        clipboard_combo.set_tooltip_text(CLIPBOARD_TOOLTIP)
        clipboard_combo.set_halign(Gtk.Align.START)
        grid.attach(clipboard_combo, 1, 2, 1, 1)
        same_width = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for combo in (ttl_combo, read_combo, clipboard_combo):
            same_width.add_widget(combo)

        grid.attach(Gtk.Label(label="Prefijo:", xalign=0), 0, 3, 1, 1)
        prefix_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._prefix_slot = Gtk.Box()
        prefix_row.pack_start(self._prefix_slot, True, True, 0)
        add_button = _icon_button("list-add-symbolic", "Añadir plantilla")
        add_button.connect("clicked", lambda _b: self._add_template())
        self._edit_template_button = _icon_button(
            "document-edit-symbolic", "Editar plantilla (solo las tuyas)"
        )
        self._edit_template_button.connect("clicked", lambda _b: self._edit_template())
        self._remove_template_button = _icon_button(
            "user-trash-symbolic", "Quitar plantilla (solo las tuyas)"
        )
        self._remove_template_button.connect("clicked", lambda _b: self._delete_template())
        for button in (add_button, self._edit_template_button, self._remove_template_button):
            prefix_row.pack_start(button, False, False, 0)
        grid.attach(prefix_row, 1, 3, 1, 1)
        self._prefix_example = Gtk.Label(xalign=0)
        self._prefix_example.get_style_context().add_class("dim-label")
        grid.attach(self._prefix_example, 1, 4, 1, 1)
        self._rebuild_prefix_combo()

        dialog.get_content_area().add(grid)
        dialog.show_all()
        dialog.run()
        dialog.destroy()
        self._defaults_dialog = None
        self._refresh_defaults_summary()

    def _rebuild_prefix_combo(self) -> None:
        """(Re)create the prefix combo from the config: built-ins (with a lock), the
        owner's templates and "Sin prefijo". Choosing one makes it the default. A combo
        never grows the window however many templates there are."""
        api = self._config["api_local"]
        self._prefix_templates = [
            dict(t, nombre=t["nombre"] + LOCK_SUFFIX) if is_builtin_template(t["id"]) else t
            for t in all_templates(api)
        ]
        for child in self._prefix_slot.get_children():
            child.destroy()
        default = _default_template(api)
        combo = build_prefix_combo(self._prefix_templates, default["id"] if default else None)
        combo.connect("changed", lambda _c: self._on_prefix_changed())
        self._prefix_combo = combo
        self._prefix_slot.pack_start(combo, True, True, 0)
        combo.show()
        self._update_prefix_controls()

    def _selected_template(self) -> dict | None:
        template_id = prefix_combo_template_id(self._prefix_combo)
        return next((t for t in self._prefix_templates if t["id"] == template_id), None)

    def _on_prefix_changed(self) -> None:
        template = self._selected_template()
        set_default_template(self._config, template["id"] if template else None)
        self._emit_config_changed()
        self._update_prefix_controls()

    def _update_prefix_controls(self) -> None:
        template = self._selected_template()
        own = template is not None and not is_builtin_template(template["id"])
        self._edit_template_button.set_sensitive(own)
        self._remove_template_button.set_sensitive(own)
        self._prefix_example.set_text(prefix_example(template["texto"] if template else None))

    def _ask_template(self, title: str, nombre: str = "", texto: str = "") -> tuple[str, str] | None:
        # Opened from the defaults window, so it sits on top of it.
        dialog = Gtk.Dialog(title=title, transient_for=self._defaults_dialog, modal=True)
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
        """A new template becomes the default, so the combo shows it right away."""
        answer = self._ask_template("Añadir plantilla")
        if answer is None:
            return
        template = add_template(self._config, *answer)
        set_default_template(self._config, template["id"])
        self._emit_config_changed()
        self._rebuild_prefix_combo()

    def _edit_template(self) -> None:
        selected = self._selected_template()
        template = find_template(self._config, selected["id"]) if selected else None
        if template is None or is_builtin_template(template["id"]):
            return
        answer = self._ask_template("Editar plantilla", template["nombre"], template["texto"])
        if answer is None:
            return
        update_template(self._config, template["id"], *answer)
        self._emit_config_changed()
        self._rebuild_prefix_combo()

    def _delete_template(self) -> None:
        """Removing the default template leaves "Sin prefijo" as the default."""
        template = self._selected_template()
        if template is None or is_builtin_template(template["id"]):
            return
        remove_template(self._config, template["id"])
        self._emit_config_changed()
        self._rebuild_prefix_combo()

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
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.pack_start(_section_title("Sesiones"), True, True, 0)
        new_button = Gtk.Button(label="+ Nueva sesión")
        new_button.connect("clicked", lambda _b: self._call_optional("on_new_session"))
        header.pack_start(new_button, False, False, 0)
        box.pack_start(header, False, False, 0)
        self._sessions_list = Gtk.ListBox()
        self._sessions_list.set_selection_mode(Gtk.SelectionMode.NONE)
        placeholder = Gtk.Label(label="No hay sesiones activas.")
        placeholder.set_margin_top(12)
        placeholder.set_margin_bottom(12)
        placeholder.show()
        self._sessions_list.set_placeholder(placeholder)
        self._sessions_scroller = Gtk.ScrolledWindow()
        self._sessions_scroller.set_shadow_type(Gtk.ShadowType.IN)
        self._sessions_scroller.set_min_content_height(80)
        self._sessions_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._sessions_scroller.add(self._sessions_list)
        box.pack_start(self._sessions_scroller, True, True, 0)
        return box

    def _call_optional(self, name: str, *args) -> None:
        """Callbacks the app may not provide yet are ignored."""
        callback = self._callbacks.get(name)
        if callback is not None:
            callback(*args)

    def _refresh_sessions(self) -> None:
        adjustment = self._sessions_scroller.get_vadjustment()
        scroll = adjustment.get_value()
        for child in self._sessions_list.get_children():
            self._sessions_list.remove(child)
        for session_id, (line1, line2), can_renew in self._sessions:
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
            copy_button = Gtk.Button(label="Copiar token")
            copy_button.connect(
                "clicked",
                lambda _b, sid=session_id: self._call_optional("on_copy_token", sid),
            )
            row.pack_start(copy_button, False, False, 0)
            if can_renew:
                renew_button = Gtk.Button(label="Renovar")
                renew_button.connect(
                    "clicked",
                    lambda _b, sid=session_id: self._call_optional("on_renew", sid),
                )
                row.pack_start(renew_button, False, False, 0)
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
        # Rebuilding resets the scroll; put it back once the new rows are allocated.

        def restore_scroll() -> bool:
            adjustment.set_value(scroll)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(restore_scroll)
