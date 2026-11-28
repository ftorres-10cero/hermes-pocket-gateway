# backend

**Español** · [English](README.en.md)

Gateway propio: único punto expuesto a Internet (TLS). Autenticación de dispositivos, sesiones, WebSocket con el móvil y cliente REST/SSE hacia Hermes.

Docs: `02`, `06`, `11`, `21`, `24`, `25`, `29`, `30`, `39` en `../docs/`.

## Estado

- **Chat de texto** de extremo a extremo según el protocolo cliente v1 (doc 39), verificado con Hermes real.
- **Puente de herramientas:** `POST /internal/v1/tool-call` (solo para `device-mcp`, cabecera `X-Internal-Key`) envía `tool.call` con id estable al móvil, espera el `tool.result`, lo reenvía tras reconexiones y rechaza lo que el móvil no declara. Sin contexto de sesión desde Hermes, elige el móvil por estado (turno en curso o conectado más reciente): **un solo usuario/móvil activo**.
- **Lista de modelos y saldo** (doc 39 §2): `catalog.py` construye la lista desde `GET /api/model/options` de Hermes (proveedores con credencial y gratuitos) y `credit.py` consulta el saldo de DeepSeek (`/user/balance`) y OpenRouter (`/api/v1/credits`) si el gateway tiene su clave.
- **Modelos que fallan**: si Hermes devuelve como respuesta un error del proveedor («HTTP 403: …», «API call failed after …»), ese texto no llega al móvil; el modelo queda fuera 24 h (401/403), 6 h (400/404) o 15 min, y el turno se repite con el siguiente que funcione (preferidos, gratuito equivalente, otro gratuito; máximo 3). Se guarda en `gateway.db` (tabla `settings`).
- **Dispositivos**: emparejamiento por QR de un solo uso (10 min) en `/admin`; el móvil registra su clave pública ECDSA y obtiene tokens de acceso cortos firmando un reto (`/api/v1/devices/pair`, `/api/v1/auth/challenge`, `/api/v1/auth/token`). Se pueden renombrar y eliminar (corta al momento sus conexiones con `4401`). Varios a la vez.
- **Página de administración** (`/admin`, `admin.py` + `admin.html`, en español, francés e inglés): dispositivos, estado, saldo, modelos con su disponibilidad, «Probar» (turno real en una sesión de Hermes que se borra), preferidos, ocultos y predeterminado. HTTP Basic con `GATEWAY_ADMIN_PASSWORD_HASH`; las peticiones que cambian algo exigen la cabecera `X-Admin: 1`. Pestañas: Estado, Ajustes (se aplican al momento), **Entorno** (variables del `.env` editables; se guardan en `gateway.db`, mandan sobre el `.env` y se aplican con «Reiniciar el Gateway»; los secretos solo se escriben o vacían, nunca se muestran; `envconfig.py`), **Seguridad** (IP bloqueadas y credenciales no válidas) y Consumo.
- **Filtro de red** (`netguard.py`, middleware ASGI): por Internet solo `/health` y `/api/v1/*`; `/admin` solo desde `GATEWAY_ADMIN_NETWORKS`; `/internal/*` solo sin proxy delante (red de Docker); el resto, 404. IP real desde `X-Forwarded-For` si quien conecta está en `GATEWAY_TRUSTED_PROXIES`. Bloqueo temporal por IP tras varias credenciales no válidas, límite de peticiones por minuto, tamaño máximo de cuerpo HTTP y de mensaje WebSocket (1009) y cabeceras de seguridad; umbrales en Ajustes › Seguridad. Las redes de administración no se bloquean nunca.
- **Recuperación** si un cambio de Entorno deja el Gateway inservible: `docker exec gateway python -m agentia_gateway.envconfig reset VARIABLE` (o `--all`) y reiniciar el contenedor. Un cambio no válido al arrancar se ignora (arranca solo con el `.env`).
- **Selección de modelo** (doc 39 §2): `GET /api/v1/models` con la lista permitida, `PUT /api/v1/sessions/{id}/model` y `model` en `POST /api/v1/sessions` y en `session.state=ready`. El modelo se guarda por sesión y se manda a Hermes en cada turno (`model` + `provider` en el chat de sesión); el modelo global de Hermes no cambia.
- 173 tests con Hermes simulado; ciclo completo verificado con un móvil simulado y Hermes real.

Se publica detrás de un proxy inverso con TLS que bloquea `/internal/`; recomendado solo en LAN o por VPN. Pendiente: voz procesada en el servidor.

Pila: Python 3.11+, FastAPI, uvicorn, httpx. Módulos (doc 21, en un solo paquete `agentia_gateway`): `app` (REST y WebSocket), `auth`, `sessions`, `protocol`, `hermes_adapter`, `storage`.

## Uso

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest                       # tests, Hermes simulado
.venv/bin/python -m agentia_gateway.auth         # token para la app + hash para el servidor
GATEWAY_HERMES_URL=http://hermes:8642 GATEWAY_HERMES_KEY=... GATEWAY_DEVICE_TOKEN_HASHES=<hash> \
  .venv/bin/uvicorn agentia_gateway.app:create_app --factory --port 8080
```

| Variable | Por defecto | Qué es |
|---|---|---|
| `GATEWAY_HERMES_URL` | `http://hermes:8642` | API de Hermes |
| `GATEWAY_HERMES_KEY` | vacío | `API_SERVER_KEY` de Hermes (secreto) |
| `GATEWAY_DEVICE_TOKEN_HASHES` | vacío | **Obsoleta.** Solo se lee una vez: la primera vez que arranca un gateway con gestión de tokens, sus hashes se importan a `gateway.db` («Importado de .env»). Desde entonces los tokens se crean, renombran y eliminan en `/admin` |
| `GATEWAY_HERMES_READ_TIMEOUT` | `190` | Segundos máximos de silencio de Hermes |
| `GATEWAY_INTERNAL_KEY` | vacío | Secreto compartido con `device-mcp`. Vacío = endpoint interno desactivado |
| `GATEWAY_TOOL_TIMEOUT` | `155` | Segundos máximos de espera de un `tool.result` (120 s de confirmación + 30 s de ejecución + margen) |
| `GATEWAY_OUTBOX_LIMIT` | `500` | Mensajes retenidos por sesión con el móvil desconectado |
| `GATEWAY_DB_PATH` | `/data/gateway.db` | SQLite con la propiedad y el modelo de cada sesión |
| `GATEWAY_MODEL_SOURCE` | `hermes` (`static` si se define `GATEWAY_MODELS`) | `hermes`: la lista permitida son los modelos de los proveedores con credencial en Hermes y los gratuitos (`/api/model/options`); `static`: solo `GATEWAY_MODELS` |
| `GATEWAY_MODELS` | DeepSeek V4 Flash y V4 Pro | JSON `[{"id", "name", "provider", "provider_name"?, "description"?, "capabilities"?}]`. Con origen `hermes` solo da nombre y descripción a esos modelos y es la lista de reserva si Hermes no responde; con `static`, la lista permitida. `id` y `provider` deben existir en Hermes |
| `GATEWAY_DEFAULT_MODEL` | `deepseek-v4-flash` | Modelo de las sesiones sin elección; debe estar en `GATEWAY_MODELS`. Si Hermes no lo ofrece se usa el actual de Hermes |
| `GATEWAY_PREFERRED_MODELS` | vacío | Ids separados por comas, en orden: a los que se pasa primero cuando un modelo no tiene saldo o falla. La página `/admin` lo sustituye |
| `GATEWAY_ADMIN_NETWORKS` | redes privadas | Redes (separadas por comas) desde las que responde `/admin` |
| `GATEWAY_TRUSTED_PROXIES` | redes privadas | Proxies de los que se acepta `X-Forwarded-For`. Mejor la IP del proxy inverso |
| `GATEWAY_ADMIN_PASSWORD_HASH` | vacío | Hash scrypt con sal de la contraseña de `/admin` (`scrypt$sal$hash`). Vacío = página desactivada. Generar: `python -m agentia_gateway.admin_hash` (pide la contraseña). Se acepta aún SHA-256 hex antiguo, pero conviene regenerarlo |
| `GATEWAY_EXCLUDED_PROVIDERS` | `moa` | Proveedores de Hermes que no se ofrecen, separados por comas |
| `GATEWAY_MODELS_TTL` | `300` | Segundos que se reutiliza la lista de Hermes |
| Claves de consumo | vacío | Solo para leer saldo o gasto (`credit.py`, `config.CREDIT_KEY_ENV`): `DEEPSEEK_API_KEY`, `OPENROUTER_MANAGEMENT_KEY` (o `OPENROUTER_API_KEY`, solo si la clave tiene límite), `OPENAI_ADMIN_KEY`, `ANTHROPIC_ADMIN_KEY`, `KIMI_API_KEY`, `KIMI_CN_API_KEY`, `NOVITA_API_KEY`, `XAI_MANAGEMENT_KEY` + `XAI_TEAM_ID`. OpenAI y Anthropic dan gasto: el saldo se estima con el apuntado en `/admin`. Se editan en `/admin` › Proveedores y valen al momento. De un proveedor sin saldo la app solo ofrece los gratuitos (`available`) |
| `GATEWAY_CREDIT_TTL` | `120` | Segundos que se reutiliza el saldo consultado |
| `GATEWAY_CREDIT_LOW` | `1.0` | Por debajo de este saldo (moneda del proveedor) se marca «saldo bajo» |

## Decisiones

- El id de sesión del cliente es el de la sesión de Hermes (`api_<epoch>_<hex>`); el gateway guarda a qué dispositivo pertenece (persiste a reinicios).
- Solo se traducen `assistant.delta` / `assistant.completed`. `tool.*`, `_thinking`, `tool_describe` y `run.completed` no salen hacia el móvil.
- Sesión desconocida o ajena → cierre WebSocket `4404`; protocolo no soportado → `4400` (ambos en el doc 39 §3, con el comportamiento esperado del cliente: `4404` crea sesión nueva, `4400` no reintenta).
- Nunca se envía la credencial del dispositivo a Hermes (doc 39 §7.5) y no se registra el contenido de los mensajes.
