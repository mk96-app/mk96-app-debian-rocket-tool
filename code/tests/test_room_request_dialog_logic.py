from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_routes import (
    DECISION_ALLOWED,
    DECISION_DENIED,
    MODE_PERMANENT,
    MODE_TEMPORARY,
    RoomDecision,
    RoomRequest,
)
from mk96_app_debian_rocket_tool.room_request_dialog import (
    DECISION_TIMEOUT,
    confirmation_text,
    decision_for,
    duration_choices,
    permanent_changes,
    permanent_label,
    room_row_text,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
ALL_LABELS = ["1 hora", "4 horas", "8 horas", "1 día", "Hasta que acabe la sesión"]


def test_duration_choices_without_session_expiry_has_all_five():
    choices = duration_choices(None, NOW)
    assert [label for label, _ in choices] == ALL_LABELS
    assert [at for _, at in choices] == [
        NOW + timedelta(hours=1),
        NOW + timedelta(hours=4),
        NOW + timedelta(hours=8),
        NOW + timedelta(hours=24),
        None,
    ]


def test_duration_choices_drops_options_past_the_session_expiry():
    choices = duration_choices(NOW + timedelta(hours=5), NOW)
    assert [label for label, _ in choices] == ["1 hora", "4 horas", "Hasta que acabe la sesión"]
    assert choices[-1][1] is None


def test_duration_choices_keeps_an_option_ending_exactly_at_the_expiry():
    choices = duration_choices(NOW + timedelta(hours=4), NOW)
    assert [label for label, _ in choices] == ["1 hora", "4 horas", "Hasta que acabe la sesión"]


def test_duration_choices_session_about_to_end_only_has_until_session_end():
    choices = duration_choices(NOW + timedelta(minutes=10), NOW)
    assert choices == [("Hasta que acabe la sesión", None)]


def test_permanent_label():
    assert permanent_label(False) == "Añadir a la configuración"
    assert permanent_label(True) == "Activar en la configuración"


def test_confirmation_text_for_a_room_not_configured():
    text = confirmation_text("general", frozenset({"POST", "READ"}), False)
    assert text == "Se va a añadir la sala general a la configuración con Leer y Publicar."


def test_confirmation_text_for_a_configured_room():
    text = confirmation_text("general", frozenset({"EDIT", "POST"}), True)
    assert text == "Se van a activar Publicar y Editar en la sala general configurada."


def test_confirmation_text_joins_three_or_more_with_commas():
    text = confirmation_text("dev", frozenset({"CLEAN", "READ", "DELETE"}), True)
    assert text == "Se van a activar Leer, Borrar y Limpiar en la sala dev configurada."


def test_confirmation_text_single_permission():
    text = confirmation_text("dev", frozenset({"READ"}), False)
    assert text == "Se va a añadir la sala dev a la configuración con Leer."


def test_decision_for_denied_ignores_everything_else():
    expected = RoomDecision(DECISION_DENIED, frozenset(), MODE_TEMPORARY, None, None)
    ticked = frozenset({"READ"})
    assert decision_for(DECISION_DENIED, ticked, True, NOW) == expected


def test_decision_for_timeout_has_no_permissions():
    got = decision_for(DECISION_TIMEOUT, frozenset({"READ"}), False, NOW)
    assert got == RoomDecision(DECISION_TIMEOUT, frozenset(), MODE_TEMPORARY, None, None)


def test_decision_for_allowed_temporary_carries_the_expiry():
    ticked = frozenset({"READ", "POST"})
    got = decision_for(DECISION_ALLOWED, ticked, False, NOW)
    assert got == RoomDecision(DECISION_ALLOWED, ticked, MODE_TEMPORARY, NOW, None)


def test_decision_for_allowed_temporary_until_session_end():
    got = decision_for(DECISION_ALLOWED, frozenset({"READ"}), False, None)
    assert got.mode == MODE_TEMPORARY and got.expires_at is None


def test_decision_for_allowed_permanent_has_no_expiry():
    ticked = frozenset({"READ"})
    got = decision_for(DECISION_ALLOWED, ticked, True, NOW)
    assert got == RoomDecision(DECISION_ALLOWED, ticked, MODE_PERMANENT, None, None)


def test_confirmation_text_single_permission_on_a_configured_room_is_singular():
    text = confirmation_text("dev", frozenset({"POST"}), True)
    assert text == "Se va a activar Publicar en la sala dev configurada."


def _request(**changes):
    fields = dict(
        client_name="cli",
        program="curl",
        cwd=None,
        pid=1,
        session_expires_at=None,
        servidor_id="srv1",
        room_id="rc-1",
        room_name="general",
        display_name=None,
        room_type="c",
        configured=True,
        permissions=frozenset({"READ", "POST", "EDIT"}),
        missing_in_config=frozenset({"EDIT"}),
        allow_permanent=True,
        reason=None,
    )
    fields.update(changes)
    return RoomRequest(**fields)


def test_permanent_changes_on_a_configured_room_are_only_the_flags_still_off():
    request = _request()
    assert permanent_changes(request, frozenset({"READ", "EDIT"})) == {"EDIT"}
    assert permanent_changes(request, frozenset({"READ", "POST"})) == frozenset()


def test_permanent_changes_on_a_room_not_configured_are_everything_ticked():
    request = _request(configured=False, missing_in_config=frozenset({"READ", "POST", "EDIT"}))
    assert permanent_changes(request, frozenset({"READ", "POST"})) == {"READ", "POST"}


def test_confirmation_text_configured_room_with_nothing_to_enable():
    text = confirmation_text("dev", frozenset(), True)
    assert text == (
        "La configuración de la sala dev no cambia: lo marcado ya está activado."
    )


def test_room_row_text_channel_without_display_name():
    assert room_row_text(_request(), "Trabajo") == "#general · canal · Trabajo"


def test_room_row_text_dm_shows_the_display_name():
    request = _request(room_name="agarcia", room_type="d", display_name="Ana García")
    assert room_row_text(request, "Trabajo") == "@agarcia (DM) · Ana García · Trabajo"


def test_room_row_text_skips_a_display_name_equal_to_the_name():
    request = _request(room_name="general", display_name="general")
    assert room_row_text(request, "Trabajo") == "#general · canal · Trabajo"
