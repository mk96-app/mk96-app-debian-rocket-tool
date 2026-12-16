"""The "Skill de IA" dialog ("Herramientas" menu): installs or updates the AI assistant
skill for Claude Code and/or Codex.

One row per tool: a checkbox and its state in colour (green "Al día", orange
"Desactualizada" when the installed copy differs from the app's, grey "No instalada" or "No
detectado"). "Instalar" copies the skill into the ticked tools and the dialog then says what
was installed or updated, with "Aceptar"; an error is shown in red and the form stays.
"""

from collections.abc import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from mk96_app_debian_rocket_tool.skill_installer import (
    STATE_MISSING,
    STATE_NOT_DETECTED,
    STATE_OUTDATED,
    STATE_UP_TO_DATE,
    SkillTarget,
    ToolRow,
    install_summary,
)

DIALOG_TITLE = "Skill de IA"
DIALOG_WIDTH = 340
DIALOG_BORDER = 14
# (text, colour) of each state; the colours are the app's (servers tab and API tab).
STATE_TEXTS = {
    STATE_UP_TO_DATE: ("Al día", "#2ec27e"),
    STATE_OUTDATED: ("Desactualizada", "#e5a50a"),
    STATE_MISSING: ("No instalada", "#9a9996"),
    STATE_NOT_DETECTED: ("No detectado", "#9a9996"),
}
ERROR_COLOR = "#e01b24"
INSTALL_FOR_TEXT = "Instalar para:"

InstallFn = Callable[[list[SkillTarget]], None]


def ticked_by_default(state: str) -> bool:
    """A tool starts ticked when its copy is missing or outdated."""
    return state in (STATE_MISSING, STATE_OUTDATED)


def _colored(text: str, color: str) -> str:
    return f'<span foreground="{color}">{GLib.markup_escape_text(text)}</span>'


class SkillDialog(Gtk.Dialog):
    def __init__(self, parent: Gtk.Window | None, rows: list[ToolRow], on_install: InstallFn):
        """`on_install(targets)` copies the skill into those tools; it raises OSError on
        failure (shown here). Not modal."""
        super().__init__(title=DIALOG_TITLE, transient_for=parent, modal=False)
        self._rows = rows
        self._on_install = on_install
        self.set_default_size(DIALOG_WIDTH, -1)
        self.set_resizable(False)
        box = self.get_content_area()
        box.set_spacing(10)
        box.set_border_width(DIALOG_BORDER)
        # A fixed width: wrapping labels would otherwise ask for a narrow, tall dialog.
        box.set_size_request(DIALOG_WIDTH - 2 * DIALOG_BORDER, -1)

        self._form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._form.pack_start(Gtk.Label(label=INSTALL_FOR_TEXT, xalign=0), False, False, 0)
        grid = Gtk.Grid(column_spacing=24, row_spacing=6)
        grid.set_margin_start(6)
        self._checks: list[tuple[ToolRow, Gtk.CheckButton]] = []
        for index, row in enumerate(rows):
            check = Gtk.CheckButton(label=row.target.tool)
            check.set_active(ticked_by_default(row.state))
            check.set_sensitive(row.state != STATE_NOT_DETECTED)
            check.set_hexpand(True)
            check.connect("toggled", lambda _c: self._update_install_button())
            state_text, color = STATE_TEXTS[row.state]
            state_label = Gtk.Label(xalign=1)
            state_label.set_markup(_colored(state_text, color))
            grid.attach(check, 0, index, 1, 1)
            grid.attach(state_label, 1, index, 1, 1)
            self._checks.append((row, check))
        self._form.pack_start(grid, False, False, 0)
        self._error_label = Gtk.Label(xalign=0)
        self._error_label.set_line_wrap(True)
        self._error_label.set_no_show_all(True)
        self._form.pack_start(self._error_label, False, False, 0)
        box.pack_start(self._form, False, False, 0)

        self._result = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._result.set_no_show_all(True)
        self._summary_label = Gtk.Label(xalign=0)
        self._summary_label.set_line_wrap(True)
        self._result.pack_start(self._summary_label, False, False, 0)
        box.pack_start(self._result, False, False, 0)

        self._cancel_button = self.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        self._install_button = self.add_button("Instalar", Gtk.ResponseType.OK)
        self._install_button.get_style_context().add_class("suggested-action")
        self._accept_button = self.add_button("Aceptar", Gtk.ResponseType.CLOSE)
        self._accept_button.set_no_show_all(True)
        self._accept_button.hide()
        self._update_install_button()
        self.connect("response", self._on_response)
        self.show_all()
        self.present()

    def _ticked(self) -> list[tuple[ToolRow, Gtk.CheckButton]]:
        return [(row, check) for row, check in self._checks if check.get_active()]

    def _update_install_button(self) -> None:
        self._install_button.set_sensitive(bool(self._ticked()))

    def _on_response(self, _dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            self._install()
        else:  # Cancelar, Aceptar, window X or Escape
            self.destroy()

    def _install(self) -> None:
        ticked = [row for row, _check in self._ticked()]
        if not ticked:
            return
        try:
            self._on_install([row.target for row in ticked])
        except OSError as exc:
            self._error_label.set_markup(
                _colored(f"No se pudo instalar: {exc.strerror or exc}", ERROR_COLOR)
            )
            self._error_label.show()
            return
        self.show_result(install_summary([(row.target, row.state) for row in ticked]))

    def show_result(self, summary: str) -> None:
        """Switch from the form to the result (what was installed or updated, Aceptar)."""
        self._form.hide()
        self._cancel_button.hide()
        self._install_button.hide()
        self._summary_label.set_markup(f"<b>{GLib.markup_escape_text(summary)}</b>")
        self._result.set_no_show_all(False)
        self._result.show_all()
        self._accept_button.show()
        self.resize(DIALOG_WIDTH, 1)  # the form's height is no longer needed
        self._accept_button.grab_focus()
