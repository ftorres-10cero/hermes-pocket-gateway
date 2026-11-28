# Protocolo Cliente ↔ Gateway v1 (implementado)
**Versión:** 1
**Estado:** Implementado en `android/` (core/model, core/network). El gateway debe cumplirlo.

Concreta los docs 06, 11, 24, 25 y 34 con las decisiones tomadas al implementar el cliente.

## 1. Autenticación

Todas las peticiones REST y el handshake WebSocket llevan `Authorization: Bearer <credencial>`. Hay dos tipos:

**Móvil emparejado (desde 2026-10-01, lo recomendado).**
1. En `/admin` › Dispositivos, «Emparejar móvil (QR)» genera un código de un solo uso (10 min, ajuste `pairing_ttl`) y un QR con `agentia://pair?url=<gateway>&code=<código>`.
2. La app crea un par de claves P-256 en el Android Keystore (StrongBox si hay; la privada no se puede extraer) y llama a `POST /api/v1/devices/pair` con `{"code", "public_key": "<SPKI DER en base64>", "name"}` → `{"device_id"}` (12 hex del SHA-256 de la clave).
3. Para conectarse: `POST /api/v1/auth/challenge {"device_id"}` → `{"nonce", "expires_in": 60}`; firma ECDSA-SHA256 (DER, base64) de `agentia-auth-v1\n<device_id>\n<nonce>`; `POST /api/v1/auth/token {"device_id", "nonce", "signature"}` → `{"access_token", "token_type": "Bearer", "expires_in": 900}` (ajuste `access_token_ttl`).
4. El cliente reutiliza el token hasta un minuto antes de que caduque. Ante un 401 (o cierre 4401) pide otro firmando un reto nuevo, una sola vez. Los retos son de un solo uso. Un reinicio del gateway anula los tokens de acceso: el cliente firma otro reto sin intervención.
5. Errores: `401 invalid_pairing_code`, `invalid_public_key`, `invalid_challenge`, `invalid_credential`. Cuentan como credencial no válida para el bloqueo por IP.

**Token fijo (sistema anterior).** Token opaco creado en `/admin` y pegado a mano en Ajustes, guardado cifrado con AES-GCM del Keystore. Solo vale mientras el ajuste «Aceptar tokens fijos» (`legacy_tokens`) esté activo; desactivarlo cuando todos los móviles estén emparejados.

Eliminar un dispositivo en `/admin` anula al momento su token fijo o su clave y sus tokens de acceso, y cierra sus conexiones (4401).

## 2. REST

### `POST /api/v1/sessions`
Crea una sesión. Cuerpo `{}` o con cualquiera de `{"model": "<id>", "agent": "<id>", "context": "<texto>"}` (todos opcionales; `model` es un id de `GET /api/v1/models` y `agent` uno de `GET /api/v1/agents`, §2.1). Respuesta `2xx`:
```json
{"id": "session_001", "model": "deepseek-v4-flash", "agent": "default"}
```
El cliente guarda el id (y su agente) y lo reutiliza hasta que el usuario empiece una conversación nueva, cambie de agente o cambie la URL del servidor. `model` es el modelo activo de la sesión: el pedido o, si no se pidió, el predeterminado. Un `model` fuera de la lista → `400 unknown_model`; un `agent` desconocido → `400 unknown_agent` (el cliente vuelve al principal); en los dos casos no se crea la sesión. `context` (hasta 60 000 caracteres) es el texto de una conversación que se continúa (§2.2).

### 2.1 Agentes (desde 2026-10-05)
`GET /api/v1/agents` → `{"agents": [{"id": "default", "name": "Hermes", "description": "…", "icon_url": "/api/v1/agents/default/icon?v=3f2a…"}, …], "default": "default"}`. Cada agente es un profile de Hermes servido por el mismo gateway multiplexado (`/p/<id>/` en la API de Hermes; `default` sin prefijo). La sesión queda ligada a su agente: turnos, compactación, permisos y métricas van a ese profile. La app muestra un selector si hay más de uno; cambiar de agente empieza una conversación nueva (la actual queda en el historial). Un gateway sin este endpoint responde 404: la app entiende «solo el principal».

La lista se gestiona en /admin › Agentes (desde 2026-10-06): alta, edición, orden, visibilidad e icono de cada agente. Con la sincronización automática, los profiles nuevos de Hermes se añaden solos y los borrados desaparecen; el Gateway los conoce por una exportación del host sin secretos (`infra/agents-export`: nombre visible, descripción y avatar de Bot Mode). `default` se puede ocultar de la lista, pero una sesión sin `agent` sigue siendo del principal.

**Icono** (opcional, desde 2026-10-06): `icon_url` es una ruta del Gateway que se pide con el mismo `Authorization: Bearer` y devuelve PNG, JPEG o WebP (hasta 512 KB): el icono subido en /admin o, si no hay, el avatar del profile en Hermes. El parámetro `v` cambia cuando cambia el icono, así que la app lo guarda en caché por versión sin caducidad. Sin `icon_url`, la app dibuja la inicial del nombre sobre un color fijo derivado del id (el mismo que /admin).

### 2.2 Continuar una conversación del historial (desde 2026-10-05)
La app guarda con cada conversación su `session_id` y su `agent`. «Continuar» vuelve a esa sesión (el servidor conserva el contexto). Si ya no existe (cierre 4404) o la conversación es anterior a guardar la sesión, la app abre otra con `context` = el texto de la conversación («Usuario: …» / «Agente: …»); el Gateway lo antepone al primer mensaje como `[Contexto: la conversación anterior…]` y no lo repite después. Al abrir la app se empieza siempre una conversación nueva.

### `GET /api/v1/models`
Modelos que el usuario puede elegir y, si se puede consultar, el saldo de cada proveedor. Respuesta `200`:
```json
{"models": [
  {"id": "deepseek-v4-flash", "name": "DeepSeek V4 Flash", "provider": "deepseek", "provider_name": "DeepSeek", "description": "Rápido y económico; el predeterminado.", "capabilities": ["reasoning", "tools"], "free": false},
  {"id": "deepseek-v4-pro", "name": "DeepSeek V4 Pro", "provider": "deepseek", "provider_name": "DeepSeek", "description": "Más capaz y más lento.", "capabilities": ["reasoning", "tools"], "free": false},
  {"id": "nemotron-3-ultra-free", "name": "Nemotron 3 Ultra", "provider": "opencode-free", "provider_name": "OpenCode Free", "description": "", "capabilities": ["reasoning"], "free": true}
], "default": "deepseek-v4-flash",
 "providers": [
  {"id": "deepseek", "name": "DeepSeek", "free": false, "credit": {"status": "ok", "balance": "4.21", "currency": "USD"}},
  {"id": "opencode-free", "name": "OpenCode Free", "free": true}
]}
```
- La lista la fija el servidor; el cliente no debe guardar ids fijos en el código. Nunca incluye URLs ni claves de proveedor. Por defecto el gateway la toma de Hermes (`GET /api/model/options`): los modelos de los proveedores con credencial (clave de API) y los gratuitos que Hermes ya puede usar, sin proveedores virtuales. Si Hermes no responde, mantiene la última lista o una de reserva.
- `id` es el nombre del modelo en Hermes salvo que dos proveedores lo repitan: entonces es `proveedor:modelo`.
- `capabilities`: etiquetas informativas (`tools`, `reasoning`, `fast`, en el futuro `vision`…). El cliente ignora las que no conozca.
- `free`: el modelo (o todo el proveedor) no consume saldo.
- `providers[].credit` solo aparece si el gateway sabe consultar el saldo de ese proveedor y tiene su clave (DeepSeek, OpenRouter, OpenAI y Anthropic —gasto con saldo apuntado, `estimated`—, Kimi, Novita y xAI). `status`: `ok`, `low` (por debajo del umbral del gateway), `empty` (sin saldo: las peticiones fallarán) o `unknown` (la consulta falló). `balance` es texto con dos decimales y punto, en `currency`. Se reutiliza unos minutos en el servidor.
- Los campos `provider_name`, `free` y `providers` son de la v1.1 del gateway; un cliente debe tolerar su ausencia.

### `PUT /api/v1/sessions/{id}/model`
Cuerpo `{"model": "<id>"}`. Respuesta `200`: `{"model": "<id>"}`.
- Se aplica **desde el siguiente turno**; si hay un turno en curso, termina con el modelo anterior (no hay `409`).
- Se guarda en el servidor: sobrevive a reconexiones y reinicios del gateway, y `session.state=ready` lo anuncia.
- Errores: `400 unknown_model` (id fuera de la lista), `400 invalid_request` (falta `model`), `401` (credencial), `404 session_not_found` (sesión desconocida o de otro dispositivo).
- La conversación se conserva: el nuevo modelo recibe el mismo historial.
- Si el servidor retira de la lista el modelo de una sesión, esta pasa al predeterminado.
- `models[].available` (desde 2026-10-01): `false` si es de pago y se sabe que su proveedor no tiene saldo (`credit.status=empty`). El cliente muestra por defecto solo los disponibles, con el proveedor marcado «Sin saldo» y debajo sus modelos gratuitos (o un aviso si no tiene); con «Todas» enseña también los no disponibles, sin dejar elegirlos. Ausente (gateway antiguo) = `true`.
- Errores adicionales: `409 no_credit` si se sabe que el proveedor del modelo no tiene saldo (`credit.status=empty`) y `409 model_unavailable` si el modelo ha fallado hace poco con un error del proveedor.
- **Modelos que fallan:** si el proveedor rechaza el modelo durante un turno, el gateway no reenvía ese error como respuesta del agente: marca el modelo como no disponible (sale de `GET /api/v1/models` durante un tiempo), pasa la sesión al siguiente modelo que funcione (`session.state=ready` con el nuevo `model`, seguido de `busy`) y repite el mensaje. Si no queda ninguno, envía `error` con código `model_unavailable`.
- **Sin saldo:** si el proveedor del modelo de una sesión se queda sin saldo, al empezar el siguiente turno el gateway la pasa al modelo gratuito más parecido (`<modelo>-free` si existe; si no, el primer gratuito), lo guarda y lo anuncia con `session.state=ready` y el nuevo `model`. Es la misma sesión de Hermes: el nuevo modelo recibe todo el historial. El predeterminado (`default`) y un `model` pedido en `POST /api/v1/sessions` siguen la misma regla. Un saldo `unknown` no provoca cambios. El cliente avisa al usuario cuando el modelo activo cambia sin que él lo haya pedido.

### Errores (doc 11)
```json
{"code": "device_revoked", "message": "Dispositivo revocado", "diagnostic_id": "d-123"}
```
`401`/`403` → el cliente deja de reintentar y pide revisar la credencial.

## 3. WebSocket

`GET /api/v1/sessions/{id}/stream` con cabeceras:

| Cabecera | Valor |
|---|---|
| `Authorization` | `Bearer <token>` |
| `X-Protocol-Version` | `1` |

- Handshake rechazado con HTTP `401`/`403`, o cierre con código `4401` (credencial inválida) / `4403` (dispositivo revocado): el cliente **no reintenta**.
- Cierres propios del gateway (además de los anteriores):

  | Código | Significado | Comportamiento del cliente |
  |---|---|---|
  | `4400` | Versión de protocolo no soportada (`X-Protocol-Version`); el gateway envía antes un `error` con código `unsupported_protocol` | **No reintenta.** Muestra «versión de la app no compatible» |
  | `4404` | Sesión desconocida o de otro dispositivo (no se distinguen) | Descarta el `session_id` guardado, crea una sesión nueva por REST y reconecta. Se pierde el hilo, que ya no existe en el servidor |
- Cualquier otro cierre o fallo: reintento con backoff exponencial 1 s → 30 s, jitter ±20 %.
- Heartbeat: ping WebSocket cada 20 s (OkHttp). El gateway debe responder a los ping (automático en la mayoría de librerías).
- Todos los mensajes son JSON con campo `type`. El cliente **ignora tipos y campos desconocidos**.

### Estados del cliente (doc 34)
`DISCONNECTED → CONNECTING → CONNECTED (socket abierto) → AUTHENTICATED (tras session.state=ready)`.
El estado `ACTIVE` de doc 34 no existe como estado de conexión: el «agente trabajando» se representa con `session.state = busy`.

## 4. Mensajes servidor → cliente

### `session.state`
```json
{"type": "session.state", "state": "ready", "session_id": "session_001", "protocol": "1", "model": "deepseek-v4-flash"}
```
- `ready`: **obligatorio** como primer mensaje tras aceptar la conexión. Hasta recibirlo el cliente no envía nada. `model` (opcional) es el modelo activo de la sesión; un gateway antiguo puede no enviarlo.
- `busy`: el agente está procesando un turno (el cliente muestra «escribiendo…»).
- `idle`: turno terminado.

### `message.agent`
```json
{"type": "message.agent", "id": "a_001", "session_id": "session_001",
 "content": {"format": "text", "text": "Estás en "}, "partial": true}
```
- `partial: true` → `text` es un fragmento que se **añade** al mensaje con ese `id` (traducción de `assistant.delta` de Hermes).
- `partial: false` → `text` es el **texto completo** y definitivo; sustituye lo acumulado. Obligatorio al final de cada respuesta.

### `tool.call`
```json
{"type": "tool.call", "id": "tool_001", "tool": "device.location", "version": "1",
 "arguments": {"accuracy": "balanced"}}
```
El `id` debe ser único y **estable**: si se reenvía la misma llamada tras una reconexión, el cliente devuelve el resultado ya obtenido sin volver a ejecutar la acción (cache de las últimas 64 llamadas).

### `ack`
```json
{"type": "ack", "id": "msg_…"}
```
Confirma la recepción de un `message.user` o `tool.result`. Mientras no llegue, el cliente lo reenvía (mismo `id`) en cada reconexión. El gateway debe **descartar duplicados por `id`** y volver a enviar el `ack`.

### `error`
```json
{"type": "error", "code": "agent_unavailable", "message": "Hermes no responde",
 "diagnostic_id": "d-123", "ref_id": "msg_…"}
```
Se muestra al usuario en la conversación.

## 5. Mensajes cliente → servidor

### `tools.catalog`
Se envía tras cada `session.state=ready` y cuando el usuario cambia la política de alguna herramienta. Solo incluye las herramientas no desactivadas. El servidor MCP propio (doc 37) debe exponer a Hermes **únicamente** estas herramientas.
```json
{"type": "tools.catalog", "tools": [{
  "name": "device.location", "version": "1",
  "description": "Ubicación actual del dispositivo…",
  "risk": "medium", "requires_confirmation": true,
  "parameters": {"type": "object", "properties": {"accuracy": {"type": "string", "enum": ["high","balanced","low"]}}, "additionalProperties": false}
}]}
```
`parameters` es JSON Schema y puede usarse directamente como `inputSchema` de la tool MCP.

### `message.user`
Formato de doc 06. `id` generado por el cliente (`msg_<uuid>`). Desde 2026-10-05 `content` admite `"attachments": [{"id": "f_…"}]` con ficheros ya subidos a la sesión (§11); el texto puede ir vacío si hay adjuntos. Un adjunto que no es de la sesión → `error` `file_not_found` y el turno no empieza.

### `tool.result`
```json
{"type": "tool.result", "id": "tool_001", "success": true, "result": {"latitude": 40.41, "longitude": -3.70, "accuracy_m": 35.0, "timestamp": "2026-09-18T20:00:00Z", "precision": "approximate"}}
```
```json
{"type": "tool.result", "id": "tool_001", "success": false, "error": {"code": "user_rejected", "message": "El usuario canceló la acción"}}
```

Códigos de error: `unknown_tool`, `unsupported_version`, `tool_disabled`, `invalid_arguments`, `permission_denied`, `user_rejected`, `user_unavailable` (sin respuesta del usuario en 120 s o app en segundo plano), `unavailable`, `timeout` (30 s de ejecución), `failed`.

**Plazo**: entre la llegada de `tool.call` y el `tool.result`, el cliente puede esperar hasta 120 s la confirmación del usuario, más hasta 30 s de ejecución. El `timeout` del servidor MCP en Hermes debe ser ≥ 160 s.

## 6. Herramientas v1

| Herramienta | Argumentos | Resultado | Riesgo | Por defecto |
|---|---|---|---|---|
| `device.location` | `accuracy?`: `high`\|`balanced`\|`low` | `latitude`, `longitude`, `accuracy_m`, `timestamp` (ISO-8601), `precision` | medio | Preguntar |
| `device.battery` | — | `level` (0-100), `charging`, `plugged` (`ac`\|`usb`\|`wireless`\|`none`\|`other`) | bajo | Permitir |
| `device.network` | — | `connected`, `transport`, `vpn`, `metered`, `internet` | bajo | Permitir |
| `app.open` | `package?` o `name?` | `opened`, `package`, `label` | medio | Preguntar |
| `maps.open` | `query` **o** `destination` + `mode?` (`driving`\|`walking`\|`bicycling`\|`transit`) | `opened` | medio | Preguntar |
| `camera.capture` | `mode`: `photo`\|`video`; `lens?`: `back`\|`front`; `countdown_seconds?` (0-5); `max_seconds?` (1-20, solo vídeo) | `kind`, `uri`, `mime`, `size_bytes`, `width`, `height`, `duration_ms?` | alto | Preguntar |
| `audio.record` | `action`: `start`\|`stop`\|`status`; `max_seconds?` (1-600, solo `start`) | `recording`, `uri?`, `duration_ms?`, `size_bytes?`, `mime?` | alto | Preguntar |
| `spotify.play` | `query`; `type?`: `track`\|`artist`\|`album`\|`playlist`; `artist?` | `opened`, `playback` (`requested`), `mode` (`play_from_search`\|`search`) | medio | Preguntar |
| `spotify.search` | `query` | `opened` | bajo | Preguntar |
| `screen.read` | — | `package`, `app` (nombre visible), `nodes[]` (`id`, `text`, `role`, `clickable`, `editable`, `scrollable?`; máx. 150), `truncated` | alto | Preguntar |
| `screen.act` | `action`: `click`\|`long_click`\|`type`\|`scroll`\|`back`\|`home`; `target?` (id de nodo de `screen.read` o texto visible); `text?` (solo `type`); `direction?`: `up`\|`down` (solo `scroll`) | `performed` | alto | Preguntar |

- La ubicación es aproximada por defecto: solo es precisa si el usuario lo permite en Ajustes, el agente no pide `low` y Android concede el permiso de ubicación precisa.
- `app.open` solo lanza apps con actividad de lanzador, nunca Intents arbitrarios.
- Todas las herramientas tienen `version` `"1"`. El usuario puede fijar por aplicación Permitir, Preguntar o Bloquear; si bloquea la app, cualquier llamada devuelve `permission_denied` («El usuario ha bloqueado esta aplicación»).
- `camera.capture`, `audio.record` (`start`) y `spotify.*` exigen la app del agente en primer plano; si no, devuelven `user_unavailable`. `screen.*` no: actúan sobre la app que esté en primer plano. Ninguna pasa de 30 s de ejecución (por eso el vídeo llega a 20 s).
- Con la app del agente en segundo plano, las confirmaciones (política Preguntar) se muestran como notificación con Permitir/Cancelar, así que el agente puede operar otras apps con confirmación.
- `camera.capture` guarda la foto o el vídeo en la galería; el agente solo recibe metadatos, nunca la imagen.
- `audio.record` graba en un servicio en primer plano con notificación; `stop` devuelve el archivo.
- `spotify.play` no puede confirmar que suene la música: `playback` es siempre `requested`.
- `screen.read` y `screen.act` exigen que el usuario active «Permitir controlar otras apps» y el servicio de accesibilidad, y que la app en primer plano no sea la del agente; si no, devuelven `unavailable`. `screen.read` oculta los campos de contraseña. Para operar una app: `app.open` → `screen.read` → `screen.act`.
- En `screen.*`, la política por aplicación se aplica a la app en primer plano (`permission_denied` si está bloqueada). Si la app en pantalla cambia entre la confirmación y la acción, devuelve `failed` («La app en pantalla cambió; vuelve a leer la pantalla»).
- En `screen.act`, un `target` con id de nodo (`nN`) solo vale para la última `screen.read` de esa misma app; si no, `invalid_arguments`.

## 7. Requisitos para el gateway derivados

1. Enviar `session.state=ready` tras autenticar el WebSocket.
2. Hacer `ack` de cada `message.user` y `tool.result`, y descartar duplicados por `id`.
3. Mantener estable el `id` de cada `tool.call` si la reenvía.
4. Guardar temporalmente los mensajes del agente mientras el móvil esté desconectado y enviarlos al reconectar. El cliente cierra la conexión 60 s después de pasar a segundo plano, salvo que el agente haya actuado sobre otras apps en los últimos 2 min o haya una grabación en curso: entonces la mantiene.
5. Nunca enviar al modelo la credencial del dispositivo.

## 8. Extensiones compatibles (2026-09-30): proceso interno, contexto y compactación

Mensajes nuevos dentro de la versión `1`. Un cliente que no los conozca los ignora (§3), así que no cambia `protocol`.

### `agent.trace` (servidor → cliente)
```json
{"type": "agent.trace", "id": "tr_a1b2c3d4_2", "session_id": "session_001", "message_id": "a_001",
 "kind": "tool", "title": "terminal", "text": "{\"command\": \"ls\"}", "state": "running", "append": false}
```
Un paso del intercambio entre Hermes y el modelo, para mostrarlo en una subconversación plegable junto a la respuesta `message_id` (puede no haber respuesta con ese id si el intento falló y se repitió).
- `kind`: `thinking` (lo que el modelo escribe antes de pedir herramientas), `tool` (una llamada a herramienta), `commentary` (texto intermedio del modelo) o `status` (aviso del gateway: reintento por límite de uso, cambio de modelo, compactación).
- Los mensajes con el mismo `id` son el **mismo paso**: con `append: true`, `text` se añade al texto anterior; con `append: false`, cada campo presente sustituye al anterior y los ausentes se conservan.
- Un paso `tool` se abre con `title` (herramienta; `tool_call→<real>` si pasa por la carga bajo demanda de Hermes), `text` (argumentos JSON) y `state: running`; después llegan `state` (`done` o `failed`) y, al terminar el turno, `result` (extracto) y `result_chars` (tamaño completo del resultado, que es lo que se queda en el contexto).
- Los textos se recortan a `GATEWAY_TRACE_MAX_CHARS` (2000 por defecto) con el sufijo `… (+N car.)`. `GATEWAY_TRACE=0` desactiva el envío.

### `session.context` (servidor → cliente)
```json
{"type": "session.context", "session_id": "session_001", "tokens": 18500, "threshold": 50000,
 "compacted": false, "turn": {"api_calls": 3, "output_tokens": 420, "cost_usd": 0.004, "duration_s": 12.3, "tool_calls": 2}}
```
Tamaño aproximado del contexto: `tokens` es el prompt medio por llamada al modelo del último turno (entrada + caché) y `threshold` el umbral al que Hermes compacta solo (`GATEWAY_CONTEXT_THRESHOLD`, igual que `compression.threshold_tokens` de Hermes). Se envía antes del `idle` de cada turno y al conectar si se conoce. `tokens` puede ser `null` (sin datos, o justo después de compactar). `compacted: true` indica que la conversación se compactó (por Hermes durante el turno o a petición del usuario).

### `session.compact` (cliente → servidor)
```json
{"type": "session.compact", "id": "cmp_…"}
```
Pide compactar ya. El servidor hace `ack` (duplicados por `id` como en §7.2), pasa a `busy`, pide al modelo un resumen de la conversación, continúa en una sesión nueva de Hermes (el `session_id` del cliente **no cambia**) y antepone el resumen al siguiente `message.user`. Informa con `agent.trace` de tipo `status` y `session.context` con `compacted: true`, y termina con `idle`. Si no se puede resumir, envía `error` con `code: compact_failed` y la conversación sigue igual.

## 9. Avisos con la app cerrada (canal del Gateway, desde 2026-10-01)

El propio Gateway entrega los avisos; ya no hay intermediarios (antes, un ntfy propio con WebPush). La app (≥ 0.14.0) los escucha en un servicio en primer plano por WebSocket con la misma credencial que el chat (doc 39 §1). Van por TLS directamente del Gateway a la app.

### `PUT /api/v1/push` / `DELETE /api/v1/push` (REST, credencial del dispositivo)
`PUT` con `{"channel": "gateway"}` activa los avisos del dispositivo → `{"enabled": true, "channel": "gateway"}`; `DELETE` los desactiva y borra sus pendientes. `GET /api/v1/push/config` → `{"channel": "gateway", "stream": "/api/v1/notifications/stream"}`.

### `GET /api/v1/notifications/stream?since=<id>` (WebSocket, credencial del dispositivo)
Al conectar llegan los avisos pendientes con id mayor que `since` (el Gateway guarda 24 h, hasta 200 por dispositivo) y después los nuevos en directo. Cada 25 s, `{"type": "ping"}`. Credencial no válida → cierre 4401 (con un móvil emparejado, la app renueva el token una vez).
```json
{"type": "notification", "id": 42, "kind": "reply", "v": 1, "text": "…", "session_id": "session_001", "ts": 1790770000}
{"type": "notification", "id": 43, "kind": "notify", "v": 1, "title": "Copias", "text": "La copia de hoy terminó bien", "ts": 1790770000}
```
La app guarda el último `id` recibido y lo manda como `since` al reconectar.

- `reply`: un turno terminó con el móvil desconectado (texto recortado a `push_max_bytes`, 3000 por defecto). Con la app en primer plano no se muestra (ya está en el chat).
- `notify`: aviso del agente con la herramienta MCP `notify(message, title?)` de `device-mcp` (`POST /internal/v1/notify`): al móvil con un turno en curso o, si no hay ninguno (p. ej. una tarea programada), a todos los que tienen los avisos activados.
- `security`: vigilancia del Gateway (dispositivo emparejado, red nueva, IP bloqueada si está activado).

## 10. Permisos del agente (aprobaciones, desde 2026-10-01)

Hermes (modo de aprobaciones `smart`) pide permiso antes de ejecutar un comando delicado y espera `approvals.timeout` (300 s). El Gateway lo lleva a la app:

### `approval.request` (servidor → cliente)
```json
{"type": "approval.request", "id": "apr_…", "session_id": "…", "command": "rm -rf /workspace/tmp", "description": "borrado recursivo", "choices": ["once", "session", "always", "deny"], "expires_at": 1790770300}
```
`choices` son las opciones que admite Hermes para esa petición (a veces solo `once` y `deny`): `once` = esta vez, `session` = durante esta conversación, `always` = siempre, `deny` = denegar. Si el móvil no está conectado (o se desconecta con la petición pendiente), llega también un aviso push `kind: "approval"` con `approval_id` y `choices`.

### `approval.response` (cliente → servidor, con `ack`)
```json
{"type": "approval.response", "id": "msg_…", "approval_id": "apr_…", "choice": "once"}
```
O por REST (p. ej. desde los botones de la notificación): `POST /api/v1/approvals/{approval_id}` con `{"choice": "once"}` → `{"id", "choice"}`. Errores: `404 approval_not_found` (no es de este dispositivo o ya no está pendiente), `400 invalid_choice`, `409 approval_expired` (Hermes ya no la espera).

### `approval.resolved` (servidor → cliente)
```json
{"type": "approval.resolved", "id": "apr_…", "session_id": "…", "status": "approved", "choice": "session"}
```
`status`: `approved`, `denied` o `expired` (sin respuesta a tiempo o el turno terminó). La app retira la petición.

## 11. Ficheros entre el móvil y el agente (desde 2026-10-05)

El Gateway guarda los ficheros; las rutas internas nunca llegan al móvil (solo `id`, `name`, `mime`, `size`).

### Subida: `POST /api/v1/sessions/{id}/files`
Cuerpo binario (no multipart), `Content-Type` del fichero y nombre en `X-File-Name` (URL-codificado). Respuesta `{"id": "f_…", "name", "mime", "size"}`. Límite `upload_max_mb` (/admin, 25 MB por defecto; más grande → `413`). Errores: `404 session_not_found`, `400 empty_file`, `503 files_unavailable` (servidor sin carpeta de ficheros). El fichero queda en el volumen `gateway_files`, que el sandbox de los agentes ve **solo lectura** en `/movil/<sesión>/<nombre>`; al adjuntarlo en `message.user` el Gateway añade al mensaje la ruta, el tipo y el tamaño para el agente.

### Descarga: `GET /api/v1/files/{id}`
Credencial del dispositivo; solo ficheros de sus sesiones (subidos o compartidos). `404 file_not_found` si no existe o ya no está. La app lo guarda en «Descargas/AgenteIA» y ofrece «Abrir».

### `file.shared` (servidor → cliente)
```json
{"type": "file.shared", "id": "f_…", "session_id": "…", "file": {"id": "f_…", "name": "tabla.csv", "mime": "text/csv", "size": 812}, "title": "Resultados"}
```
El agente llama a la herramienta MCP `share_file(path, title?)` de `device-mcp` con la ruta de un fichero de su `/workspace` (o de `/movil`); el Gateway (`POST /internal/v1/share-file`) comprueba que la ruta real no sale de esas carpetas (ni `..` ni enlaces), que es un fichero y que no pasa de `share_max_mb` (100 MB), lo registra y lo envía a la sesión con turno en curso (o la conectada más reciente), por el buzón si el móvil no está. `title` es opcional. La app lo muestra como tarjeta con «Descargar». Repetido tras reconectar, se muestra una vez.

