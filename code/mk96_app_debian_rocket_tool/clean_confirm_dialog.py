"""Confirmation popup for a local API "clean room" request.

The app opens it (main thread, via GLib.idle_add) when a local program asks to empty a
room: the owner confirms or cancels; without a confirmation nothing is deleted.
It only collects the decision; calling Rocket.Chat is up to whoever opens it.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from mk96_app_debian_rocket_tool.api_approval_dialog import short_path
from mk96_app_debian_rocket_tool.local_api_routes import CleanRequest
from mk96_app_debian_rocket_tool.local_api_window import describe_exposure_room

logger = logging.getLogger(__name__)

CLEAN_TIMEOUT_S = 60
DECISION_CONFIRMED = "CONFIRMED"
DECISION_DENIED = "DENIED"
DECISION_TIMEOUT = "TIMEOUT"
WHOLE_HISTORY_TEXT = "todo el historial"
RANGE_FORMAT = "%d/%m/%Y %H:%M"


def _local(iso_utc: str) -> datetime:
    """ISO-8601 UTC string (with `Z` or an offset) as a datetime in local time."""
    parsed = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone()


def describe_clean_range(oldest: str, latest: str, whole_history: bool, now: datetime) -> str:
    """"todo el historial", or "del dd/mm/aaaa HH:MM al dd/mm/aaaa HH:MM" in local time.
    `now` is accepted for the caller's convenience; the text always carries both full
    dates so it is unambiguous."""
    if whole_history:
        return WHOLE_HISTORY_TEXT
    return f"del {_local(oldest):{RANGE_FORMAT}} al {_local(latest):{RANGE_FORMAT}}"


def describe_pinned(exclude_pinned: bool) -> str:
    """What happens to pinned messages: "se conservan" or "también se borran"."""
    return "se conservan" if exclude_pinned else "también se borran"


class CleanConfirmDialog(Gtk.Dialog):
    def __init__(self, request: CleanRequest, on_done: Callable[[str], None]):
        """`on_done(decision)` is called exactly once: "CONFIRMED" ("Vaciar sala"),
        "DENIED" (Cancelar, window X or Escape) or "TIMEOUT" (no answer in 60 s).
        "Cancelar" has the default focus so a stray Enter never deletes anything."""
        super().__init__(title="Confirmar limpieza de sala", modal=False)
        self._on_done = on_done
        self._finished = False
        self._remaining_s = CLEAN_TIMEOUT_S
        self._timer_id: int | None = None

        self.set_keep_above(True)
        self.set_default_size(460, -1)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        client = GLib.markup_escape_text(request.client_name)
        room = GLib.markup_escape_text(describe_exposure_room(request.exposure))
        box.pack_start(
            self._label(f'⚠ <b>"{client}"</b> quiere <b>VACIAR</b> <b>{room}</b>'), False, False, 0
        )

        folder = short_path(request.cwd, str(Path.home()))
        info = Gtk.Grid(column_spacing=12, row_spacing=4)
        rows = (
            ("Programa:", f"{request.program} · Carpeta: {folder}"),
            (
                "Rango:",
                describe_clean_range(
                    request.oldest, request.latest, request.whole_history, datetime.now(timezone.utc)
                ),
            ),
            ("Mensajes fijados:", describe_pinned(request.exclude_pinned)),
        )
        for row, (title, value) in enumerate(rows):
            info.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            value_label = self._label(GLib.markup_escape_text(value))
            value_label.set_hexpand(True)
            info.attach(value_label, 1, row, 1, 1)
        box.pack_start(info, False, False, 0)

        box.pack_start(
            self._label("<b>Se borran los mensajes de TODOS los miembros.\nNo se puede deshacer.</b>"),
            False,
            False,
            0,
        )
        self._countdown_label = Gtk.Label(xalign=0)
        box.pack_start(self._countdown_label, False, False, 0)
        self._update_countdown_label()

        cancel_button = self.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        clean_button = self.add_button("Vaciar sala", Gtk.ResponseType.OK)
        clean_button.get_style_context().add_class("destructive-action")
        self.set_default(cancel_button)

        self.connect("response", self._on_response)
        self._timer_id = GLib.timeout_add_seconds(1, self._on_tick)
        self.show_all()
        cancel_button.grab_focus()
        self.present()

    def close_without_result(self) -> None:
        """Close the popup from outside (e.g. the API was switched off) without calling
        `on_done`; the caller already knows the request is over. Safe to call twice."""
        if self._finished:
            return
        self._finished = True
        self._stop_timer()
        self.destroy()

    @staticmethod
    def _label(markup: str) -> Gtk.Label:
        label = Gtk.Label(xalign=0)
        label.set_markup(markup)
        label.set_line_wrap(True)
        return label

    def _update_countdown_label(self) -> None:
        self._countdown_label.set_text(f"Se cancelará automáticamente en {self._remaining_s} s")

    def _stop_timer(self) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None

    def _on_tick(self) -> bool:
        self._remaining_s -= 1
        if self._remaining_s <= 0:
            self._timer_id = None  # returning False below removes the source
            self._finish(DECISION_TIMEOUT)
            return False
        self._update_countdown_label()
        return True

    def _on_response(self, _dialog, response_id: int) -> None:
        # Cancelar button, window X or Escape all count as a denial.
        self._finish(DECISION_CONFIRMED if response_id == Gtk.ResponseType.OK else DECISION_DENIED)

    def _finish(self, decision: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._stop_timer()
        logger.info("Local API clean decision: %s", decision)
        self._on_done(decision)
        self.destroy()
