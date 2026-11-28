# Integración con Hermes Agent: paso a paso

**Español** · [English](HERMES-INTEGRATION.md)

Cómo conectar **Hermes Agent** (en tu servidor), **hermes-pocket-gateway** (este repositorio) y la app **[hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android)**.

> Historia y motivación del proyecto: [artículo en ftorres.es](https://www.ftorres.es/ia/hermes-agent-app-android-servidor-local/). Desarrollado por [10.Cero](https://10cero.es/es/aplicaciones-web-a-medida/).

```
┌──────────── servidor (Docker) ─────────────────────────────┐
│  hermes ◄──REST/SSE── gateway ◄──WS/HTTPS── proxy TLS ◄────┼── App Android
│    │  ▲                 ▲                                  │   (LAN o VPN)
│    │  └─────MCP──── device-mcp                             │
│    └──SSH──► agentia-sandbox (terminal aislado)            │
└────────────────────────────────────────────────────────────┘
```

## Requisitos

- Linux con Docker y Docker Compose.
- Un proxy inverso con TLS (Nginx Proxy Manager, Caddy, Traefik…) y un nombre DNS que resuelva en tu LAN o VPN.
- Clave de API de al menos un proveedor de modelos configurado en Hermes (o un modelo local).
- Móvil Android 8.0 (API 26) o superior.

## 1. Red compartida

```bash
docker network create hermes_net
```

Hermes, el gateway, `device-mcp` y el proxy inverso deben estar en ella (el proxy, como red `external` en su propio compose, para que no la pierda al recrearse).

## 2. Hermes Agent con su API activada

Ejemplo mínimo de `docker-compose.yml` para Hermes (ajusta ruta de datos y UID/GID con `id`):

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

No publiques el puerto 8642: solo el gateway habla con Hermes, por la red interna. Configura en Hermes tus proveedores y modelos como indica su [documentación](https://hermes-agent.nousresearch.com/docs).

## 3. Gateway y servidor MCP

```bash
git clone https://github.com/ftorres-10cero/hermes-pocket-gateway.git
cd hermes-pocket-gateway/infra
cp .env.example .env
chmod 600 .env
```

Rellena en `.env` como mínimo:

| Variable | Valor |
|---|---|
| `GATEWAY_HERMES_KEY` | El mismo `API_SERVER_KEY` de Hermes |
| `GATEWAY_INTERNAL_KEY` | Secreto nuevo (`openssl rand -hex 32`), compartido con `device-mcp` |
| `GATEWAY_ADMIN_PASSWORD_HASH` | Salida de `docker run --rm -it agente-ia/gateway:dev python -m agentia_gateway.admin_hash` (tras el primer build) |
| `GATEWAY_TRUSTED_PROXIES` | IP de tu proxy inverso en `hermes_net` |
| `GATEWAY_ADMIN_NETWORKS` | Tu red local, p. ej. `192.168.1.0/24` |

Arranca:

```bash
docker compose -f agentia-server.compose.yml up -d --build gateway device-mcp
docker logs gateway        # «Uvicorn running on http://0.0.0.0:8080»
```

## 4. Herramientas del móvil en Hermes (MCP)

Añade a `hermes-data/config.yaml`:

```yaml
mcp_servers:
  device:
    url: http://device-mcp:8000/mcp
    timeout: 170          # ≥ 160 s: deja tiempo a la confirmación en el móvil
```

Reinicia Hermes (`docker restart hermes`). Las herramientas aparecen como `mcp__device__device_location`, `mcp__device__camera_capture`, etc.

## 5. Proxy inverso con TLS

Crea un host (p. ej. `agente.midominio.es`) que apunte a `gateway:8080` con:

- certificado TLS (Let's Encrypt; para un nombre solo de LAN, validación DNS-01),
- soporte de **WebSocket** activado,
- **bloqueo de `/internal/`** (en Nginx: `location /internal/ { return 404; }`),
- idealmente, lista de acceso limitada a tu LAN/VPN.

Comprueba: `curl https://agente.midominio.es/health` → `{"status":"ok"}`.

## 6. Acceso desde fuera de casa: VPN

No abras el gateway a Internet. Instala WireGuard o Tailscale en el servidor y en el móvil y usa el mismo nombre DNS por la VPN. Así tienes tus agentes en cualquier sitio sin exponer nada.

## 7. Emparejar el móvil

1. Instala la app (compila [hermes-pocket-android](https://github.com/ftorres-10cero/hermes-pocket-android) o usa su release).
2. En el ordenador abre `https://agente.midominio.es/admin` (desde la LAN) › **Emparejar móvil (QR)** y escanea el QR con la app. El móvil genera su propia clave en el Keystore; el código QR caduca a los 10 minutos y sirve una sola vez.
3. Elige modelo y escribe «¿cuánta batería tengo?»: la app pedirá confirmación y el agente responderá con el dato del móvil.

## 8. Terminal aislado (recomendado)

Para que el agente ejecute comandos sin tocar el contenedor de Hermes (donde están sus claves):

```bash
cd infra
sandbox/setup.sh                                   # clave SSH de Hermes → .env
docker compose -f agentia-server.compose.yml up -d --build agentia-sandbox
```

Añade `agentia_sandbox` a las redes del servicio `hermes` (como `external`), ejecuta `sandbox/setup.sh --configure-hermes`, reinicia Hermes y aplica el cortafuegos: `sudo sandbox/firewall.sh` (instala `sandbox/agentia-sandbox-firewall.service` para que persista).

## 9. Aprobaciones para tus propios scripts

Cualquier proceso en `hermes_net` con `GATEWAY_INTERNAL_KEY` puede pedir permiso en el móvil antes de algo delicado (`POST /internal/v1/approvals`, ver `backend/agentia_gateway/app.py`). El script espera la respuesta del usuario y solo continúa si la aprueba.

## Problemas frecuentes

| Síntoma | Causa |
|---|---|
| La app da 502 | El proxy no está en `hermes_net` (o la perdió al recrearse) |
| 401 al conectar | Token revocado o `GATEWAY_HERMES_KEY` distinto de `API_SERVER_KEY` |
| El agente no ve las herramientas | Falta `mcp_servers.device` en `config.yaml` o no se reinició Hermes |
| `/admin` da 404 | Entras desde una red fuera de `GATEWAY_ADMIN_NETWORKS` o falta el hash |
| Herramienta «tool_disabled» | Desactivada en la app (Ajustes › Herramientas) |

---

¿Quieres algo así para tu empresa? [10.Cero](https://10cero.es/es/aplicaciones-web-a-medida/) · [Contacto](https://10cero.es/es/contacto/)
