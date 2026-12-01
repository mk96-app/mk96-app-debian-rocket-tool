"""Approval dialog for local API sessions.

The app opens it (main thread, via GLib.idle_add) when a local program asks for a
session: the owner allows or denies it and picks which exposed rooms it can read/post.
It only collects the decision; creating the session is up to whoever opens it.
"""

import logging
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from mk96_app_debian_rocket_tool.config import API_READ_LIMIT_OPTIONS, API_TTL_HOURS_OPTIONS
from mk96_app_debian_rocket_tool.local_api_routes import ApprovalRequest
from mk96_app_debian_rocket_tool.local_api_sessions import Grant, SessionOptions

logger = logging.getLogger(__name__)

APPROVAL_TIMEOUT_S = 60
DECISION_ALLOWED = "ALLOWED"
DECISION_DENIED = "DENIED"
DECISION_TIMEOUT = "TIMEOUT"
CHAIN_SEPARATOR = " ← "
UNKNOWN_PROCESS = "desconocido"
UNKNOWN_FOLDER = "desconocida"
NO_PREFIX_LABEL = "Sin prefijo"


def grants_from_selection(
    exposures: list[dict], selection: dict[str, tuple[bool, bool]]
) -> dict[str, Grant]:
    """Grants (by exposure id) for what the owner ticked, clipped to what the config
    allows (`leer`/`publicar`); rooms left with neither permission are dropped."""
    grants: dict[str, Grant] = {}
    for exposure in exposures:
        wants_read, wants_post = selection.get(exposure["id"], (False, False))
        read = bool(wants_read and exposure["leer"])
        post = bool(wants_post and exposure["publicar"])
        if read or post:
            grants[exposure["id"]] = Grant(exposure["id"], read, post)
    return grants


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


class ApprovalDialog(Gtk.Dialog):
    def __init__(
        self,
        request: ApprovalRequest,
        templates: list[dict],
        default_template_id: str | None,
        default_ttl_hours: int,
        default_max_read: int,
        on_done: Callable[[str, dict[str, Grant], SessionOptions | None], None],
    ):
        """`on_done(decision, grants, options)` is called exactly once: "ALLOWED" with the
        chosen grants and session options, or "DENIED" (button or window X) / "TIMEOUT"
        with no grants and no options. `templates` is the current list (never cached by
        id across config reloads); the defaults preselect the combos."""
        super().__init__(title="Solicitud de acceso a la API local", modal=False)
        self._exposures = request.exposures
        self._templates = list(templates)
        self._on_done = on_done
        self._finished = False
        self._remaining_s = APPROVAL_TIMEOUT_S
        self._timer_id: int | None = None
        self._checks: dict[str, tuple[Gtk.CheckButton, Gtk.CheckButton]] = {}

        self.set_keep_above(True)
        self.set_default_size(480, 1)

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

        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        grid.attach(self._label("<b>Salas</b>"), 0, 0, 1, 1)
        grid.attach(self._label("<b>Leer</b>"), 1, 0, 1, 1)
        grid.attach(self._label("<b>Publicar</b>"), 2, 0, 1, 1)
        for row, exposure in enumerate(self._exposures, start=1):
            name = Gtk.Label(label=exposure["nombre"], xalign=0)
            name.set_hexpand(True)
            read = Gtk.CheckButton()
            post = Gtk.CheckButton()
            for check, allowed in ((read, exposure["leer"]), (post, exposure["publicar"])):
                check.set_active(bool(allowed))
                check.set_sensitive(bool(allowed))
            grid.attach(name, 0, row, 1, 1)
            grid.attach(read, 1, row, 1, 1)
            grid.attach(post, 2, row, 1, 1)
            self._checks[exposure["id"]] = (read, post)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(220)
        scroll.add(grid)
        box.pack_start(scroll, False, False, 0)

        options = Gtk.Grid(column_spacing=12, row_spacing=4)
        self._prefix_combo = Gtk.ComboBoxText()
        for template in self._templates:
            self._prefix_combo.append_text(f'{template["nombre"]} — {template["texto"]}')
        self._prefix_combo.append_text(NO_PREFIX_LABEL)
        ids = [t["id"] for t in self._templates]
        self._prefix_combo.set_active(
            ids.index(default_template_id) if default_template_id in ids else len(ids)
        )
        self._ttl_combo = self._number_combo(
            API_TTL_HOURS_OPTIONS, default_ttl_hours, lambda hours: f"{hours} h"
        )
        self._read_combo = self._number_combo(
            API_READ_LIMIT_OPTIONS, default_max_read, lambda n: f"{n} mensajes"
        )
        self._add_row(options, 0, "Prefijo:", self._prefix_combo)
        self._add_row(options, 1, "Duración:", self._ttl_combo)
        self._add_row(options, 2, "Lectura máxima:", self._read_combo)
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
    def _add_row(grid: Gtk.Grid, row: int, title: str, widget: Gtk.Widget) -> None:
        grid.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
        widget.set_hexpand(True)
        grid.attach(widget, 1, row, 1, 1)

    @staticmethod
    def _number_combo(values: tuple[int, ...], current: int, fmt) -> Gtk.ComboBoxText:
        combo = Gtk.ComboBoxText()
        for value in values:
            combo.append_text(fmt(value))
        combo.set_active(values.index(current) if current in values else 0)
        return combo

    def _selected_options(self) -> SessionOptions:
        index = self._prefix_combo.get_active()
        template_id = self._templates[index]["id"] if 0 <= index < len(self._templates) else None
        return options_from_selection(
            template_id,
            self._templates,
            API_TTL_HOURS_OPTIONS[self._ttl_combo.get_active()],
            API_READ_LIMIT_OPTIONS[self._read_combo.get_active()],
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
            selection = {
                exposure_id: (read.get_active(), post.get_active())
                for exposure_id, (read, post) in self._checks.items()
            }
            self._finish(
                DECISION_ALLOWED,
                grants_from_selection(self._exposures, selection),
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
