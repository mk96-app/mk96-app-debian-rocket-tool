"""Room request dialog for local API sessions.

The app opens it (main thread, via GLib.idle_add) when a local program asks for
permissions on a Rocket.Chat room: the owner allows or denies, unticks what they do not
want to give, and chooses a temporary grant (for a time) or, when offered, a permanent one
(written to the configuration after a second confirmation). A permission the owner's
Rocket.Chat user lacks is shown unticked and disabled.
It only collects the decision; applying it is up to whoever opens it.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from mk96_app_debian_rocket_tool.api_approval_dialog import (
    APPROVAL_TIMEOUT_S,
    short_path,
)
from mk96_app_debian_rocket_tool.local_api_routes import (
    DECISION_ALLOWED,
    DECISION_DENIED,
    MODE_PERMANENT,
    MODE_TEMPORARY,
    RoomDecision,
    RoomRequest,
)
from mk96_app_debian_rocket_tool.local_api_sessions import (
    DEFAULT_TEMPORARY_HOURS,
    PERMISSIONS,
    TEMPORARY_HOURS_OPTIONS,
)
from mk96_app_debian_rocket_tool.local_api_window import describe_exposure_room
from mk96_app_debian_rocket_tool.rooms_table import (
    PERMISSION_FULL_NAMES,
    check_state,
)

logger = logging.getLogger(__name__)

DECISION_TIMEOUT = "TIMEOUT"
UNTIL_SESSION_END_LABEL = "Hasta que acabe la sesión"
NO_REASON_TEXT = "sin motivo"
ROOM_TYPE_NAMES = {"c": "canal", "p": "grupo privado"}
PERMANENT_ADD_LABEL = "Añadir a la configuración"
PERMANENT_ACTIVATE_LABEL = "Activar en la configuración"
_HOURS_LABELS = {1: "1 hora", 4: "4 horas", 8: "8 horas", 24: "1 día"}


def duration_choices(
    session_expires_at: datetime | None, now: datetime
) -> list[tuple[str, datetime | None]]:
    """(label, expiry) of the temporary-duration choices. Options that would end after the
    session's own expiry are left out; "Hasta que acabe la sesión" (expiry None) is
    always last."""
    choices: list[tuple[str, datetime | None]] = []
    for hours in TEMPORARY_HOURS_OPTIONS:
        expires_at = now + timedelta(hours=hours)
        if session_expires_at is None or expires_at <= session_expires_at:
            choices.append((_HOURS_LABELS.get(hours, f"{hours} horas"), expires_at))
    choices.append((UNTIL_SESSION_END_LABEL, None))
    return choices


def permanent_label(configured: bool) -> str:
    """Label of the permanent option: the room is added, or its flags are switched on."""
    return PERMANENT_ACTIVATE_LABEL if configured else PERMANENT_ADD_LABEL


def _join_names(permissions: frozenset[str]) -> str:
    """Full Spanish names in PERMISSIONS order: "A", "A y B", "A, B y C"."""
    names = [PERMISSION_FULL_NAMES[p] for p in PERMISSIONS if p in permissions]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} y {names[-1]}"


def room_row_text(request: RoomRequest, server_name: str) -> str:
    """The "Sala:" row: the room, its visible name when it says something more (a DM's
    other user), its type (not for a DM, already described as "(DM)") and its server."""
    room = describe_exposure_room({"room_type": request.room_type, "nombre": request.room_name})
    if request.display_name and request.display_name != request.room_name:
        room += f" · {request.display_name}"
    if request.room_type != "d":
        room += f" · {ROOM_TYPE_NAMES.get(request.room_type, request.room_type)}"
    return f"{room} · {server_name}"


def permanent_changes(request: RoomRequest, ticked: frozenset[str]) -> frozenset[str]:
    """What the permanent option switches on: on a configured room only the ticked
    permissions the config still has off; a room not configured is added with all of
    them."""
    return ticked & request.missing_in_config if request.configured else ticked


def confirmation_text(room_name: str, permissions: frozenset[str], configured: bool) -> str:
    """Second confirmation of the permanent option: says exactly what changes
    (`permissions` are the changes, see `permanent_changes`)."""
    names = _join_names(permissions)
    if configured and not permissions:
        return f"La configuración de la sala {room_name} no cambia: lo marcado ya está activado."
    if configured:
        verb = "van a activar" if len(permissions) > 1 else "va a activar"
        return f"Se {verb} {names} en la sala {room_name} configurada."
    return f"Se va a añadir la sala {room_name} a la configuración con {names}."


def decision_for(
    response: str, ticked: frozenset[str], permanent: bool, expires_at: datetime | None
) -> RoomDecision:
    """The decision for a UI state: `response` is ALLOWED, DENIED or TIMEOUT. Only ALLOWED
    carries the ticked permissions (and, for a temporary grant, `expires_at`)."""
    if response != DECISION_ALLOWED:
        return RoomDecision(response, frozenset(), MODE_TEMPORARY, None, None)
    if permanent:
        return RoomDecision(DECISION_ALLOWED, ticked, MODE_PERMANENT, None, None)
    return RoomDecision(DECISION_ALLOWED, ticked, MODE_TEMPORARY, expires_at, None)


class RoomRequestDialog(Gtk.Dialog):
    def __init__(
        self,
        request: RoomRequest,
        now: datetime,
        on_done: Callable[[RoomDecision], None],
        capabilities: frozenset[str],
        *,
        server_name: str,
    ):
        """`on_done(decision)` is called exactly once: ALLOWED with the ticked permissions
        and the temporary or permanent choice, DENIED (button, window X or Escape) or
        TIMEOUT (no answer in 60 s, the double check of the permanent option included).
        `capabilities` is what the Rocket.Chat user can do in the room; `server_name` is the
        display name of its server. "Denegar" has the
        default focus."""
        super().__init__(title="Solicitud de permisos", modal=False)
        self._request = request
        self._on_done = on_done
        self._finished = False
        self._remaining_s = APPROVAL_TIMEOUT_S
        self._timer_id: int | None = None
        self._confirm_dialog: Gtk.MessageDialog | None = None
        self._choices = duration_choices(request.session_expires_at, now)
        self._permanent_radio: Gtk.RadioButton | None = None

        self.set_keep_above(True)
        self.set_default_size(480, -1)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        client = GLib.markup_escape_text(request.client_name)
        heading = self._markup(f'<b>"{client}"</b> pide permisos en una sala')
        box.pack_start(heading, False, False, 0)

        info = Gtk.Grid(column_spacing=12, row_spacing=4)
        folder = short_path(request.cwd, str(Path.home()))
        room = room_row_text(request, server_name)
        configured = "configurada" if request.configured else "no configurada"
        rows = (
            ("Programa:", f"{request.program} · PID {request.pid}"),
            ("Carpeta:", folder),
            ("Sala:", room),
            ("Configuración:", configured),
            ("Motivo:", request.reason or NO_REASON_TEXT),
        )
        for row, (row_title, value) in enumerate(rows):
            info.attach(Gtk.Label(label=row_title, xalign=0), 0, row, 1, 1)
            # set_text, never markup: the reason comes from an untrusted client.
            value_label = Gtk.Label(xalign=0)
            value_label.set_text(value)
            value_label.set_line_wrap(True)
            value_label.set_hexpand(True)
            info.attach(value_label, 1, row, 1, 1)
        box.pack_start(info, False, False, 0)

        box.pack_start(self._markup("<b>Permisos</b>"), False, False, 0)
        self._checks: dict[str, Gtk.CheckButton] = {}
        for permission in PERMISSIONS:
            if permission not in request.permissions:
                continue
            active, sensitive, tooltip = check_state(permission, True, True, capabilities)
            check = Gtk.CheckButton(label=PERMISSION_FULL_NAMES[permission])
            check.set_active(active)
            check.set_sensitive(sensitive)
            check.set_tooltip_text(tooltip)
            box.pack_start(check, False, False, 0)
            self._checks[permission] = check

        box.pack_start(self._markup("<b>Concesión</b>"), False, False, 0)
        temporary_radio = Gtk.RadioButton.new_with_label_from_widget(None, "Temporal")
        box.pack_start(temporary_radio, False, False, 0)
        self._duration_combo = Gtk.ComboBoxText()
        for label, _expires_at in self._choices:
            self._duration_combo.append_text(label)
        self._duration_combo.set_active(self._default_duration_index())
        self._duration_combo.set_margin_start(24)
        box.pack_start(self._duration_combo, False, False, 0)
        if request.allow_permanent:
            self._permanent_radio = Gtk.RadioButton.new_with_label_from_widget(
                temporary_radio, permanent_label(request.configured)
            )
            self._permanent_radio.connect("toggled", self._on_mode_toggled)
            box.pack_start(self._permanent_radio, False, False, 0)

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
    def _markup(markup: str) -> Gtk.Label:
        label = Gtk.Label(xalign=0)
        label.set_markup(markup)
        label.set_line_wrap(True)
        return label

    def _default_duration_index(self) -> int:
        """The default duration when offered, else the first choice."""
        default_label = _HOURS_LABELS[DEFAULT_TEMPORARY_HOURS]
        labels = [label for label, _expires_at in self._choices]
        return labels.index(default_label) if default_label in labels else 0

    def _is_permanent(self) -> bool:
        return self._permanent_radio is not None and self._permanent_radio.get_active()

    def _ticked(self) -> frozenset[str]:
        return frozenset(p for p, check in self._checks.items() if check.get_active())

    def _on_mode_toggled(self, _radio) -> None:
        self._duration_combo.set_sensitive(not self._is_permanent())

    def _update_countdown_label(self) -> None:
        self._countdown_label.set_text(
            f"Se denegará automáticamente en {self._remaining_s} s"
        )

    def _on_tick(self) -> bool:
        self._remaining_s -= 1
        if self._remaining_s <= 0:
            self._timer_id = None  # returning False below removes the source
            self._finish(decision_for(DECISION_TIMEOUT, frozenset(), False, None))
            return False
        self._update_countdown_label()
        return True

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id != Gtk.ResponseType.OK:  # Denegar button, window X or Escape
            self._finish(decision_for(DECISION_DENIED, frozenset(), False, None))
            return
        ticked = self._ticked()
        # Nothing ticked: nothing to write to the configuration, so no double check.
        if self._is_permanent() and ticked:
            self._confirm_permanent(ticked)
            return
        _label, expires_at = self._choices[self._duration_combo.get_active()]
        self._finish(decision_for(DECISION_ALLOWED, ticked, False, expires_at))

    def _confirm_permanent(self, ticked: frozenset[str]) -> None:
        """Second confirmation (modal, inside the same 60 s). "Cancelar" goes back to
        this dialog."""
        confirm = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            text=confirmation_text(
                self._request.room_name,
                permanent_changes(self._request, ticked),
                self._request.configured,
            ),
        )
        cancel_button = confirm.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        confirm.add_button("Confirmar", Gtk.ResponseType.OK)
        confirm.set_default(cancel_button)
        confirm.set_keep_above(True)
        self._confirm_dialog = confirm

        def on_confirm_response(_dialog, response_id: int) -> None:
            self._confirm_dialog = None
            confirm.destroy()
            if response_id == Gtk.ResponseType.OK:
                self._finish(decision_for(DECISION_ALLOWED, ticked, True, None))

        confirm.connect("response", on_confirm_response)
        confirm.show_all()
        cancel_button.grab_focus()

    def _finish(self, decision: RoomDecision) -> None:
        if self._finished:
            return
        self._finished = True
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        if self._confirm_dialog is not None:
            self._confirm_dialog.destroy()
            self._confirm_dialog = None
        logger.info("Local API room request decision: %s", decision.decision)
        try:
            self._on_done(decision)
        finally:
            self.destroy()
