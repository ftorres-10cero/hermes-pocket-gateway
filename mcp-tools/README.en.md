# mcp-tools

[Español](README.md) · **English**

Hermes Pocket's own HTTP MCP server exposing the phone's tools. Hermes consumes it as an MCP client; every call is forwarded to the gateway, which carries it to the phone (`tool.call` / `tool.result`).

Design docs (Spanish): `08`, `26`, `31`, `39` in `../docs/`.

## Status

Exposes `device.battery`, `device.location`, `device.network`, `app.open`, `maps.open`, `camera.capture`, `audio.record`, `spotify.play`, `spotify.search`, `screen.read` and `screen.act` (contract: doc 39 §6). It doesn't decide permissions: the phone authorises, and the gateway rejects (`tool_disabled`) anything the phone doesn't declare in `tools.catalog`.

- `server.py`: official `mcp` SDK (FastMCP), `streamable-http`, endpoint `/mcp`, port 8000.
- Forwards to `GATEWAY_URL` (`http://gateway:8080`) via `POST /internal/v1/tool-call` with `GATEWAY_INTERNAL_KEY` (secret shared with the gateway).
- Deployment: `../infra/agentia-server.compose.yml` (`hermes_net` network, no published port).
- In Hermes: `mcp_servers.device` with `url: http://device-mcp:8000/mcp` and `timeout: 170` (≥ 160 s, doc 39 §5).

Hermes exposes each tool as `mcp__device__<name>` with dots replaced by `_` (`device.battery` → `mcp__device__device_battery`); the gateway only receives the protocol names.

Pending: announce to Hermes only the tools in the phone's catalog (today all are announced and the gateway rejects inactive ones).
