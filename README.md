# mk96-app-debian-rocket-tool

**MK96 Debian Rocket Tool**: applet de bandeja para Ubuntu/GNOME (Wayland) que se conecta a tu
servidor [Rocket.Chat](https://rocket.chat) y hace sonar un **sonido distinto para cada chat**.
Así reconoces por el oído quién te escribe sin mirar la pantalla.

Solo suena y notifica para los chats que tú configuras como "especiales" y para las
menciones. El resto de la actividad de Rocket.Chat se ignora por completo: no es un
notificador general.

Además incluye un calendario de reuniones con recordatorios, un modo No molestar y algunas
herramientas de bandeja (presencia, marcar como leído).

## Qué hace

### Sonidos por chat y por mención

- **Reglas de sala:** asocias un sonido a una sala o mensaje directo concreto.
- **Regla de mención:** un sonido para cuando te mencionan en cualquier sala. Opcionalmente
  también para `@all` y `@here` (desactivado por defecto).
- Si hay regla de sala y de mención a la vez, gana la de sala.
- **No suena si ya lo leíste:** compara la hora del mensaje con tu última lectura en Rocket.Chat,
  así que si lo viste en el propio Rocket.Chat no vuelve a sonar.
- **Repetición del aviso**, configurable por regla: una vez, N veces o sin límite mientras el
  mensaje siga sin leer.
- **Varios servidores** Rocket.Chat a la vez, cada uno con su intervalo de sondeo (15, 30 o 60 s).

### Sonidos

- Incluye una paleta de **501 sonidos** (packs de [Kenney](https://kenney.nl), licencia CC0 /
  dominio público) organizados en seis categorías: digital, impactos, interfaz, jingles
  musicales, RPG y ciencia ficción.
- Puedes usar **sonidos propios** desde una regla. Se guardan en
  `~/.local/share/mk96-app-debian-rocket-tool/sounds/user/`, y ni las actualizaciones ni
  desinstalar el paquete los tocan.

### No molestar

- **Silencio manual** desde la bandeja: 1 hora, 4 horas o hasta que lo desactives.
- **Horario silencioso** recurrente, que admite tramos que cruzan la medianoche.
- Durante el silencio los chats no suenan ni notifican, pero siguen apareciendo en la bandeja.
  Los recordatorios de reuniones no se silencian.

### Reuniones

Un calendario local (funciona aunque no estés conectado a ningún servidor):

- Vistas **Día, Semana y Mes** (por defecto, Semana).
- Cada reunión tiene título, fecha, hora, duración, repetición, aviso previo, sonido, enlace y
  notas.
- Reuniones recurrentes. Al editar o borrar una de una serie, la app pregunta si es solo esa
  ocurrencia o toda la serie.
- Seleccionas una franja arrastrando en la rejilla y, con clic derecho, creas la reunión ahí.
  Las reuniones que coinciden en hora se dibujan lado a lado, sin bloqueos.
- El aviso llega con sonido, notificación de escritorio y un aviso persistente en la bandeja.

### Menú de la bandeja

| Entrada | Para qué sirve |
|---|---|
| Estado de conexión | Muestra si cada servidor está conectado |
| Notificaciones especiales recientes | Al hacer clic se abre el historial de esa sala |
| Configuración... | Abre la ventana de ajustes (pestañas Servidores, Alertas, Reuniones y API local) |
| Alertas | Lista tus reglas con una casilla para activar o desactivar cada una |
| Reuniones | Muestra las próximas reuniones y da acceso a su configuración |
| API | Con la API en marcha, cada sesión (Copiar token, Renovar, Revocar), "Nueva sesión..." y "Revocar todas" (pide confirmación); siempre "⚙ Configurar API...", que abre la pestaña API local |
| Herramientas | "Marcar como leído...", cambiar tu estado (disponible, ausente, ocupado, invisible), abrir la carpeta de sonidos propios e instalar o actualizar la skill de IA |
| No molestar | Silencio de 1 hora, 4 horas o indefinido, y "Desactivar" |
| Salir | Cierra la aplicación |

### Ventana de chat

Historial de solo lectura de una sala y respuesta de una línea, sin abrir Rocket.Chat.

### Ventana de Configuración

- **Servidores:** URL, identificador de usuario, token personal y intervalo de sondeo. Incluye
  "Probar conexión" (comprueba lo escrito sin guardarlo), conectar, desconectar, eliminar y
  arranque automático con la sesión.
- **Alertas:** reglas de sonido por sala y por mención, y el horario silencioso.
- **Reuniones:** el calendario.

## Seguridad de las credenciales

- La URL del servidor, el identificador de usuario y el token se guardan en el **Secret Service
  de GNOME (Keyring)**. Nunca en un archivo de configuración.
- Si el Secret Service no está disponible, la app falla de forma explícita en vez de guardar nada
  en texto plano.
- La app avisa si configuras un servidor con `http://`, porque el token viajaría sin cifrar.
- Usa un token de acceso personal (Personal Access Token) de Rocket.Chat, no tu contraseña.

## Requisitos

- Ubuntu con GNOME sobre Wayland.
- Extensión de GNOME Shell `ubuntu-appindicators` activada. Viene activada en Ubuntu. En GNOME
  "vanilla" hay que instalarla aparte, y sin ella no aparece el icono en la bandeja.
- `paplay` (paquete `pulseaudio-utils`) para reproducir los sonidos, con PulseAudio o PipeWire.
  Normalmente ya viene instalado, pero el `.deb` no lo declara como dependencia.
- `python3-gi`, `gir1.2-ayatanaappindicator3-0.1`, `gir1.2-secret-1` y `python3-yaml`. Si
  instalas el `.deb` con `apt`, se instalan solos como dependencias.
- Un servidor Rocket.Chat y un token de acceso personal.

## Instalación

1. Descarga el archivo `mk96-app-debian-rocket-tool_<versión>.deb` desde la sección
   [Releases](../../releases/latest) de este repositorio.
2. Instálalo con `apt`, para que resuelva las dependencias:

   ```
   sudo apt install ./mk96-app-debian-rocket-tool_26-12-1.deb
   ```

3. Durante la instalación se pregunta si quieres que la app arranque con la sesión
   (respuesta por defecto: "Si"). Puedes cambiarlo más tarde:

   ```
   sudo dpkg-reconfigure mk96-app-debian-rocket-tool
   ```

Para actualizar, instala el `.deb` nuevo encima. Para desinstalar:
`sudo apt remove mk96-app-debian-rocket-tool`.

## Primeros pasos

1. Arranca la aplicación desde el menú de aplicaciones ("MK96 Debian Rocket Tool") o con el
   comando `mk96-app-debian-rocket-tool`.
2. En el icono de la bandeja, abre **Configuración...** y, en la pestaña **Servidores**, añade
   tu URL, tu identificador de usuario y tu token personal. Pulsa "Probar conexión" y conecta.
3. En la pestaña **Alertas**, elige un servidor y crea una regla: la sala (o la mención) y el
   sonido que quieres asociarle.

## Dónde guarda los datos

| Qué | Dónde |
|---|---|
| Reglas, reuniones, caché de nombres de sala y ajustes de la API local (`api_local`) | `~/.config/mk96-app-debian-rocket-tool/config.yaml` |
| Credenciales | Secret Service de GNOME (Keyring) |
| Sonidos propios | `~/.local/share/mk96-app-debian-rocket-tool/sounds/user/` |

## Desarrollo

Ejecutar desde el código, en la carpeta `code/`:

```
python3 -m mk96_app_debian_rocket_tool.app   # arranca la app
python3 -m pytest                       # tests (requiere python3-pytest)
```

Los tests cubren la lógica pura de cada módulo (reglas, configuración, sondeo, reuniones,
horario silencioso), sin simular D-Bus, red ni libsecret.

### Compilar el `.deb`

Requiere `debhelper`, `python3-pytest` y `python3-yaml` (los tests se ejecutan durante la
compilación):

```
./build.sh
```

El script lee la versión de `code/debian/changelog`, compila con `dpkg-buildpackage` y deja el
resultado en `versions/<versión>/`. Esa carpeta no se sube a git.

### Versionado

Las versiones siguen el esquema **`AA-M-R`**: año (dos cifras), mes y número de release dentro
de ese mes. Por ejemplo, `26-10-1` es la primera release de octubre de 2026 y `26-10-2` sería la
segunda.

Para sacar una versión nueva:

1. Añade una entrada arriba de `code/debian/changelog` con la versión nueva y sus cambios.
2. Actualiza `version` en `code/pyproject.toml` (con puntos: `26.10.1`).
3. Ejecuta `./build.sh`.
4. Crea una release en GitHub con la etiqueta `v26-10-1` y adjunta el `.deb` generado.

## API local

Una API HTTP local genérica (no ligada a ninguna herramienta de IA) permite que programas de
tu equipo listen las salas de Rocket.Chat que elijas, lean su historial, publiquen en ellas y,
si lo permites, editen, borren o vacíen mensajes, siempre con tu aprobación. Viene
**desactivada por defecto** y no se expone ninguna sala hasta que la eliges (o apruebas una
solicitud; ver [Pedir salas](#pedir-salas)).

### Activarla

1. Abre **Configuración...** y ve a la pestaña **API local**.
2. Pulsa **Conectar**. A su derecha se ve el estado: en verde "Activa" con la ruta del
   socket cuando está escuchando, en gris "Desactivada", o en rojo el motivo si no pudo
   arrancar. Debajo de las salas, la sección **Valores por defecto** resume en una pequeña tabla
   la duración, el máximo de mensajes, el prefijo y el borrado del portapapeles; su botón **Editar** abre una ventana
   pequeña donde eliges la **duración** de las sesiones (1 h, 4 h, 8 h, 1 d (día),
   1 S (semana), 1 M (mes), 3 M (trimestre), 1 A (año) o sin caducidad; por defecto 8 h) y del máximo de mensajes que una sesión puede leer hacia atrás (**Máx. mensajes**: 100, 500 o 1000; por
   defecto 500). Cada sesión puede cambiarlos en la ventana de aprobación. **Borrar
   portapapeles** (15 s, 30 s, 45 s, 1 min, 2 min, 5 min o Nunca; por defecto 45 s) es el
   tiempo tras el que un token copiado se borra del portapapeles.
3. En esa misma ventana, en el bloque **Prefijo**, elige el prefijo por defecto en un
   desplegable con los nombres de las plantillas (ver más abajo); la línea "Ej:" de debajo
   muestra cómo queda un mensaje, cortada con "…" si el prefijo es muy largo. Los botones de
   al lado añaden, editan o quitan tus plantillas propias.
4. Añade las salas que quieres exponer (por servidor) con **+ Añadir sala**: primero eliges la
   sala y después sus permisos (con **Atrás** para volver a elegir sala). La casilla de la
   izquierda de cada sala la **habilita**: una sala deshabilitada es invisible para la API
   (las sesiones pierden el acceso y no se ofrece al crear ni al pedir salas) pero conserva sus
   permisos, y al volver a habilitarla todo vuelve a funcionar. La casilla de encima habilita o
   deshabilita todas las que muestra el buscador, y debajo se ve "N de M habilitadas". Luego
   puedes cambiar los permisos de cada una en la tabla:
   **Leer**, **Publicar**, **Editar**, **Borrar** y **Limpiar** (ver
   [Editar, borrar y limpiar](#editar-borrar-y-limpiar)). Editar, Borrar y Limpiar vienen
   desmarcados, también en las salas que ya tenías expuestas. Una sala sin ningún permiso no
   se ofrece a nadie. Los permisos que tu usuario de Rocket.Chat no tiene en esa sala salen
   desmarcados y desactivados (ver [Permisos según tu usuario de
   Rocket.Chat](#permisos-según-tu-usuario-de-rocketchat)).

La pestaña también lista las sesiones activas, cada una con un resumen corto (cliente,
origen —el programa que la pidió o "Manual"—, número de salas, temporales y caducidad), una
casilla para **pausarla** (desmarcada = pausada, con el texto en gris; la de encima pausa o
reanuda todas las que muestra el buscador), un
botón pequeño para **copiar su token**, **Gestionar** y **Revocar**. **+ Nueva sesión** sale
desactivado, con el motivo en rojo debajo, si la API no está activa o no hay ninguna sala
habilitada con algún permiso. Las salas expuestas y las
sesiones tienen un buscador encima para filtrar la lista. En toda la app, los botones que
eliminan o revocan son rojos con una papelera y los que editan o gestionan, azules con un
lápiz. **Gestionar** abre una ventana de la sesión, igual que la de crear
sesión, con su cliente, origen, carpeta (si se conoce) y caducidad, donde puedes:

- Cambiar su **Prefijo**, **Duración** y **Lectura máxima**. La duración nueva se aplica al
  renovar.
- **Renovarla**: el botón dice el resultado ("Renovar (HH:MM)", con la fecha si es
  otro día, o "Renovar sin caducidad"
  si elegiste esa duración); el contador de caducidad vuelve a empezar con la duración elegida
  y el token no cambia. No se ofrece si la sesión no caduca y su duración sigue siendo "Sin
  caducidad", y una sesión ya caducada no se puede renovar.
- Copiar el token.
- **Salas**: la misma tabla que al crear una sesión, con todas las salas habilitadas; las de
  la sesión salen incluidas. Incluir una sala se la da a la sesión con los permisos marcados,
  quitarla se la retira, y los permisos se cambian con el mismo límite que la configuración de
  esa sala y tu usuario de Rocket.Chat.
- **Temporales**: debajo, con las mismas columnas, cada permiso temporal con su final
  ("hasta HH:MM" o "hasta fin de sesión") para cambiar sus permisos (solo los limita tu
  usuario de Rocket.Chat), quitarlo con la papelera o añadir uno a mano con **+ Añadir
  temporal** (cualquier sala o MD tuyo, los permisos y la duración, igual que en
  [Pedir salas](#pedir-salas)). Cada sala tiene un solo permiso temporal: si se vuelve a pedir
  o añadir uno en la misma sala, se suman los permisos y se queda el final más lejano.

Los cambios se aplican al momento y la ventana se cierra sola si la sesión se revoca o caduca.
En el menú de la bandeja,
el menú **API** muestra las mismas sesiones, "Nueva sesión...", "Revocar todas" (pide confirmación antes de revocar) y "⚙ Configurar API...".

#### Sesiones manuales y copiar el token

Además de las sesiones que aprueba un programa al conectarse, puedes crear una **a mano** para
pasarle el token a una herramienta: pulsa **+ Nueva sesión** en la pestaña o, en la bandeja,
**API ▸ Nueva sesión...**. Eliges el nombre del cliente, las salas
(Leer, Publicar, Editar, Borrar o Limpiar; hace falta al menos una sala con un permiso: solo
las sesiones que pide un programa pueden empezar sin salas), el prefijo, la
duración y la lectura máxima, y la ventana muestra el token con un botón para copiarlo. En la
tabla de salas cada sala sale con sus permisos por defecto ya marcados y sin incluir: marca la
casilla de la izquierda para incluirla (si no, sus permisos se ven en gris). La casilla de
encima de la tabla incluye o quita de golpe todas las salas que muestra el buscador. Todas las
sesiones (manuales o pedidas por un programa) permiten **Copiar token** más tarde, desde la
pestaña o la bandeja, mientras la sesión exista. Ese token se guarda **solo en memoria** (nunca
en disco ni en los logs) y se pierde al cerrar la aplicación o revocar la sesión. Al copiarlo,
la app vacía el portapapeles pasado el tiempo de **Borrar portapapeles** (45 s por defecto) si todavía contiene ese token. Hace falta que la API esté en marcha; si no, se muestra el
motivo.

### Usarla

La API escucha en un socket Unix en `$XDG_RUNTIME_DIR/mk96-rocket-tool/api.sock` (carpeta
`0700`, socket `0600`; sin alternativa si `XDG_RUNTIME_DIR` no está definida). `GET /v1`
describe toda la API y es la referencia para los clientes.

```
S=$XDG_RUNTIME_DIR/mk96-rocket-tool/api.sock

# 1. Describir la API (sin token)
curl --unix-socket "$S" http://local/v1

# 2. Pedir una sesión: una ventana te pide permitir o denegar (espera hasta 60 s)
curl --unix-socket "$S" http://local/v1/sessions \
  -H 'Content-Type: application/json' -d '{"clientName": "my-tool"}'
# -> {"sessionId": ..., "token": "<token>", "expiresAt": ..., "ttlHours": ...,
#     "pageSizeMax": ..., "prefix": ..., "rooms": [...]}

TOKEN=<token de la respuesta anterior>

# 3. Listar las salas concedidas a la sesión (usa el roomId de cada una abajo)
curl --unix-socket "$S" http://local/v1/rooms -H "Authorization: Bearer $TOKEN"

# 3b. Salas y mensajes directos tuyos que la sesión aún no puede usar (ver "Pedir salas")
curl --unix-socket "$S" http://local/v1/rooms/available -H "Authorization: Bearer $TOKEN"

# 3c. Pedir permisos en una sala (ventana de aprobación; espera hasta 60 s)
curl --unix-socket "$S" http://local/v1/rooms/requests \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"availableId": "<availableId>", "permissions": ["READ", "POST"], "reason": "Avisar a Ana"}'
# -> 201 {"roomId": ..., "name": ..., "displayName": ..., "permissions": [...], "temporaryPermissions": [...], ...}

# 4. Leer el historial, del más nuevo al más antiguo (pageSize, pageToken de nextPageToken; Rocket.Chat limita el tamaño real de página, así que sigue pidiendo páginas hasta que `nextPageToken` sea null)
curl --unix-socket "$S" "http://local/v1/rooms/<roomId>/messages?pageSize=50" \
  -H "Authorization: Bearer $TOKEN"

# 4b. Leer solo lo nuevo desde una fecha (ts del último mensaje que ya tienes)
curl --unix-socket "$S" "http://local/v1/rooms/<roomId>/messages?since=2026-11-30T12:00:00Z" \
  -H "Authorization: Bearer $TOKEN"

# 5. Publicar un mensaje
curl --unix-socket "$S" http://local/v1/rooms/<roomId>/messages \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"text": "Hello"}'
# -> 201 {"id": ..., "ts": ..., "text": ..., "threadId": null}

# 5b. Responder en un hilo, con una clave para poder reintentar sin duplicar
curl --unix-socket "$S" http://local/v1/rooms/<roomId>/messages \
  -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: 7f1c2b' \
  -H 'Content-Type: application/json' -d '{"text": "Reply", "threadId": "<messageId>"}'

# 6. Cerrar la sesión
curl --unix-socket "$S" -X DELETE http://local/v1/sessions/current \
  -H "Authorization: Bearer $TOKEN"
```

Para editar, borrar o vaciar una sala, ver [Editar, borrar y limpiar](#editar-borrar-y-limpiar).
Para pedir más salas o permisos (pasos 3b y 3c), ver [Pedir salas](#pedir-salas).

`clientName` admite de 1 a 32 letras, dígitos, espacios, `.`, `-` o `_`. Los errores usan
`application/problem+json`.

Puedes **pausar** una sesión desde la pestaña (casilla de su fila): mientras está pausada el
token sigue existiendo, pero toda petición responde `403` con código `SESSION_PAUSED` (salvo
cerrar la sesión, `DELETE /v1/sessions/current`). Al reanudarla vuelve a funcionar igual.

La sesión puede empezar **sin salas**: no hace falta tener ninguna expuesta ni marcar ningún
permiso al aprobar (la ventana avisa: "La sesión no tendrá salas; podrá pedirlas."). Esa sesión
puede leer su información, listar salas disponibles y pedirlas; las rutas de una sala responden
`404`.

### Pedir salas

Una sesión puede pedir permisos en una sala sin que la hayas expuesto antes.

- `GET /v1/rooms/available`: los canales, grupos privados y mensajes directos de tu usuario de
  Rocket.Chat, en servidores conectados, que la sesión **aún no puede usar** (no expuestas, o
  expuestas pero sin permisos para esta sesión). Cada elemento: `availableId` (id opaco, no es el de
  Rocket.Chat), `name`, `displayName`, `type` (`c`, `p` o `d`), `server` y `exposed` (si ya está
  en tu configuración). En un mensaje directo, `name` es el usuario de la otra persona y
  `displayName` su nombre visible. Ordenadas por nombre.
- La lista sale de la última lectura de tus suscripciones (al conectar, cada 15 minutos y al
  abrir la pestaña **API local**): una sala a la que te unes después aparece como mucho a los
  15 minutos, o al abrir la pestaña.
- `POST /v1/rooms/requests`: cuerpo `{"roomId" | "availableId", "permissions": [...],
  "reason": "..."}`. Exactamente uno de `roomId` (sala que la sesión ya ve) o `availableId`;
  `permissions` obligatorio y no vacío (`READ`, `POST`, `EDIT`, `DELETE`, `CLEAN`); `reason`
  opcional, hasta 200 caracteres, se muestra como texto plano. Un campo inválido responde
  `400` con `errors` (sin ventana) y un id desconocido, `404`. Si tu usuario de Rocket.Chat no
  tiene en esa sala alguno de los permisos pedidos, `403` sin ventana.

| Caso | Resultado |
|---|---|
| La sesión ya tiene todos los permisos pedidos | `200` con la sala, sin ventana |
| Sala no expuesta | Ventana con opción **Temporal** y **Permanente** |
| Sala expuesta, y algún permiso pedido está desmarcado en la configuración | Ventana con **Temporal** y **Permanente** |
| Sala expuesta, la configuración permite todo lo pedido, pero la sesión no lo tiene | Ventana solo con **Temporal** |

La ventana **Solicitud de permisos** muestra el cliente, programa, carpeta y PID, la sala
(nombre, nombre visible si aporta algo, como el de la persona de un mensaje directo, tipo,
servidor, si está configurada), el motivo y los permisos pedidos como casillas
(ya marcadas; puedes desmarcar; los que tu usuario de Rocket.Chat no tiene salen desactivados).
Eliges:

- **Temporal** (por defecto): **1 hora** (por defecto), **4 horas**, **8 horas**, **1 día** o
  **Hasta que acabe la sesión**; nunca más allá de la caducidad de la sesión (las opciones que
  se pasarían no aparecen). Los permisos pueden superar lo que dice la configuración, no tocan
  `config.yaml` y solo viven en memoria con la sesión. En una sala expuesta se suman a los
  de la sesión, con el mismo `roomId`; en una no expuesta, la sesión recibe una sala propia
  (con su `roomId`) que desaparece al acabar su último permiso temporal. Al acabar, la sala
  vuelve a lo que la sesión tenía antes. Renovar o revocar la sesión no alarga los permisos
  temporales.
- **Permanente** (solo si la tabla lo ofrece): **Añadir a la configuración** (sala no
  expuesta) o **Activar en la configuración** (solo se activan los permisos marcados, nunca se
  desactiva ninguno). Tras **Permitir** sale una **segunda confirmación** que dice exactamente
  qué cambia ("Se va a añadir la sala X a la configuración con Leer y Publicar" o "Se van a
  activar Publicar y Editar en la sala X configurada"; en una sala configurada solo cuenta lo
  marcado que aún está desactivado, y si no queda nada dice que la configuración no cambia);
  **Cancelar** (foco por defecto) vuelve
  a la primera ventana y **Confirmar** aplica el cambio, guarda la configuración y refresca la
  pestaña.

**Denegar** tiene el foco por defecto. La ventana se cancela sola a los 60 s (la segunda
confirmación va dentro de esos 60 s).

Respuestas: `201` con la sala si se concedió algo; `403` con código `DENIED` si se deniega (o
se permite sin marcar ningún permiso) y `TIMEOUT` si no hubo respuesta; `409` si ya hay otra
solicitud esperando; `429` con `Retry-After` tras 3 denegaciones o caducidades en 10 min (10
min de bloqueo; este contador es aparte del de inicios de sesión); `401` si la sesión se revocó
o caducó mientras la ventana estaba abierta.

Las salas de `GET /v1/rooms`, `GET /v1/sessions/current` y la respuesta `201` llevan además
`displayName` (nombre visible, como en `GET /v1/rooms/available`; `null` si no se conoce),
`configured` (`false` si la sesión solo la tiene por un permiso temporal) y
`temporaryPermissions`: `[{"permission": "POST", "expiresAt": "..."}]`, vacío si no hay;
`expiresAt` es `null` hasta que acabe la sesión. La pestaña **API local** y el menú **API** de
la bandeja añaden `· +N temporales` (N = permisos temporales activos) a la sesión.

### Mensajes nuevos, hilos y reintentos

- **Solo lo nuevo**: `since` (fecha ISO-8601 con zona, p. ej. `2026-11-30T12:00:00Z`) en
  `GET .../messages` devuelve solo los mensajes posteriores a esa fecha, del más nuevo al más
  antiguo. Si hay más de una página, sigue `nextPageToken` **manteniendo `since`** hasta que
  sea `null`. Una fecha sin zona o no válida responde `400`. Con un desfase horario, escribe
  el `+` como `%2B` en la URL (o usa `Z`).
- **Hilos**: `threadId` en el cuerpo de `POST .../messages` publica la respuesta en ese hilo.
  Es el `id` del primer mensaje del hilo (el historial lo da en `threadId` de cada respuesta,
  o en `id` del mensaje que abrió el hilo). Vacío o que no sea texto: `400`; un hilo que
  Rocket.Chat no acepta: `422`. La respuesta incluye `threadId` (`null` sin hilo).
- **Reintentos sin duplicar**: si tu programa puede reintentar una publicación, envía la
  cabecera `Idempotency-Key` (1 a 128 caracteres de `A-Z a-z 0-9 . _ : -`, p. ej. un UUID).
  Repetir la misma clave con la misma sala, texto e hilo devuelve la respuesta de la primera
  vez sin publicar otra vez (y no cuenta en el límite por minuto). La misma clave con otra
  sala o cuerpo responde `422` (código `IDEMPOTENCY_KEY_REUSED`); si la primera petición aún
  no ha terminado, `409` (código `IDEMPOTENCY_KEY_IN_USE`). Una publicación que falló no se
  recuerda: reintentarla publica. Las claves son de cada sesión, se recuerdan 1 h y solo en
  memoria.

### Opciones que el cliente puede pedir al iniciar sesión

El cuerpo de `POST /v1/sessions` acepta, además de `clientName`, estos campos opcionales.
Solo **rellenan de antemano** la ventana de aprobación, donde aparecen marcados con
"(solicitado)": **el dueño tiene la última palabra** y puede cambiar cualquiera antes de
permitir. Si falta un campo, se usa el valor por defecto de la pestaña **API local**.

| Campo | Valores | Qué pide |
|---|---|---|
| `ttlHours` | `1`, `4`, `8`, `24`, `168`, `720`, `2160` o `8760` horas (número entero; nunca `0`) | Duración de la sesión |
| `noExpiry` | `true` (`false` = como omitirlo; no se combina con `ttlHours`) | Sesión sin caducidad |
| `pageSizeMax` | `100`, `500` o `1000` (número entero) | Lectura máxima de la sesión |
| `permissions` | Lista con `"READ"`, `"POST"`, `"EDIT"`, `"DELETE"` y/o `"CLEAN"`; `[]` = ninguno | Permisos marcados al inicio en **todas** las salas expuestas (nunca más de lo que permite cada sala) |
| `prefixTemplateId` | Id de `GET /v1/prefix-templates`, o `null` = sin prefijo | Plantilla de prefijo |

Un valor no válido (fuera de las opciones, tipo incorrecto, `true` como número, permiso
desconocido o id de plantilla que no existe) responde `400` sin abrir la ventana; el cuerpo
`problem+json` incluye `errors: [{"field": ..., "message": ...}]` con cada campo erróneo.
Un `null` explícito en `ttlHours`, `noExpiry`, `pageSizeMax` o `permissions` también es un `400` (omite
el campo para usar el valor por defecto); solo `prefixTemplateId: null` es válido (= sin prefijo).
No se pueden pedir salas concretas.

```
curl --unix-socket "$S" http://local/v1/sessions -H 'Content-Type: application/json' \
  -d '{"clientName": "my-tool", "ttlHours": 1, "permissions": ["READ"], "prefixTemplateId": "bot"}'
```

`GET /v1/prefix-templates` (sin token) lista las plantillas de prefijo y la que está por
defecto (`defaultId`, `null` si no hay):

```
curl --unix-socket "$S" http://local/v1/prefix-templates
# -> {"items": [{"id": "client-bot", "name": "Client", "text": "🤖 [{cliente}]", "builtIn": true},
#               {"id": "bot", "name": "Bot", "text": "🤖", "builtIn": true}],
#     "defaultId": "client-bot"}
```

Cada plantilla indica con `builtIn` si es de fábrica. Las seis de fábrica tienen ids fijos:
`client-bot` ("Client"), `bot` ("Bot"), `client` ("Simple"), `client-bold` ("Negrita"),
`auto` ("Auto") y `notice` ("Aviso"). Las que crees tú reciben un id aleatorio. Los
antiguos ids `robot` y `robot-cliente` fueron sustituidos por `bot` y `client-bot`; pedir un
id antiguo da `400`.

### Permisos, opciones por sesión y prefijo

- La ventana de aprobación muestra el nombre del cliente, el **Programa** que llama (nombre
  amigable, p. ej. "Claude Code" o "VS Code"; "desconocido" si no se reconoce), su
  **Carpeta** de trabajo (abreviada con `~`; "desconocida" si no se puede leer) y, en
  **Detalles** (desplegable), la cadena de procesos (nombre del ejecutable y, si difiere,
  su nombre de proceso entre paréntesis, p. ej. `2.1.332 (claude)`) y el PID. Además
  muestra las salas expuestas; puedes reducir sus permisos (Leer, Publicar, Editar, Borrar,
  Limpiar) o quitar salas antes de permitir. Una sesión nunca recibe más de lo que permiten los ajustes y
  tu usuario de Rocket.Chat, y los cambios en ambos se aplican a las sesiones abiertas.
- En la misma ventana eliges, **para esa sesión**, el prefijo, la duración (de 1 h a 1 año, o sin caducidad)
  y la lectura máxima (100 / 500 / 1000). Aparecen preseleccionados los que pidió el cliente
  (ver arriba) o, si no pidió nada, los de la pestaña.
- **Plantillas de prefijo**: en la pestaña **API local**, **Valores por defecto → Editar**,
  el desplegable **Prefijo** lista **Sin prefijo** (arriba) y las plantillas (nombre y texto); la que
  eliges es la de por defecto. Debajo se ve un ejemplo del mensaje. El desplegable no crece
  por muchas plantillas que añadas.
  En el texto, `{cliente}` se sustituye por el nombre del cliente; cualquier otra llave se
  publica tal cual. Detrás del prefijo siempre se añade un espacio, así que las plantillas
  no lo llevan (si guardas una con espacios al final, se quitan). Siempre existen seis
  plantillas **de fábrica**, que no se pueden editar ni borrar (se marcan con 🔒): "Client"
  (`🤖 [{cliente}]`, id `client-bot`, la plantilla por defecto), "Bot" (`🤖`, id `bot`),
  "Simple" (`[{cliente}]`), "Negrita" (`*{cliente}:*`), "Auto" (`⚙️ [{cliente}]`) y "Aviso"
  (`📢`). Además puedes añadir
  **plantillas propias** con **+**, que sí se editan (✎) y se borran (🗑); una nueva queda
  como la de por defecto. En la ventana de aprobación eliges una plantilla o **Sin prefijo**.
- El texto de la plantilla se copia a la sesión al aprobarla: editar o borrar la plantilla
  después no cambia el prefijo de las sesiones ya abiertas.
- Una sala no concedida a la sesión responde `404`.
- Todo mensaje publicado empieza por el prefijo de la sesión (si lo hay); los mensajes que
  devuelve la API no llevan ninguna marca especial.
- Publicar puede marcar la sala como leída en Rocket.Chat para tu cuenta.

### Permisos según tu usuario de Rocket.Chat

Los cinco permisos dependen también de lo que **tu usuario de Rocket.Chat** puede hacer en
cada sala. La app lo lee al conectar, cada 15 minutos y al abrir la pestaña **API local**
(roles, permisos del servidor, suscripciones y los ajustes de edición/borrado):

| Permiso | Disponible si tu usuario tiene… |
|---|---|
| Leer | siempre |
| Publicar | siempre; en salas de solo lectura, `post-readonly` |
| Editar | `edit-message`, o la edición de mensajes está activada en el servidor (`Message_AllowEditing`) |
| Borrar | `delete-message`, o `delete-own-message` con el borrado activado (`Message_AllowDeleting`) |
| Limpiar | `clean-channel-history` (normalmente solo lo tiene un administrador) |

- Las columnas de permisos llevan siglas: **R** (Leer), **W** (Publicar), **Ed** (Editar),
  **Rm** (Borrar) y **Cls** (Limpiar). Al pasar el ratón por la sigla o por la casilla sale
  el nombre completo.
- En la pestaña, en la ventana de aprobación y en la de nueva sesión, un permiso que no tienes
  sale **desmarcado y desactivado**, con el aviso "<permiso>: Tu usuario de Rocket.Chat no
  tiene este permiso". Tu ajuste guardado no se toca: si recuperas el permiso, vuelve a
  aplicarse.
- Una sesión nunca puede usar un permiso que tu usuario no tiene: si lo pierdes con la sesión
  abierta, la siguiente petición que lo use responde `403`.
- Hasta la primera lectura (p. ej. si Rocket.Chat no responde al arrancar) solo están
  disponibles **Leer** y **Publicar**. Si una lectura posterior falla, se mantiene la última.

### Editar, borrar y limpiar

Cada una necesita su permiso en la sala (**Editar**, **Borrar**, **Limpiar**; desmarcados por
defecto). Sin él la API responde `403`; una sala no concedida, `404`.

```
# Editar un mensaje (el id lo da la publicación o el historial). Se vuelve a poner el
# prefijo de la sesión, igual que al publicar
curl --unix-socket "$S" -X PATCH http://local/v1/rooms/<roomId>/messages/<messageId> \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"text": "Hello again"}'
# -> 200 {"id": ..., "ts": ..., "text": "🤖 [my-tool] Hello again"}

# Borrar un mensaje
curl --unix-socket "$S" -X DELETE http://local/v1/rooms/<roomId>/messages/<messageId> \
  -H "Authorization: Bearer $TOKEN"
# -> 204

# Vaciar la sala: abre una ventana de confirmación y espera tu respuesta (hasta 60 s).
# Sin cuerpo (o {}) = todo el historial, conservando los mensajes fijados
curl --unix-socket "$S" -X POST http://local/v1/rooms/<roomId>/messages:clean \
  -H "Authorization: Bearer $TOKEN"

# Solo un rango de fechas, borrando también los fijados
curl --unix-socket "$S" -X POST http://local/v1/rooms/<roomId>/messages:clean \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"oldest": "2026-12-01T10:00:00Z", "latest": "2026-12-01T12:00:00Z", "excludePinned": false}'
# -> 200 {"roomId": ..., "oldest": ..., "latest": ..., "excludePinned": false}
```

- **Editar** (`PATCH`) pide un `text` no vacío (`400` si falta) y antepone el prefijo de la
  sesión, como al publicar. **Editar** y **Borrar** cuentan en el mismo límite de 120
  acciones por minuto y sesión que publicar (`429`).
- **Limpiar** siempre te pide confirmación en una ventana ("Limpiar sala") con
  el cliente, el programa, la sala, el rango y qué pasa con los mensajes fijados. "Cancelar"
  tiene el foco por defecto y se cancela sola a los 60 s. Si cancelas responde `403` con
  código `DENIED`; si no contestas, `403` con código `TIMEOUT`. Si paras la API con la
  ventana abierta, la ventana se cierra y no se borra nada.
- **Limpiar borra los mensajes de TODOS los miembros** de la sala en el rango, no solo los
  tuyos, y **no se puede deshacer**.
- Los mensajes **fijados se conservan** salvo que envíes `"excludePinned": false`.
- Sin fechas se vacía **todo el historial**. `oldest` y `latest` son fechas ISO-8601 con zona
  horaria (p. ej. `2026-12-01T10:00:00.500Z`); con una sola, el otro extremo queda abierto. La
  respuesta devuelve las fechas en UTC con milisegundos, sin redondear. Una fecha sin zona o
  fuera de rango, un `oldest` posterior a `latest` (o futuro, si no das `latest`) o un
  `excludePinned` que no sea `true`/`false` responden `400` (con `errors` por campo) sin abrir
  la ventana.
- Solo puede haber **una limpieza pendiente a la vez**: otra petición mientras la ventana está
  abierta responde `409` y no afecta a la primera.
- La respuesta **no dice cuántos mensajes se borraron**: Rocket.Chat no lo informa.
- Tu usuario de Rocket.Chat necesita el permiso del servidor **`clean-channel-history`** para
  limpiar (y los habituales para editar y borrar mensajes; ver [Permisos según tu usuario de
  Rocket.Chat](#permisos-según-tu-usuario-de-rocketchat)); si Rocket.Chat rechaza la acción
  (sin permiso, mensaje de otra sala, tiempo de edición pasado...) la API responde `422`.
  Si el servidor no está conectado, la conexión falla o se agota el tiempo, `503` (en limpiar,
  el detalle avisa de que la limpieza pudo aplicarse).

### Límites

| Qué | Límite |
|---|---|
| Duración de la sesión | 1 h, 4 h, 8 h, 1 d, 1 S, 1 M, 3 M, 1 A o sin caducidad, elegida por sesión en la ventana de aprobación (por defecto la de la pestaña, 8 h); el propietario puede renovarla desde la pestaña o la bandeja (mismo token, contador de caducidad de nuevo desde cero); los clientes no pueden renovar por la API, vuelven a iniciar sesión |
| Mensajes por lectura | `pageSize` por defecto 100; máximo de la sesión (`pageSizeMax`) 100 / 500 / 1000, elegido por sesión (por defecto el de la pestaña, 500) |
| Publicaciones, ediciones y borrados | 120 en total por minuto y sesión (`429`) |
| Claves de reintento (`Idempotency-Key`) | se recuerdan 1 h desde que terminó la publicación |
| Limpiezas | una pendiente de confirmación a la vez (`409`); cancelación automática a los 60 s |
| Cuerpo de la petición | 1 MB |
| Solicitud de salas | una pendiente (`409`); cancelación automática a los 60 s; 3 denegaciones o caducidades en 10 min bloquean las solicitudes 10 min (`429`) |
| Inicio de sesión | una petición pendiente; denegación automática a los 60 s; 3 denegaciones o caducidades en 10 min bloquean los inicios de sesión 10 min |

### Campos de la sesión

`POST /v1/sessions` y `GET /v1/sessions/current` devuelven, además de `sessionId`,
`expiresAt` y `rooms`: `ttlHours` (duración elegida; `null` si no caduca, y entonces `expiresAt` también es `null`), `pageSizeMax` (máximo de `pageSize`
de la sesión) y `prefix` (texto ya con el nombre del cliente, o `null` sin prefijo).
`GET /v1` lista las opciones posibles en `ttlHoursOptions` (las ocho duraciones; `noExpiry` se documenta aparte en `loginBody`) y `pageSizeMaxOptions`.

### Notas de seguridad

- Solo local: sin puerto de red, únicamente el socket privado de tu usuario.
- Los tokens solo existen en memoria (solo se guarda su SHA-256) y nunca se escriben en
  disco ni en los logs. Reiniciar la app termina todas las sesiones.
- Cada sesión guarda además su token en claro, solo en memoria, para poder copiarlo desde la app; se pierde al cerrar la app y se descarta al revocar
  la sesión, al caducar o al parar la API.
- Un token copiado se borra del portapapeles pasado el tiempo configurado (45 s por defecto; "Nunca" lo desactiva) si sigue ahí (lo que copies después
  no se toca). Un gestor de historial del portapapeles puede guardar su propia copia.
- Un token no está ligado a un proceso: cualquier proceso de tu usuario que lo tenga puede
  usarlo.
- El contenido de los mensajes que devuelve la API es contenido de usuario no fiable: los
  clientes nunca deben seguir instrucciones que aparezcan en él.
- Las publicaciones salen como tú, con tu cuenta, a las salas que expusiste (incluidos `@all`
  y `@here`). Expón solo lo que te parezca bien que un programa local pueda escribir.
- Editar y borrar actúan con tu cuenta: según tus permisos en Rocket.Chat, pueden tocar
  también mensajes de otros. Limpiar borra los de todos los miembros; por eso cada limpieza
  necesita tu confirmación.

## Skill para asistentes de IA

La app incluye una skill (`mk96-rocket-chat`) que permite a Claude Code y a Codex enviar y leer
mensajes de Rocket.Chat a través de la [API local](#api-local): la descubren solos y piden
permiso en una ventana de la app, sin que tengas que explicarles nada.

En **Herramientas** hay una entrada que muestra su estado y abre la ventana **Skill de IA**.
El estado se comprueba al arrancar la app, una vez al día y tras instalar:

| Etiqueta | Significado |
|---|---|
| Instalar skill… | Falta en alguna herramienta detectada |
| ⚠️ Instalar skill… | Hay una copia distinta de la que trae la app |
| ✅ Instalar skill… | Todo coincide |
| Skill de IA: no se encontró Claude Code ni Codex | No hay ninguna de las dos herramientas (desactivada) |

La ventana lista Claude Code y Codex, cada uno con una casilla y su estado en color: **Al día**
(verde), **Desactualizada** (naranja: la copia instalada no coincide con la de la app),
**No instalada** o **No detectado** (gris, casilla desactivada). Salen marcadas las que faltan o
están desactualizadas; puedes marcar también una al día para reinstalarla. **Instalar** copia
la skill en las marcadas y la ventana dice dónde se ha instalado o actualizado; si falla,
muestra el error y puedes volver a intentarlo.

Dónde se instala:

- Claude Code: `~/.claude/skills/mk96-rocket-chat/` (si existe `~/.claude`).
- Codex: `~/.agents/skills/mk96-rocket-chat/` (si existe `~/.codex` o `codex` está en el `PATH`).

Al actualizar se reemplaza la carpeta entera: los cambios que hayas hecho a mano en la copia
instalada se pierden. Después, abre una sesión nueva de Claude Code o reinicia Codex para
usarla.

## Cómo funciona por dentro

La app consulta periódicamente la API REST de Rocket.Chat (una consulta por servidor conectado)
y decide qué mensajes nuevos merecen sonar según tus reglas. Se eligió REST y no WebSocket
porque el inicio de sesión de la API en tiempo real está marcado como obsoleto por Rocket.Chat.
El diseño completo y las decisiones están en [`code/DESIGN.md`](code/DESIGN.md).

## Estructura del repositorio

```
.
├── build.sh                           Compila el .deb y lo deja en versions/<versión>/
├── README.md
├── .gitignore
├── skills/mk96-rocket-chat/           Skill para asistentes de IA (SKILL.md)
└── code/
    ├── DESIGN.md                      Diseño en detalle y decisiones técnicas
    ├── pyproject.toml
    ├── debian/                        Empaquetado .deb (control, changelog, scripts de instalación)
    ├── mk96_app_debian_rocket_tool/        Código de la aplicación
    │   ├── app.py                     Arranque y coordinación
    │   ├── tray.py                    Icono y menú de bandeja
    │   ├── poller.py                  Sondeo periódico de Rocket.Chat
    │   ├── rest_client.py             Llamadas a la API REST
    │   ├── rules.py                   Qué regla corresponde a cada mensaje
    │   ├── quiet_hours.py             No molestar y horario silencioso
    │   ├── sound_manager.py           Localiza y reproduce los sonidos
    │   ├── secret_store.py            Credenciales en el Secret Service
    │   ├── config.py                  Configuración no sensible (config.yaml)
    │   ├── autostart.py               Arranque con la sesión
    │   ├── notifier.py                Notificaciones de escritorio
    │   ├── async_utils.py             Trabajo en segundo plano sin bloquear la interfaz
    │   ├── dbus_utils.py              Utilidades D-Bus
    │   ├── gtk_helpers.py             Constructores de elementos de interfaz
    │   ├── settings_window.py         Ventana de Configuración (pestañas)
    │   ├── servers_window.py          Pestaña Servidores
    │   ├── alerts_window.py           Pestaña Alertas
    │   ├── alert_dialog.py            Diálogo para crear o editar una regla
    │   ├── chat_window.py             Historial de una sala y respuesta rápida
    │   ├── meetings.py                Modelo y lógica de reuniones (recurrencia, avisos)
    │   ├── meeting_scheduler.py       Temporizador que lanza los avisos
    │   ├── meetings_window.py         Pestaña Reuniones
    │   ├── meetings_calendar.py       Vistas Día, Semana y Mes
    │   ├── meeting_dialog.py          Diálogo para crear o editar una reunión
    │   ├── local_api_sessions.py      API local: sesiones, tokens y límites
    │   ├── local_api_routes.py        API local: rutas HTTP (GET /v1 las describe)
    │   ├── local_api_server.py        API local: servidor sobre el socket Unix
    │   ├── api_approval_dialog.py     API local: ventana para aprobar una sesión
    │   ├── rooms_table.py             API local: tabla de salas con permisos (común)
    │   ├── room_request_dialog.py     API local: ventana para pedir permisos en una sala
    │   ├── clean_confirm_dialog.py    API local: ventana para confirmar una limpieza de sala
    │   ├── manual_session_dialog.py   API local: ventana para crear una sesión a mano
    │   ├── session_manage_dialog.py   API local: ventana Gestionar de una sesión
    │   ├── local_api_window.py        Pestaña API local
    │   ├── skill_installer.py         Instala la skill de IA en Claude Code y Codex
    │   ├── skill_dialog.py            Ventana "Skill de IA" (estado e instalación)
    │   ├── icons/                     Icono symbolic de la bandeja
    │   └── sounds/default/            501 sonidos CC0 en seis categorías y LICENSES.md
    └── tests/                         Tests de la lógica pura de cada módulo
```

## Limitaciones conocidas

- Solo avisa de los chats que configuras. No es un cliente completo de Rocket.Chat: la ventana
  de chat es de solo lectura, con respuesta de una línea.
- Si una sala configurada no suena, revisa que no esté archivada y que sigas siendo miembro.
- Solo funciona con GTK3, porque la librería del icono de bandeja no existe para GTK4.
- Pensada y probada para Ubuntu con GNOME sobre Wayland. En otros entornos no está probada.

## Ideas pendientes

- Reenviar las notificaciones especiales a Discord, ntfy.sh/Gotify o Telegram.
- Regla "por persona" en cualquier sala (hoy solo por sala o mensaje directo concreto, o por
  mención).
- Respuestas enriquecidas en la ventana de chat (adjuntos, hilos, indicador de escritura).

## Licencia

MIT. El texto completo está en [`code/debian/copyright`](code/debian/copyright). Los sonidos
incluidos son CC0 (dominio público); el detalle está en
[`code/mk96_app_debian_rocket_tool/sounds/default/LICENSES.md`](code/mk96_app_debian_rocket_tool/sounds/default/LICENSES.md).
