# Hermes Agent integration: step by step

[Español](INTEGRACION-HERMES.md) · **English**

How to connect **Hermes Agent** (on your server), **hermes-pocket-gateway** (this repository) and the **[hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android)** app.

> The story and motivation behind the project (Spanish): [article on ftorres.es](https://www.ftorres.es/ia/hermes-agent-app-android-servidor-local/). Built by [10.Cero](https://10cero.es/en/custom-web-applications/).

```
┌──────────── server (Docker) ───────────────────────────────┐
│  hermes ◄──REST/SSE── gateway ◄──WS/HTTPS── TLS proxy ◄────┼── Android app
│    │  ▲                 ▲                                  │   (LAN or VPN)
│    │  └─────MCP──── device-mcp                             │
│    └──SSH──► agentia-sandbox (isolated terminal)           │
└────────────────────────────────────────────────────────────┘
```

## Requirements

- Linux with Docker and Docker Compose.
- A reverse proxy with TLS (Nginx Proxy Manager, Caddy, Traefik…) and a DNS name that resolves on your LAN or VPN.
- An API key for at least one model provider configured in Hermes (or a local model).
- An Android 8.0 (API 26) or newer phone.

## 1. Shared network

```bash
docker network create hermes_net
```

Hermes, the gateway, `device-mcp` and the reverse proxy must all join it (the proxy as an `external` network in its own compose file, so it doesn't lose it when recreated).

## 2. Hermes Agent with its API enabled

Minimal `docker-compose.yml` for Hermes (adjust the data path and UID/GID with `id`):

```yaml
services:
  hermes:
    image: nousresearch/hermes-agent
    container_name: hermes
    restart: unless-stopped
    command: ["gateway", "run"]
    volumes:
      - ./hermes-data:/opt/data
    environment:
      HERMES_UID: "1000"
      HERMES_GID: "1000"
      API_SERVER_ENABLED: "true"
      API_SERVER_KEY: ${API_SERVER_KEY}     # openssl rand -hex 32
    networks: [hermes_net]
networks:
  hermes_net:
    external: true
```

Don't publish port 8642: only the gateway talks to Hermes, over the internal network. Configure your providers and models in Hermes as described in its [documentation](https://hermes-agent.nousresearch.com/docs).

## 3. Gateway and MCP server

```bash
git clone https://github.com/ftorres-10cero/hermes-pocket-gateway.git
cd hermes-pocket-gateway/infra
cp .env.example .env
chmod 600 .env
```

In `.env`, fill in at least:

| Variable | Value |
|---|---|
| `GATEWAY_HERMES_KEY` | The same `API_SERVER_KEY` as Hermes |
| `GATEWAY_INTERNAL_KEY` | A new secret (`openssl rand -hex 32`), shared with `device-mcp` |
| `GATEWAY_ADMIN_PASSWORD_HASH` | Output of `docker run --rm -it agente-ia/gateway:dev python -m agentia_gateway.admin_hash` (after the first build) |
| `GATEWAY_TRUSTED_PROXIES` | Your reverse proxy's IP on `hermes_net` |
| `GATEWAY_ADMIN_NETWORKS` | Your local network, e.g. `192.168.1.0/24` |

Start it:

```bash
docker compose -f agentia-server.compose.yml up -d --build gateway device-mcp
docker logs gateway        # «Uvicorn running on http://0.0.0.0:8080»
```

## 4. Phone tools in Hermes (MCP)

Add to `hermes-data/config.yaml`:

```yaml
mcp_servers:
  device:
    url: http://device-mcp:8000/mcp
    timeout: 170          # ≥ 160 s: leaves time for confirmation on the phone
```

Restart Hermes (`docker restart hermes`). The tools show up as `mcp__device__device_location`, `mcp__device__camera_capture`, and so on.

## 5. Reverse proxy with TLS

Create a host (e.g. `agent.mydomain.com`) pointing to `gateway:8080` with:

- a TLS certificate (Let's Encrypt; for a LAN-only name, use DNS-01 validation),
- **WebSocket** support enabled,
- **`/internal/` blocked** (in Nginx: `location /internal/ { return 404; }`),
- ideally, an access list restricted to your LAN/VPN.

Check: `curl https://agent.mydomain.com/health` → `{"status":"ok"}`.

## 6. Access from outside your home: VPN

Don't open the gateway to the Internet. Install WireGuard or Tailscale on the server and the phone and use the same DNS name over the VPN. That way you have your agents anywhere without exposing anything.

## 7. Pair the phone

1. Install the app (build [hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android) or use its release).
2. On your computer open `https://agent.mydomain.com/admin` (from the LAN) › **Pair phone (QR)** and scan the code with the app. The phone generates its own key in the Keystore; the QR code expires after 10 minutes and works only once.
3. Pick a model and type «how much battery do I have?»: the app will ask for confirmation and the agent will answer with the phone's reading.

## 8. Isolated terminal (recommended)

So the agent runs commands without touching the Hermes container (where its keys live):

```bash
cd infra
sandbox/setup.sh                                   # Hermes SSH key → .env
docker compose -f agentia-server.compose.yml up -d --build agentia-sandbox
```

Add `agentia_sandbox` to the `hermes` service's networks (as `external`), run `sandbox/setup.sh --configure-hermes`, restart Hermes and apply the firewall: `sudo sandbox/firewall.sh` (install `sandbox/agentia-sandbox-firewall.service` so it persists).

## 9. Approvals for your own scripts

Any process on `hermes_net` holding `GATEWAY_INTERNAL_KEY` can ask for permission on the phone before something sensitive (`POST /internal/v1/approvals`, see `backend/agentia_gateway/app.py`). The script waits for the user's answer and only continues if they approve.

## Troubleshooting

| Symptom | Cause |
|---|---|
| The app gets a 502 | The proxy isn't on `hermes_net` (or lost it when recreated) |
| 401 when connecting | Revoked token, or `GATEWAY_HERMES_KEY` differs from `API_SERVER_KEY` |
| The agent doesn't see the tools | `mcp_servers.device` missing from `config.yaml`, or Hermes wasn't restarted |
| `/admin` returns 404 | You're connecting from outside `GATEWAY_ADMIN_NETWORKS`, or the hash is missing |
| «tool_disabled» tool | Disabled in the app (Settings › Tools) |

---

Want something like this for your company? [10.Cero](https://10cero.es/en/custom-web-applications/) · [Contact](https://10cero.es/en/contact/)
