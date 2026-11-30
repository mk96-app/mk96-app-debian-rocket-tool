"""Diálogo de aprobación de sesión de la API local.

Lo abre la app (hilo principal, vía GLib.idle_add) cuando un programa local pide una
sesión: el dueño permite o deniega y elige qué salas expuestas puede leer/publicar. Aquí
solo se recoge la decisión -crear la sesión lo hace quien lo abre.
"""

import logging
from collections.abc import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from mk96_app_debian_rocket_tool.local_api_sessions import Grant

logger = logging.getLogger(__name__)

APPROVAL_TIMEOUT_S = 60
DECISION_ALLOWED = "ALLOWED"
DECISION_DENIED = "DENIED"
DECISION_TIMEOUT = "TIMEOUT"
CHAIN_SEPARATOR = " ← "
UNKNOWN_PROCESS = "desconocido"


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


class ApprovalDialog(Gtk.Dialog):
    def __init__(
        self,
        client_name: str,
        process_chain: list[str],
        exposures: list[dict],
        on_done: Callable[[str, dict[str, Grant]], None],
    ):
        """`on_done(decision, grants)` is called exactly once: "ALLOWED" with the chosen
        grants, or "DENIED" (button or window X) / "TIMEOUT" with no grants."""
        super().__init__(title="Solicitud de acceso a la API local", modal=False)
        self._exposures = exposures
        self._on_done = on_done
        self._finished = False
        self._remaining_s = APPROVAL_TIMEOUT_S
        self._timer_id: int | None = None
        self._checks: dict[str, tuple[Gtk.CheckButton, Gtk.CheckButton]] = {}

        self.set_keep_above(True)
        self.set_default_size(460, 1)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        box.pack_start(self._label(f"<b>{GLib.markup_escape_text(client_name)}</b>\n"
                                   "declarado por el cliente"), False, False, 0)
        chain = CHAIN_SEPARATOR.join(process_chain) if process_chain else UNKNOWN_PROCESS
        box.pack_start(self._label("Proceso que conecta:\n"
                                   f"{GLib.markup_escape_text(chain)}"), False, False, 0)
        box.pack_start(self._label("Salas a las que puede acceder:"), False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        for row, exposure in enumerate(exposures):
            name = Gtk.Label(label=exposure["nombre"], xalign=0)
            name.set_hexpand(True)
            read = Gtk.CheckButton(label="Leer")
            post = Gtk.CheckButton(label="Publicar")
            for check, allowed in ((read, exposure["leer"]), (post, exposure["publicar"])):
                check.set_active(bool(allowed))
                check.set_sensitive(bool(allowed))
            grid.attach(name, 0, row, 1, 1)
            grid.attach(read, 1, row, 1, 1)
            grid.attach(post, 2, row, 1, 1)
            self._checks[exposure["id"]] = (read, post)
        box.pack_start(grid, False, False, 0)

        self._countdown_label = Gtk.Label(xalign=0)
        box.pack_start(self._countdown_label, False, False, 0)
        self._update_countdown_label()

        deny_button = self.add_button("Denegar", Gtk.ResponseType.CANCEL)
        self.add_button("Permitir", Gtk.ResponseType.OK)
        self.set_default(deny_button)
        deny_button.grab_focus()

        self.connect("response", self._on_response)
        self._timer_id = GLib.timeout_add_seconds(1, self._on_tick)
        self.show_all()
        self.present()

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
            self._finish(DECISION_TIMEOUT, {})
            return False
        self._update_countdown_label()
        return True

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            selection = {
                exposure_id: (read.get_active(), post.get_active())
                for exposure_id, (read, post) in self._checks.items()
            }
            self._finish(DECISION_ALLOWED, grants_from_selection(self._exposures, selection))
        else:  # Denegar button, window X or Escape
            self._finish(DECISION_DENIED, {})

    def _finish(self, decision: str, grants: dict[str, Grant]) -> None:
        if self._finished:
            return
        self._finished = True
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        logger.info("Local API approval decision: %s", decision)
        self._on_done(decision, grants)
        self.destroy()
