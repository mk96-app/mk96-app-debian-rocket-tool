"""Settings tab "API local": the owner turns the local API on, picks which rooms are
exposed (per server) with per-room permissions (read, post, edit, delete, clean), sets the limits and sees/revokes the
active sessions. It only edits the config and reports through callbacks; the app owns
the server and the sessions. A permission the owner's Rocket.Chat user lacks in a room is
shown unticked and disabled, and its stored flag is left as it is."""

import logging
import os
from collections.abc import Callable, Iterable
from datetime import datetime

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.action_buttons import delete_button, edit_button
from mk96_app_debian_rocket_tool.api_approval_dialog import (
    NO_PREFIX_LABEL,
    build_prefix_combo,
    prefix_combo_template_id,
)
from mk96_app_debian_rocket_tool.config import (
    API_CLIPBOARD_SECONDS_OPTIONS,
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    describe_clipboard_seconds,
    describe_ttl,
    normalize_exposure,
    add_exposure,
    add_template,
    all_templates,
    find_exposure,
    find_template,
    is_builtin_template,
    remove_exposure,
    remove_template,
    set_default_template,
    set_exposure_enabled,
    set_exposure_permissions,
    update_template,
)
from mk96_app_debian_rocket_tool.gtk_helpers import open_room_picker
from mk96_app_debian_rocket_tool.local_api_server import socket_path
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CONFIG_KEYS,
    PERMISSION_READ,
    PERMISSIONS,
    Session,
    TemporaryGrant,
    available_permissions,
    exposure_permissions,
    render_prefix,
)
from mk96_app_debian_rocket_tool.rooms_table import (
    GRID_PERMISSIONS,
    PERMISSION_FULL_NAMES,
    RoomsTable,
    all_included,
    BUTTON_ROW_HEIGHT,
    bulk_include,
    check_state,
    darken_list,
    list_search_entry,
    placeholder_label,
    text_matches,
    unpadded_row,
)

logger = logging.getLogger(__name__)

SESSION_FIELD_SEPARATOR = " · "
ROOM_TYPE_DIRECT = "d"
SESSION_ROW_BORDER = 6  # px around each session row; its check column title repeats it
SESSION_ROW_HEIGHT = 48  # px of a session row (two lines and its buttons, Yaru)
SESSIONS_MIN_ROWS = 2  # the sessions list never shows fewer before scrolling
EXPOSED_ROOMS_ROWS = 4  # the exposed rooms list is this tall; more rooms scroll
# px of extra room above and below the lines between the tab's sections (less above)
SEPARATOR_GAP_TOP = 6
SEPARATOR_GAP_BOTTOM = 10
DEFAULTS_SECTION_TITLE = "Valores por defecto"
DEFAULTS_PAIR_GAP = 24  # px between the first and second pair of each defaults row
DEFAULTS_WINDOW_TITLE = "Valores por defecto"
MAX_READ_TOOLTIP = "Cuántos mensajes hacia atrás puede leer una sesión, como máximo"
CLIPBOARD_TOOLTIP = "Tras copiar un token, se borra del portapapeles pasado este tiempo si sigue ahí"
STATUS_CONNECTED = "conectado"
# Same colours as the servers tab (servers_window.STATUS_COLORS).
API_STATE_COLORS = {"running": "#2ec27e", "off": "#9a9996", "error": "#e01b24"}
API_OFF_TEXT = "Desactivada"
API_STARTING_TEXT = "Activa, sin escuchar todavía"
NO_SOCKET_TEXT = "no disponible (falta XDG_RUNTIME_DIR)"
CONNECT_SERVER_HINT = "Conecta el servidor"
ENABLE_ROOM_TOOLTIP = "Habilitada (si no, invisible para la API)"
ENABLE_ALL_ROOMS_TOOLTIP = "Habilitar o deshabilitar todas"
NO_EXPOSED_ROOMS_TEXT = "Este servidor no tiene salas expuestas."
NO_SESSIONS_TEXT = "No hay sesiones activas."
API_OFF_HINT = "Activa la API"
NO_SESSION_ROOMS_HINT = "Habilita una sala con permisos"
SESSION_ACTIVE_TOOLTIP = "Activa (desmarca para pausarla)"
SESSION_PAUSED_TOOLTIP = "Pausada: marca para reanudarla"
ACTIVATE_ALL_SESSIONS_TOOLTIP = "Activar o pausar todas"
ENABLE_LABEL = "Conectar"
DISABLE_LABEL = "Desconectar"
TEMPORARY_COUNT_TEXT = "+{} temporales"


NO_EXPIRY_TEXT = "sin caducidad"


def expiry_value(expires_at: datetime | None, now: datetime) -> str:
    """`HH:MM` in local time, with the date `dd/mm` when the expiry is not today
    (`dd/mm/yyyy` when it falls in another year); `sin caducidad` for a session that never
    expires."""
    if expires_at is None:
        return NO_EXPIRY_TEXT
    expires_local = expires_at.astimezone()
    if expires_local.date() == now.astimezone().date():
        return f"{expires_local:%H:%M}"
    if expires_local.year == now.astimezone().year:
        return f"{expires_local:%d/%m %H:%M}"
    return f"{expires_local:%d/%m/%Y %H:%M}"


def expiry_text(expires_at: datetime | None, now: datetime) -> str:
    """`caduca <expiry_value>`, or `sin caducidad` for a session that never expires."""
    if expires_at is None:
        return NO_EXPIRY_TEXT
    return f"caduca {expiry_value(expires_at, now)}"


def _temporary_text(temporary: Iterable[TemporaryGrant], now: datetime) -> str | None:
    """`+N temporales`, N = permissions across the temporary grants still active at `now`
    (pure: ended grants still in the list are skipped); None when there are none."""
    count = sum(
        len(grant.permissions)
        for grant in temporary
        if grant.expires_at is None or grant.expires_at > now
    )
    return TEMPORARY_COUNT_TEXT.format(count) if count else None


PAUSED_TEXT = "pausada"


def _room_count_text(count: int) -> str:
    if count == 0:
        return "sin salas"
    return "1 sala" if count == 1 else f"{count} salas"


def describe_session(session: Session, now: datetime) -> tuple[str, str]:
    """Two short lines for the session list: `client · origin` (the program, or `Manual`) and
    `pausada · N salas · +M temporales · caduca HH:MM`. `pausada` only for a paused session;
    `+M temporales` counts the permissions of the active temporary grants, only when there
    is any. The details (rooms, permissions, prefix, folder) are in the "Gestionar" window."""
    first = SESSION_FIELD_SEPARATOR.join((session.client_name, session.program))
    # Copy: a request thread may add a grant meanwhile.
    temporary = _temporary_text(list(session.temporary), now)
    second = SESSION_FIELD_SEPARATOR.join(
        filter(
            None,
            (
                PAUSED_TEXT if session.paused else None,
                _room_count_text(len(session.grants)),
                temporary,
                expiry_text(session.expires_at, now),
            ),
        )
    )
    return first, second


def describe_session_short(
    client_name: str,
    expires_at: datetime | None,
    now: datetime,
    temporary: Iterable[TemporaryGrant] = (),
    paused: bool = False,
) -> str:
    """Tray label: `client · caduca HH:MM`, same expiry rules as describe_session, with
    `pausada` after the client for a paused session, plus ` · +N temporales` when the
    session has active temporary grants (`temporary`)."""
    parts = [client_name] + ([PAUSED_TEXT] if paused else []) + [expiry_text(expires_at, now)]
    temporary_text = _temporary_text(temporary, now)
    if temporary_text is not None:
        parts.append(temporary_text)
    return SESSION_FIELD_SEPARATOR.join(parts)


def describe_exposure_room(exposure: dict) -> str:
    """`#room` for channels/private groups, `@person (DM)` for direct messages."""
    if exposure["room_type"] == ROOM_TYPE_DIRECT:
        return f"@{exposure['nombre']} (DM)"
    return f"#{exposure['nombre']}"


LOCK_SUFFIX = " 🔒"
EXAMPLE_CLIENT_NAME = "cliente"
EXAMPLE_MESSAGE = "mensaje"
# The example line is always this wide and cut with "…" past it: changing the prefix never
# resizes the window.
EXAMPLE_MAX_CHARS = 36


def _default_template(api_local: dict) -> dict | None:
    """The default prefix template, or None for "Sin prefijo" (also when the stored id is
    unknown)."""
    default_id = api_local.get("plantilla_defecto")
    return next((t for t in all_templates(api_local) if t["id"] == default_id), None)


def describe_defaults(api_local: dict) -> tuple[tuple[tuple[str, str], ...], ...]:
    """The session defaults as two rows of (title, value) pairs, shown in the tab under the
    rooms as an aligned table."""
    template = _default_template(api_local)
    prefix = template["nombre"] if template else NO_PREFIX_LABEL
    return (
        (
            ("Duración:", describe_ttl(api_local["ttl_horas"])),
            ("Máx. mensajes:", str(api_local["max_mensajes_lectura"])),
        ),
        (
            ("Prefijo:", prefix),
            ("Portapapeles:", describe_clipboard_seconds(api_local["portapapeles_segundos"])),
        ),
    )


def prefix_example(template_text: str | None) -> str:
    """How a message looks with that prefix template (None = no prefix)."""
    return f'Ej: "{render_prefix(template_text, EXAMPLE_CLIENT_NAME)}{EXAMPLE_MESSAGE}"'


def new_session_blocker(
    running: bool, exposures: list[dict], capabilities_for: Callable[[dict], frozenset[str]]
) -> str | None:
    """Why "+ Nueva sesión" is disabled (None: it is not): the API must be listening and
    some enabled room must have a permission to give (config and Rocket.Chat)."""
    if not running:
        return API_OFF_HINT
    if not any(e["habilitada"] and available_permissions(e, capabilities_for(e)) for e in exposures):
        return NO_SESSION_ROOMS_HINT
    return None


def enabled_rooms_text(enabled: int, total: int) -> str:
    """The line under the exposed rooms: how many the API can see."""
    return f"{enabled} de {total} habilitadas"


def flags_from_checks(active: dict[str, bool], capabilities: frozenset[str]) -> dict[str, bool]:
    """Config flags to save from a row of the exposed-rooms table ({permission: ticked}).
    Permissions the Rocket.Chat user lacks are left out, so their stored flag is never
    rewritten by the unticked checkbox that stands for them."""
    return {
        PERMISSION_CONFIG_KEYS[permission]: ticked
        for permission, ticked in active.items()
        if permission in capabilities
    }


def api_state_text(
    enabled: bool, running: bool, error: str | None, socket: str | None
) -> tuple[str, str]:
    """(text, colour key of API_STATE_COLORS) of the state shown next to the
    Activar/Desactivar button: listening (with the socket path), an error, off, or switched
    on but not listening yet."""
    if running:
        return f"Activa · {socket or NO_SOCKET_TEXT}", "running"
    if error:
        return error, "error"
    if not enabled:
        return API_OFF_TEXT, "off"
    return API_STARTING_TEXT, "off"


def _section_separator() -> Gtk.Separator:
    separator = Gtk.Separator()
    separator.set_margin_top(SEPARATOR_GAP_TOP)
    separator.set_margin_bottom(SEPARATOR_GAP_BOTTOM)
    return separator


def _icon_button(icon_name: str, tooltip: str) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
    button.set_tooltip_text(tooltip)
    return button


LIST_ADD_BUTTON_WIDTH = 150  # px, the same for "+ Añadir sala" and "+ Nueva sesión"
GO_BACK = object()  # "Atrás" in the permissions step of "+ Añadir sala"
ROOM_PERMISSIONS_DIALOG_WIDTH = 380
ROOM_PERMISSIONS_PER_ROW = 3  # 3 + 2 checkboxes, so they use the dialog's width


def _list_header(title: str, search: Gtk.SearchEntry, add_button: Gtk.Button) -> Gtk.Box:
    """A list's title row, the same in every section: the title on the left, then the search
    box and the add button together on the right, both with a fixed width."""
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    header.pack_start(_section_title(title), True, True, 0)
    add_button.set_size_request(LIST_ADD_BUTTON_WIDTH, -1)
    header.pack_end(add_button, False, False, 0)
    header.pack_end(search, False, False, 0)
    return header


def _filter_list(
    list_box: Gtk.ListBox, search: Gtk.SearchEntry, search_texts: dict[Gtk.ListBoxRow, str]
) -> None:
    """Show only the rows whose text (`search_texts`, kept up to date by whoever fills
    the list) contains what is typed in `search`, case-insensitive."""
    list_box.set_filter_func(
        lambda row: text_matches(search_texts.get(row, ""), search.get_text())
    )
    search.connect("search-changed", lambda _entry: list_box.invalidate_filter())


def _section_title(text: str) -> Gtk.Label:
    label = Gtk.Label(xalign=0)
    label.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
    return label


class LocalApiWindow(Gtk.Box):
    def __init__(self, config: dict, callbacks: dict):
        """callbacks: on_config_changed(config), on_revoke(session_id),
        capabilities_for(exposure) -> frozenset of permissions the Rocket.Chat user has
        there; optional (absent-safe): on_new_session(), on_copy_token(session_id),
        on_manage(session_id), on_pause(session_id, paused), on_opened() (the tab was
        shown)."""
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

        # Like Conectar/Desconectar in the servers tab: the button, then the state.
        self._api_running = False
        self._api_error: str | None = None
        self._socket_path = socket_path(os.environ.get("XDG_RUNTIME_DIR"))
        state_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        # Both labels live in a stack, which is as wide as the longest one: the button
        # keeps its size when its text changes.
        self._enable_button = Gtk.Button()
        self._enable_labels = Gtk.Stack()
        for text in (ENABLE_LABEL, DISABLE_LABEL):
            label = Gtk.Label(label=text)
            label.show()  # a stack only switches to a visible child
            self._enable_labels.add_named(label, text)
        self._enable_button.add(self._enable_labels)
        self._enable_button.connect("clicked", self._on_enable_clicked)
        state_row.pack_start(self._enable_button, False, False, 0)
        self._state_label = Gtk.Label(xalign=0, selectable=True)
        self._state_label.set_line_wrap(True)
        state_row.pack_start(self._state_label, True, True, 0)
        content.pack_start(state_row, False, False, 0)
        self._refresh_api_state()

        server_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        server_row.pack_start(Gtk.Label(label="Servidor:", xalign=0), False, False, 0)
        self._server_combo = Gtk.ComboBoxText()
        self._server_combo.set_hexpand(True)
        self._server_combo_handler = self._server_combo.connect(
            "changed", self._on_server_combo_changed
        )
        server_row.pack_start(self._server_combo, True, True, 0)
        content.pack_start(server_row, False, False, 0)
        content.pack_start(_section_separator(), False, False, 0)

        # The defaults window (and the template dialog it opens) while it is open.
        self._defaults_dialog: Gtk.Dialog | None = None
        content.pack_start(self._build_rooms_section(), False, False, 0)
        content.pack_start(_section_separator(), False, False, 0)
        content.pack_start(self._build_defaults_section(), False, False, 0)
        content.pack_start(_section_separator(), False, False, 0)
        content.pack_start(self._build_sessions_section(), True, True, 0)

        self._refresh_server_combo()
        self._refresh_sessions()
        self.show_all()
        # A notebook page is mapped when it becomes the visible tab.
        self.connect("map", lambda _widget: self._call_optional("on_opened"))

    # -- State pushed by the app ----------------------------------------------------------

    def set_config(self, config: dict) -> None:
        """Sync changes made outside this tab (servers added/removed) keeping the selection."""
        self._config = config
        self._refresh_api_state()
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

    def set_status(self, error: str | None, running: bool) -> None:
        """Whether the API is listening, and why it could not start (no XDG_RUNTIME_DIR,
        socket owned by another instance...; None: no error)."""
        self._api_error = error
        self._api_running = running
        self._refresh_api_state()
        self._refresh_new_session_button()

    def set_sessions(self, rows: list[tuple[str, tuple[str, str], bool]]) -> None:
        """rows: (session_id, (line1, line2), paused), see describe_session."""
        self._sessions = list(rows)
        self._refresh_sessions()

    # -- Enable switch and server selector ------------------------------------------------

    def _emit_config_changed(self) -> None:
        self._callbacks["on_config_changed"](self._config)

    def _on_enable_clicked(self, _button) -> None:
        api = self._config["api_local"]
        api["activa"] = not api["activa"]
        self._refresh_api_state()
        self._emit_config_changed()

    def _refresh_api_state(self) -> None:
        enabled = self._config["api_local"]["activa"]
        self._enable_labels.set_visible_child_name(DISABLE_LABEL if enabled else ENABLE_LABEL)
        text, color_key = api_state_text(
            enabled, self._api_running, self._api_error, self._socket_path
        )
        color = API_STATE_COLORS[color_key]
        escaped = GLib.markup_escape_text(text)
        self._state_label.set_markup(f'<span foreground="{color}">{escaped}</span>')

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
        """The exposed rooms of the selected server, in the shared rooms table: a check to
        enable each room (a disabled one is invisible to the API but keeps its permissions),
        its permissions (the config flags) and a bin button."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._add_button = Gtk.Button(label="+ Añadir sala")
        self._add_button.set_size_request(LIST_ADD_BUTTON_WIDTH, -1)
        self._add_button.connect("clicked", lambda _b: self._add_room())
        self._rooms_table = RoomsTable(
            [],
            {},
            self._capabilities_for,
            title_markup="<b>Salas expuestas</b>",
            # Here the owner sets the config flags themselves: any permission can be ticked.
            allowed_for=lambda _exposure: frozenset(PERMISSIONS),
            name_for=describe_exposure_room,
            always_includable=True,
            include_tooltip=ENABLE_ROOM_TOOLTIP,
            master_tooltip=ENABLE_ALL_ROOMS_TOOLTIP,
            count_text=enabled_rooms_text,
            header_widgets=[self._add_button],
            extra_titles=("",),
            row_extras=self._exposure_extras,
            empty_text=NO_EXPOSED_ROOMS_TEXT,
            min_rows=EXPOSED_ROOMS_ROWS,
            max_rows=EXPOSED_ROOMS_ROWS,
            row_height=BUTTON_ROW_HEIGHT,
            darker=True,
        )
        self._rooms_table.connect_row_changed(self._on_exposure_changed)
        box.pack_start(self._rooms_table.widget, False, False, 0)

        # Says why "+ Añadir sala" is disabled; shown under the list only then.
        self._add_hint = Gtk.Label(xalign=0)
        self._add_hint.set_markup(
            f'<span foreground="{API_STATE_COLORS["error"]}">{CONNECT_SERVER_HINT}</span>'
        )
        self._add_hint.set_no_show_all(True)
        box.pack_start(self._add_hint, False, False, 0)
        return box

    def _exposure_extras(self, exposure: dict) -> list[Gtk.Widget]:
        remove_button = delete_button("Eliminar")
        remove_button.connect("clicked", lambda _b: self._remove_room(exposure["id"]))
        return [remove_button]

    def _on_exposure_changed(self, exposure_id: str, enabled: bool, ticked: frozenset[str]) -> None:
        """The owner changed a row: save its enabled flag and its permission flags (those
        the Rocket.Chat user lacks keep their stored value, see flags_from_checks)."""
        exposure = find_exposure(self._config, exposure_id)
        if exposure is None:
            return
        active = {permission: permission in ticked for permission in PERMISSIONS}
        set_exposure_enabled(self._config, exposure_id, enabled)
        set_exposure_permissions(
            self._config, exposure_id, flags_from_checks(active, self._capabilities_for(exposure))
        )
        self._emit_config_changed()
        self._refresh_new_session_button()

    def _refresh_rooms_list(self) -> None:
        exposures = [
            e for e in self._config["api_local"]["salas"] if e["servidor_id"] == self._selected_server_id
        ]
        self._rooms_table.set_rooms(
            exposures,
            {e["id"]: exposure_permissions(e) for e in exposures},
            {e["id"] for e in exposures if e["habilitada"]},
        )
        self._refresh_add_button()
        self._refresh_new_session_button()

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
        # Two steps: the room, then its permissions; "Atrás" goes back to the room.
        while True:
            room = open_room_picker(self.get_toplevel(), known_rooms)
            if room is None:
                return
            permissions = self._ask_room_permissions(servidor_id, room)
            if permissions is not GO_BACK:
                break
        if permissions is None:
            return
        exposure = add_exposure(self._config, servidor_id, room)
        set_exposure_permissions(self._config, exposure["id"], permissions)
        self._emit_config_changed()
        self._refresh_rooms_list()

    def _ask_room_permissions(self, servidor_id: str, room: dict):
        """Second step of "+ Añadir sala": the permissions (config flags) of the new room,
        limited by what the Rocket.Chat user can do there. Returns the flags, GO_BACK
        ("Atrás") or None (cancelled)."""
        exposure = normalize_exposure(
            {
                "servidor_id": servidor_id,
                "room_id": room["room_id"],
                "room_type": room.get("tipo"),
                "nombre": room.get("nombre", ""),
            }
        )
        capabilities = self._capabilities_for(exposure)
        dialog = Gtk.Dialog(
            title="Permisos", transient_for=self.get_toplevel(), modal=True
        )
        dialog.set_default_size(ROOM_PERMISSIONS_DIALOG_WIDTH, -1)
        back = dialog.add_button("Atrás", Gtk.ResponseType.REJECT)
        # "Atrás" sits apart on the left, so it is not read as one of the closing choices.
        back.get_parent().set_child_secondary(back, True)
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        add = dialog.add_button("Añadir", Gtk.ResponseType.OK)
        add.get_style_context().add_class("suggested-action")
        box = dialog.get_content_area()
        box.set_spacing(12)
        box.set_border_width(18)
        box.pack_start(_section_title(describe_exposure_room(exposure)), False, False, 0)
        grid = Gtk.Grid(column_spacing=24, row_spacing=8, column_homogeneous=True)
        grid.set_margin_bottom(12)  # room between the permissions and the buttons
        box.pack_start(grid, False, False, 0)
        checks: dict[str, Gtk.CheckButton] = {}
        for index, (permission, _abbreviation, _full_name) in enumerate(GRID_PERMISSIONS):
            active, sensitive, tooltip = check_state(
                permission, permission == PERMISSION_READ, True, capabilities
            )
            check = Gtk.CheckButton(label=PERMISSION_FULL_NAMES[permission])
            check.set_active(active)
            check.set_sensitive(sensitive)
            check.set_tooltip_text(tooltip)
            row, column = divmod(index, ROOM_PERMISSIONS_PER_ROW)
            grid.attach(check, column, row, 1, 1)
            checks[permission] = check
        dialog.show_all()
        response = dialog.run()
        active = {permission: check.get_active() for permission, check in checks.items()}
        dialog.destroy()
        if response == Gtk.ResponseType.REJECT:
            return GO_BACK
        if response != Gtk.ResponseType.OK:
            return None
        return flags_from_checks(active, capabilities)

    def _remove_room(self, exposure_id: str) -> None:
        remove_exposure(self._config, exposure_id)
        self._emit_config_changed()
        self._refresh_rooms_list()

    # -- Session defaults -----------------------------------------------------------------

    def _build_defaults_section(self) -> Gtk.Box:
        """Small section under the rooms: the defaults as a borderless 2x2 table and a pencil (edit) button
        that opens the defaults window."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.pack_start(_section_title(DEFAULTS_SECTION_TITLE), True, True, 0)
        defaults_button = edit_button("Editar")
        defaults_button.connect("clicked", lambda _b: self._open_defaults_window())
        header.pack_end(defaults_button, False, False, 0)
        box.pack_start(header, False, False, 0)
        # Titles and values in their own columns, so both pairs of each row line up.
        self._defaults_summary = Gtk.Grid(column_spacing=6, row_spacing=2)
        self._defaults_summary.get_style_context().add_class("dim-label")
        box.pack_start(self._defaults_summary, False, False, 0)
        self._refresh_defaults_summary()
        return box

    def _refresh_defaults_summary(self) -> None:
        for child in self._defaults_summary.get_children():
            self._defaults_summary.remove(child)
        for row, pairs in enumerate(describe_defaults(self._config["api_local"])):
            for pair_index, (title, value) in enumerate(pairs):
                column = pair_index * 2
                title_label = Gtk.Label(label=title, xalign=0)
                value_label = Gtk.Label(label=value, xalign=0)
                if pair_index > 0:
                    title_label.set_margin_start(DEFAULTS_PAIR_GAP)
                self._defaults_summary.attach(title_label, column, row, 1, 1)
                self._defaults_summary.attach(value_label, column + 1, row, 1, 1)
        self._defaults_summary.show_all()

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

        # The prefix gets a block of its own under a line: its combo shows only the
        # template names, its buttons sit next to it and the example line shows the text.
        prefix_separator = Gtk.Separator()
        prefix_separator.set_margin_top(4)
        grid.attach(prefix_separator, 0, 3, 2, 1)
        grid.attach(_section_title("Prefijo"), 0, 4, 2, 1)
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
        grid.attach(prefix_row, 0, 5, 2, 1)
        self._prefix_example = Gtk.Label(xalign=0)
        self._prefix_example.set_ellipsize(Pango.EllipsizeMode.END)
        self._prefix_example.set_width_chars(EXAMPLE_MAX_CHARS)
        self._prefix_example.set_max_width_chars(EXAMPLE_MAX_CHARS)
        self._prefix_example.get_style_context().add_class("dim-label")
        grid.attach(self._prefix_example, 0, 6, 2, 1)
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
        combo = build_prefix_combo(
            self._prefix_templates, default["id"] if default else None, with_text=False
        )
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
        """Like the rooms table: a master check over a check per session (on: active, off:
        paused), the session's two lines (dim while paused) and its buttons."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._sessions_search = list_search_entry()
        self._new_session_button = Gtk.Button(label="+ Nueva sesión")
        self._new_session_button.connect(
            "clicked", lambda _b: self._call_optional("on_new_session")
        )
        box.pack_start(
            _list_header("Sesiones", self._sessions_search, self._new_session_button),
            False,
            False,
            0,
        )
        self._session_check_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        titles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        titles.set_margin_start(SESSION_ROW_BORDER + 1)
        self._sessions_master = Gtk.CheckButton()
        self._sessions_master.set_tooltip_text(ACTIVATE_ALL_SESSIONS_TOOLTIP)
        self._sessions_master_handler = self._sessions_master.connect(
            "toggled", self._on_sessions_master_toggled
        )
        self._session_check_column.add_widget(self._sessions_master)
        titles.pack_start(self._sessions_master, False, False, 0)
        box.pack_start(titles, False, False, 0)
        self._sessions_list = Gtk.ListBox()
        self._sessions_list.set_selection_mode(Gtk.SelectionMode.NONE)
        darken_list(self._sessions_list)
        self._session_search_texts: dict[Gtk.ListBoxRow, str] = {}
        _filter_list(self._sessions_list, self._sessions_search, self._session_search_texts)
        self._sessions_search.connect(
            "search-changed", lambda _entry: self._update_sessions_master()
        )
        self._sessions_list.set_placeholder(placeholder_label(NO_SESSIONS_TEXT))
        self._sessions_scroller = Gtk.ScrolledWindow()
        self._sessions_scroller.set_shadow_type(Gtk.ShadowType.IN)
        self._sessions_scroller.set_min_content_height(SESSIONS_MIN_ROWS * SESSION_ROW_HEIGHT)
        self._sessions_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._sessions_scroller.add(self._sessions_list)
        box.pack_start(self._sessions_scroller, True, True, 0)
        # Says why "+ Nueva sesión" is disabled; shown under the list only then.
        self._new_session_hint = Gtk.Label(xalign=0)
        self._new_session_hint.set_no_show_all(True)
        box.pack_start(self._new_session_hint, False, False, 0)
        return box

    def _refresh_new_session_button(self) -> None:
        blocker = new_session_blocker(
            self._api_running, self._config["api_local"]["salas"], self._capabilities_for
        )
        self._new_session_button.set_sensitive(blocker is None)
        self._new_session_hint.set_visible(blocker is not None)
        if blocker is not None:
            color = API_STATE_COLORS["error"]
            self._new_session_hint.set_markup(f'<span foreground="{color}">{blocker}</span>')

    def _visible_session_ids(self) -> list[str]:
        query = self._sessions_search.get_text()
        return [
            session_id
            for session_id, (line1, _line2), _paused in self._sessions
            if text_matches(line1, query)
        ]

    def _active_session_ids(self) -> frozenset[str]:
        return frozenset(session_id for session_id, _lines, paused in self._sessions if not paused)

    def _update_sessions_master(self) -> None:
        visible = self._visible_session_ids()
        all_ids = [session_id for session_id, _lines, _paused in self._sessions]
        with self._sessions_master.handler_block(self._sessions_master_handler):
            self._sessions_master.set_active(
                all_included(self._active_session_ids(), visible, all_ids)
            )
        self._sessions_master.set_sensitive(bool(visible))

    def _on_sessions_master_toggled(self, master: Gtk.CheckButton) -> None:
        """Activate or pause every session the search shows."""
        active = self._active_session_ids()
        all_ids = [session_id for session_id, _lines, _paused in self._sessions]
        wanted = bulk_include(active, self._visible_session_ids(), all_ids, master.get_active())
        for session_id in all_ids:
            if (session_id in wanted) != (session_id in active):
                self._set_session_paused(session_id, session_id not in wanted)

    def _set_session_paused(self, session_id: str, paused: bool) -> None:
        # Deferred: the app redraws the list, which must not happen inside the check's own
        # "toggled" signal.
        GLib.idle_add(lambda: self._call_optional("on_pause", session_id, paused) and False)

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
        self._session_search_texts.clear()
        for session_id, (line1, line2), paused in self._sessions:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_border_width(SESSION_ROW_BORDER)
            active_check = Gtk.CheckButton()
            active_check.set_active(not paused)
            active_check.set_valign(Gtk.Align.CENTER)
            active_check.set_tooltip_text(SESSION_PAUSED_TOOLTIP if paused else SESSION_ACTIVE_TOOLTIP)
            active_check.connect(
                "toggled",
                lambda check, sid=session_id: self._set_session_paused(sid, not check.get_active()),
            )
            self._session_check_column.add_widget(active_check)
            row.pack_start(active_check, False, False, 0)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            texts.set_sensitive(not paused)  # greyed out while paused, like an excluded room
            first = Gtk.Label(label=line1, xalign=0)
            first.set_ellipsize(Pango.EllipsizeMode.END)
            second = Gtk.Label(label=line2, xalign=0)
            second.set_ellipsize(Pango.EllipsizeMode.END)
            second.get_style_context().add_class("dim-label")
            texts.pack_start(first, False, False, 0)
            texts.pack_start(second, False, False, 0)
            row.pack_start(texts, True, True, 0)
            copy_button = _icon_button("edit-copy-symbolic", "Copiar token")
            copy_button.set_valign(Gtk.Align.CENTER)
            copy_button.connect(
                "clicked",
                lambda _b, sid=session_id: self._call_optional("on_copy_token", sid),
            )
            row.pack_start(copy_button, False, False, 0)
            manage_button = edit_button("Gestionar")
            manage_button.set_valign(Gtk.Align.CENTER)
            manage_button.connect(
                "clicked", lambda _b, sid=session_id: self._call_optional("on_manage", sid)
            )
            row.pack_start(manage_button, False, False, 0)
            revoke_button = delete_button("Revocar")
            revoke_button.set_valign(Gtk.Align.CENTER)
            revoke_button.connect(
                "clicked", lambda _b, sid=session_id: self._callbacks["on_revoke"](sid)
            )
            row.pack_start(revoke_button, False, False, 0)
            list_row = unpadded_row(row)
            self._session_search_texts[list_row] = line1  # client and origin
            self._sessions_list.add(list_row)
        self._sessions_list.show_all()
        self._update_sessions_master()
        # Rebuilding resets the scroll; put it back once the new rows are allocated.

        def restore_scroll() -> bool:
            adjustment.set_value(scroll)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(restore_scroll)
