# mcp-tools

**Español** · [English](README.en.md)

Servidor MCP HTTP propio con las herramientas del dispositivo. Hermes lo consume como cliente MCP; cada llamada se reenvía al gateway, que la lleva al móvil (`tool.call` / `tool.result`).

Docs: `08`, `26`, `31`, `39` en `../docs/`.

## Estado

Expone `device.battery`, `device.location`, `device.network`, `app.open`, `maps.open`, `camera.capture`, `audio.record`, `spotify.play`, `spotify.search`, `screen.read` y `screen.act` (contrato: doc 39 §6). No decide permisos: el móvil autoriza y el gateway rechaza (`tool_disabled`) las que el móvil no declara en `tools.catalog`.

- `server.py`: SDK oficial `mcp` (FastMCP), `streamable-http`, endpoint `/mcp`, puerto 8000.
- Reenvía a `GATEWAY_URL` (`http://gateway:8080`) por `POST /internal/v1/tool-call` con `GATEWAY_INTERNAL_KEY` (secreto compartido con el gateway).
- Despliegue: `../infra/agentia-server.compose.yml` (red `hermes_net`, sin puerto publicado).
- En Hermes: `mcp_servers.device` con `url: http://device-mcp:8000/mcp` y `timeout: 170` (≥ 160 s, doc 39 §5).

Hermes expone cada herramienta como `mcp__device__<nombre>` con los puntos sustituidos por `_` (`device.battery` → `mcp__device__device_battery`); el gateway solo recibe los nombres del protocolo.

Pendiente: anunciar a Hermes solo las herramientas del catálogo del móvil (hoy se anuncian todas y el gateway rechaza las inactivas).
