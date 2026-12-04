"""Approval dialog for local API sessions.

The app opens it (main thread, via GLib.idle_add) when a local program asks for a
session: the owner allows or denies it and picks which exposed rooms it can use, and
with which permissions. A permission the owner's Rocket.Chat user lacks in a room is shown
unticked and disabled.
It only collects the decision; creating the session is up to whoever opens it.
"""

import logging
from collections.abc import Callable, Collection
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.config import (
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    NO_EXPIRY,
    describe_ttl,
)
from mk96_app_debian_rocket_tool.local_api_routes import (
    ApprovalRequest,
    CapabilitiesFn,
    SessionRequestOptions,
)
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CLEAN,
    PERMISSION_DELETE,
    PERMISSION_EDIT,
    PERMISSION_POST,
    PERMISSION_READ,
    Grant,
    SessionOptions,
    available_permissions,
    exposure_permissions,
)

logger = logging.getLogger(__name__)

APPROVAL_TIMEOUT_S = 60
DECISION_ALLOWED = "ALLOWED"
DECISION_DENIED = "DENIED"
DECISION_TIMEOUT = "TIMEOUT"
CHAIN_SEPARATOR = " ← "
UNKNOWN_PROCESS = "desconocido"
UNKNOWN_FOLDER = "desconocida"
NO_PREFIX_LABEL = "Sin prefijo"
NO_PREFIX_TEXT = "—"
NO_PREFIX_ID = ""  # combo id of "Sin prefijo"; template ids are never empty
REQUESTED_MARK = "(solicitado)"
TEMPLATE_MAX_CHARS = 40  # the template combo ellipsizes past this, so it never widens the dialog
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
PERMISSION_FULL_NAMES = {permission: full_name for permission, _abbr, full_name in GRID_PERMISSIONS}
MISSING_CAPABILITY_TOOLTIP = "Tu usuario de Rocket.Chat no tiene este permiso"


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


def grants_from_selection(
    exposures: list[dict],
    selection: dict[str, frozenset[str]],
    capabilities_for: CapabilitiesFn,
) -> dict[str, Grant]:
    """Grants (by exposure id) for what the owner ticked ({exposure id: permissions}),
    clipped to what the config allows and the Rocket.Chat user can do; rooms left with
    no permission are dropped."""
    grants: dict[str, Grant] = {}
    for exposure in exposures:
        available = available_permissions(exposure, capabilities_for(exposure))
        permissions = selection.get(exposure["id"], frozenset()) & available
        if permissions:
            grants[exposure["id"]] = Grant(exposure["id"], permissions)
    return grants


def initial_selection(
    exposures: list[dict],
    requested: SessionRequestOptions,
    defaults: dict,
    template_ids: Collection[str],
    capabilities_for: CapabilitiesFn,
) -> dict:
    """Initial values of the popup: what the client requested, else the owner's
    defaults (`defaults`: "template_id", "ttl_hours", "max_read").

    Returns "checks" ({exposure id: frozenset of permissions}), "template_id", "ttl_hours",
    "max_read" and "requested" ({"template", "ttl_hours", "max_read", "permissions":
    bool}) telling which values came from the request, to mark them in the popup.
    Requested permissions apply to every room, clipped to what it allows and what the
    Rocket.Chat user can do there; without them every available permission starts
    ticked. A requested template that is no longer in `template_ids` (deleted after the
    login was validated) falls back to the default."""
    perms = requested.permissions
    ttl_requested = requested.no_expiry or requested.ttl_hours is not None
    ttl_hours = NO_EXPIRY if requested.no_expiry else requested.ttl_hours
    checks = {}
    for exposure in exposures:
        available = available_permissions(exposure, capabilities_for(exposure))
        checks[exposure["id"]] = available if perms is None else available & perms
    template_flag = requested.template_requested and (
        requested.template_id is None or requested.template_id in template_ids
    )
    return {
        "checks": checks,
        "template_id": requested.template_id if template_flag else defaults["template_id"],
        "ttl_hours": defaults["ttl_hours"] if ttl_hours is None else ttl_hours,
        "max_read": defaults["max_read"] if requested.max_read is None else requested.max_read,
        "requested": {
            "template": template_flag,
            "ttl_hours": ttl_requested,
            "max_read": requested.max_read is not None,
            "permissions": perms is not None,
        },
    }


def short_path(path: str | None, home: str) -> str:
    """`path` with the home folder shown as `~`; "desconocida" when it is unknown."""
    if not path:
        return UNKNOWN_FOLDER
    if path == home:
        return "~"
    if home and path.startswith(home.rstrip("/") + "/"):
        return "~" + path[len(home.rstrip("/")):]
    return path


def options_from_selection(
    template_id: str | None, templates: list[dict], ttl_hours: int, max_read: int
) -> SessionOptions:
    """Session options for the owner's choice. The template TEXT is copied (snapshot), so
    later edits or deletion of the template do not affect the session; an unknown or
    None id means no prefix."""
    template = next((t for t in templates if t["id"] == template_id), None)
    return SessionOptions(
        ttl_hours=ttl_hours,
        max_read=max_read,
        prefix_template=None if template is None else template["texto"],
    )


def build_rooms_section(
    box: Gtk.Box,
    exposures: list[dict],
    checks: dict[str, frozenset[str]],
    capabilities_for: CapabilitiesFn,
    title_markup: str = "<b>Salas</b>",
) -> dict[str, dict[str, Gtk.CheckButton]]:
    """Pack the rooms table into `box`: a fixed header (outside the scrolled area so it
    stays visible) and one row per exposure with a checkbox per GRID_PERMISSIONS column,
    starting at `checks` ({exposure id: permissions}); permissions the config forbids
    or the Rocket.Chat user lacks are insensitive (see apply_capabilities). Returns
    {exposure id: {permission: check}}, see selection_from_checks."""
    # One size group per column keeps the header titles aligned with the checkboxes below.
    columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in GRID_PERMISSIONS]
    header = Gtk.Grid(column_spacing=12)
    header_name = _markup_label(title_markup)
    header_name.set_hexpand(True)
    header.attach(header_name, 0, 0, 1, 1)
    for index, ((_permission, abbreviation, full_name), column) in enumerate(
        zip(GRID_PERMISSIONS, columns)
    ):
        column_title = _markup_label(f"<b>{abbreviation}</b>")
        column_title.set_xalign(0.5)
        column_title.set_tooltip_text(full_name)
        header.attach(column_title, index + 1, 0, 1, 1)
        column.add_widget(column_title)
    box.pack_start(header, False, False, 0)

    result: dict[str, dict[str, Gtk.CheckButton]] = {}
    grid = Gtk.Grid(column_spacing=12, row_spacing=4)
    for row, exposure in enumerate(exposures):
        name = Gtk.Label(label=exposure["nombre"], xalign=0)
        name.set_hexpand(True)
        grid.attach(name, 0, row, 1, 1)
        row_checks: dict[str, Gtk.CheckButton] = {}
        for index, ((permission, _abbreviation, _full_name), column) in enumerate(
            zip(GRID_PERMISSIONS, columns)
        ):
            check = Gtk.CheckButton()
            check.set_halign(Gtk.Align.CENTER)
            check.set_active(permission in checks[exposure["id"]])
            grid.attach(check, index + 1, row, 1, 1)
            column.add_widget(check)
            row_checks[permission] = check
        result[exposure["id"]] = row_checks
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_propagate_natural_height(True)
    scroll.set_max_content_height(220)
    scroll.add(grid)
    box.pack_start(scroll, False, False, 0)
    apply_capabilities(result, exposures, capabilities_for)
    return result


def apply_capabilities(
    checks: dict[str, dict[str, Gtk.CheckButton]],
    exposures: list[dict],
    capabilities_for: CapabilitiesFn,
) -> None:
    """Main thread: update the checkboxes of build_rooms_section to the current
    capabilities (on build and whenever a new snapshot arrives). A lost permission is
    unticked; one that comes back is enabled but left unticked."""
    for exposure in exposures:
        allowed = exposure_permissions(exposure)
        capabilities = capabilities_for(exposure)
        for permission, check in checks[exposure["id"]].items():
            active, sensitive, tooltip = check_state(
                permission, check.get_active(), permission in allowed, capabilities
            )
            check.set_active(active)
            check.set_sensitive(sensitive)
            check.set_tooltip_text(tooltip)


def selection_from_checks(
    checks: dict[str, dict[str, Gtk.CheckButton]],
) -> dict[str, frozenset[str]]:
    """{exposure id: ticked permissions} from the checkboxes of build_rooms_section."""
    return {
        exposure_id: frozenset(p for p, check in row.items() if check.get_active())
        for exposure_id, row in checks.items()
    }


def prefix_choices(templates: list[dict]) -> list[tuple[str, str]]:
    """(combo id, text) of the prefix combo: "Sin prefijo" first, then one per template
    as "name — text"."""
    choices = [(NO_PREFIX_ID, f"{NO_PREFIX_LABEL} — {NO_PREFIX_TEXT}")]
    choices += [(t["id"], f'{t["nombre"]} — {t["texto"]}') for t in templates]
    return choices


def prefix_combo_template_id(combo: Gtk.ComboBoxText) -> str | None:
    """Template id chosen in a combo from build_prefix_combo; None for "Sin prefijo"."""
    return combo.get_active_id() or None


def build_prefix_combo(templates: list[dict], template_id: str | None) -> Gtk.ComboBoxText:
    """Combo with "Sin prefijo" and one entry per template (prefix_choices), set to
    `template_id` (or "Sin prefijo" when unknown). Long texts are ellipsized and the full
    text goes in the tooltip, so the dialog never widens."""
    combo = Gtk.ComboBoxText()
    for choice_id, text in prefix_choices(templates):
        combo.append(choice_id, text)
    for cell in combo.get_cells():
        cell.set_property("ellipsize", Pango.EllipsizeMode.END)
        cell.set_property("max-width-chars", TEMPLATE_MAX_CHARS)
    texts = {t["id"]: t["texto"] for t in templates}

    def on_changed(widget: Gtk.ComboBoxText) -> None:
        widget.set_tooltip_text(texts.get(prefix_combo_template_id(widget)))

    combo.connect("changed", on_changed)
    combo.set_active_id(template_id if template_id in texts else NO_PREFIX_ID)
    return combo


def build_number_combo(values: tuple[int, ...], current: int, fmt) -> Gtk.ComboBoxText:
    combo = Gtk.ComboBoxText()
    for value in values:
        combo.append_text(fmt(value))
    combo.set_active(values.index(current) if current in values else 0)
    return combo


def selected_options(
    templates: list[dict],
    prefix_combo: Gtk.ComboBoxText,
    ttl_combo: Gtk.ComboBoxText,
    read_combo: Gtk.ComboBoxText,
) -> SessionOptions:
    """Session options for the three combos built by the functions above."""
    template_id = prefix_combo_template_id(prefix_combo)
    return options_from_selection(
        template_id,
        templates,
        API_TTL_HOURS_OPTIONS[ttl_combo.get_active()],
        API_READ_LIMIT_OPTIONS[read_combo.get_active()],
    )


def _markup_label(markup: str) -> Gtk.Label:
    label = Gtk.Label(xalign=0)
    label.set_markup(markup)
    label.set_line_wrap(True)
    return label


class ApprovalDialog(Gtk.Dialog):
    def __init__(
        self,
        request: ApprovalRequest,
        templates: list[dict],
        default_template_id: str | None,
        default_ttl_hours: int,
        default_max_read: int,
        on_done: Callable[[str, dict[str, Grant], SessionOptions | None], None],
        capabilities_for: CapabilitiesFn,
    ):
        """`on_done(decision, grants, options)` is called exactly once: "ALLOWED" with the
        chosen grants and session options, or "DENIED" (button or window X) / "TIMEOUT"
        with no grants and no options. `capabilities_for(exposure)` tells what the
        Rocket.Chat user can do in each room (read on the main thread). `templates` is the
        current list (never cached by id across config reloads); the combos start at the
        options the client requested (`request.requested`, marked "(solicitado)") or else
        at the owner's defaults."""
        super().__init__(title="Solicitud de acceso a la API local", modal=False)
        self._exposures = request.exposures
        self._templates = list(templates)
        self._on_done = on_done
        self._capabilities_for = capabilities_for
        self._finished = False
        self._remaining_s = APPROVAL_TIMEOUT_S
        self._timer_id: int | None = None

        self.set_keep_above(True)
        # Height -1: natural height, so the room list shows several rows (with 1 it
        # shrank to its minimum, a single row).
        self.set_default_size(480, -1)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        client = GLib.markup_escape_text(request.client_name)
        box.pack_start(self._label(f'<b>"{client}"</b> quiere conectarse'), False, False, 0)

        info = Gtk.Grid(column_spacing=12, row_spacing=4)
        folder = short_path(request.cwd, str(Path.home()))
        self._add_row(info, 0, "Programa:", self._label(GLib.markup_escape_text(request.program)))
        self._add_row(info, 1, "Carpeta:", self._label(GLib.markup_escape_text(folder)))
        box.pack_start(info, False, False, 0)

        chain = CHAIN_SEPARATOR.join(request.process_chain) if request.process_chain else UNKNOWN_PROCESS
        expander = Gtk.Expander(label="Detalles")
        expander.add(self._label(GLib.markup_escape_text(f"{chain} · PID {request.pid}")))
        box.pack_start(expander, False, False, 0)

        initial = initial_selection(
            self._exposures,
            request.requested,
            {
                "template_id": default_template_id,
                "ttl_hours": default_ttl_hours,
                "max_read": default_max_read,
            },
            [t["id"] for t in self._templates],
            capabilities_for,
        )
        marked = initial["requested"]

        rooms_title = "<b>Salas</b>"
        if marked["permissions"]:
            rooms_title += f" <small>{REQUESTED_MARK}</small>"
        self._checks = build_rooms_section(
            box, self._exposures, initial["checks"], capabilities_for, rooms_title
        )

        options = Gtk.Grid(column_spacing=12, row_spacing=4)
        self._prefix_combo = build_prefix_combo(self._templates, initial["template_id"])
        self._ttl_combo = build_number_combo(
            API_TTL_HOURS_OPTIONS, initial["ttl_hours"], describe_ttl
        )
        self._read_combo = build_number_combo(
            API_READ_LIMIT_OPTIONS, initial["max_read"], lambda n: f"{n} mensajes"
        )
        self._add_row(options, 0, "Prefijo:", self._prefix_combo, marked["template"])
        self._add_row(options, 1, "Duración:", self._ttl_combo, marked["ttl_hours"])
        self._add_row(options, 2, "Lectura máxima:", self._read_combo, marked["max_read"])
        box.pack_start(options, False, False, 0)

        self._countdown_label = Gtk.Label(xalign=0)
        box.pack_start(self._countdown_label, False, False, 0)
        self._update_countdown_label()

        deny_button = self.add_button("Denegar", Gtk.ResponseType.CANCEL)
        self.add_button("Permitir", Gtk.ResponseType.OK)
        self.set_default(deny_button)

        self.connect("response", self._on_response)
        self._timer_id = GLib.timeout_add_seconds(1, self._on_tick)
        self.show_all()
        deny_button.grab_focus()
        self.present()

    @staticmethod
    def _add_row(
        grid: Gtk.Grid, row: int, title: str, widget: Gtk.Widget, requested: bool = False
    ) -> None:
        grid.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
        widget.set_hexpand(True)
        grid.attach(widget, 1, row, 1, 1)
        if requested:
            mark = Gtk.Label(xalign=0)
            mark.set_markup(f"<small>{REQUESTED_MARK}</small>")
            mark.set_tooltip_text("Valor pedido por el cliente; puedes cambiarlo.")
            grid.attach(mark, 2, row, 1, 1)

    def refresh_capabilities(self) -> None:
        """Main thread: a new capabilities snapshot arrived."""
        apply_capabilities(self._checks, self._exposures, self._capabilities_for)

    def _selected_options(self) -> SessionOptions:
        return selected_options(
            self._templates, self._prefix_combo, self._ttl_combo, self._read_combo
        )

    @staticmethod
    def _label(markup: str) -> Gtk.Label:
        label = Gtk.Label(xalign=0)
        label.set_markup(markup)
        label.set_line_wrap(True)
        return label

    def _update_countdown_label(self) -> None:
        self._countdown_label.set_text(
            f"Se denegará automáticamente en {self._remaining_s} s"
        )

    def _on_tick(self) -> bool:
        self._remaining_s -= 1
        if self._remaining_s <= 0:
            self._timer_id = None  # returning False below removes the source
            self._finish(DECISION_TIMEOUT, {}, None)
            return False
        self._update_countdown_label()
        return True

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            selection = selection_from_checks(self._checks)
            self._finish(
                DECISION_ALLOWED,
                grants_from_selection(self._exposures, selection, self._capabilities_for),
                self._selected_options(),
            )
        else:  # Denegar button, window X or Escape
            self._finish(DECISION_DENIED, {}, None)

    def _finish(
        self, decision: str, grants: dict[str, Grant], options: SessionOptions | None
    ) -> None:
        if self._finished:
            return
        self._finished = True
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        logger.info("Local API approval decision: %s", decision)
        self._on_done(decision, grants, options)
        self.destroy()
