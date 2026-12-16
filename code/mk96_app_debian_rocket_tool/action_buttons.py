"""The app's standard row buttons, so every window looks the same: icon only, with what
they do (Eliminar, Revocar, Editar, Gestionar) as the tooltip. Deleting things is red with
a bin icon, editing them is blue with a pencil icon."""

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

DELETE_ICON = "user-trash-symbolic"
EDIT_ICON = "document-edit-symbolic"
DELETE_CLASS = "mk96-delete-button"
EDIT_CLASS = "mk96-edit-button"

# Own colours: Yaru drops the red of "destructive-action" on icon-only buttons, and a grey
# pencil was hard to see. Works on light and dark themes (white icon on a solid colour).
ACTION_BUTTONS_CSS = Gtk.CssProvider()
ACTION_BUTTONS_CSS.load_from_data(
    b"button.mk96-delete-button { background-image: none; background-color: #c01c28;"
    b" border-color: #a51d2d; color: #ffffff; }"
    b" button.mk96-delete-button:hover { background-color: #e01b24; }"
    b" button.mk96-edit-button { background-image: none; background-color: #3584e4;"
    b" border-color: #1c71d8; color: #ffffff; }"
    b" button.mk96-edit-button:hover { background-color: #62a0ea; }"
    b" button.mk96-delete-button:disabled, button.mk96-edit-button:disabled { opacity: 0.5; }"
)


def delete_button(tooltip: str) -> Gtk.Button:
    """Red bin button, for actions that remove something."""
    return _icon_button(tooltip, DELETE_ICON, DELETE_CLASS)


def edit_button(tooltip: str) -> Gtk.Button:
    """Blue pencil button, for actions that open something to change it."""
    return _icon_button(tooltip, EDIT_ICON, EDIT_CLASS)


def _icon_button(tooltip: str, icon_name: str, css_class: str) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
    button.set_tooltip_text(tooltip)
    context = button.get_style_context()
    context.add_provider(ACTION_BUTTONS_CSS, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    context.add_class(css_class)
    return button
