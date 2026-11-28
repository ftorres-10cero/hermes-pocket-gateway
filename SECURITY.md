# Seguridad / Security

[Español](#modelo-de-amenaza) · [English](#english)

## Modelo de amenaza

El gateway da a un agente de IA acceso a tu móvil y, si lo configuras, a tu servidor. Trátalo como un panel de administración:

1. **No lo publiques directamente en Internet.** Úsalo en la LAN y, para acceder desde fuera, por **VPN** (WireGuard, Tailscale…). Si aun así lo publicas, hazlo solo detrás de un proxy inverso con TLS que exponga **únicamente `/health` y `/api/v1/`**.
2. `/internal/*` (usado por `device-mcp`) nunca debe pasar por el proxy. El gateway lo rechaza si llega con cabeceras de proxy y exige `GATEWAY_INTERNAL_KEY`.
3. `/admin` solo responde desde `GATEWAY_ADMIN_NETWORKS` (por defecto, redes privadas). Contraseña con hash **scrypt con sal** (`python -m agentia_gateway.admin_hash`).
4. `GATEWAY_TRUSTED_PROXIES`: pon **solo la IP de tu proxy**, no redes enteras, para que nadie falsee `X-Forwarded-For`.
5. Cada móvil tiene su propia credencial (emparejamiento por QR con clave ECDSA del dispositivo); revocarla corta sus conexiones al momento.
6. Bloqueo temporal por IP tras credenciales erróneas, límite de peticiones, tamaño máximo de mensajes y cabeceras de seguridad (Ajustes › Seguridad en `/admin`).
7. El terminal del agente debe ir en el **sandbox** (`infra/sandbox`) con su cortafuegos (`sudo infra/sandbox/firewall.sh`), nunca en el contenedor de Hermes, donde están sus claves.
8. Contenedores con `read_only`, `cap_drop: [ALL]`, `no-new-privileges` y límites de memoria. Secretos solo en `.env` (no versionado).
9. La app decide qué herramientas puede usar el agente y pide confirmación; aun así, **revisa qué permites** y desactiva lo que no uses (control de pantalla, cámara, micrófono).

## Riesgos propios de los agentes

Un agente de IA puede ser manipulado por el contenido que lee (*prompt injection*): webs, correos, documentos. Las confirmaciones en el móvil son la última barrera: no apruebes acciones que no hayas pedido.

## Informar de una vulnerabilidad

No abras un issue público. Usa **GitHub › Security › Report a vulnerability** (aviso privado) en este repositorio o escribe mediante el [formulario de contacto de 10.Cero](https://10cero.es/es/contacto/). Responderemos lo antes posible.

---

## English

### Threat model

The gateway gives an AI agent access to your phone and, if you configure it, to your server. Treat it like an admin panel:

1. **Don't publish it directly on the Internet.** Use it on your LAN and, to reach it from outside, over a **VPN** (WireGuard, Tailscale…). If you publish it anyway, do so only behind a TLS reverse proxy exposing **only `/health` and `/api/v1/`**.
2. `/internal/*` (used by `device-mcp`) must never go through the proxy. The gateway rejects it if it arrives with proxy headers and requires `GATEWAY_INTERNAL_KEY`.
3. `/admin` only answers from `GATEWAY_ADMIN_NETWORKS` (private networks by default). Password stored as a **salted scrypt hash** (`python -m agentia_gateway.admin_hash`).
4. `GATEWAY_TRUSTED_PROXIES`: set **only your proxy's IP**, not whole networks, so nobody can spoof `X-Forwarded-For`.
5. Each phone has its own credential (QR pairing with the device's ECDSA key); revoking it cuts its connections immediately.
6. Temporary per-IP block after invalid credentials, request rate limit, maximum message size and security headers (Settings › Security in `/admin`).
7. The agent's terminal must run in the **sandbox** (`infra/sandbox`) with its firewall (`sudo infra/sandbox/firewall.sh`), never in the Hermes container, where its keys live.
8. Containers run `read_only`, with `cap_drop: [ALL]`, `no-new-privileges` and memory limits. Secrets only in `.env` (never committed).
9. The app decides which tools the agent may use and asks for confirmation; even so, **review what you allow** and disable what you don't use (screen control, camera, microphone).

### Agent-specific risks

An AI agent can be manipulated by the content it reads (*prompt injection*): web pages, emails, documents. Confirmations on the phone are the last line of defence: don't approve actions you didn't ask for.

### Reporting a vulnerability

Don't open a public issue. Use **GitHub › Security › Report a vulnerability** (private advisory) in this repository, or write through the [10.Cero contact form](https://10cero.es/en/contact/). We'll answer as soon as possible.
