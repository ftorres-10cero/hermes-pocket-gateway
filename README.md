# Hermes Pocket · Gateway

**Hermes Pocket** lleva tu agente al bolsillo. **Gateway y servidor MCP para hablar con tu [Hermes Agent](https://github.com/NousResearch/hermes-agent) local desde el móvil.**
Software libre (Apache-2.0) desarrollado por [10.Cero](https://10cero.es/es/).

Es la parte servidor de un proyecto de dos piezas:

| Repositorio | Qué es |
|---|---|
| **hermes-pocket-gateway** (este) | Gateway (FastAPI) + servidor MCP con las herramientas del móvil + sandbox para el terminal del agente |
| [hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android) | App Android (Kotlin + Jetpack Compose): chat, voz, herramientas del dispositivo y aprobaciones |

📖 **Artículo con la historia del proyecto:** [Hermes Agent en el bolsillo: app Android conectada a nuestro servidor local](https://www.ftorres.es/ia/hermes-agent-app-android-servidor-local/)

```
App Android ──WebSocket/HTTPS──> gateway ──REST/SSE──> Hermes Agent
                                    ▲                       │
                                    └──── device-mcp <──MCP─┘
```

## Qué hace

- **Chat en streaming** entre la app y Hermes con un protocolo propio versionado ([docs/39-Protocolo-Cliente-v1.md](docs/39-Protocolo-Cliente-v1.md)): `ack`, reenvío idempotente tras reconexión, códigos de cierre claros.
- **Herramientas del móvil para el agente** vía MCP (`device-mcp`): ubicación, batería, red, abrir apps y mapas, cámara, audio, Spotify y lectura/control de pantalla. El móvil decide y pide confirmación.
- **Aprobaciones externas**: cualquier script del servidor puede pedir permiso al usuario en el móvil antes de una acción delicada.
- **Varios agentes** (profiles de Hermes) con icono propio, **selección de modelo** por conversación y salto automático a otro modelo si uno falla o se queda sin saldo.
- **Página `/admin`** (ES/EN/FR): dispositivos y emparejamiento por QR, modelos, saldo, consumo, seguridad y variables de entorno.
- **Sandbox** para el terminal del agente: sin privilegios, solo lectura, límites y cortafuegos que le cierra la LAN.

## Puesta en marcha

Guía completa paso a paso: **[docs/INTEGRACION-HERMES.md](docs/INTEGRACION-HERMES.md)**.

Resumen:

```bash
docker network create hermes_net            # red compartida con Hermes
cd infra && cp .env.example .env            # rellenar GATEWAY_HERMES_KEY, GATEWAY_INTERNAL_KEY, hash de /admin
docker compose -f agentia-server.compose.yml up -d --build gateway device-mcp
```

## Seguridad

Diseñado para **LAN o VPN**. Lee [SECURITY.md](SECURITY.md) antes de exponer nada a Internet.

## Desarrollo

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest          # Hermes simulado, sin red
```

Detalles del gateway y todas sus variables: [backend/README.md](backend/README.md). Servidor MCP: [mcp-tools/README.md](mcp-tools/README.md). Especificación: [docs/](docs/).

## Créditos: Hermes Agent

Este proyecto se apoya en **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**, el agente de IA de código abierto (licencia MIT) de **[Nous Research](https://nousresearch.com)**: memoria persistente, habilidades (*skills*), varios perfiles, programación de tareas y cliente MCP. Nuestro código no incluye ni modifica Hermes; se conecta a su API.

- Repositorio: [github.com/NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- Documentación: [hermes-agent.nousresearch.com/docs](https://hermes-agent.nousresearch.com/docs)
- Estándar abierto de habilidades: [agentskills.io](https://agentskills.io)
- Model Context Protocol: [modelcontextprotocol.io](https://modelcontextprotocol.io)
- Qué es Hermes Agent y cómo instalarlo (en español): [artículo en ftorres.es](https://www.ftorres.es/ia/hermes-agent-que-es-como-instalarlo-y-utilizarlo/)

Proyecto independiente: no está afiliado a Nous Research ni respaldado por ella.

## Licencia

[Apache License 2.0](LICENSE). © 2026 [10.Cero](https://10cero.es/es/).

## ¿Necesitas algo a medida?

En **10.Cero** desarrollamos [aplicaciones web a medida](https://10cero.es/es/aplicaciones-web-a-medida/), [apps móviles](https://10cero.es/es/app-movil-prestashop/) e [integraciones con asistentes de IA](https://10cero.es/es/desarrollo-prestashop/tienda-prestashop-asistentes-ia-bots/). [Contacta con nosotros](https://10cero.es/es/contacto/).

---

## English

**Hermes Pocket** puts your agent in your pocket. **Gateway and MCP server to talk to your local [Hermes Agent](https://github.com/NousResearch/hermes-agent) from your phone.** Free software (Apache-2.0) by [10.Cero](https://10cero.es/en/).

Server half of a two-part project; the Android client lives in [hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android). It provides streaming chat over a versioned WebSocket protocol, phone tools for the agent through MCP (location, camera, apps, screen…), human approvals on the phone for sensitive server actions, multiple agents and per-conversation model choice, an `/admin` page with QR device pairing, and a locked-down sandbox for the agent's terminal.

- Setup guide (Spanish, commands are universal): [docs/INTEGRACION-HERMES.md](docs/INTEGRACION-HERMES.md)
- Security notes: [SECURITY.md](SECURITY.md) — designed for LAN or VPN use.
- Project story (Spanish): [ftorres.es article](https://www.ftorres.es/ia/hermes-agent-app-android-servidor-local/)

Built on **[Hermes Agent](https://github.com/NousResearch/hermes-agent)** by [Nous Research](https://nousresearch.com) (MIT; [docs](https://hermes-agent.nousresearch.com/docs)). This code does not bundle or modify Hermes; it talks to its API. Independent project, not affiliated with or endorsed by Nous Research.

Need custom work? 10.Cero builds [custom web applications](https://10cero.es/en/custom-web-applications/), [mobile apps](https://10cero.es/en/prestashop-mobile-app/) and [AI assistant integrations](https://10cero.es/en/prestashop-development/prestashop-store-ai-assistants-bots/). [Get in touch](https://10cero.es/en/contact/).
