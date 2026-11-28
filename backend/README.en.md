# backend

[Español](README.md) · **English**

Hermes Pocket's own gateway: the only component exposed to the network (TLS). Device authentication, sessions, the WebSocket with the phone and the REST/SSE client to Hermes.

Design docs (Spanish): `02`, `06`, `11`, `21`, `24`, `25`, `29`, `30`, `39` in `../docs/`.

## Status

- **Text chat** end to end following client protocol v1 (doc 39), verified against a real Hermes.
- **Tool bridge:** `POST /internal/v1/tool-call` (only for `device-mcp`, `X-Internal-Key` header) sends a `tool.call` with a stable id to the phone, waits for the `tool.result`, resends it after reconnections and rejects anything the phone hasn't declared. With no session context from Hermes, it picks the phone by state (turn in progress, or most recently connected): **one active user/phone**.
- **Model list and credit** (doc 39 §2): `catalog.py` builds the list from Hermes's `GET /api/model/options` (providers with credentials, plus free ones) and `credit.py` checks the balance on DeepSeek (`/user/balance`) and OpenRouter (`/api/v1/credits`) when the gateway holds their key.
- **Failing models**: if Hermes returns a provider error as the reply («HTTP 403: …», «API call failed after …»), that text never reaches the phone; the model is benched for 24 h (401/403), 6 h (400/404) or 15 min, and the turn is retried with the next one that works (preferred, equivalent free model, another free one; at most 3). Stored in `gateway.db` (`settings` table).
- **Devices**: one-time QR pairing (10 min) from `/admin`; the phone registers its ECDSA public key and gets short-lived access tokens by signing a challenge (`/api/v1/devices/pair`, `/api/v1/auth/challenge`, `/api/v1/auth/token`). They can be renamed and deleted (deleting cuts their connections immediately with `4401`). Several at once.
- **Admin page** (`/admin`, `admin.py` + `admin.html`, in Spanish, French and English): devices, status, credit, models and their availability, «Test» (a real turn in a throwaway Hermes session), preferred, hidden and default models. HTTP Basic with `GATEWAY_ADMIN_PASSWORD_HASH`; requests that change anything require the `X-Admin: 1` header. Tabs: Status, Settings (applied immediately), **Environment** (editable `.env` variables, stored in `gateway.db`, overriding `.env`, applied with «Restart the Gateway»; secrets can only be written or cleared, never shown; `envconfig.py`), **Security** (blocked IPs and invalid credentials) and Usage.
- **Network filter** (`netguard.py`, ASGI middleware): from the Internet only `/health` and `/api/v1/*`; `/admin` only from `GATEWAY_ADMIN_NETWORKS`; `/internal/*` only without a proxy in front (Docker network); anything else, 404. Real IP from `X-Forwarded-For` when the peer is in `GATEWAY_TRUSTED_PROXIES`. Temporary per-IP block after repeated invalid credentials, per-minute request limit, maximum HTTP body and WebSocket message size (1009) and security headers; thresholds under Settings › Security. Admin networks are never blocked.
- **Recovery** if an Environment change breaks the Gateway: `docker exec gateway python -m agentia_gateway.envconfig reset VARIABLE` (or `--all`) and restart the container. An invalid value at startup is ignored (it starts with `.env` only).
- **Model selection** (doc 39 §2): `GET /api/v1/models` with the allowed list, `PUT /api/v1/sessions/{id}/model`, and `model` in `POST /api/v1/sessions` and in `session.state=ready`. The model is stored per session and sent to Hermes on every turn (`model` + `provider` in the session chat); Hermes's global model doesn't change.
- 173 tests with a simulated Hermes; full cycle verified with a simulated phone and a real Hermes.

Published behind a TLS reverse proxy that blocks `/internal/`; recommended on the LAN or over a VPN only. Pending: server-side voice processing.

Stack: Python 3.11+, FastAPI, uvicorn, httpx. Modules (doc 21, in a single `agentia_gateway` package): `app` (REST and WebSocket), `auth`, `sessions`, `protocol`, `hermes_adapter`, `storage`.

## Usage

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest                       # tests, simulated Hermes
GATEWAY_HERMES_URL=http://hermes:8642 GATEWAY_HERMES_KEY=... \
  .venv/bin/uvicorn agentia_gateway.app:create_app --factory --port 8080
```

| Variable | Default | What it is |
|---|---|---|
| `GATEWAY_HERMES_URL` | `http://hermes:8642` | Hermes API |
| `GATEWAY_HERMES_KEY` | empty | Hermes's `API_SERVER_KEY` (secret) |
| `GATEWAY_DEVICE_TOKEN_HASHES` | empty | **Deprecated.** Read once only: the first time a gateway with token management starts, these hashes are imported into `gateway.db`. Devices are managed in `/admin` from then on |
| `GATEWAY_HERMES_READ_TIMEOUT` | `190` | Maximum seconds of silence from Hermes |
| `GATEWAY_INTERNAL_KEY` | empty | Secret shared with `device-mcp`. Empty = internal endpoint disabled |
| `GATEWAY_TOOL_TIMEOUT` | `155` | Maximum seconds to wait for a `tool.result` (120 s confirmation + 30 s execution + margin) |
| `GATEWAY_OUTBOX_LIMIT` | `500` | Messages kept per session while the phone is offline |
| `GATEWAY_DB_PATH` | `/data/gateway.db` | SQLite with each session's owner and model |
| `GATEWAY_MODEL_SOURCE` | `hermes` (`static` if `GATEWAY_MODELS` is set) | `hermes`: the allowed list is the models from providers with credentials in Hermes plus free ones (`/api/model/options`); `static`: `GATEWAY_MODELS` only |
| `GATEWAY_MODELS` | DeepSeek V4 Flash and V4 Pro | JSON `[{"id", "name", "provider", "provider_name"?, "description"?, "capabilities"?}]`. With source `hermes` it only names and describes those models and is the fallback list if Hermes doesn't answer; with `static`, it is the allowed list. `id` and `provider` must exist in Hermes |
| `GATEWAY_DEFAULT_MODEL` | `deepseek-v4-flash` | Model for sessions without a choice; must be in `GATEWAY_MODELS`. If Hermes doesn't offer it, Hermes's current model is used |
| `GATEWAY_PREFERRED_MODELS` | empty | Comma-separated ids, in order: tried first when a model has no credit or fails. Overridden by the `/admin` page |
| `GATEWAY_ADMIN_NETWORKS` | private networks | Comma-separated networks `/admin` answers from |
| `GATEWAY_TRUSTED_PROXIES` | private networks | Proxies whose `X-Forwarded-For` is trusted. Best set to your reverse proxy's IP |
| `GATEWAY_ADMIN_PASSWORD_HASH` | empty | Salted scrypt hash of the `/admin` password (`scrypt$salt$hash`). Empty = page disabled. Generate with `python -m agentia_gateway.admin_hash` (prompts for the password). Legacy SHA-256 hex is still accepted, but regenerate it |
| `GATEWAY_EXCLUDED_PROVIDERS` | `moa` | Comma-separated Hermes providers not offered |
| `GATEWAY_MODELS_TTL` | `300` | Seconds the Hermes model list is cached |
| Usage keys | empty | Only to read balance or spend (`credit.py`, `config.CREDIT_KEY_ENV`): `DEEPSEEK_API_KEY`, `OPENROUTER_MANAGEMENT_KEY` (or `OPENROUTER_API_KEY`, only if the key has a limit), `OPENAI_ADMIN_KEY`, `ANTHROPIC_ADMIN_KEY`, `KIMI_API_KEY`, `KIMI_CN_API_KEY`, `NOVITA_API_KEY`, `XAI_MANAGEMENT_KEY` + `XAI_TEAM_ID`. OpenAI and Anthropic report spend: the balance is estimated from the amount entered in `/admin`. Edited in `/admin` › Providers, effective immediately. For a provider with no credit the app only offers free models (`available`) |
| `GATEWAY_CREDIT_TTL` | `120` | Seconds the checked balance is cached |
| `GATEWAY_CREDIT_LOW` | `1.0` | Below this balance (provider's currency) it is flagged «low credit» |

## Design decisions

- The client's session id is the Hermes session id (`api_<epoch>_<hex>`); the gateway records which device owns it (persists across restarts).
- Only `assistant.delta` / `assistant.completed` are translated. `tool.*`, `_thinking`, `tool_describe` and `run.completed` are not sent to the phone.
- Unknown or foreign session → WebSocket close `4404`; unsupported protocol → `4400` (both in doc 39 §3, with the expected client behaviour: `4404` creates a new session, `4400` doesn't retry).
- The device credential is never sent to Hermes (doc 39 §7.5) and message content is never logged.
