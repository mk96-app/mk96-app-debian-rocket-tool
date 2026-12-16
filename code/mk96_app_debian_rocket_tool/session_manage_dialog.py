""""Gestionar sesión" window: the owner sees and edits one local API session by hand.

Built like "Crear sesión": the session's data (client, program, folder, expiry with
"Renovar" and a copy-token button), the shared rooms table with every enabled room (the
session's own ones included and ticked as granted), "Temporales" below with the same
columns plus "Hasta" and a bin button ("+ Añadir temporal" grants permissions on any of the
owner's rooms or DMs for a while, like the room-request popup), then the prefix, duration
and read limit. Every change applies at once through the app's actions; the window follows
the live session and closes when the session is gone."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from mk96_app_debian_rocket_tool.action_buttons import delete_button
from mk96_app_debian_rocket_tool.api_approval_dialog import (
    build_number_combo,
    build_prefix_combo,
    prefix_combo_template_id,
    short_path,
)
from mk96_app_debian_rocket_tool.config import (
    API_READ_LIMIT_OPTIONS,
    API_TTL_HOURS_OPTIONS,
    NO_EXPIRY,
    describe_ttl,
    normalize_exposure,
)
from mk96_app_debian_rocket_tool.local_api_routes import AvailableRoom
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSIONS,
    Session,
    SessionOptions,
    TemporaryGrant,
    available_permissions,
    session_exposure,
    utc_now,
)
from mk96_app_debian_rocket_tool.local_api_window import (
    SESSION_FIELD_SEPARATOR,
    describe_exposure_room,
    expiry_value,
)
from mk96_app_debian_rocket_tool.room_request_dialog import duration_choices
from mk96_app_debian_rocket_tool.rooms_table import (
    BUTTON_ROW_HEIGHT,
    PERMISSION_FULL_NAMES,
    RoomsTable,
    check_state,
    shared_column_groups,
)

WINDOW_TITLE = "Gestionar sesión"
DIALOG_WIDTH = 480  # px; "Crear sesión" plus the bin column of "Temporales"
UNTIL_SESSION_END_TEXT = "fin de sesión"
NO_TEMPORARY_TEXT = "Sin permisos temporales"
COPY_TOKEN_TOOLTIP = "Copiar token"
RENEW_NO_EXPIRY_LABEL = "Renovar sin caducidad"
TEMPORARY_EXTRA_TITLES = ("",)  # after the permissions: a bin button
# Fixed list heights (more rows scroll): the window keeps its size when rooms or temporary
# grants come and go, and never gets smaller than this.
ROOMS_ROWS = 3
TEMPORARY_ROWS = 2
# Prefix combo entry for a session prefix that matches no template any more (kept as is).
CURRENT_PREFIX_ID = "__current__"
CURRENT_PREFIX_LABEL = "Actual"


@dataclass(frozen=True, slots=True)
class TemporaryRow:
    """One active temporary grant, as the columns of the "Temporales" table."""

    grant: TemporaryGrant
    room: str
    exposure: dict | None  # None when the room is no longer known
    until: str


@dataclass(frozen=True, slots=True)
class TemporaryTarget:
    """A room a temporary grant can go to: a config exposure, or the session's own copy of
    an unconfigured room (an existing one, else a new one with every flag off)."""

    label: str
    exposure: dict
    configured: bool


@dataclass(frozen=True, slots=True)
class ManageActions:
    """What the window may read and change, all bound to one session by the app. Every
    change refreshes the app's views (and this window) itself."""

    get_session: Callable[[], Session | None]
    exposures: Callable[[], list[dict]]
    capabilities_for: Callable[[dict], frozenset[str]]
    available_rooms: Callable[[], list[AvailableRoom]]
    templates: Callable[[], list[dict]]
    set_options: Callable[[SessionOptions], None]
    set_grant: Callable[[str, frozenset[str]], None]
    set_temporary: Callable[[TemporaryGrant, frozenset[str]], None]
    remove_temporary: Callable[[TemporaryGrant], None]
    add_temporary: Callable[[TemporaryTarget, frozenset[str], datetime | None], None]
    renew: Callable[[], None]
    copy_token: Callable[[], None]


def room_checks(
    session: Session, exposures: list[dict], capabilities_for: Callable[[dict], frozenset[str]]
) -> dict[str, frozenset[str]]:
    """Ticks of the rooms table: a room of the session shows its grant; any other room the
    permissions it would get when included (config flags ∩ Rocket.Chat), as in "Crear
    sesión"."""
    return {
        e["id"]: (
            session.grants[e["id"]].permissions
            if e["id"] in session.grants
            else available_permissions(e, capabilities_for(e))
        )
        for e in exposures
    }


def temporary_rows(session: Session, exposures: list[dict], now: datetime) -> list[TemporaryRow]:
    """The temporary grants still active at `now`: room and when it ends (`HH:MM` /
    `fin de sesión`, shown after the room as "hasta ...")."""
    rows = []
    for grant in list(session.temporary):
        if grant.expires_at is not None and grant.expires_at <= now:
            continue
        exposure = session_exposure(session, exposures, grant.exposure_id)
        room = describe_exposure_room(exposure) if exposure is not None else grant.exposure_id
        until = (
            UNTIL_SESSION_END_TEXT
            if grant.expires_at is None
            else f"{grant.expires_at.astimezone():%H:%M}"
        )
        rows.append(TemporaryRow(grant, room, exposure, until))
    return rows


def _target_label(exposure: dict, display_name: str | None) -> str:
    label = describe_exposure_room(exposure)
    if display_name and display_name != exposure["nombre"]:
        label += f"{SESSION_FIELD_SEPARATOR}{display_name}"
    return label


def temporary_targets(
    session: Session, exposures: list[dict], available_rooms: list[AvailableRoom]
) -> list[TemporaryTarget]:
    """Enabled configured rooms first (config order), then the owner's other rooms and DMs
    by name. A room is offered once: an unconfigured room the session already has its own
    copy of reuses that copy. A disabled room is invisible to the API, so it is never
    offered (not even as an unconfigured one)."""
    targets = [TemporaryTarget(describe_exposure_room(e), e, True) for e in exposures if e["habilitada"]]
    configured = {(e["servidor_id"], e["room_id"]) for e in exposures}
    own_by_room = {(e["servidor_id"], e["room_id"]): e for e in session.own_exposures.values()}
    others = []
    for room in available_rooms:
        key = (room.servidor_id, room.listing.room_id)
        if key in configured:
            continue
        exposure = own_by_room.get(key) or normalize_exposure(
            {
                "id": secrets.token_hex(8),
                "servidor_id": room.servidor_id,
                "room_id": room.listing.room_id,
                "room_type": room.listing.room_type,
                "nombre": room.listing.name,
            }
        )
        label = _target_label(exposure, room.listing.display_name)
        others.append(TemporaryTarget(label, exposure, False))
    others.sort(key=lambda target: target.label.lower())
    return targets + others


def renew_label(session: Session, now: datetime) -> str | None:
    """What "Renovar" would do with the session's (possibly edited) duration: `Renovar
    (new expiry)` (see expiry_value), `Renovar sin caducidad`, or None when it never
    expires and keeps so."""
    if session.options.ttl_hours == NO_EXPIRY:
        return None if session.expires_at is None else RENEW_NO_EXPIRY_LABEL
    renewed = now + timedelta(hours=session.options.ttl_hours)
    return f"Renovar ({expiry_value(renewed, now)})"


def prefix_choice_id(templates: list[dict], prefix_text: str | None) -> str | None:
    """Prefix combo entry of the session's prefix text: the first template with that text,
    None for no prefix, CURRENT_PREFIX_ID when no template has it (any more)."""
    if prefix_text is None:
        return None
    match = next((t["id"] for t in templates if t["texto"] == prefix_text), None)
    return match or CURRENT_PREFIX_ID


def temporary_expiry(session: Session, chosen: datetime | None) -> datetime | None:
    """"Hasta que acabe la sesión" (None) is pinned to the session's current expiry, as for
    the room-request popup."""
    return session.expires_at if chosen is None else chosen


def _permission_checks(
    allowed: frozenset[str], ticked: frozenset[str], capabilities: frozenset[str]
) -> dict[str, Gtk.CheckButton]:
    """One labelled checkbox per permission, in PERMISSIONS order: only `allowed` ones can
    change; the tooltip gives the full name (and says so when the Rocket.Chat user lacks
    it)."""
    checks = {}
    for permission in PERMISSIONS:
        active, sensitive, tooltip = check_state(
            permission, permission in ticked, permission in allowed, capabilities
        )
        check = Gtk.CheckButton(label=PERMISSION_FULL_NAMES[permission])
        check.set_active(active and permission in allowed)
        check.set_sensitive(sensitive)
        check.set_tooltip_text(tooltip)
        checks[permission] = check
    return checks


def _ticked(checks: dict[str, Gtk.CheckButton]) -> frozenset[str]:
    return frozenset(p for p, check in checks.items() if check.get_active())


def _rooms_signature(session: Session, exposures: list[dict]) -> tuple:
    """What the rooms table shows; it is rebuilt only when this changes, so a click on it
    keeps its search, scroll and focus."""
    enabled = tuple(e["id"] for e in exposures if e["habilitada"])
    grants = tuple(sorted((i, g.permissions) for i, g in session.grants.items()))
    return enabled, grants


def _temporary_signature(rows: list[TemporaryRow]) -> tuple:
    return tuple((id(row.grant), row.grant.permissions, row.until) for row in rows)


class SessionManageDialog(Gtk.Dialog):
    def __init__(self, parent: Gtk.Window | None, actions: ManageActions):
        super().__init__(title=WINDOW_TITLE, transient_for=parent, modal=False)
        self._actions = actions
        self._refresh_pending = False
        self._rooms_shown: tuple | None = None
        self._temporary_shown: tuple | None = None
        self._temporary_by_id: dict[str, TemporaryGrant] = {}
        session = actions.get_session()
        self.set_default_size(DIALOG_WIDTH, -1)
        self.add_button("Aceptar", Gtk.ResponseType.CLOSE)
        self.connect("response", lambda dialog, _response: dialog.destroy())
        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)

        box.pack_start(self._build_header(session), False, False, 0)
        # Both tables share their column widths, so the permission columns line up.
        columns = shared_column_groups(len(TEMPORARY_EXTRA_TITLES))
        # An empty cell under the bin column keeps the tables' columns aligned.
        self._rooms = RoomsTable(
            [],
            {},
            actions.capabilities_for,
            extra_titles=("",) * len(TEMPORARY_EXTRA_TITLES),
            row_extras=lambda _room: [Gtk.Box() for _ in TEMPORARY_EXTRA_TITLES],
            column_groups=columns,
            min_rows=ROOMS_ROWS,
            max_rows=ROOMS_ROWS,
        )
        self._rooms.connect_row_changed(self._on_room_changed)
        box.pack_start(self._rooms.widget, True, True, 0)

        add_button = Gtk.Button(label="+ Añadir temporal")
        add_button.connect("clicked", lambda _b: self._ask_temporary())
        self._temporary = RoomsTable(
            [],
            {},
            self._temporary_capabilities,
            title_markup="<b>Temporales</b>",
            # Temporary grants are limited by Rocket.Chat only, not by the config flags.
            allowed_for=self._temporary_capabilities,
            name_for=lambda row: row["nombre"],
            with_include=False,
            searchable=False,
            count_text=None,
            header_widgets=[add_button],
            extra_titles=TEMPORARY_EXTRA_TITLES,
            row_extras=self._temporary_extras,
            column_groups=columns,
            empty_text=NO_TEMPORARY_TEXT,
            min_rows=TEMPORARY_ROWS,
            max_rows=TEMPORARY_ROWS,
            row_height=BUTTON_ROW_HEIGHT,
        )
        self._temporary.connect_row_changed(self._on_temporary_changed)
        box.pack_start(self._temporary.widget, False, False, 0)
        box.pack_start(self._build_options(session), False, False, 0)

        self._update()
        self.show_all()
        self.present()

    def refresh(self) -> None:
        """The session changed (or time passed): update once the current event is done, so
        a checkbox is never destroyed inside its own signal."""
        if self._refresh_pending:
            return
        self._refresh_pending = True

        def run() -> bool:
            self._refresh_pending = False
            self._update()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(run)

    def _update(self) -> None:
        session = self._actions.get_session()
        if session is None:
            self.destroy()
            return
        now = utc_now()
        exposures = self._actions.exposures()
        self._update_header(session, now)
        signature = _rooms_signature(session, exposures)
        if signature != self._rooms_shown:
            self._rooms_shown = signature
            enabled = [e for e in exposures if e["habilitada"]]
            self._rooms.set_rooms(
                enabled,
                room_checks(session, enabled, self._actions.capabilities_for),
                set(session.grants) & {e["id"] for e in enabled},
            )
        rows = temporary_rows(session, exposures, now)
        signature = _temporary_signature(rows)
        if signature != self._temporary_shown:
            self._temporary_shown = signature
            self._temporary_by_id = {str(index): row.grant for index, row in enumerate(rows)}
            self._temporary.set_rooms(
                [self._temporary_room(str(index), row) for index, row in enumerate(rows)],
                {str(index): row.grant.permissions for index, row in enumerate(rows)},
            )

    # -- Header and options ---------------------------------------------------------------

    def _build_header(self, session: Session) -> Gtk.Grid:
        """Cliente, Origen, Carpeta (unknown for manual sessions: no row) and Caducidad,
        whose row also has "Renovar" and the copy-token button."""
        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        rows = [("Cliente:", session.client_name), ("Origen:", session.program)]
        if session.cwd is not None:
            rows.append(("Carpeta:", short_path(session.cwd, str(Path.home()))))
        for row, (title, value) in enumerate(rows):
            grid.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            value_label = Gtk.Label(xalign=0)
            value_label.set_text(value)  # client-provided text: never markup
            value_label.set_ellipsize(Pango.EllipsizeMode.END)
            value_label.set_hexpand(True)
            grid.attach(value_label, 1, row, 2, 1)
        expiry_row = len(rows)
        grid.attach(Gtk.Label(label="Caducidad:", xalign=0), 0, expiry_row, 1, 1)
        self._expiry_label = Gtk.Label(xalign=0)
        self._expiry_label.set_hexpand(True)
        grid.attach(self._expiry_label, 1, expiry_row, 1, 1)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._renew_button = Gtk.Button()
        self._renew_button.set_no_show_all(True)
        self._renew_button.connect("clicked", lambda _b: self._actions.renew())
        buttons.pack_start(self._renew_button, False, False, 0)
        copy_button = Gtk.Button.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON)
        copy_button.set_tooltip_text(COPY_TOKEN_TOOLTIP)
        copy_button.connect("clicked", lambda _b: self._actions.copy_token())
        buttons.pack_start(copy_button, False, False, 0)
        grid.attach(buttons, 2, expiry_row, 1, 1)
        return grid

    def _update_header(self, session: Session, now: datetime) -> None:
        self._expiry_label.set_text(expiry_value(session.expires_at, now))
        label = renew_label(session, now)
        self._renew_button.set_visible(label is not None)
        if label is not None:
            self._renew_button.set_label(label)

    def _build_options(self, session: Session) -> Gtk.Grid:
        """Prefijo, Duración and Lectura máxima as in "Crear sesión", applied at once. A
        new duration changes the expiry on the next "Renovar"."""
        options = session.options
        templates = self._actions.templates()
        choice_id = prefix_choice_id(templates, options.prefix_template)
        prefix_combo = build_prefix_combo(templates, choice_id)
        if choice_id == CURRENT_PREFIX_ID:
            prefix_combo.append(
                CURRENT_PREFIX_ID, f"{CURRENT_PREFIX_LABEL} — {options.prefix_template}"
            )
            prefix_combo.set_active_id(CURRENT_PREFIX_ID)
        ttl_combo = build_number_combo(API_TTL_HOURS_OPTIONS, options.ttl_hours, describe_ttl)
        read_combo = build_number_combo(
            API_READ_LIMIT_OPTIONS, options.max_read, lambda n: f"{n} mensajes"
        )
        texts = {t["id"]: t["texto"] for t in templates}

        def on_changed(_combo) -> None:
            chosen = prefix_combo_template_id(prefix_combo)
            prefix = options.prefix_template if chosen == CURRENT_PREFIX_ID else texts.get(chosen)
            self._actions.set_options(
                SessionOptions(
                    API_TTL_HOURS_OPTIONS[ttl_combo.get_active()],
                    API_READ_LIMIT_OPTIONS[read_combo.get_active()],
                    prefix,
                )
            )

        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        for row, (title, combo) in enumerate(
            (("Prefijo:", prefix_combo), ("Duración:", ttl_combo), ("Lectura máxima:", read_combo))
        ):
            grid.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            combo.set_hexpand(True)
            combo.connect("changed", on_changed)
            grid.attach(combo, 1, row, 1, 1)
        return grid

    # -- Rooms ----------------------------------------------------------------------------

    def _on_room_changed(self, exposure_id: str, included: bool, ticked: frozenset[str]) -> None:
        """Including a room grants its ticked permissions; excluding it (or unticking them
        all) takes the room away from the session."""
        self._actions.set_grant(exposure_id, ticked if included else frozenset())

    # -- Temporary grants -----------------------------------------------------------------

    def _temporary_room(self, row_id: str, row: TemporaryRow) -> dict:
        """A "Temporales" table row: the grant's room name, plus what the table reads."""
        name = f"{row.room}{SESSION_FIELD_SEPARATOR}hasta {row.until}"
        return {"id": row_id, "nombre": name, "exposure": row.exposure}

    def _temporary_capabilities(self, room: dict) -> frozenset[str]:
        exposure = room["exposure"]
        return self._actions.capabilities_for(exposure) if exposure is not None else frozenset()

    def _temporary_extras(self, room: dict) -> list[Gtk.Widget]:
        remove_button = delete_button("Eliminar")
        grant = self._temporary_by_id[room["id"]]
        remove_button.connect("clicked", lambda _b: self._actions.remove_temporary(grant))
        return [remove_button]

    def _on_temporary_changed(self, row_id: str, _included: bool, ticked: frozenset[str]) -> None:
        self._actions.set_temporary(self._temporary_by_id[row_id], ticked)

    def _ask_temporary(self) -> None:
        session = self._actions.get_session()
        if session is None:
            return
        targets = temporary_targets(
            session, self._actions.exposures(), self._actions.available_rooms()
        )
        dialog, box = self._small_dialog("Añadir temporal")
        combo = Gtk.ComboBoxText()
        for target in targets:
            combo.append_text(target.label)
        box.pack_start(combo, False, False, 0)
        checks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.pack_start(checks_box, False, False, 0)
        checks: dict[str, Gtk.CheckButton] = {}
        choices = duration_choices(session.expires_at, utc_now())
        duration = Gtk.ComboBoxText()
        for label, _expires_at in choices:
            duration.append_text(label)
        duration.set_active(0)
        box.pack_start(Gtk.Label(label="Duración:", xalign=0), False, False, 0)
        box.pack_start(duration, False, False, 0)

        def on_room_changed(_combo) -> None:
            for child in checks_box.get_children():
                checks_box.remove(child)
            capabilities = self._actions.capabilities_for(targets[combo.get_active()].exposure)
            checks.clear()
            # Temporary grants are not limited by the config flags, only by Rocket.Chat.
            checks.update(_permission_checks(capabilities, frozenset(), capabilities))
            for check in checks.values():
                checks_box.pack_start(check, False, False, 0)
            checks_box.show_all()

        combo.connect("changed", on_room_changed)
        if targets:
            combo.set_active(0)
        dialog.show_all()
        response = dialog.run()
        ticked = _ticked(checks)
        if response == Gtk.ResponseType.OK and targets and ticked:
            _label, chosen = choices[duration.get_active()]
            self._actions.add_temporary(
                targets[combo.get_active()], ticked, temporary_expiry(session, chosen)
            )
        dialog.destroy()

    def _small_dialog(self, title: str) -> tuple[Gtk.Dialog, Gtk.Box]:
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True)
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        dialog.add_button("Añadir", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(6)
        box.set_border_width(12)
        return dialog, box
