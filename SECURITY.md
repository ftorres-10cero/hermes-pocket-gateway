# Seguridad / Security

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

**English summary:** run it on your LAN or behind a VPN; if you must publish it, expose only `/health` and `/api/v1/` through a TLS reverse proxy; keep `/internal/*` private; restrict `/admin` networks and trusted proxies; run the agent's terminal in the provided sandbox. Report vulnerabilities privately via GitHub Security Advisories or the [10.Cero contact form](https://10cero.es/en/contact/).
