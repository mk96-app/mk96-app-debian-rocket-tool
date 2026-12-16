import datetime

import pytest
import yaml

from mk96_app_debian_rocket_tool.config import (
    add_exposure,
    BUILTIN_TEMPLATES,
    add_template,
    all_templates,
    default_config,
    find_exposure,
    find_room_rule,
    find_template,
    get_active_servers,
    is_builtin_template,
    normalize_api_local,
    API_TTL_HOURS_OPTIONS,
    NO_EXPIRY,
    describe_ttl,
    API_CLIPBOARD_SECONDS_OPTIONS,
    CLIPBOARD_NEVER,
    describe_clipboard_seconds,
    normalize_rule,
    normalize_server,
    parse_config,
    remove_exposure,
    remove_server_exposures,
    remove_template,
    rules_for_server,
    serialize_config,
    set_default_template,
    set_exposure_permissions,
    set_server_active,
    update_template,
)
from mk96_app_debian_rocket_tool.meetings import normalize_meeting


def test_default_config_is_empty():
    config = default_config()
    assert config["servidores"] == []
    assert config["reglas"] == []
    assert config["salas_cache"] == {}
    assert config["reuniones"] == []


def test_parse_config_empty_text_returns_default():
    assert parse_config("") == default_config()


def test_parse_config_none_returns_default():
    assert parse_config(None) == default_config()


def test_parse_config_normalizes_servers():
    raw = """
servidores:
  - nombre: Trabajo
    activo: true
"""
    config = parse_config(raw)
    server = config["servidores"][0]
    assert server["nombre"] == "Trabajo"
    assert server["activo"] is True
    assert "id" in server and server["id"]


def test_parse_config_normalizes_rules_with_servidor_id():
    raw = """
reglas:
  - servidor_id: s1
    tipo: sala
    room_id: abc123
    sonido_id: cat
"""
    config = parse_config(raw)
    rule = config["reglas"][0]
    assert rule["servidor_id"] == "s1"
    assert rule["activa"] is True
    assert rule["etiqueta"] == ""
    assert "id" in rule and rule["id"]


def test_normalize_rule_keeps_explicit_values():
    rule = normalize_rule(
        {"servidor_id": "s1", "tipo": "mencion", "sonido_id": "bell", "activa": False, "id": "m1"}
    )
    assert rule == {
        "id": "m1",
        "servidor_id": "s1",
        "tipo": "mencion",
        "sonido_id": "bell",
        "etiqueta": "",
        "activa": False,
        "mencion_todos": False,
        "room_id": None,
        "room_type": None,
        "repeticion_modo": "una_vez",
        "repeticion_n": None,
        "repeticion_cada_polls": 1,
    }


def test_normalize_rule_defaults_repeticion_to_una_vez():
    rule = normalize_rule({"servidor_id": "s1", "tipo": "sala", "room_id": "r1", "sonido_id": "cat"})
    assert rule["repeticion_modo"] == "una_vez"
    assert rule["repeticion_n"] is None
    assert rule["repeticion_cada_polls"] == 1


def test_normalize_rule_keeps_explicit_repeticion_values():
    rule = normalize_rule(
        {
            "servidor_id": "s1",
            "tipo": "sala",
            "room_id": "r1",
            "sonido_id": "cat",
            "repeticion_modo": "n_veces",
            "repeticion_n": 3,
            "repeticion_cada_polls": 2,
        }
    )
    assert rule["repeticion_modo"] == "n_veces"
    assert rule["repeticion_n"] == 3
    assert rule["repeticion_cada_polls"] == 2


def test_normalize_server_keeps_explicit_values():
    server = normalize_server(
        {"id": "s1", "nombre": "Personal", "activo": True, "poll_interval_s": 60}
    )
    assert server == {"id": "s1", "nombre": "Personal", "activo": True, "poll_interval_s": 60}


def test_normalize_server_defaults_activo_to_false():
    server = normalize_server({"id": "s1", "nombre": "Personal"})
    assert server["activo"] is False


def test_normalize_server_defaults_poll_interval_to_30():
    server = normalize_server({"id": "s1", "nombre": "Personal"})
    assert server["poll_interval_s"] == 30


def test_normalize_server_keeps_explicit_poll_interval():
    server = normalize_server({"id": "s1", "nombre": "Personal", "poll_interval_s": 15})
    assert server["poll_interval_s"] == 15


def test_get_active_servers_empty_when_no_servers():
    assert get_active_servers(default_config()) == []


def test_get_active_servers_returns_all_flagged_ones():
    config = default_config()
    config["servidores"] = [
        normalize_server({"id": "s1", "nombre": "Trabajo", "activo": True}),
        normalize_server({"id": "s2", "nombre": "Personal", "activo": True}),
        normalize_server({"id": "s3", "nombre": "Otro", "activo": False}),
    ]
    assert [s["id"] for s in get_active_servers(config)] == ["s1", "s2"]


def test_set_server_active_only_touches_that_server():
    config = default_config()
    config["servidores"] = [
        normalize_server({"id": "s1", "nombre": "Trabajo", "activo": True}),
        normalize_server({"id": "s2", "nombre": "Personal", "activo": False}),
    ]
    set_server_active(config, "s2", True)
    assert [s["activo"] for s in config["servidores"]] == [True, True]
    set_server_active(config, "s1", False)
    assert [s["activo"] for s in config["servidores"]] == [False, True]


def test_parse_config_fills_quiet_hours_defaults():
    assert parse_config("")["no_molestar"]["horario_activo"] is False


def test_parse_config_reads_quiet_hours():
    config = parse_config("no_molestar:\n  horario_activo: true\n  desde: '23:00'\n")
    assert config["no_molestar"]["horario_activo"] is True
    assert config["no_molestar"]["desde"] == "23:00"
    assert config["no_molestar"]["hasta"] == "08:00"


def test_normalize_rule_mencion_todos_defaults_to_false():
    rule = normalize_rule({"servidor_id": "s1", "tipo": "mencion", "sonido_id": "x"})
    assert rule["mencion_todos"] is False


def test_rules_for_server_filters_by_servidor_id():
    config = default_config()
    config["reglas"] = [
        normalize_rule({"servidor_id": "s1", "tipo": "sala", "room_id": "r1", "sonido_id": "cat"}),
        normalize_rule({"servidor_id": "s2", "tipo": "sala", "room_id": "r2", "sonido_id": "dog"}),
    ]
    result = rules_for_server(config, "s1")
    assert len(result) == 1
    assert result[0]["room_id"] == "r1"


def test_find_room_rule_returns_matching_rule():
    config = default_config()
    config["reglas"] = [
        normalize_rule({"servidor_id": "s1", "tipo": "sala", "room_id": "r1", "sonido_id": "cat"}),
    ]
    found = find_room_rule(config, "s1", "r1")
    assert found is not None
    assert found["sonido_id"] == "cat"


def test_find_room_rule_returns_none_when_no_match():
    config = default_config()
    config["reglas"] = [
        normalize_rule({"servidor_id": "s1", "tipo": "sala", "room_id": "r1", "sonido_id": "cat"}),
    ]
    assert find_room_rule(config, "s1", "r2") is None


def test_find_room_rule_ignores_other_servers():
    config = default_config()
    config["reglas"] = [
        normalize_rule({"servidor_id": "s2", "tipo": "sala", "room_id": "r1", "sonido_id": "cat"}),
    ]
    assert find_room_rule(config, "s1", "r1") is None


def test_find_room_rule_ignores_mention_rules():
    config = default_config()
    config["reglas"] = [
        normalize_rule({"servidor_id": "s1", "tipo": "mencion", "sonido_id": "bell"}),
    ]
    assert find_room_rule(config, "s1", "r1") is None


def test_serialize_and_parse_roundtrip():
    config = default_config()
    config["servidores"].append(normalize_server({"nombre": "Trabajo", "activo": True}))
    servidor_id = config["servidores"][0]["id"]
    config["reglas"].append(
        normalize_rule({"servidor_id": servidor_id, "tipo": "sala", "room_id": "r1", "sonido_id": "dog"})
    )
    config["salas_cache"]["r1"] = "Sala de prueba"

    text = serialize_config(config)
    assert parse_config(text) == config


def test_default_config_includes_empty_reuniones():
    assert default_config()["reuniones"] == []


def test_parse_config_normalizes_meetings():
    raw = """
reuniones:
  - titulo: Sync semanal
    fecha_hora: "2026-08-20T10:00"
"""
    config = parse_config(raw)
    meeting = config["reuniones"][0]
    assert meeting["titulo"] == "Sync semanal"
    assert meeting["repeticion_modo"] == "ninguna"
    assert "id" in meeting and meeting["id"]


def test_serialize_and_parse_roundtrip_includes_meetings():
    config = default_config()
    config["reuniones"].append(
        normalize_meeting(
            {"titulo": "Sync", "fecha_hora": "2026-08-20T10:00", "repeticion_fin": "2026-12-31"}
        )
    )
    text = serialize_config(config)
    assert parse_config(text) == config


def test_default_config_has_api_local_off_and_empty():
    api = default_config()["api_local"]
    assert api == {
        "activa": False,
        "ttl_horas": 8,
        "max_mensajes_lectura": 500,
        "portapapeles_segundos": 45,
        "salas": [],
        "plantillas": [],
        "plantilla_defecto": "client-bot",
    }


def test_parse_config_normalizes_api_local():
    config = parse_config(
        "api_local:\n"
        "  activa: true\n"
        "  ttl_horas: 3\n"
        "  max_mensajes_lectura: 1000\n"
        "  salas:\n"
        "    - servidor_id: s1\n"
        "      room_id: r1\n"
        "      nombre: general\n"
    )
    api = config["api_local"]
    assert api["activa"] is True
    assert api["ttl_horas"] == 8
    assert api["max_mensajes_lectura"] == 1000
    assert api["salas"][0]["id"]
    assert api["salas"][0]["room_type"] == "c"
    assert api["salas"][0]["leer"] is False
    assert api["salas"][0]["publicar"] is False


@pytest.mark.parametrize(
    "raw",
    [None, {"ttl_horas": "x", "max_mensajes_lectura": 7, "portapapeles_segundos": 7}],
)
def test_normalize_api_local_invalid_values_fall_back_to_defaults(raw):
    api = normalize_api_local(raw)
    assert api["ttl_horas"] == 8
    assert api["max_mensajes_lectura"] == 500
    assert api["portapapeles_segundos"] == 45
    assert api["activa"] is False


@pytest.mark.parametrize("ttl", [1, 24])
def test_normalize_api_local_keeps_valid_ttl(ttl):
    assert normalize_api_local({"ttl_horas": ttl})["ttl_horas"] == ttl


def test_ttl_options_and_labels():
    assert API_TTL_HOURS_OPTIONS == (NO_EXPIRY, 1, 4, 8, 24, 168, 720, 2160, 8760)
    assert NO_EXPIRY == 0
    assert [describe_ttl(hours) for hours in API_TTL_HOURS_OPTIONS] == [
        "Sin caducidad", "1 h", "4 h", "8 h", "1 d", "1 S", "1 M", "3 M", "1 A",
    ]


def test_clipboard_options_and_labels():
    assert API_CLIPBOARD_SECONDS_OPTIONS == (15, 30, 45, 60, 120, 300, CLIPBOARD_NEVER)
    assert CLIPBOARD_NEVER == 0
    assert [describe_clipboard_seconds(s) for s in API_CLIPBOARD_SECONDS_OPTIONS] == [
        "15 s", "30 s", "45 s", "1 min", "2 min", "5 min", "Nunca",
    ]


@pytest.mark.parametrize(
    "stored, expected", [(15, 15), (0, 0), (300, 300), (46, 45), ("x", 45), (False, 45), (True, 45)]
)
def test_clipboard_seconds_load(stored, expected):
    assert normalize_api_local({"portapapeles_segundos": stored})["portapapeles_segundos"] == expected


@pytest.mark.parametrize("stored, expected", [(24, 24), (0, 0), (8760, 8760), (5, 8), ("x", 8), (False, 8), (True, 8)])
def test_old_ttl_values_load(stored, expected):
    assert normalize_api_local({"ttl_horas": stored})["ttl_horas"] == expected


def test_add_exposure_is_idempotent_per_room():
    config = default_config()
    room = {"room_id": "r1", "nombre": "general", "tipo": "p", "descripcion": ""}
    first = add_exposure(config, "s1", room)
    second = add_exposure(config, "s1", room)
    assert len(config["api_local"]["salas"]) == 1
    assert second is first
    assert first["leer"] is False and first["publicar"] is False
    assert first["room_type"] == "p"
    assert first["nombre"] == "general"


def test_remove_and_set_permissions():
    config = default_config()
    room = {"room_id": "r1", "nombre": "general", "tipo": "c", "descripcion": ""}
    exposure = add_exposure(config, "s1", room)
    set_exposure_permissions(config, exposure["id"], {"leer": True, "publicar": False})
    found = find_exposure(config, exposure["id"])
    assert found["leer"] is True and found["publicar"] is False
    remove_exposure(config, exposure["id"])
    assert find_exposure(config, exposure["id"]) is None
    assert config["api_local"]["salas"] == []


@pytest.mark.parametrize("value", ["false", 1, None])
def test_normalize_exposure_non_boolean_permissions_are_denied(value):
    from mk96_app_debian_rocket_tool.config import normalize_exposure

    exposure = normalize_exposure(
        {"servidor_id": "s1", "room_id": "r1", "leer": value, "publicar": value}
    )
    assert exposure["leer"] is False
    assert exposure["publicar"] is False


def test_remove_server_exposures_only_drops_that_server():
    config = default_config()
    room = {"room_id": "r1", "nombre": "general", "tipo": "c", "descripcion": ""}
    add_exposure(config, "s1", room)
    keep = add_exposure(config, "s2", room)
    remove_server_exposures(config, "s1")
    assert config["api_local"]["salas"] == [keep]


@pytest.mark.parametrize("value", ["false", 1, None])
def test_normalize_api_local_activa_must_be_boolean_true(value):
    assert normalize_api_local({"activa": value})["activa"] is False


def test_builtin_templates_always_present_and_first():
    custom = {"id": "a", "nombre": "Mine", "texto": "m"}
    for raw in ({}, {"plantillas": [custom]}, {"plantillas": 5}, {"plantillas": []}):
        merged = all_templates(normalize_api_local(raw))
        assert merged[: len(BUILTIN_TEMPLATES)] == [
            {"id": "client-bot", "nombre": "Client", "texto": "🤖 [{cliente}]"},
            {"id": "bot", "nombre": "Bot", "texto": "🤖"},
            {"id": "client", "nombre": "Simple", "texto": "[{cliente}]"},
            {"id": "client-bold", "nombre": "Negrita", "texto": "*{cliente}:*"},
            {"id": "auto", "nombre": "Auto", "texto": "⚙️ [{cliente}]"},
            {"id": "notice", "nombre": "Aviso", "texto": "📢"},
        ]
    assert all_templates(normalize_api_local({"plantillas": [custom]}))[len(BUILTIN_TEMPLATES):] == [
        custom
    ]
    assert normalize_api_local({"plantillas": 5})["plantillas"] == []
    # Fresh copies: mutating the merged list never alters the constants.
    all_templates({})[0]["texto"] = "x"
    assert BUILTIN_TEMPLATES[0]["texto"] == "🤖 [{cliente}]"


def test_saved_template_loses_its_trailing_space():
    config = normalize_api_local({"plantillas": [{"id": "a", "nombre": "Mine", "texto": "🤖  "}]})
    assert config["plantillas"][0]["texto"] == "🤖"


def test_missing_default_is_client_bot():
    assert normalize_api_local({})["plantilla_defecto"] == "client-bot"
    assert normalize_api_local(None)["plantilla_defecto"] == "client-bot"
    assert normalize_api_local({"plantilla_defecto": None})["plantilla_defecto"] is None


@pytest.mark.parametrize("old, new", [("robot-cliente", "client-bot"), ("robot", "bot")])
def test_old_default_ids_are_mapped(old, new):
    assert normalize_api_local({"plantilla_defecto": old})["plantilla_defecto"] == new


def test_stored_entries_with_builtin_or_old_ids_are_dropped():
    api = normalize_api_local(
        {
            "plantillas": [
                {"id": "bot", "nombre": "Hacked", "texto": "x"},
                {"id": "client-bot", "nombre": "Hacked", "texto": "x"},
                {"id": "robot", "nombre": "Old", "texto": "x"},
                {"id": "robot-cliente", "nombre": "Old", "texto": "x"},
                {"id": "mine", "nombre": "Mine", "texto": "m"},
            ],
        }
    )
    assert api["plantillas"] == [{"id": "mine", "nombre": "Mine", "texto": "m"}]


def test_builtin_templates_cannot_be_edited_or_removed():
    config = default_config()
    for template_id in ("client-bot", "bot"):
        assert is_builtin_template(template_id)
        with pytest.raises(ValueError):
            update_template(config, template_id, "x", "y")
        with pytest.raises(ValueError):
            remove_template(config, template_id)
    assert not is_builtin_template("other")
    assert find_template(config, "bot")["nombre"] == "Bot"
    assert config["api_local"]["plantilla_defecto"] == "client-bot"


def test_empty_custom_list_stays_empty():
    api = normalize_api_local({"plantillas": [], "plantilla_defecto": "x"})
    assert api["plantillas"] == []
    assert api["plantilla_defecto"] is None


def test_template_missing_keys_is_dropped():
    api = normalize_api_local(
        {
            "plantillas": [
                {"id": "a", "nombre": "ok", "texto": "t"},
                {"id": "b", "nombre": "no text"},
                {"id": "c", "texto": "no name"},
                {"id": "d", "nombre": 1, "texto": "t"},
                {"id": "e", "nombre": "n", "texto": None},
                "garbage",
            ],
            "plantilla_defecto": "a",
        }
    )
    assert api["plantillas"] == [{"id": "a", "nombre": "ok", "texto": "t"}]
    assert api["plantilla_defecto"] == "a"


def test_template_without_id_gets_one():
    api = normalize_api_local({"plantillas": [{"nombre": "n", "texto": "t"}]})
    assert api["plantillas"][0]["id"]


def test_dangling_default_becomes_none():
    api = normalize_api_local(
        {"plantillas": [{"id": "a", "nombre": "n", "texto": "t"}], "plantilla_defecto": "gone"}
    )
    assert api["plantilla_defecto"] is None


def test_remove_default_template_clears_default():
    config = default_config()
    template = add_template(config, "Mine", "m ")
    set_default_template(config, template["id"])
    remove_template(config, template["id"])
    assert find_template(config, template["id"]) is None
    assert config["api_local"]["plantilla_defecto"] is None
    assert config["api_local"]["plantillas"] == []


def test_add_update_remove_template():
    config = default_config()
    template = add_template(config, "Mine", "[{cliente}] ")
    assert find_template(config, template["id"]) == template
    assert template["texto"] == "[{cliente}]"  # the space after the prefix is always added
    update_template(config, template["id"], "Renamed", "x ")
    assert find_template(config, template["id"])["nombre"] == "Renamed"
    assert find_template(config, template["id"])["texto"] == "x"
    set_default_template(config, template["id"])
    assert config["api_local"]["plantilla_defecto"] == template["id"]
    set_default_template(config, None)
    assert config["api_local"]["plantilla_defecto"] is None
    remove_template(config, template["id"])
    assert find_template(config, template["id"]) is None
    update_template(config, "missing", "a", "b")


@pytest.mark.parametrize(
    "api_local",
    [
        {"plantillas": 5},
        {"plantillas": "robot"},
        {"plantillas": [{"id": 1, "nombre": "a", "texto": "t"}]},
        {"plantillas": [{"id": True, "nombre": "a", "texto": "t"}]},
        {"plantillas": [{"id": datetime.date(2026, 1, 1), "nombre": "a", "texto": "t"}]},
        {"plantillas": [{"id": ["x"], "nombre": "a", "texto": "t"}]},
        {"plantillas": [{"id": "", "nombre": "a", "texto": "t"}]},
        {"plantilla_defecto": ["x"]},
        {
            "plantillas": [
                {"id": "dup", "nombre": "a", "texto": "t"},
                {"id": "dup", "nombre": "b", "texto": "u"},
            ],
            "plantilla_defecto": "dup",
        },
    ],
)
def test_parse_config_hand_edited_templates_never_crash(api_local):
    text = yaml.safe_dump({"api_local": api_local})
    section = parse_config(text)["api_local"]
    ids = [t["id"] for t in all_templates(section)]
    assert all(isinstance(i, str) and i for i in ids)
    assert len(ids) == len(set(ids))
    default = section["plantilla_defecto"]
    assert default is None or default in ids


NEW_PERMISSION_KEYS = ("editar", "borrar", "limpiar")


def test_old_exposure_loads_new_permissions_false():
    raw = yaml.safe_dump(
        {
            "api_local": {
                "salas": [
                    {
                        "id": "e1",
                        "servidor_id": "s1",
                        "room_id": "r1",
                        "nombre": "general",
                        "leer": True,
                        "publicar": True,
                    }
                ]
            }
        }
    )
    exposure = parse_config(raw)["api_local"]["salas"][0]
    assert exposure["leer"] is True and exposure["publicar"] is True
    assert all(exposure[key] is False for key in NEW_PERMISSION_KEYS)


@pytest.mark.parametrize(
    "value, expected", [(True, True), (False, False), ("true", False), (1, False), (None, False)]
)
def test_new_permission_flags_strict_booleans(value, expected):
    from mk96_app_debian_rocket_tool.config import normalize_exposure

    exposure = normalize_exposure(
        {"servidor_id": "s1", "room_id": "r1", **{key: value for key in NEW_PERMISSION_KEYS}}
    )
    assert all(exposure[key] is expected for key in NEW_PERMISSION_KEYS)


def test_new_permission_flags_survive_a_save_and_load():
    config = default_config()
    exposure = add_exposure(config, "s1", {"room_id": "r1", "nombre": "general", "tipo": "c"})
    assert all(exposure[key] is False for key in NEW_PERMISSION_KEYS)
    set_exposure_permissions(config, exposure["id"], {"editar": True, "limpiar": True})
    loaded = parse_config(serialize_config(config))["api_local"]["salas"][0]
    assert {key: loaded[key] for key in ("leer", "publicar", *NEW_PERMISSION_KEYS)} == {
        "leer": False,
        "publicar": False,
        "editar": True,
        "borrar": False,
        "limpiar": True,
    }


def test_set_exposure_permissions_only_changes_given_flags():
    config = default_config()
    exposure = add_exposure(config, "s1", {"room_id": "r1", "nombre": "general", "tipo": "c"})
    set_exposure_permissions(config, exposure["id"], {"borrar": True})
    set_exposure_permissions(config, exposure["id"], {"leer": True, "publicar": False})
    assert exposure["borrar"] is True and exposure["leer"] is True


@pytest.mark.parametrize(
    "flags", [{"admin": True}, {"Leer": True}, {"editar": 1}, {"borrar": "true"}]
)
def test_set_exposure_permissions_rejects_unknown_keys_and_non_booleans(flags):
    config = default_config()
    exposure = add_exposure(config, "s1", {"room_id": "r1", "nombre": "general", "tipo": "c"})
    with pytest.raises(ValueError):
        set_exposure_permissions(config, exposure["id"], flags)
    assert all(exposure[key] is False for key in ("leer", "publicar", *NEW_PERMISSION_KEYS))


@pytest.mark.parametrize(
    "raw_value, expected",
    [(None, True), (True, True), (False, False), ("no", True), (0, True)],
)
def test_normalize_exposure_is_enabled_unless_explicitly_false(raw_value, expected):
    from mk96_app_debian_rocket_tool.config import normalize_exposure

    raw = {"servidor_id": "s", "room_id": "r"}
    if raw_value is not None:
        raw["habilitada"] = raw_value
    assert normalize_exposure(raw)["habilitada"] is expected


def test_set_exposure_enabled_keeps_its_permissions():
    from mk96_app_debian_rocket_tool.config import (
        add_exposure,
        find_exposure,
        set_exposure_enabled,
    )

    config = default_config()
    exposure = add_exposure(config, "s", {"room_id": "r", "nombre": "general"})
    set_exposure_permissions(config, exposure["id"], {"leer": True})
    set_exposure_enabled(config, exposure["id"], False)
    assert find_exposure(config, exposure["id"])["habilitada"] is False
    assert find_exposure(config, exposure["id"])["leer"] is True
    set_exposure_enabled(config, exposure["id"], True)
    assert find_exposure(config, exposure["id"])["habilitada"] is True


def test_api_snapshot_hides_disabled_rooms_and_keeps_them_apart():
    from mk96_app_debian_rocket_tool.config import api_snapshot, normalize_exposure

    enabled = normalize_exposure({"id": "a", "servidor_id": "s", "room_id": "r1"})
    disabled = normalize_exposure({"id": "b", "servidor_id": "s", "room_id": "r2", "habilitada": False})
    api_local = normalize_api_local({"salas": [enabled, disabled]})
    snapshot = api_snapshot(api_local)
    assert [e["id"] for e in snapshot["salas"]] == ["a"]
    assert [e["id"] for e in snapshot["salas_deshabilitadas"]] == ["b"]
    snapshot["salas"][0]["leer"] = True  # a copy: the config is never changed through it
    assert api_local["salas"][0]["leer"] is False
