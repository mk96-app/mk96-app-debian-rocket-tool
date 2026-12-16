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
    Grant,
    SessionOptions,
    available_permissions,
)
from mk96_app_debian_rocket_tool.rooms_table import RoomsTable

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
NO_ROOMS_NOTICE = "La sesión no tendrá salas; podrá pedirlas."
TEMPLATE_MAX_CHARS = 40  # the template combo ellipsizes past this, so it never widens the dialog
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


def no_rooms_notice_visible(selection: dict[str, frozenset[str]]) -> bool:
    """True when nothing is ticked, so approving would start a session with no rooms."""
    return not any(selection.values())


def prefix_choices(templates: list[dict], with_text: bool = True) -> list[tuple[str, str]]:
    """(combo id, text) of the prefix combo: "Sin prefijo" first, then one per template
    as "name — text" (just "name" without `with_text`, where an example shows the text)."""
    if not with_text:
        return [(NO_PREFIX_ID, NO_PREFIX_LABEL)] + [(t["id"], t["nombre"]) for t in templates]
    choices = [(NO_PREFIX_ID, f"{NO_PREFIX_LABEL} — {NO_PREFIX_TEXT}")]
    choices += [(t["id"], f'{t["nombre"]} — {t["texto"]}') for t in templates]
    return choices


def prefix_combo_template_id(combo: Gtk.ComboBoxText) -> str | None:
    """Template id chosen in a combo from build_prefix_combo; None for "Sin prefijo"."""
    return combo.get_active_id() or None


def build_prefix_combo(
    templates: list[dict], template_id: str | None, with_text: bool = True
) -> Gtk.ComboBoxText:
    """Combo with "Sin prefijo" and one entry per template (prefix_choices), set to
    `template_id` (or "Sin prefijo" when unknown). Long texts are ellipsized and the full
    text goes in the tooltip, so the dialog never widens."""
    combo = Gtk.ComboBoxText()
    for choice_id, text in prefix_choices(templates, with_text):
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
        super().__init__(title="Solicitud de acceso", modal=False)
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
        # Every room starts included, with what the client asked for (or all it can get).
        self._rooms = RoomsTable(
            self._exposures, initial["checks"], capabilities_for, True, title_markup=rooms_title
        )
        box.pack_start(self._rooms.widget, True, True, 0)

        self._no_rooms_label = Gtk.Label(label=NO_ROOMS_NOTICE, xalign=0)
        self._no_rooms_label.set_line_wrap(True)
        box.pack_start(self._no_rooms_label, False, False, 0)
        self._rooms.connect_changed(self._update_no_rooms_notice)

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
        self._update_no_rooms_notice()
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
        self._rooms.refresh_capabilities()

    def _update_no_rooms_notice(self) -> None:
        self._no_rooms_label.set_visible(no_rooms_notice_visible(self._rooms.selection()))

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
            selection = self._rooms.selection()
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
