# MK96 Debian Rocket Tool — diseño actual

Applet de bandeja para GNOME (Ubuntu, Wayland) que se conecta a un servidor Rocket.Chat
propio y asigna **sonidos distintivos** a salas/DMs concretos y a las menciones, para
reconocer por el oído de quién llega una notificación sin mirar la pantalla. Solo genera
sonido/notificación para chats explícitamente configurados como "especiales" — el resto de
la actividad de Rocket.Chat se ignora por completo (no es un notificador general).

## Requisitos de sistema

- `python3-gi` (PyGObject).
- `gir1.2-ayatanaappindicator3-0.1` — icono de bandeja (extensión GNOME Shell
  `ubuntu-appindicators` necesaria en GNOME vanilla, viene por defecto en Ubuntu).
- `gir1.2-secret-1` — Secret Service (GNOME Keyring) para guardar credenciales.
- `python3-yaml` — config no sensible.
- `paplay` (PulseAudio/PipeWire) — reproducción de sonidos.
- `python3-pytest` para los tests.

## Ejecutar y testear

```
python3 -m mk96_app_debian_rocket_tool.app   # arranca la app
python3 -m pytest                        # corre los tests de lógica pura
```

## Arquitectura

- **`poller.py`** — polling periódico (GLib) sobre la REST API de Rocket.Chat, **una
  instancia por servidor conectado**. Las peticiones corren en un hilo
  (`async_utils.run_in_thread`) y los callbacks vuelven siempre al hilo principal; solo
  hay un sondeo en vuelo a la vez. Tras un fallo de red reintenta con backoff exponencial
  (`backoff_ticks`); un 401 (`AuthError`) detiene el polling y avisa de token inválido. Las
  salas cuyo historial falló se reintentan aunque el delta de suscripciones no las traiga.
  Detalle del sondeo:
  `subscriptions.get` en modo delta para detectar salas con actividad, e
  historial (`channels.history`/`im.history` con cursor `oldest`, paginado) para los
  mensajes nuevos de las salas que interesan a alguna regla. Decide si un
  mensaje ya fue leído comparando su `ts` contra el `ls` de la suscripción -así
  no suena si ya lo leíste en el propio Rocket.Chat. Intervalo configurable por
  servidor (15/30/60s); repetición de aviso configurable por regla (una vez / N
  veces / infinito) mientras el mensaje siga sin leer.
- **`rules.py`** — función pura `match_rule(evento, reglas)`. Reglas de tipo `sala` (por
  `room_id`) o `mencion` (global); una regla de sala coincidente tiene prioridad. La regla
  de mención puede incluir `@all`/`@here` (`mencion_todos`, desactivado por defecto).
- **`quiet_hours.py`** — lógica pura de No molestar: silencio manual temporal desde la
  bandeja (1 h / 4 h / indefinido) y horario silencioso recurrente (admite tramos que
  cruzan la medianoche). Durante el silencio los chats no suenan ni notifican pero siguen
  apareciendo en la bandeja; los recordatorios de reuniones no se silencian.
- **`autostart.py`** — arranque con la sesión por usuario (`~/.config/autostart/`, con
  override `Hidden=true` si el paquete instaló el de sistema vía debconf).
- **`async_utils.py`** — `run_in_thread(work, on_done)`: trabajo bloqueante fuera del hilo
  de GTK, resultado entregado en el hilo principal.
- **`sound_manager.py`** — resuelve un `sonido_id` a fichero (busca primero en la carpeta de
  sonidos propios del usuario, luego en la paleta empaquetada) y lo reproduce con `paplay`
  vía `subprocess` (mismo enfoque "shell-out a CLI" que usa `pactl` en mk96-app-debian-switchboard).
- **`secret_store.py`** — wrapper sobre libsecret para URL del servidor, user id y token.
  Si el Secret Service no está disponible, falla explícitamente (sin fallback inseguro a
  texto plano).
- **`config.py`** — `~/.config/mk96-app-debian-rocket-tool/config.yaml`: lista de reglas y caché
  de nombres de sala. Nunca guarda credenciales.
- **`rest_client.py`** — todas las llamadas REST: listar salas, historial (con cursor
  `oldest`), suscripciones (`subscriptions.get`, para el polling de `poller.py`), enviar
  mensaje. El PAT se usa directamente como `X-Auth-Token`/`X-User-Id`, sin login previo.
- **`tray.py`** — menú AppIndicator: estado de conexión, notificaciones especiales
  recientes (abren `chat_window` al hacer clic), submenús "Alertas" y "Reuniones" (con acceso directo a su pestaña de
  Configuración), "Configuración...",
  "No molestar", "Salir".
- **`settings_window.py`** — ventana "Configuración": `Gtk.Notebook` con los paneles
  Servidores (por defecto), Alertas y Reuniones, y un botón "Aceptar" común.
- **`servers_window.py`** — panel "Servidores": lista de servidores con estado de
  conexión, formulario de conexión (URL + user id + PAT + intervalo), "Probar conexión"
  (`rest_client.check_connection`: prueba lo escrito, sin guardar, en un hilo), conectar /
  desconectar / eliminar, y arranque automático con la sesión.
- **`alerts_window.py`** — panel "Alertas": selector de servidor + reglas de sonido (sala +
  sonido, con selector de archivo para sonidos propios; regla de mención global con
  `@all`/`@here`) y horario silencioso de No molestar. No gestiona conexiones: buscar
  salas nuevas exige que el servidor esté conectado. Pensada para fusionarse más adelante
  con `servers_window.py` como pestañas de una sola ventana de ajustes.
- **`chat_window.py`** — historial de solo lectura de una sala + respuesta de una línea.
- **`meetings.py`** — calendario local de reuniones: modelo de datos y lógica pura de
  recurrencia (`next_occurrence`) y de qué reunión debe avisar en cada tick
  (`due_meetings`). Sin GLib ni GTK, testeada como el resto de la lógica del proyecto.
- **`meeting_scheduler.py`** — temporizador GLib (30s) que llama a `due_meetings` e
  invoca sonido + notificación + aviso persistente en bandeja; funciona sin servidor
  Rocket.Chat conectado.
- **`meetings_calendar.py`** — construye las vistas de calendario Día/Semana/Mes
  (`Gtk.Grid`/`Gtk.Box`) a partir de las funciones puras de solapes/rejilla de
  `meetings.py` (`occurrences_in_range`, `assign_lanes`, `filas_para_bloque`,
  `posicion_columna`); no repite lógica de recurrencia ni de solapes, solo la dibuja.
  Las reuniones inactivas se siguen mostrando (atenuadas con la clase CSS
  `meeting-off`, gris) y siguen siendo clicables, para que la única vía de reactivarlas o
  borrarlas -las vistas de calendario- nunca las deje inalcanzables.
- **`meetings_window.py`** — panel solo de calendario: selector/navegación de vistas
  Día/Semana/Mes (delegadas en `meetings_calendar.py`) y botón "+ Nueva reunión". En
  Día/Semana el clic izquierdo (arrastrando) selecciona una franja de la rejilla (filas de
  30 min, dentro de un día) y el clic derecho sobre ella ofrece crear una reunión con ese
  inicio y duración; el resaltado y la marca roja de la hora actual (exacta al minuto, se
  mueve cada 20 s) se pintan con cairo en el `draw` de cada hueco. Con clic derecho en una
  reunión, un hueco o un día (Mes) se abre un popover (clic fuera lo cierra); "+N más" del mes salta a la
  vista Día: hueco → "Añadir reunión aquí"; reunión →
  Editar / Activar-Desactivar / Eliminar, y en una serie se pregunta "solo esta o toda la
  serie". Las reuniones que coinciden en hora no se validan ni se bloquean: se dibujan en
  carriles lado a lado (las inactivas, atenuadas). Vista por defecto: Semana. Los diálogos se abren con `GLib.idle_add`, fuera del
  manejador del clic, para que reciban el foco.
- **Ocurrencias sueltas** (`meetings.py`): `meeting["excepciones"]` = `{"YYYY-MM-DDTHH:MM":
  "borrada"|"inactiva"}`. Solo se aplican en `next_occurrence` (por donde pasan avisos,
  bandeja y calendario), con un bucle que termina siempre; el calendario usa
  `ocurrencias_visibles` para seguir viendo las inactivas. Editar la serie conserva las
  excepciones salvo que cambie fecha_hora/repetición (`reunion_editada`). Reactivar una
  serie desactivada es siempre de toda la serie: no hay excepciones "activa".
- **`meeting_dialog.py`** — diálogo modal de alta/edición (Cancelar / Guardar, y Borrar
  con confirmación al editar): título, fecha, hora, duración, repetición, aviso previo,
  sonido, enlace y notas. La validación está en `validate_meeting_form` (pura).
- **`local_api_sessions.py`** — lógica pura de la API local (sin E/S ni GTK, testeada):
  creación de tokens (`secrets.token_urlsafe(32)`, solo se guarda el SHA-256, comparado con
  `hmac.compare_digest`), caducidad (`expires_at` es `None` en las sesiones sin caducidad, que nunca expiran ni se podan), permisos intersectados en cada petición con la config y con
  lo que puede hacer el usuario de Rocket.Chat en esa sala (`effective_grant(grant, exposure,
  capabilities)`; `available_permissions` = flags de la config ∩ capacidades),
  limitación de inicios de sesión (uno pendiente; 3 denegaciones/caducidades en 10 min
  bloquean los inicios 10 min) y limitador de 120 acciones/min por sesión (publicar, editar y
  borrar comparten el mismo cupo). Permisos por sala, en este orden: `READ`, `POST`, `EDIT`,
  `DELETE`, `CLEAN`. También define
  `SessionOptions` (duración, límite de lectura y texto de la plantilla de prefijo, copiado al
  aprobar la sesión; `MANUAL_PROGRAM` es el programa de las sesiones creadas a mano),
  `render_prefix` (sustituye `{cliente}` con `str.replace`; otras llaves
  quedan literales) y `describe_program` (nombre amigable del programa que llama, a partir de
  la cadena de procesos). Todas las sesiones guardan además
  su token en claro, solo en memoria, para `token_for(session_id)`;
  `renew(session_id)` (solo el dueño, sin endpoint) reinicia la caducidad a ahora + su duración
  y devuelve False si la sesión no existe, ya caducó o no caduca nunca; se descarta al revocarla,
  caducar o parar la API, y las demás sesiones nunca lo guardan. Protegida con
  un lock: la usan varios hilos de petición.
- **`local_api_routes.py`** — convierte (método, ruta, cabeceras, cuerpo) en una respuesta,
  con los servicios inyectados (sesiones, copia de la config, acceso a Rocket.Chat, callback
  de aprobación, que devuelve decisión, permisos y `SessionOptions`). `parse_requested_options`
  valida las opciones que el cliente pide al iniciar sesión (`SessionRequestOptions`, solo
  rellenan la ventana; inválidas → `400` con `errors`), y `GET /v1/prefix-templates` (sin
  token) lista las plantillas, con el campo `builtIn`. Aquí viven la validación,
  el prefijo de la sesión y los errores
  `application/problem+json`. La tabla `ROUTES` genera `GET /v1`, la referencia para los
  clientes; un test comprueba que todas las rutas aparecen.
  Editar (`PATCH .../messages/{messageId}`) vuelve a poner el prefijo de la sesión; borrar
  (`DELETE`) responde `204`. Limpiar (`POST .../messages:clean`) valida el cuerpo con
  `parse_clean_body` (fechas ISO-8601 con zona; sin fechas = desde `1970-01-01T00:00:00.000Z`
  hasta ahora; las fechas se devuelven en UTC con milisegundos; un `oldest` futuro → `400`; `excludePinned` por defecto `true`; errores → `400` sin ventana), admite una
  sola limpieza pendiente (`409`), pide la confirmación con el callback `confirm_clean`
  (`CleanRequest` → `CONFIRMED`/`DENIED`/`TIMEOUT`; las dos últimas → `403` con ese código)
  y, tras la confirmación, vuelve a autenticar la petición (sesión revocada o caducada → `401`)
  y a comprobar el permiso (config y capacidades) antes de llamar a Rocket.Chat. La respuesta no lleva número
  de mensajes borrados porque `rooms.cleanHistory` no lo devuelve. Los rechazos de
  Rocket.Chat (HTTP 400 o 403) dan `422`; un servidor no disponible o un fallo de red/timeout
  dan `503` (en limpiar, el detalle avisa de que pudo aplicarse), igual que al publicar.
  Todas las comprobaciones de permiso (leer, publicar, editar, borrar, limpiar, incluida la
  segunda tras la confirmación), el JSON de salas/sesión y las salas que se ofrecen al iniciar
  sesión usan además `capabilities_for(exposure)` (inyectado; solo lee la instantánea en
  memoria, sin red ni GTK): un permiso que el usuario de Rocket.Chat pierde da `403` en la
  siguiente petición aunque la casilla siga marcada.
- **`rc_capabilities.py`** — qué puede hacer el usuario de Rocket.Chat en cada sala.
  `ServerAccess` (roles globales de `/me`, tabla permiso→roles de `permissions.listAll`,
  `Message_AllowEditing`/`Message_AllowDeleting` o `None` si no se pueden leer) y
  `room_capabilities` (pura) aplican la tabla: READ siempre; POST salvo sala de solo lectura
  sin `post-readonly`; EDIT con `edit-message` o edición permitida; DELETE con `delete-message`,
  o `delete-own-message` con borrado permitido; CLEAN con `clean-channel-history`. Los roles de
  sala (owner/moderator/leader) y el `ro` salen de las suscripciones. `ServerSnapshot` (acceso +
  salas) es inmutable; `exposure_capabilities(snapshot, room_id)` da READ/POST sin instantánea
  y trata una sala que no está en las suscripciones como sin roles ni solo lectura;
  `fetch_server_snapshot(client)` hace las llamadas de red.
- **`local_api_server.py`** — capa fina de E/S: HTTP/1.1 sobre el socket Unix
  `$XDG_RUNTIME_DIR/mk96-rocket-tool/api.sock` (carpeta `0700`, socket `0600`, sin alternativa
  si falta `XDG_RUNTIME_DIR`), detección de socket obsoleto, `SO_PEERCRED` para obtener la
  cadena de procesos que llama, servidor con hilos y límite de cuerpo de 1 MB. Los hilos de
  petición nunca tocan GTK: `app.py` pasa al hilo principal (`GLib.idle_add`) para abrir el
  diálogo de aprobación.
- **`api_approval_dialog.py`** — ventana que aparece cuando un programa local pide una
  sesión: nombre del cliente, Programa, Carpeta, Detalles (cadena de procesos y PID) y salas
  expuestas, con casillas de los cinco permisos (leer, publicar, editar, borrar, limpiar;
  encabezados con siglas R, W, Ed, Rm, Cls y el nombre completo como tooltip del encabezado y
  de cada casilla, `GRID_PERMISSIONS`) para reducirlos (las que el usuario de Rocket.Chat no
  tiene salen desmarcadas y desactivadas, con el tooltip "<permiso>: Tu usuario de
  Rocket.Chat no tiene este permiso": `check_state` y
  `apply_capabilities`, que también se usa al llegar una instantánea nueva), y selectores de
  prefijo (plantilla o "Sin prefijo"), duración y lectura máxima de esa sesión; los valores
  iniciales salen de lo que pidió el cliente (marcados "(solicitado)") o de los de la pestaña
  (`initial_selection`, pura); deniega sola a los 60 s. Se abre con
  `GLib.idle_add` para que reciba el foco. Solo recoge la decisión y las opciones; `app.py` las devuelve a las rutas, que crean la sesión.
- **`clean_confirm_dialog.py`** — ventana (`CleanConfirmDialog`) "Confirmar limpieza de sala":
  cliente, programa, carpeta, sala, rango (`describe_clean_range`, pura) y qué pasa con los
  fijados (`describe_pinned`, pura), con el aviso de que borra los mensajes de todos los
  miembros. "Cancelar" tiene el foco por defecto y se cancela sola a los 60 s. Llama a su
  `on_done` una sola vez (`CONFIRMED`, `DENIED` o `TIMEOUT`); `close_without_result()` la cierra
  desde fuera sin decidir. Solo recoge la decisión; no llama a Rocket.Chat.
- **`manual_session_dialog.py`** — ventana (`NewSessionDialog`) para crear una sesión a mano:
  nombre del cliente, salas (leer, publicar, editar, borrar, limpiar), prefijo, duración y lectura máxima; "Crear" se
  habilita solo con nombre válido y algún permiso disponible (config y usuario de
  Rocket.Chat; `can_create`, pura). Delega la creación en un
  callback que devuelve el token y lo muestra con un botón "Copiar"; los errores del callback se
  muestran sin token y la ventana no es modal. Reutiliza los constructores de `api_approval_dialog.py`.
- **`local_api_window.py`** — pestaña "API local" de la ventana de Configuración: interruptor,
  sección "Valores por defecto" con un resumen de una línea (`describe_defaults`, pura) y un
  botón "Editar" que abre una ventana modal (`_open_defaults_window`, rehecha en cada
  apertura) con Duración, Máx. mensajes, Borrar portapapeles y Prefijo: un desplegable (`build_prefix_combo`)
  con "Sin prefijo" arriba, las de fábrica (🔒) y las propias (el combo trabaja por id:
  `prefix_choices`, `prefix_combo_template_id`), que fija la predeterminada, botones
  de icono para añadir/editar/quitar las propias y un ejemplo del mensaje (`prefix_example`), salas expuestas con cinco columnas de permisos (Leer, Publicar, Editar,
  Borrar, Limpiar; un permiso que el usuario de Rocket.Chat no tiene sale desmarcado y
  desactivado, y al guardar `flags_from_checks` lo deja fuera para no reescribir su flag) y
  sesiones activas (dos líneas por sesión, `describe_session`) con revocación, "Renovar" (solo sesiones con caducidad), "+ Nueva sesión" y
  "Copiar token" (todas las sesiones). Solo edita la config y avisa por callbacks; `app.py` es
  dueña del servidor y de las sesiones. El selector de salas (`gtk_helpers.open_room_picker`)
  se movió a `gtk_helpers.py` y lo comparte el panel Alertas.
- **Conexión de la API local** — `app.py` arranca/para el servidor cuando cambia
  `api_local.activa` y entrega a los hilos de petición una copia de la sección `api_local`
  (se sustituye bajo un lock; los hilos de petición nunca leen la config viva ni tocan GTK);
  `_request_approval` empaqueta la petición en un `PendingApproval` (petición, copia de ajustes,
  generación) y devuelve `(decisión, permisos, opciones)`; tiempo agotado, abandono o API
  parada dan `TIMEOUT`/`DENIED` sin opciones. `ConnectionRoomService` (el acceso a Rocket.Chat de
  las rutas) lee, publica, edita, borra y limpia con el `RestClient` de la conexión; servidor
  desconectado o credenciales rechazadas → `RoomUnavailable`. `_confirm_clean` hace lo mismo
  que la aprobación con un `PendingClean`: abre `CleanConfirmDialog` con `GLib.idle_add`,
  espera como mucho 65 s y, si se rinde, lo marca abandonado (una confirmación tardía no borra
  nada), cierra la ventana con `close_without_result()` y devuelve `TIMEOUT`; si la API se
  paró antes de abrirla devuelve `DENIED` sin abrirla, y parar la API con la ventana abierta la
  cierra y despierta la petición con `TIMEOUT`. Capacidades de Rocket.Chat: `app.py` guarda
  en `_rc_snapshots` un `ServerSnapshot` por servidor; al conectar (estado "conectado"), cada
  15 min (`GLib.timeout_add_seconds` en el hilo principal) y al abrir la pestaña "API local",
  `_refresh_capabilities` lanza `fetch_server_snapshot` en un hilo (`run_in_thread`; uno a la
  vez por servidor). El resultado vuelve al hilo principal, que asigna un diccionario nuevo
  (nunca lo modifica, así los hilos de petición siempre leen una instantánea completa) y
  redibuja la pestaña, la ventana de aprobación y la de nueva sesión si cambió. Un fallo deja
  un aviso en el log (solo el tipo de error) y conserva la última instantánea; sin ninguna,
  solo Leer y Publicar. `_capabilities_for(exposure)` solo lee esa instantánea. `tray.py` muestra un menú "API" de primer nivel
  (`build_api_menu_rows`): mientras la API está activa, cada sesión con "Copiar token", "Renovar" (solo
  las que caducan) y "Revocar", más "Nueva sesión..." y "Revocar todas"; siempre "⚙ Configurar API...",
  que abre la pestaña API local. "Revocar todas" pide confirmación (`app._confirm_revoke_all`). `app.py` crea las
  sesiones manuales (`_create_manual_session`), copia el token al portapapeles
  (`_copy_session_token`, nunca lo registra; `gtk_helpers.copy_secret_to_clipboard`, que también usa
  el botón Copiar de la ventana de nueva sesión, vacía el portapapeles pasados `portapapeles_segundos` si aún contiene el token) y, con la API parada, no crea nada: muestra el
  motivo en la pestaña y en una notificación.

## Almacenamiento y persistencia

- **Secretos**: Secret Service (`gir1.2-secret-1`). Nunca en `config.yaml`.
- **Config no sensible**: `~/.config/mk96-app-debian-rocket-tool/config.yaml`.
- **Reuniones**: `reuniones` en el mismo `config.yaml` -sin credenciales, así que no
  pasa por Secret Service.
- **API local**: `api_local` en el mismo `config.yaml` (`activa`, `ttl_horas` (1, 4, 8, 24, 168, 720, 2160, 8760 horas o `0` = sin caducidad, constante `NO_EXPIRY` de `config.py`; otro valor carga como 8; `describe_ttl` da la etiqueta),
  `max_mensajes_lectura`, `portapapeles_segundos` (15, 30, 45, 60, 120, 300 o `0` = nunca, constante
  `CLIPBOARD_NEVER`; otro valor carga como 45; `describe_clipboard_seconds` da la etiqueta), `plantillas` (`id`, `nombre`, `texto`), `plantilla_defecto`,
  `salas` con `leer`/`publicar`/`editar`/`borrar`/`limpiar`, booleanos estrictos; los tres
  últimos son `false` por defecto y una config antigua que no los tiene carga con ellos a
  `false`). Las seis de fábrica (`BUILTIN_TEMPLATES`: `client-bot`, `bot`, `client`,
  `client-bold`, `auto`, `notice`),
  son constantes del código y nunca se guardan; `plantillas` solo contiene las
  personalizadas. Al cargar se descartan las entradas guardadas con ids de fábrica o con los
  ids antiguos `robot`/`robot-cliente`; un `plantilla_defecto` antiguo se traduce a
  `client-bot`/`bot`, si falta pasa a `client-bot` y `null` = Sin prefijo. Desactivada por defecto y sin salas
  expuestas. Los tokens nunca se guardan en disco: de cada sesión vive en memoria el SHA-256 de su token
  (más el token en claro, para copiarlo) y las sesiones se pierden al reiniciar.
- **Sonidos de usuario**: `~/.local/share/mk96-app-debian-rocket-tool/sounds/user/` — el
  paquete Debian nunca escribe ni limpia ahí, así que sobrevive a actualizaciones,
  reinstalaciones o `apt purge` seguido de reinstalación.
- **Sonidos empaquetados**: `mk96_app_debian_rocket_tool/sounds/` (instalados junto al paquete
  Python) — paleta CC0, ver `sounds/LICENSES.md` para el registro de licencias exigido
  antes de añadir cualquier fichero.

## Empaquetado `.deb` (`debian/`)

Mismo patrón que mk96-app-debian-switchboard: paquete Debian nativo
(`debian/source/format: 3.0 (native)`), dos carpetas hermanas `code/` y `versions/`.
`./build.sh` desde la raíz lee la versión de `debian/changelog`, compila con
`dpkg-buildpackage -us -uc -b` y mueve el resultado a `versions/<versión>/`. Autoarranque
configurable por debconf (`mk96-app-debian-rocket-tool.templates`/`.config`, `postinst`/`postrm`
gestionan `/etc/xdg/autostart/`).

## Historial: por qué REST y no WebSocket

La primera versión usaba la Realtime API (WebSocket/DDP) de Rocket.Chat. Se
descartó en favor del polling REST actual porque el `login` DDP (necesario
para autenticar el socket) es justo el mecanismo que Rocket.Chat marca como
deprecado y sin mantenimiento activo, con comportamiento dependiente de 2FA y
sin manejo de errores fiable. El polling sobre REST usa endpoints estables y
activamente mantenidos.

También relevante para las reglas de tipo `sala`: si una sala configurada no
dispara sonido, lo primero a revisar es su preferencia de notificación en
Rocket.Chat (aunque el polling no depende de las push notifications como sí
dependía el WebSocket, conviene descartar primero que la sala esté archivada o
que el usuario ya no sea miembro).

## Testing

`tests/` cubre la lógica pura de cada módulo (motor de reglas, parseo/normalización de
config, resolución de `sonido_id`, decisiones de polling/repetición de `poller.py`) sin
mocks de D-Bus/red/libsecret — mismo enfoque que mk96-app-debian-switchboard.

## Backlog (no implementado)

- Reenvío de notificaciones especiales a Discord (webhook), ntfy.sh/Gotify o Telegram (bot
  personal).
- Regla "por persona en cualquier sala" (hoy solo por sala/DM concreto o mención global).
- Respuestas enriquecidas en `chat_window` (adjuntos, hilos, indicador de escritura).
