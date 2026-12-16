from datetime import datetime, timedelta, timezone

from mk96_app_debian_rocket_tool.local_api_routes import AvailableRoom
from mk96_app_debian_rocket_tool.local_api_window import expiry_value
from mk96_app_debian_rocket_tool.local_api_sessions import (
    PERMISSION_CONFIG_KEYS,
    PERMISSIONS,
    Grant,
    Session,
    SessionOptions,
    TemporaryGrant,
)
from mk96_app_debian_rocket_tool.rc_capabilities import RoomListing
from mk96_app_debian_rocket_tool.session_manage_dialog import (
    renew_label,
    room_checks,
    temporary_expiry,
    temporary_rows,
    temporary_targets,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc).astimezone()
ALL = frozenset(PERMISSIONS)


def _exposure(exposure_id, room_id, name, room_type="c", allowed=("READ", "POST")):
    return {
        "id": exposure_id,
        "servidor_id": "s1",
        "room_id": room_id,
        "room_type": room_type,
        "nombre": name,
        "habilitada": True,
        **{PERMISSION_CONFIG_KEYS[p]: p in allowed for p in PERMISSIONS},
    }


CONFIG = [_exposure("e1", "r1", "general"), _exposure("e2", "r2", "ana", "d", ("READ",))]


def _session(grants=None, temporary=None, expires=NOW + timedelta(hours=8)):
    return Session(
        session_id="s",
        client_name="claude-code",
        process_chain=[],
        program="Claude Code",
        cwd="/home/u/x",
        pid=1,
        token_hash="h",
        expires_at=expires,
        grants=grants or {},
        options=SessionOptions(ttl_hours=8, max_read=500, prefix_template=None),
        temporary=temporary or [],
    )


def test_room_checks_show_the_grant_or_the_room_defaults():
    session = _session({"e1": Grant("e1", frozenset({"POST"}))})
    # A granted room shows its grant; any other room the permissions it would get.
    assert room_checks(session, CONFIG, lambda e: ALL) == {
        "e1": frozenset({"POST"}),
        "e2": frozenset({"READ"}),
    }


def test_temporary_rows_show_room_permissions_and_end():
    end = NOW + timedelta(hours=1)
    session = _session(
        temporary=[
            TemporaryGrant("e1", frozenset({"POST"}), end),
            TemporaryGrant("e1", frozenset({"READ"}), NOW - timedelta(minutes=1)),  # ended
            TemporaryGrant("e2", frozenset({"READ"}), None),
        ]
    )
    rows = temporary_rows(session, CONFIG, NOW)
    assert [(r.room, r.grant.permissions, r.until) for r in rows] == [
        ("#general", frozenset({"POST"}), f"{end.astimezone():%H:%M}"),
        ("@ana (DM)", frozenset({"READ"}), "fin de sesión"),
    ]
    assert rows[1].exposure is CONFIG[1]
    assert rows[0].grant is session.temporary[0]


def test_temporary_targets_offer_configured_rooms_then_unconfigured_listings_once():
    own = _exposure("own1", "r3", "random", allowed=())
    session = _session()
    session.own_exposures = {"own1": own}
    rooms = [
        AvailableRoom("s1", RoomListing("r1", "general", "General", "c")),  # configured
        AvailableRoom("s1", RoomListing("r3", "random", None, "c")),  # own copy reused
        AvailableRoom("s1", RoomListing("r4", "luis", "Luis Pérez", "d")),
    ]
    targets = temporary_targets(session, CONFIG, rooms)
    assert [t.label for t in targets] == [
        "#general",
        "@ana (DM)",
        "#random",
        "@luis (DM) · Luis Pérez",
    ]
    assert [t.configured for t in targets] == [True, True, False, False]
    assert targets[2].exposure is own
    new = targets[3].exposure
    assert (new["servidor_id"], new["room_id"], new["room_type"]) == ("s1", "r4", "d")
    assert not any(new[PERMISSION_CONFIG_KEYS[p]] for p in PERMISSIONS)


def test_temporary_targets_skip_disabled_rooms():
    disabled = {**CONFIG[1], "habilitada": False}
    rooms = [AvailableRoom("s1", RoomListing("r2", "ana", None, "d"))]
    # Disabled rooms are invisible to the API: not offered, not even as an unconfigured room.
    targets = temporary_targets(_session(), [CONFIG[0], disabled], rooms)
    assert [t.label for t in targets] == ["#general"]


def test_renew_label_follows_the_chosen_duration():
    session = _session()
    renewed = NOW + timedelta(hours=8)
    assert renew_label(session, NOW) == f"Renovar ({expiry_value(renewed, NOW)})"
    session.options = SessionOptions(ttl_hours=168, max_read=500, prefix_template=None)
    week = (NOW + timedelta(hours=168)).astimezone()
    assert renew_label(session, NOW) == f"Renovar ({week:%d/%m %H:%M})"  # another day: date too
    forever = _session(expires=None)
    forever.options = SessionOptions(ttl_hours=0, max_read=500, prefix_template=None)
    assert renew_label(forever, NOW) is None  # nothing to renew
    session.options = SessionOptions(ttl_hours=0, max_read=500, prefix_template=None)
    assert renew_label(session, NOW) == "Renovar sin caducidad"


def test_prefix_choice_id_matches_a_template_text_or_keeps_the_current_one():
    from mk96_app_debian_rocket_tool.session_manage_dialog import (
        CURRENT_PREFIX_ID,
        prefix_choice_id,
    )

    templates = [{"id": "bot", "nombre": "Bot", "texto": "🤖 "}]
    assert prefix_choice_id(templates, "🤖 ") == "bot"
    assert prefix_choice_id(templates, None) is None
    assert prefix_choice_id(templates, "[old] ") == CURRENT_PREFIX_ID


def test_temporary_expiry_until_session_end_is_the_session_expiry():
    session = _session()
    end = NOW + timedelta(hours=1)
    assert temporary_expiry(session, end) == end
    assert temporary_expiry(session, None) == session.expires_at


def test_expiry_value_has_no_caduca_word():
    from mk96_app_debian_rocket_tool.local_api_window import expiry_value

    assert expiry_value(NOW.replace(hour=21, minute=13), NOW) == "21:13"
    assert expiry_value(None, NOW) == "sin caducidad"
