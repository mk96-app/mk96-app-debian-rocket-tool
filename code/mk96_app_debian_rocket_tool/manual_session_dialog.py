"""Dialog where the owner creates a local API session by hand.

For handing a token to a tool yourself: pick the client name, the rooms to include (each
starts excluded, with its default permissions ticked: Leer, Publicar, Editar, Borrar,
Limpiar as the config and the owner's Rocket.Chat user allow), prefix template, duration and
read limit, press "Crear" and the dialog shows the token with a copy button.
Creating the session is up to the `on_create` callback; the token is never logged.
"""

import logging
from collections.abc import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    build_number_combo,
    build_prefix_combo,
    grants_from_selection,
    selected_options,
)
from mk96_app_debian_rocket_tool.config import (
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    describe_ttl,
)
from mk96_app_debian_rocket_tool.gtk_helpers import copy_secret_to_clipboard
from mk96_app_debian_rocket_tool.local_api_routes import CapabilitiesFn
from mk96_app_debian_rocket_tool.local_api_sessions import (
    Grant,
    SessionOptions,
    available_permissions,
    sanitize_client_name,
)
from mk96_app_debian_rocket_tool.rooms_table import RoomsTable

logger = logging.getLogger(__name__)

DIALOG_WIDTH = 400  # px; the content needs about 330
CREATED_TITLE = "Sesión creada"
COPY_TOKEN_TOOLTIP = "Copiar token"


def can_create(
    client_name: str,
    exposures: list[dict],
    selection: dict[str, frozenset[str]],
    capabilities_for: CapabilitiesFn,
) -> bool:
    """True when the client name is valid and at least one ticked permission (`selection`:
    {exposure id: ticked permissions}) is available in its room, i.e. allowed by the
    config and by the Rocket.Chat user."""
    if sanitize_client_name(client_name) is None:
        return False
    return bool(grants_from_selection(exposures, selection, capabilities_for))


class NewSessionDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window | None,
        exposures: list[dict],
        templates: list[dict],
        default_template_id: str | None,
        default_ttl_hours: int,
        default_max_read: int,
        clipboard_seconds: int,
        on_create: Callable[[str, dict[str, Grant], SessionOptions], str],
        capabilities_for: CapabilitiesFn,
    ):
        """`on_create(client_name, grants, options)` creates the session and returns its
        token, which the dialog then shows. If it raises, the error is shown here (never
        a token) and the dialog stays on the form. `clipboard_seconds`: when copying clears
        the token from the clipboard again (see copy_secret_to_clipboard). Not modal: it never blocks the app.
        `capabilities_for(exposure)` tells what the Rocket.Chat user can do in each room."""
        super().__init__(title="Crear sesión", transient_for=parent, modal=False)
        self._exposures = exposures
        self._templates = list(templates)
        self._on_create = on_create
        self._capabilities_for = capabilities_for
        self._clipboard_seconds = clipboard_seconds
        self.set_default_size(DIALOG_WIDTH, -1)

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
        name_row.pack_start(Gtk.Label(label="Cliente:", xalign=0), False, False, 0)
        name_row.pack_start(self._name_entry, True, True, 0)
        self._form.pack_start(name_row, False, False, 0)

        # Rooms start excluded (the owner opts in), each with its default permissions.
        default_checks = {e["id"]: available_permissions(e, capabilities_for(e)) for e in exposures}
        self._rooms = RoomsTable(exposures, default_checks, capabilities_for, False)
        self._form.pack_start(self._rooms.widget, True, True, 0)
        self._rooms.connect_changed(self._on_input_changed)

        options = Gtk.Grid(column_spacing=12, row_spacing=4)
        self._prefix_combo = build_prefix_combo(self._templates, default_template_id)
        self._ttl_combo = build_number_combo(
            API_TTL_HOURS_OPTIONS, default_ttl_hours, describe_ttl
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
        title = Gtk.Label(xalign=0)
        title.set_markup(f"<b>{CREATED_TITLE}</b>")
        # Plain selectable text, not an entry: the token cannot be edited.
        self._token_label = Gtk.Label(xalign=0, selectable=True)
        self._token_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._token_label.get_style_context().add_class("monospace")
        self._copy_button = Gtk.Button.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON)
        self._copy_button.set_tooltip_text(COPY_TOKEN_TOOLTIP)
        self._copy_button.connect("clicked", self._on_copy)
        token_row = Gtk.Box(spacing=8)
        token_row.pack_start(self._token_label, True, True, 0)
        token_row.pack_start(self._copy_button, False, False, 0)
        self._result.pack_start(title, False, False, 0)
        self._result.pack_start(token_row, False, False, 0)
        box.pack_start(self._result, False, False, 0)

        self._cancel_button = self.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        self._create_button = self.add_button("Crear", Gtk.ResponseType.OK)
        self._close_button = self.add_button("Aceptar", Gtk.ResponseType.CLOSE)
        self._close_button.set_no_show_all(True)
        self._close_button.hide()
        self._on_input_changed()

        self.connect("response", self._on_response)
        self.show_all()
        self._name_entry.grab_focus()

    def refresh_capabilities(self) -> None:
        """Main thread: a new capabilities snapshot arrived."""
        self._rooms.refresh_capabilities()

    def _selection(self) -> dict[str, frozenset[str]]:
        return self._rooms.selection()

    def _can_create(self) -> bool:
        return can_create(
            self._name_entry.get_text(), self._exposures, self._selection(), self._capabilities_for
        )

    def _on_input_changed(self, *_args) -> None:
        self._create_button.set_sensitive(self._can_create())

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            self._create()
        else:  # Cancelar, Aceptar, window X or Escape
            self.destroy()

    def _create(self) -> None:
        selection = self._selection()
        name = sanitize_client_name(self._name_entry.get_text())
        if name is None or not self._can_create():
            return
        grants = grants_from_selection(self._exposures, selection, self._capabilities_for)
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
        """Switch the dialog from the form to the result view (token, copy button, Aceptar),
        shrunk to that view's height."""
        self._form.hide()
        self._error_label.hide()
        self._create_button.hide()
        self._cancel_button.hide()
        self._token_label.set_text(token)
        self._result.set_no_show_all(False)
        self._result.show_all()
        self._close_button.show()
        self.resize(DIALOG_WIDTH, 1)  # the form's height is no longer needed
        self._copy_button.grab_focus()

    def _on_copy(self, _button) -> None:
        copy_secret_to_clipboard(self._token_label.get_text(), self._clipboard_seconds)
