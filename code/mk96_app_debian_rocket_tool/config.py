"""Config no sensible: ~/.config/mk96-app-debian-rocket-tool/config.yaml.

Guarda la lista de servidores configurados (id, nombre visible, cuáles están activos
-conectados, puede haber varios a la vez-), el modo No molestar, las
reglas de sonido (cada una asociada a un servidor_id) y una caché de nombres de sala para
la UI. Las credenciales (URL del servidor, user id, Personal Access Token) viven en
secret_store.py, indexadas por el mismo servidor_id -nunca aquí.

La sección api_local configura la API local (socket Unix): si está activa (apagada por
defecto), la duración de las sesiones, el máximo de mensajes por lectura y las salas
expuestas con sus permisos de lectura/publicación. Nunca guarda tokens: de la sesión
solo existe en memoria el hash.
"""

import copy
import os
import uuid

import yaml

from mk96_app_debian_rocket_tool.meetings import normalize_meeting
from mk96_app_debian_rocket_tool.quiet_hours import default_quiet_config, normalize_quiet

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "mk96-app-debian-rocket-tool")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.yaml")

NO_EXPIRY = 0  # ttl_horas / ttlHours value of a session that never expires
API_TTL_HOURS_OPTIONS = (NO_EXPIRY, 1, 4, 8, 24, 168, 720, 2160, 8760)  # dropdown order
# What a client may ask in `ttlHours`; no expiry is requested with `noExpiry` instead.
API_REQUESTABLE_TTL_HOURS = tuple(hours for hours in API_TTL_HOURS_OPTIONS if hours != NO_EXPIRY)
# Short units: h hours, d days, S weeks, M months (3 M = a quarter), A years.
_TTL_LABELS = {
    24: "1 d",
    168: "1 S",
    720: "1 M",
    2160: "3 M",
    8760: "1 A",
    NO_EXPIRY: "Sin caducidad",
}
API_DEFAULT_TTL_HOURS = 8


def describe_ttl(hours: int) -> str:
    """Label of a session duration: `4 h`, `1 d`, `1 S`, `3 M`, `1 A`, ..., `Sin caducidad`."""
    return _TTL_LABELS.get(hours, f"{hours} h")


API_READ_LIMIT_OPTIONS = (100, 500, 1000)
API_DEFAULT_READ_LIMIT = 500
CLIPBOARD_NEVER = 0  # portapapeles_segundos value: a copied token is never cleared
# Seconds after which a copied token is cleared from the clipboard.
API_CLIPBOARD_SECONDS_OPTIONS = (15, 30, 45, 60, 120, 300, CLIPBOARD_NEVER)
API_DEFAULT_CLIPBOARD_SECONDS = 45
SECONDS_PER_MINUTE = 60


def describe_clipboard_seconds(seconds: int) -> str:
    """Label of a clipboard clearing time: `15 s`, `1 min`, ..., `Nunca`."""
    if seconds == CLIPBOARD_NEVER:
        return "Nunca"
    if seconds % SECONDS_PER_MINUTE == 0:
        return f"{seconds // SECONDS_PER_MINUTE} min"
    return f"{seconds} s"

API_DEFAULT_ROOM_TYPE = "c"
# Per-room permission flags of an exposed room, in the order of
# local_api_sessions.PERMISSIONS (READ, POST, EDIT, DELETE, CLEAN).
API_PERMISSION_KEYS = ("leer", "publicar", "editar", "borrar", "limpiar")


def default_config() -> dict:
    return {
        "servidores": [],
        "reglas": [],
        "salas_cache": {},
        "reuniones": [],
        "no_molestar": default_quiet_config(),
        "api_local": normalize_api_local(None),
    }


def normalize_server(raw_server: dict) -> dict:
    return {
        "id": raw_server.get("id") or str(uuid.uuid4()),
        "nombre": raw_server["nombre"],
        "activo": raw_server.get("activo", False),
        "poll_interval_s": raw_server.get("poll_interval_s", 30),
    }


def normalize_rule(raw_rule: dict) -> dict:
    """Rellena los campos opcionales de una regla con sus valores por defecto."""
    return {
        "id": raw_rule.get("id") or str(uuid.uuid4()),
        "servidor_id": raw_rule["servidor_id"],
        "tipo": raw_rule["tipo"],
        "room_id": raw_rule.get("room_id"),
        "room_type": raw_rule.get("room_type"),
        "sonido_id": raw_rule["sonido_id"],
        "etiqueta": raw_rule.get("etiqueta", ""),
        "activa": raw_rule.get("activa", True),
        "mencion_todos": raw_rule.get("mencion_todos", False),
        "repeticion_modo": raw_rule.get("repeticion_modo", "una_vez"),
        "repeticion_n": raw_rule.get("repeticion_n"),
        "repeticion_cada_polls": raw_rule.get("repeticion_cada_polls", 1),
    }


def normalize_exposure(raw: dict) -> dict:
    """Sala expuesta por la API local; por defecto sin permisos (solo booleanos reales) y
    habilitada (solo un False real la deshabilita: las salas guardadas antes de existir el
    campo siguen habilitadas)."""
    return {
        "id": raw.get("id") or str(uuid.uuid4()),
        "servidor_id": raw["servidor_id"],
        "room_id": raw["room_id"],
        "room_type": raw.get("room_type") or API_DEFAULT_ROOM_TYPE,
        "nombre": raw.get("nombre", ""),
        "habilitada": raw.get("habilitada") is not False,
        **{key: raw.get(key) is True for key in API_PERMISSION_KEYS},
    }


def api_snapshot(api_local: dict) -> dict:
    """Copia de `api_local` para la API: en "salas" solo las habilitadas (una sala
    deshabilitada es invisible para la API) y aparte, en "salas_deshabilitadas", las
    demás, para rechazar las peticiones sobre ellas."""
    snapshot = copy.deepcopy(api_local)
    snapshot["salas"] = [e for e in snapshot["salas"] if e["habilitada"]]
    snapshot["salas_deshabilitadas"] = [
        copy.deepcopy(e) for e in api_local["salas"] if not e["habilitada"]
    ]
    return snapshot


# Template texts have no trailing space: render_prefix always adds one after the prefix.
BUILTIN_TEMPLATES: tuple[dict, ...] = (
    {"id": "client-bot", "nombre": "Client", "texto": "🤖 [{cliente}]"},
    {"id": "bot", "nombre": "Bot", "texto": "🤖"},
    {"id": "client", "nombre": "Simple", "texto": "[{cliente}]"},
    {"id": "client-bold", "nombre": "Negrita", "texto": "*{cliente}:*"},
    {"id": "auto", "nombre": "Auto", "texto": "⚙️ [{cliente}]"},
    {"id": "notice", "nombre": "Aviso", "texto": "📢"},
)
DEFAULT_TEMPLATE_ID = BUILTIN_TEMPLATES[0]["id"]
# Ids the built-ins had before they became fixed constants; a saved default using one
# of them is mapped to its built-in successor.
_OLD_DEFAULT_TEMPLATE_IDS = {"robot-cliente": "client-bot", "robot": "bot"}


def is_builtin_template(template_id: str) -> bool:
    return any(t["id"] == template_id for t in BUILTIN_TEMPLATES)


def all_templates(api_local: dict) -> list[dict]:
    """Built-in templates first, then the owner's custom ones; plain `{id, nombre, texto}`
    dicts. `plantillas` (custom only) that is not a list counts as no custom templates."""
    custom = api_local.get("plantillas")
    return [dict(t) for t in BUILTIN_TEMPLATES] + (
        [dict(t) for t in custom] if isinstance(custom, list) else []
    )


def normalize_template(raw: object) -> dict | None:
    """Plantilla de prefijo válida, o None si no es un dict con nombre y texto str. El
    texto pierde los espacios finales (los de plantillas guardadas antes de que el espacio
    tras el prefijo se añadiera siempre)."""
    if not isinstance(raw, dict):
        return None
    nombre, texto = raw.get("nombre"), raw.get("texto")
    if not isinstance(nombre, str) or not isinstance(texto, str):
        return None
    template_id = raw.get("id")
    if not isinstance(template_id, str) or not template_id:
        template_id = str(uuid.uuid4())
    return {"id": template_id, "nombre": nombre, "texto": texto.rstrip()}


def normalize_api_local(raw: dict | None) -> dict:
    """Sección api_local con valores por defecto; opciones inválidas vuelven al defecto."""
    raw = raw or {}
    ttl = raw.get("ttl_horas")
    limit = raw.get("max_mensajes_lectura")
    clipboard_seconds = raw.get("portapapeles_segundos")
    templates = []
    seen: set[str] = {t["id"] for t in BUILTIN_TEMPLATES}
    stored = raw.get("plantillas")
    for template in filter(None, map(normalize_template, stored if isinstance(stored, list) else [])):
        if is_builtin_template(template["id"]) or template["id"] in _OLD_DEFAULT_TEMPLATE_IDS:
            continue  # built-ins are code constants; stale copies of them are dropped
        if template["id"] in seen:
            template["id"] = str(uuid.uuid4())  # later duplicate gets a fresh id
        seen.add(template["id"])
        templates.append(template)
    if "plantilla_defecto" not in raw:
        default_id = DEFAULT_TEMPLATE_ID
    else:
        default_id = raw["plantilla_defecto"]
        if isinstance(default_id, str):
            default_id = _OLD_DEFAULT_TEMPLATE_IDS.get(default_id, default_id)
        if not isinstance(default_id, str) or default_id not in seen:
            default_id = None
    return {
        "activa": raw.get("activa") is True,
        "ttl_horas": ttl
        if not isinstance(ttl, bool) and ttl in API_TTL_HOURS_OPTIONS
        else API_DEFAULT_TTL_HOURS,
        "max_mensajes_lectura": (
            limit if limit in API_READ_LIMIT_OPTIONS else API_DEFAULT_READ_LIMIT
        ),
        "portapapeles_segundos": clipboard_seconds
        if not isinstance(clipboard_seconds, bool)
        and clipboard_seconds in API_CLIPBOARD_SECONDS_OPTIONS
        else API_DEFAULT_CLIPBOARD_SECONDS,
        "salas": [normalize_exposure(s) for s in raw.get("salas", []) or []],
        "plantillas": templates,
        "plantilla_defecto": default_id,
    }


def parse_config(raw_text: str | None) -> dict:
    data = yaml.safe_load(raw_text) if raw_text else None
    data = data or {}

    config = default_config()
    config["salas_cache"] = data.get("salas_cache", {}) or {}
    config["servidores"] = [normalize_server(s) for s in data.get("servidores", []) or []]
    config["reglas"] = [normalize_rule(rule) for rule in data.get("reglas", []) or []]
    config["reuniones"] = [normalize_meeting(m) for m in data.get("reuniones", []) or []]
    config["no_molestar"] = normalize_quiet(data.get("no_molestar"))
    config["api_local"] = normalize_api_local(data.get("api_local"))
    return config


def serialize_config(config: dict) -> str:
    return yaml.safe_dump(config, allow_unicode=True, sort_keys=False)


def load_config(path: str = CONFIG_PATH) -> dict:
    if not os.path.exists(path):
        return default_config()
    with open(path, "r", encoding="utf-8") as handle:
        return parse_config(handle.read())


def save_config(config: dict, path: str = CONFIG_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(serialize_config(config))


def get_active_servers(config: dict) -> list:
    """Servidores marcados como conectados: se reconectan al arrancar la aplicación."""
    return [s for s in config["servidores"] if s["activo"]]


def set_server_active(config: dict, servidor_id: str, activo: bool) -> None:
    for server in config["servidores"]:
        if server["id"] == servidor_id:
            server["activo"] = activo


def rules_for_server(config: dict, servidor_id: str) -> list:
    return [rule for rule in config["reglas"] if rule["servidor_id"] == servidor_id]


def find_room_rule(config: dict, servidor_id: str, room_id: str) -> dict | None:
    """Regla de tipo 'sala' ya existente para esa sala/persona en ese servidor, si hay
    alguna -para no dejar dos sonidos apuntando al mismo sitio."""
    return next(
        (
            rule
            for rule in config["reglas"]
            if rule["servidor_id"] == servidor_id
            and rule["tipo"] == "sala"
            and rule["room_id"] == room_id
        ),
        None,
    )


def find_exposure(config: dict, exposure_id: str) -> dict | None:
    return next((e for e in config["api_local"]["salas"] if e["id"] == exposure_id), None)


def add_exposure(config: dict, servidor_id: str, room: dict) -> dict:
    """Expone una sala (item de RestClient.list_rooms()) sin permisos. Si ya estaba
    expuesta en ese servidor, devuelve la existente sin cambiarla."""
    existing = next(
        (
            e
            for e in config["api_local"]["salas"]
            if e["servidor_id"] == servidor_id and e["room_id"] == room["room_id"]
        ),
        None,
    )
    if existing is not None:
        return existing
    exposure = normalize_exposure(
        {
            "servidor_id": servidor_id,
            "room_id": room["room_id"],
            "room_type": room.get("tipo"),
            "nombre": room.get("nombre", ""),
        }
    )
    config["api_local"]["salas"].append(exposure)
    return exposure


def remove_exposure(config: dict, exposure_id: str) -> None:
    config["api_local"]["salas"] = [
        e for e in config["api_local"]["salas"] if e["id"] != exposure_id
    ]


def remove_server_exposures(config: dict, servidor_id: str) -> None:
    """Drop every exposed room that belongs to the given server."""
    config["api_local"]["salas"] = [
        e for e in config["api_local"]["salas"] if e["servidor_id"] != servidor_id
    ]


def set_exposure_enabled(config: dict, exposure_id: str, enabled: bool) -> None:
    """Habilita o deshabilita una sala expuesta sin tocar sus permisos."""
    exposure = find_exposure(config, exposure_id)
    if exposure is not None:
        exposure["habilitada"] = enabled


def set_exposure_permissions(config: dict, exposure_id: str, flags: dict[str, bool]) -> None:
    """Set some permission flags of an exposed room (keys from API_PERMISSION_KEYS); the
    flags not given keep their value. Unknown keys or non-bool values raise ValueError
    before anything changes."""
    for key, value in flags.items():
        if key not in API_PERMISSION_KEYS:
            raise ValueError(f"unknown permission flag {key!r}")
        if not isinstance(value, bool):
            raise ValueError(f"permission flag {key!r} must be a bool")
    exposure = find_exposure(config, exposure_id)
    if exposure is not None:
        exposure.update(flags)


def find_template(config: dict, template_id: str) -> dict | None:
    """Built-in or custom template with that id (a copy for built-ins)."""
    return next((t for t in all_templates(config["api_local"]) if t["id"] == template_id), None)


def add_template(config: dict, nombre: str, texto: str) -> dict:
    template = {"id": str(uuid.uuid4()), "nombre": nombre, "texto": texto.rstrip()}
    config["api_local"]["plantillas"].append(template)
    return template


def update_template(config: dict, template_id: str, nombre: str, texto: str) -> None:
    if is_builtin_template(template_id):
        raise ValueError("Built-in templates cannot be edited.")
    template = next((t for t in config["api_local"]["plantillas"] if t["id"] == template_id), None)
    if template is not None:
        template["nombre"] = nombre
        template["texto"] = texto.rstrip()


def remove_template(config: dict, template_id: str) -> None:
    if is_builtin_template(template_id):
        raise ValueError("Built-in templates cannot be removed.")
    api = config["api_local"]
    api["plantillas"] = [t for t in api["plantillas"] if t["id"] != template_id]
    if api["plantilla_defecto"] == template_id:
        api["plantilla_defecto"] = None


def set_default_template(config: dict, template_id: str | None) -> None:
    config["api_local"]["plantilla_defecto"] = template_id
