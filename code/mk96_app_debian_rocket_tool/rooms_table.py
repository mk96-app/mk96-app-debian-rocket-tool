"""The rooms-with-permissions table shared by the local API windows.

One look everywhere ("Crear sesión", "Solicitud de acceso", "Gestionar sesión" and the
"Salas expuestas" list of the API tab): a header with the title, a search box and optional
buttons; a row of column titles (a master include check, the permission abbreviations and
any extra columns); then a framed list with one row per room: an include check, the name,
one check per permission and the extra widgets (a bin button, a "Hasta" date...). A room
that is not included keeps its ticks, greyed out. The pure helpers below hold the rules, so
they are tested without a display.
"""

from collections.abc import Callable, Collection, Sequence

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CLEAN,
    PERMISSION_DELETE,
    PERMISSION_EDIT,
    PERMISSION_POST,
    PERMISSION_READ,
    exposure_permissions,
)

# Permission columns of the rooms grids (name, header abbreviation, full name shown as the
# header tooltip). Short headers keep the columns narrow. A permission without a column is
# never ticked from a grid.
GRID_PERMISSIONS = (
    (PERMISSION_READ, "R", "Leer"),
    (PERMISSION_POST, "W", "Publicar"),
    (PERMISSION_EDIT, "Ed", "Editar"),
    (PERMISSION_DELETE, "Rm", "Borrar"),
    (PERMISSION_CLEAN, "Cls", "Limpiar"),
)
# Every permission column of the rooms tables has this width, so the columns are evenly
# spaced whatever the abbreviation ("Cls" is wider than a checkbox).
PERMISSION_COLUMN_WIDTH = 36  # px; fits a short header and a checkbox
PERMISSION_FULL_NAMES = {permission: full_name for permission, _abbr, full_name in GRID_PERMISSIONS}
MISSING_CAPABILITY_TOOLTIP = "Tu usuario de Rocket.Chat no tiene este permiso"

LIST_SEARCH_WIDTH_CHARS = 14
LIST_SEARCH_PLACEHOLDER = "Buscar"
ROOMS_VISIBLE_ROWS = 6  # default: past this many rooms the list scrolls
PLAIN_ROW_HEIGHT = 25  # px of a row of checkboxes (Yaru); rows are measured when shown
BUTTON_ROW_HEIGHT = 42  # px of a row with a button (a bin...)
PLACEHOLDER_MARGIN = 12  # px above and below the text of an empty list
PLACEHOLDER_HEIGHT = 2 * PLACEHOLDER_MARGIN + 17  # px; 17: one line of text (Yaru)
ROOM_ROW_BORDER = 4
ROOM_ROW_SPACING = 12
INCLUDE_TOOLTIP = "Incluir en la sesión"
NOTHING_TO_INCLUDE_TOOLTIP = "Sin permisos disponibles"
INCLUDE_ALL_TOOLTIP = "Incluir o quitar todas"
NO_MATCH_TEXT = "Ninguna sala coincide"
NO_ROOMS_TEXT = "No hay salas expuestas"

# The theme pads list rows; without it the column titles (outside the list) line up with
# the checks whatever the theme.
ROOM_ROW_CSS = Gtk.CssProvider()
ROOM_ROW_CSS.load_from_data(b"row { padding: 0; }")
# Inside a notebook page the page and a list share one background colour; this darkens the
# list a little, as a list looks against a dialog's background.
DARKER_LIST_CSS = Gtk.CssProvider()
DARKER_LIST_CSS.load_from_data(b"list { background-color: shade(@theme_bg_color, 0.78); }")

RowChangedFn = Callable[[str, bool, frozenset[str]], None]


def check_state(
    permission: str, ticked: bool, editable: bool, capabilities: frozenset[str]
) -> tuple[bool, bool, str]:
    """(active, sensitive, tooltip) of one rooms-grid checkbox. The tooltip is the
    permission's full name (the column header is only an abbreviation). A permission the
    Rocket.Chat user lacks is always unticked and insensitive, and its tooltip adds
    MISSING_CAPABILITY_TOOLTIP, whatever is ticked or stored in the config."""
    full_name = PERMISSION_FULL_NAMES[permission]
    if permission not in capabilities:
        return False, False, f"{full_name}: {MISSING_CAPABILITY_TOOLTIP}"
    return ticked, editable, full_name


def text_matches(name: str, query: str) -> bool:
    """Whether a row (a room name, a session) passes a list's search box: the query
    anywhere in it, case-insensitive; an empty query matches every row."""
    return query.strip().lower() in name.lower()


def list_search_entry() -> Gtk.SearchEntry:
    """The search box of the app's lists, the same size everywhere."""
    entry = Gtk.SearchEntry()
    entry.set_placeholder_text(LIST_SEARCH_PLACEHOLDER)
    entry.set_width_chars(LIST_SEARCH_WIDTH_CHARS)
    entry.set_valign(Gtk.Align.CENTER)
    return entry


def rooms_count_text(included: int, total: int) -> str:
    """The line under the rooms list: how many rooms go into the session."""
    return f"{included} de {total} salas"


def bulk_include(
    included: frozenset[str], visible: Collection[str], includable: Collection[str], include: bool
) -> frozenset[str]:
    """Included room ids after the master check is switched on (`include`) or off: only the
    rooms the search shows (`visible`) that can get some permission (`includable`) change."""
    targets = set(visible) & set(includable)
    return frozenset(included | targets) if include else frozenset(included - targets)


def all_included(
    included: frozenset[str], visible: Collection[str], includable: Collection[str]
) -> bool:
    """State of the master include check: on when every room the search shows that can
    get some permission is included (off when there is none)."""
    targets = set(visible) & set(includable)
    return bool(targets) and targets <= included


def included_selection(
    selection: dict[str, frozenset[str]], included: Collection[str]
) -> dict[str, frozenset[str]]:
    """{room id: ticked permissions} counting only included rooms: an excluded room keeps
    its ticks on screen but gives nothing."""
    return {
        room_id: permissions if room_id in included else frozenset()
        for room_id, permissions in selection.items()
    }


def shared_column_groups(extra_columns: int) -> list[Gtk.SizeGroup]:
    """One horizontal size group per permission column and per extra column."""
    return [
        Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for _ in range(len(GRID_PERMISSIONS) + extra_columns)
    ]


def visible_rows(count: int, min_rows: int, max_rows: int) -> tuple[int, bool]:
    """(rows the list is tall enough for, whether it scrolls): as many as there are, never
    fewer than `min_rows` (so the window never shrinks below them) nor more than
    `max_rows` (past them the list scrolls at that height)."""
    return max(min_rows, min(count, max_rows)), count > max_rows


def darken_list(list_box: Gtk.ListBox) -> None:
    """See DARKER_LIST_CSS: for lists inside a notebook page."""
    list_box.get_style_context().add_provider(
        DARKER_LIST_CSS, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def placeholder_label(text: str) -> Gtk.Label:
    """Dim text a list shows when it has no rows (or none matches the search)."""
    label = Gtk.Label(label=text)
    label.set_margin_top(PLACEHOLDER_MARGIN)
    label.set_margin_bottom(PLACEHOLDER_MARGIN)
    label.get_style_context().add_class("dim-label")
    label.show()
    return label


def unpadded_row(child: Gtk.Widget) -> Gtk.ListBoxRow:
    """A non-activatable list row without the theme's padding (see ROOM_ROW_CSS)."""
    list_row = Gtk.ListBoxRow()
    list_row.set_activatable(False)
    list_row.get_style_context().add_provider(ROOM_ROW_CSS, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    list_row.add(child)
    return list_row


class RoomsTable:
    """See the module docstring. `rooms` are exposure-like dicts ("id" and whatever
    `name_for`, `allowed_for` and `capabilities_for` read); rows start at `checks` ({room
    id: permissions}). A permission can be ticked when the room is included, `allowed_for`
    allows it (the config flags by default) and the Rocket.Chat user has it
    (`capabilities_for`). The list is as tall as its rows, between `min_rows` and
    `max_rows` (see visible_rows), so a window never grows past max_rows nor shrinks below
    min_rows; with min_rows == max_rows its height never changes. `widget` is what to
    pack."""

    def __init__(
        self,
        rooms: list[dict],
        checks: dict[str, frozenset[str]],
        capabilities_for: Callable[[dict], frozenset[str]],
        included: bool | Collection[str] = False,
        *,
        title_markup: str = "<b>Salas</b>",
        allowed_for: Callable[[dict], frozenset[str]] = exposure_permissions,
        name_for: Callable[[dict], str] = lambda room: room["nombre"],
        with_include: bool = True,
        always_includable: bool = False,
        include_tooltip: str = INCLUDE_TOOLTIP,
        master_tooltip: str = INCLUDE_ALL_TOOLTIP,
        searchable: bool = True,
        count_text: Callable[[int, int], str] | None = rooms_count_text,
        header_widgets: Sequence[Gtk.Widget] = (),
        extra_titles: Sequence[str] = (),
        row_extras: Callable[[dict], list[Gtk.Widget]] | None = None,
        column_groups: Sequence[Gtk.SizeGroup] | None = None,
        empty_text: str = NO_ROOMS_TEXT,
        min_rows: int = 0,
        max_rows: int = ROOMS_VISIBLE_ROWS,
        row_height: int = PLAIN_ROW_HEIGHT,
        darker: bool = False,
    ):
        """`included`: True for every room that can get a permission, False for none, or
        the ids to include. Without `with_include` every row counts as included and there
        is no include column. With `always_includable` the include check never depends on
        the permissions (the config's own enabled flag, kept while the server is
        disconnected). `count_text(included, total)` is the line under the list
        (None: no line). `header_widgets` go right of the search box; `row_extras(room)`
        gives one widget per `extra_titles` column, after the permissions. Tables stacked
        in one window pass the same `column_groups` (one size group per permission and
        extra column, see shared_column_groups) so their columns line up. `row_height`:
        the expected height of a row (the real one is measured once there are rows), used
        for the list's height. `darker`: inside a notebook page (see darken_list)."""
        self._capabilities_for = capabilities_for
        self._allowed_for = allowed_for
        self._name_for = name_for
        self._with_include = with_include
        self._always_includable = always_includable
        self._include_tooltip = include_tooltip
        self._count_text = count_text
        self._row_extras = row_extras
        self._empty_text = empty_text
        self._min_rows = min_rows
        self._max_rows = max_rows
        self._row_height = row_height
        self._changed_callbacks: list[Callable[[], None]] = []
        self._row_callbacks: list[RowChangedFn] = []
        self._quiet = False  # set while the table itself changes checks (no row callbacks)
        groups = list(column_groups or shared_column_groups(len(extra_titles)))
        self._columns = groups[: len(GRID_PERMISSIONS)]
        self._extra_columns = groups[len(GRID_PERMISSIONS) :]
        self._include_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._search = list_search_entry()
        self._master_check = Gtk.CheckButton()
        self._master_check.set_tooltip_text(master_tooltip)
        self._master_handler = self._master_check.connect("toggled", self._on_master_toggled)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(xalign=0)  # no line wrap: a wrapping label asks for extra height
        title.set_markup(title_markup)
        header.pack_start(title, True, True, 0)
        for widget in reversed(header_widgets):
            header.pack_end(widget, False, False, 0)
        if searchable:
            header.pack_end(self._search, False, False, 0)
        self.widget.pack_start(header, False, False, 0)
        self.widget.pack_start(self._column_titles(extra_titles), False, False, 0)
        self._list = Gtk.ListBox()
        self._list.set_selection_mode(Gtk.SelectionMode.NONE)
        if darker:
            darken_list(self._list)
        self._list.set_filter_func(
            lambda row: text_matches(self._row_names.get(row, ""), self._search.get_text())
        )
        self._search.connect("search-changed", self._on_search_changed)
        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_shadow_type(Gtk.ShadowType.IN)
        self._scroll.add(self._list)
        self.widget.pack_start(self._scroll, True, True, 0)
        self._count_label = Gtk.Label(xalign=0)
        self._count_label.get_style_context().add_class("dim-label")
        self._count_label.set_no_show_all(count_text is None)
        self.widget.pack_start(self._count_label, False, False, 0)
        self.set_rooms(rooms, checks, included)

    # -- Public ----------------------------------------------------------------------

    def connect_changed(self, callback: Callable[[], None]) -> None:
        """`callback()` runs whenever what selection() returns may have changed."""
        self._changed_callbacks.append(callback)

    def connect_row_changed(self, callback: RowChangedFn) -> None:
        """`callback(room_id, included, ticked)` runs when the owner changes a row (its
        include check, one of its permissions, or the master check); never for the table's
        own changes (building it, refresh_capabilities)."""
        self._row_callbacks.append(callback)

    def selection(self) -> dict[str, frozenset[str]]:
        """{room id: ticked permissions}, empty for excluded rooms."""
        return included_selection(
            {room_id: self._ticked(room_id) for room_id in self._permission_checks},
            self._included(),
        )

    def set_rooms(
        self,
        rooms: list[dict],
        checks: dict[str, frozenset[str]],
        included: bool | Collection[str] = False,
    ) -> None:
        """Rebuild the rows (e.g. after the config or the session changed); the search
        text and the scroll position are kept."""
        adjustment = self._scroll.get_vadjustment()
        scroll = adjustment.get_value()
        self._rooms = list(rooms)
        self._include_checks: dict[str, Gtk.CheckButton] = {}
        self._permission_checks: dict[str, dict[str, Gtk.CheckButton]] = {}
        self._row_names: dict[Gtk.ListBoxRow, str] = {}
        self._row_ids: dict[Gtk.ListBoxRow, str] = {}
        for child in self._list.get_children():
            self._list.remove(child)
        self._list.set_placeholder(placeholder_label(NO_MATCH_TEXT if rooms else self._empty_text))
        self._quiet = True
        try:
            for room in self._rooms:
                list_row = unpadded_row(self._build_row(room, checks.get(room["id"], frozenset())))
                self._row_names[list_row] = self._name_for(room)
                self._row_ids[list_row] = room["id"]
                self._list.add(list_row)
            self._apply_capabilities()
            if included is True:
                included = self._includable()
            self._set_included(frozenset(included or ()))
        finally:
            self._quiet = False
        self._list.show_all()
        self._set_scroll_policy()
        self._update_state()
        # Removing the rows reset the scroll; put it back once the new ones are allocated.
        GLib.idle_add(lambda: adjustment.set_value(scroll) or GLib.SOURCE_REMOVE)

    def refresh_capabilities(self) -> None:
        """Main thread: apply the current capabilities (whenever a new snapshot arrives). A
        lost permission is unticked; one that comes back is enabled but left unticked. A
        room left with no permission it could get is excluded."""
        self._quiet = True
        try:
            self._apply_capabilities()
        finally:
            self._quiet = False
        self._update_state()

    # -- Building --------------------------------------------------------------------

    def _column_titles(self, extra_titles: Sequence[str]) -> Gtk.Box:
        """The master include check over the include checks, the permission abbreviations
        and the extra titles over their columns (same size groups as the rows). The margins
        match the list's frame and row border, so each one sits over its column."""
        titles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=ROOM_ROW_SPACING)
        titles.set_margin_start(ROOM_ROW_BORDER + 1)
        titles.set_margin_end(ROOM_ROW_BORDER + 1)
        if self._with_include:
            self._include_column.add_widget(self._master_check)
            titles.pack_start(self._master_check, False, False, 0)
        titles.pack_start(Gtk.Box(), True, True, 0)  # over the names
        for (_permission, abbreviation, full_name), column in zip(GRID_PERMISSIONS, self._columns):
            title = Gtk.Label(xalign=0.5)
            title.set_markup(f"<b>{abbreviation}</b>")
            title.set_size_request(PERMISSION_COLUMN_WIDTH, -1)
            title.set_tooltip_text(full_name)
            column.add_widget(title)
            titles.pack_start(title, False, False, 0)
        for text, column in zip(extra_titles, self._extra_columns):
            title = Gtk.Label(xalign=0)
            title.set_markup(f"<b>{text}</b>" if text else "")
            column.add_widget(title)
            titles.pack_start(title, False, False, 0)
        return titles

    def _build_row(self, room: dict, ticked: frozenset[str]) -> Gtk.Box:
        room_id = room["id"]
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=ROOM_ROW_SPACING)
        row.set_border_width(ROOM_ROW_BORDER)
        include_check = Gtk.CheckButton()
        include_check.set_active(not self._with_include)
        include_check.connect("toggled", lambda _c: self._on_include_toggled(room))
        self._include_checks[room_id] = include_check
        if self._with_include:
            self._include_column.add_widget(include_check)
            row.pack_start(include_check, False, False, 0)
        name = Gtk.Label(label=self._name_for(room), xalign=0)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_tooltip_text(self._name_for(room))
        row.pack_start(name, True, True, 0)
        row_checks: dict[str, Gtk.CheckButton] = {}
        for (permission, _abbreviation, _full_name), column in zip(GRID_PERMISSIONS, self._columns):
            check = Gtk.CheckButton()
            check.set_active(permission in ticked)
            check.set_halign(Gtk.Align.CENTER)
            check.connect("toggled", lambda _c: self._on_permission_toggled(room_id))
            # Centred in a column-wide cell instead of being stretched to the column width.
            cell = Gtk.Box()
            cell.pack_start(check, True, False, 0)
            column.add_widget(cell)
            row.pack_start(cell, False, False, 0)
            row_checks[permission] = check
        self._permission_checks[room_id] = row_checks
        extras = self._row_extras(room) if self._row_extras is not None else []
        for widget, column in zip(extras, self._extra_columns):
            widget.set_valign(Gtk.Align.CENTER)
            column.add_widget(widget)
            row.pack_start(widget, False, False, 0)
        return row

    def _set_scroll_policy(self) -> None:
        """The list's height (see visible_rows). Rows always get at least `row_height` and
        the first one is measured, so the height fits whole rows whatever the theme."""
        rows = self._list.get_children()
        row_height = self._row_height
        if rows:
            row_height = max(row_height, rows[0].get_preferred_height().natural_height)
        for row in rows:
            row.set_size_request(-1, row_height)
        shown, _scrolls = visible_rows(len(rows), self._min_rows, self._max_rows)
        # Always AUTOMATIC: with NEVER, GTK ignores the minimum content height. The
        # scrollbar only shows past `shown` rows, since the list is exactly that tall.
        self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        if shown:
            self._scroll.set_min_content_height(shown * row_height)
        else:  # no rows and no minimum: as tall as the placeholder
            self._scroll.set_min_content_height(PLACEHOLDER_HEIGHT)

    # -- State -----------------------------------------------------------------------

    def _ticked(self, room_id: str) -> frozenset[str]:
        row = self._permission_checks[room_id]
        return frozenset(p for p, check in row.items() if check.get_active())

    def _included(self) -> frozenset[str]:
        return frozenset(i for i, check in self._include_checks.items() if check.get_active())

    def _includable(self) -> frozenset[str]:
        return frozenset(i for i, check in self._include_checks.items() if check.get_sensitive())

    def _visible_ids(self) -> list[str]:
        query = self._search.get_text()
        return [i for row, i in self._row_ids.items() if text_matches(self._row_names[row], query)]

    def _set_included(self, included: frozenset[str]) -> None:
        if not self._with_include:
            return
        for room_id, check in self._include_checks.items():
            check.set_active(room_id in included)  # toggled -> _on_include_toggled

    def _apply_capabilities(self) -> None:
        for room in self._rooms:
            include_check = self._include_checks[room["id"]]
            capabilities = self._capabilities_for(room)
            includable = self._always_includable or bool(self._allowed_for(room) & capabilities)
            if self._with_include:
                include_check.set_sensitive(includable)
                include_check.set_tooltip_text(
                    self._include_tooltip if includable else NOTHING_TO_INCLUDE_TOOLTIP
                )
                if not includable:
                    include_check.set_active(False)
            self._apply_row_state(room)

    def _apply_row_state(self, room: dict) -> None:
        """Permission checks of one row: editable only when the room is included,
        `allowed_for` allows the permission and the Rocket.Chat user has it (check_state)."""
        included = self._include_checks[room["id"]].get_active()
        allowed = self._allowed_for(room)
        capabilities = self._capabilities_for(room)
        for permission, check in self._permission_checks[room["id"]].items():
            active, sensitive, tooltip = check_state(
                permission, check.get_active(), included and permission in allowed, capabilities
            )
            check.set_active(active)
            check.set_sensitive(sensitive)
            check.set_tooltip_text(tooltip)

    def _on_search_changed(self, _entry) -> None:
        self._list.invalidate_filter()
        self._update_state()

    def _on_master_toggled(self, master: Gtk.CheckButton) -> None:
        self._set_included(
            bulk_include(
                self._included(), self._visible_ids(), self._includable(), master.get_active()
            )
        )

    def _on_include_toggled(self, room: dict) -> None:
        self._apply_row_state(room)
        self._notify_row(room["id"])
        self._update_state()

    def _on_permission_toggled(self, room_id: str) -> None:
        self._notify_row(room_id)
        self._emit_changed()

    def _notify_row(self, room_id: str) -> None:
        if self._quiet:
            return
        included = self._include_checks[room_id].get_active()
        for callback in self._row_callbacks:
            callback(room_id, included, self._ticked(room_id))

    def _update_state(self) -> None:
        """Count line and master check, then tell the window."""
        included = self._included()
        visible, includable = self._visible_ids(), self._includable()
        if self._count_text is not None:
            self._count_label.set_text(self._count_text(len(included), len(self._rooms)))
        # Blocked: following the rows must not include or exclude them all again.
        with self._master_check.handler_block(self._master_handler):
            self._master_check.set_active(all_included(included, visible, includable))
        self._master_check.set_sensitive(bool(set(visible) & includable))
        self._emit_changed()

    def _emit_changed(self) -> None:
        for callback in self._changed_callbacks:
            callback()
