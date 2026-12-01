"""Dialog where the owner creates a local API session by hand.

For handing a token to a tool yourself: pick the client name, rooms (Leer/Publicar),
prefix template, duration and read limit, press "Crear" and the dialog shows the token
with a "Copiar" button. Creating the session is up to the `on_create` callback; the
token is never logged.
"""

import logging
from collections.abc import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    build_number_combo,
    build_prefix_combo,
    build_rooms_section,
    grants_from_selection,
    selected_options,
)
from mk96_app_debian_rocket_tool.config import API_READ_LIMIT_OPTIONS, API_TTL_HOURS_OPTIONS
from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    SessionOptions,
    sanitize_client_name,
)

logger = logging.getLogger(__name__)

SAVE_NOTE = "Guárdalo: también podrás copiarlo desde la bandeja mientras la sesión exista."


def can_create(client_name: str, selection: dict[str, tuple[bool, bool]]) -> bool:
    """True when the client name is valid and at least one permission is ticked."""
    return sanitize_client_name(client_name) is not None and any(
        read or post for read, post in selection.values()
    )


class NewSessionDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window | None,
        exposures: list[dict],
        templates: list[dict],
        default_template_id: str | None,
        default_ttl_hours: int,
        default_max_read: int,
        on_create: Callable[[str, dict[str, Grant], SessionOptions], str],
    ):
        """`on_create(client_name, grants, options)` creates the session and returns its
        token, which the dialog then shows. If it raises, the error is shown here (never
        a token) and the dialog stays on the form. Not modal: it never blocks the app."""
        super().__init__(title="Crear sesión de API", transient_for=parent, modal=False)
        self._exposures = exposures
        self._templates = list(templates)
        self._on_create = on_create
        self.set_default_size(480, -1)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)

        self._form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.pack_start(self._form, True, True, 0)

        self._name_entry = Gtk.Entry()
        self._name_entry.set_placeholder_text("p. ej. mi-herramienta")
        self._name_entry.set_activates_default(False)
        self._name_entry.connect("changed", self._on_input_changed)
        name_row = Gtk.Box(spacing=12)
        name_row.pack_start(Gtk.Label(label="Nombre del cliente:", xalign=0), False, False, 0)
        name_row.pack_start(self._name_entry, True, True, 0)
        self._form.pack_start(name_row, False, False, 0)

        self._checks = build_rooms_section(
            self._form, exposures, {e["id"]: (False, False) for e in exposures}
        )
        for read, post in self._checks.values():
            read.connect("toggled", self._on_input_changed)
            post.connect("toggled", self._on_input_changed)

        options = Gtk.Grid(column_spacing=12, row_spacing=4)
        self._prefix_combo = build_prefix_combo(self._templates, default_template_id)
        self._ttl_combo = build_number_combo(
            API_TTL_HOURS_OPTIONS, default_ttl_hours, lambda hours: f"{hours} h"
        )
        self._read_combo = build_number_combo(
            API_READ_LIMIT_OPTIONS, default_max_read, lambda n: f"{n} mensajes"
        )
        for row, (title, combo) in enumerate(
            (
                ("Prefijo:", self._prefix_combo),
                ("Duración:", self._ttl_combo),
                ("Lectura máxima:", self._read_combo),
            )
        ):
            options.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            combo.set_hexpand(True)
            options.attach(combo, 1, row, 1, 1)
        self._form.pack_start(options, False, False, 0)

        self._error_label = Gtk.Label(xalign=0)
        self._error_label.set_line_wrap(True)
        self._error_label.set_no_show_all(True)
        box.pack_start(self._error_label, False, False, 0)

        self._result = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._result.set_no_show_all(True)
        self._token_entry = Gtk.Entry()
        self._token_entry.set_editable(False)
        self._token_entry.set_width_chars(40)
        note = Gtk.Label(label=SAVE_NOTE, xalign=0)
        note.set_line_wrap(True)
        self._copy_button = Gtk.Button(label="Copiar")
        self._copy_button.connect("clicked", self._on_copy)
        token_row = Gtk.Box(spacing=8)
        token_row.pack_start(self._token_entry, True, True, 0)
        token_row.pack_start(self._copy_button, False, False, 0)
        self._result.pack_start(Gtk.Label(label="Sesión creada. Token:", xalign=0), False, False, 0)
        self._result.pack_start(token_row, False, False, 0)
        self._result.pack_start(note, False, False, 0)
        box.pack_start(self._result, False, False, 0)

        self._cancel_button = self.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        self._create_button = self.add_button("Crear", Gtk.ResponseType.OK)
        self._close_button = self.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        self._close_button.set_no_show_all(True)
        self._close_button.hide()
        self._on_input_changed()

        self.connect("response", self._on_response)
        self.show_all()
        self._name_entry.grab_focus()

    def _selection(self) -> dict[str, tuple[bool, bool]]:
        return {
            exposure_id: (read.get_active(), post.get_active())
            for exposure_id, (read, post) in self._checks.items()
        }

    def _on_input_changed(self, *_args) -> None:
        self._create_button.set_sensitive(
            can_create(self._name_entry.get_text(), self._selection())
        )

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            self._create()
        else:  # Cancelar, Cerrar, window X or Escape
            self.destroy()

    def _create(self) -> None:
        selection = self._selection()
        name = sanitize_client_name(self._name_entry.get_text())
        if name is None or not can_create(name, selection):
            return
        grants = grants_from_selection(self._exposures, selection)
        options = selected_options(
            self._templates, self._prefix_combo, self._ttl_combo, self._read_combo
        )
        try:
            token = self._on_create(name, grants, options)
        except Exception as exc:  # shown to the owner; the dialog stays open
            logger.warning("Manual API session creation failed: %s", type(exc).__name__)
            self._error_label.set_markup(
                f"<span foreground='red'>No se pudo crear la sesión: "
                f"{GLib.markup_escape_text(str(exc))}</span>"
            )
            self._error_label.show()
            return
        self.show_token(token)

    def show_token(self, token: str) -> None:
        """Switch the dialog from the form to the result view (token, Copiar, Cerrar)."""
        self._form.hide()
        self._error_label.hide()
        self._create_button.hide()
        self._cancel_button.hide()
        self._token_entry.set_text(token)
        self._result.set_no_show_all(False)
        self._result.show_all()
        self._close_button.show()
        self._token_entry.select_region(0, -1)
        self._copy_button.grab_focus()

    def _on_copy(self, _button) -> None:
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(self._token_entry.get_text(), -1)
        clipboard.store()
