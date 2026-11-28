# Hermes Pocket · Gateway

[Español](README.md) · **English**

**Hermes Pocket** puts your agent in your pocket. **Gateway and MCP server to talk to your local [Hermes Agent](https://github.com/NousResearch/hermes-agent) from your phone.**
Free software (Apache-2.0) built by [10.Cero](https://10cero.es/en/custom-web-applications/).

This is the server half of a two-part project:

| Repository | What it is |
|---|---|
| **hermes-pocket-gateway** (this one) | Gateway (FastAPI) + MCP server exposing the phone's tools + sandbox for the agent's terminal |
| [hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android) | Android app (Kotlin + Jetpack Compose): chat, voice, device tools and approvals |

📖 **The story behind the project (Spanish):** [Hermes Agent desde el móvil](https://www.ftorres.es/ia/hermes-agent-app-android-servidor-local/)

```
Android app ──WebSocket/HTTPS──> gateway ──REST/SSE──> Hermes Agent
                                    ▲                       │
                                    └──── device-mcp <──MCP─┘
```

## What it does

- **Streaming chat** between the app and Hermes over a versioned protocol of its own ([docs/39-Protocolo-Cliente-v1.md](docs/39-Protocolo-Cliente-v1.md), Spanish): `ack`s, idempotent resend after reconnecting, explicit close codes.
- **Phone tools for the agent** through MCP (`device-mcp`): location, battery, network, opening apps and maps, camera, audio, Spotify, and reading/controlling the screen. The phone decides and asks for confirmation.
- **External approvals**: any script on the server can ask the user for permission on the phone before a sensitive action.
- **Multiple agents** (Hermes profiles) with their own icon, **per-conversation model choice** and automatic fallback to another model when one fails or runs out of credit.
- **`/admin` page** (EN/ES/FR): devices and QR pairing, models, credit, usage, security and environment variables.
- **Sandbox** for the agent's terminal: unprivileged, read-only, resource limits and a firewall that cuts it off from your LAN.

## Getting started

Full step-by-step guide: **[docs/HERMES-INTEGRATION.md](docs/HERMES-INTEGRATION.md)**.

In short:

```bash
docker network create hermes_net            # network shared with Hermes
cd infra && cp .env.example .env            # fill in GATEWAY_HERMES_KEY, GATEWAY_INTERNAL_KEY, /admin hash
docker compose -f agentia-server.compose.yml up -d --build gateway device-mcp
```

## Security

Designed for **LAN or VPN** use. Read [SECURITY.md](SECURITY.md) before exposing anything to the Internet.

## Development

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest          # simulated Hermes, no network
```

Gateway details and every variable: [backend/README.en.md](backend/README.en.md). MCP server: [mcp-tools/README.en.md](mcp-tools/README.en.md). Design specification (Spanish): [docs/](docs/README.en.md).

## Credits: Hermes Agent

This project builds on **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**, the open-source AI agent (MIT licence) by **[Nous Research](https://nousresearch.com)**: persistent memory, skills, multiple profiles, task scheduling and an MCP client. Our code does not bundle or modify Hermes; it talks to its API.

- Repository: [github.com/NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- Documentation: [hermes-agent.nousresearch.com/docs](https://hermes-agent.nousresearch.com/docs)
- Open skills standard: [agentskills.io](https://agentskills.io)
- Model Context Protocol: [modelcontextprotocol.io](https://modelcontextprotocol.io)

Independent project: not affiliated with or endorsed by Nous Research.

## Licence

[Apache License 2.0](LICENSE). © 2026 [10.Cero](https://10cero.es/en/custom-web-applications/).

## Need something custom?

At **10.Cero** we build [custom web applications](https://10cero.es/en/custom-web-applications/), [mobile apps](https://10cero.es/en/prestashop-mobile-app/) and [AI assistant integrations](https://10cero.es/en/prestashop-development/prestashop-store-ai-assistants-bots/), and we look after our clients' sites with our [maintenance service](https://10cero.es/en/prestashop-maintenance/). [Get in touch](https://10cero.es/en/contact/).
