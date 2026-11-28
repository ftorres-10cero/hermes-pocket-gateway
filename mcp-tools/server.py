"""Servidor MCP HTTP de herramientas del dispositivo (doc 39 §6).

Cada herramienta reenvía la llamada al gateway (`/internal/v1/tool-call`), que la lleva al móvil
(`tool.call` / `tool.result`) y devuelve el resultado. Este servidor no decide nada sobre permisos:
el móvil sigue siendo quien autoriza y el gateway rechaza las herramientas que el móvil no declara
en su `tools.catalog` (`tool_disabled`).

Hermes ve estas herramientas como `mcp__device__<nombre>` con los puntos sustituidos por `_`; el
gateway solo recibe los nombres del protocolo (`device.battery`, ...).
"""

import os
from typing import Annotated, Literal

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://gateway:8080").rstrip("/")
INTERNAL_KEY = os.environ.get("GATEWAY_INTERNAL_KEY", "")
# Más que el plazo del gateway (155 s) para recibir siempre su respuesta, y menos que el `timeout` de Hermes (170 s).
CALL_TIMEOUT = float(os.environ.get("GATEWAY_CALL_TIMEOUT", "162"))

# Solo alcanzable por la red interna de Docker; la protección DNS-rebinding de la SDK rechazaría el
# `Host: device-mcp:8000` de Hermes, así que se limita a los hosts esperados.
ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("MCP_ALLOWED_HOSTS", "device-mcp:8000,localhost:8000").split(",")
    if h.strip()
]

mcp = FastMCP(
    "device",
    host=os.environ.get("MCP_HOST", "0.0.0.0"),
    port=int(os.environ.get("MCP_PORT", "8000")),
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=ALLOWED_HOSTS),
)


async def call_device(tool: str, arguments: dict) -> dict:
    """Pide al gateway que ejecute `tool` en el móvil. Los fallos suben como error de la herramienta."""
    if not INTERNAL_KEY:
        raise ToolError("unavailable: GATEWAY_INTERNAL_KEY no configurada")
    try:
        async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
            resp = await client.post(
                f"{GATEWAY_URL}/internal/v1/tool-call",
                headers={"X-Internal-Key": INTERNAL_KEY},
                json={"tool": tool, "arguments": arguments},
            )
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ToolError("unavailable: el gateway no responde") from exc
    if resp.status_code != 200:
        raise ToolError(f"{data.get('code', 'failed')}: {data.get('message', 'error del gateway')}")
    if data.get("success"):
        return data.get("result") or {}
    err = data.get("error") or {}
    raise ToolError(f"{err.get('code', 'failed')}: {err.get('message', 'La herramienta falló')}")


def _clean(**kwargs) -> dict:
    return {k: v for k, v in kwargs.items() if v is not None}


@mcp.tool(
    name="device.battery",
    description="Estado de la batería del móvil del usuario: level (0-100), charging y plugged (ac|usb|wireless|none|other).",
)
async def device_battery() -> dict:
    return await call_device("device.battery", {})


@mcp.tool(
    name="device.location",
    description=(
        "Ubicación actual del móvil: latitude, longitude, accuracy_m, timestamp y precision. "
        "Es aproximada por defecto; el usuario puede tener que confirmar. accuracy: high|balanced|low."
    ),
)
async def device_location(accuracy: Literal["high", "balanced", "low"] | None = None) -> dict:
    return await call_device("device.location", _clean(accuracy=accuracy))


@mcp.tool(
    name="device.network",
    description="Estado de la red del móvil: connected, transport, vpn, metered e internet.",
)
async def device_network() -> dict:
    return await call_device("device.network", {})


@mcp.tool(
    name="app.open",
    description="Abre una app instalada en el móvil, por package o por nombre. Puede requerir confirmación del usuario.",
)
async def app_open(package: str | None = None, name: str | None = None) -> dict:
    if not package and not name:
        raise ToolError("invalid_arguments: indica package o name")
    return await call_device("app.open", _clean(package=package, name=name))


@mcp.tool(
    name="maps.open",
    description=(
        "Abre Google Maps en el móvil con una búsqueda (query) o una ruta (destination y mode opcional: "
        "driving|walking|bicycling|transit). Indica query O destination. Puede requerir confirmación del usuario."
    ),
)
async def maps_open(
    query: str | None = None,
    destination: str | None = None,
    mode: Literal["driving", "walking", "bicycling", "transit"] | None = None,
) -> dict:
    if bool(query) == bool(destination):
        raise ToolError("invalid_arguments: indica query o destination, no ambos")
    return await call_device("maps.open", _clean(query=query, destination=destination, mode=mode))


# Avisos comunes de las herramientas de cámara, audio, Spotify y pantalla (doc 39 §6).
_FOREGROUND = (
    "Exige la app del agente en primer plano en el móvil (si no, user_unavailable). Si el usuario ha bloqueado "
    "esta app en el móvil devuelve permission_denied. Máximo 30 s de ejecución."
)
_SCREEN = (
    "Actúa sobre la app que esté en primer plano, que no puede ser la del agente. Requiere que el usuario "
    "active «Permitir controlar otras apps» y el servicio de accesibilidad (si no, unavailable). Si el usuario "
    "ha bloqueado la app en pantalla devuelve permission_denied; si la app en pantalla cambia antes de actuar, "
    "failed (vuelve a leer la pantalla). Las confirmaciones pueden llegar como notificación. Máximo 30 s de "
    "ejecución. Para operar una app: app.open, después screen.read, después screen.act."
)


@mcp.tool(
    name="camera.capture",
    description=(
        "Toma una foto o un vídeo con la cámara del móvil dentro de la app y lo guarda en la galería. "
        "No devuelve la imagen, solo metadatos: kind, uri, mime, size_bytes, width, height y duration_ms (vídeo). "
        "mode: photo|video; lens: back|front; countdown_seconds 0-5; max_seconds 1-20 (solo vídeo). "
        "Riesgo alto; el usuario suele tener que confirmar. " + _FOREGROUND
    ),
)
async def camera_capture(
    mode: Literal["photo", "video"],
    lens: Literal["back", "front"] | None = None,
    countdown_seconds: Annotated[int, Field(ge=0, le=5)] | None = None,
    max_seconds: Annotated[int, Field(ge=1, le=20)] | None = None,
) -> dict:
    if max_seconds is not None and mode != "video":
        raise ToolError("invalid_arguments: max_seconds solo vale con mode=video")
    return await call_device(
        "camera.capture",
        _clean(mode=mode, lens=lens, countdown_seconds=countdown_seconds, max_seconds=max_seconds),
    )


@mcp.tool(
    name="audio.record",
    description=(
        "Grabadora de voz del móvil (servicio en primer plano con notificación). action: start|stop|status; "
        "max_seconds 1-600 (solo start). Devuelve recording y, al parar, uri, duration_ms, size_bytes y mime. "
        "Riesgo alto; el usuario suele tener que confirmar. start exige la app del agente en primer plano "
        "(si no, user_unavailable). Si el usuario ha bloqueado esta app en el móvil devuelve permission_denied."
    ),
)
async def audio_record(
    action: Literal["start", "stop", "status"],
    max_seconds: Annotated[int, Field(ge=1, le=600)] | None = None,
) -> dict:
    if max_seconds is not None and action != "start":
        raise ToolError("invalid_arguments: max_seconds solo vale con action=start")
    return await call_device("audio.record", _clean(action=action, max_seconds=max_seconds))


@mcp.tool(
    name="spotify.play",
    description=(
        "Abre Spotify en el móvil y pide reproducir query (type opcional: track|artist|album|playlist; artist "
        "opcional para afinar). Devuelve opened, playback=requested (Spotify no confirma que empiece a sonar) y "
        "mode: play_from_search|search. "
        "Puede requerir confirmación del usuario. " + _FOREGROUND
    ),
)
async def spotify_play(
    query: str,
    type: Literal["track", "artist", "album", "playlist"] | None = None,
    artist: str | None = None,
) -> dict:
    return await call_device("spotify.play", _clean(query=query, type=type, artist=artist))


@mcp.tool(
    name="spotify.search",
    description=(
        "Abre Spotify en el móvil mostrando la búsqueda de query. Devuelve opened. "
        "Puede requerir confirmación del usuario. " + _FOREGROUND
    ),
)
async def spotify_search(query: str) -> dict:
    return await call_device("spotify.search", {"query": query})


@mcp.tool(
    name="screen.read",
    description=(
        "Lee la pantalla de la app que está en primer plano en el móvil. Devuelve package, app (nombre visible), "
        "nodes (id, text, role, clickable, editable, scrollable; máximo 150, contraseñas ocultas) y truncated. "
        "Riesgo alto; el usuario suele tener que confirmar. " + _SCREEN
    ),
)
async def screen_read() -> dict:
    return await call_device("screen.read", {})


@mcp.tool(
    name="screen.act",
    description=(
        "Actúa sobre la pantalla actual del móvil. action: click|long_click|type|scroll|back|home; target: id de "
        "nodo (nN) de la última screen.read de esa misma app, o texto visible; text solo con type; direction "
        "(up|down) solo con scroll. Devuelve performed. Riesgo alto; el usuario suele tener que confirmar. " + _SCREEN
    ),
)
async def screen_act(
    action: Literal["click", "long_click", "type", "scroll", "back", "home"],
    target: str | None = None,
    text: str | None = None,
    direction: Literal["up", "down"] | None = None,
) -> dict:
    if text is not None and action != "type":
        raise ToolError("invalid_arguments: text solo vale con action=type")
    if direction is not None and action != "scroll":
        raise ToolError("invalid_arguments: direction solo vale con action=scroll")
    return await call_device("screen.act", _clean(action=action, target=target, text=text, direction=direction))


def _agent(ctx: Context | None) -> str | None:
    """Profile de Hermes que llama: cabecera `X-Agent` de su `mcp_servers.device` (la pone cada crear.sh), para
    que el aviso diga en el móvil qué agente lo genera."""
    try:
        request = ctx.request_context.request if ctx is not None else None
        value = request.headers.get("x-agent") if request is not None else None
    except (AttributeError, LookupError, ValueError):
        return None
    return value.strip()[:64] if value and value.strip() else None


@mcp.tool(
    name="notify",
    description=(
        "Envía un aviso push al móvil del usuario, que le llega aunque la app esté cerrada. Úsalo cuando el "
        "usuario pida que le avises de algo, para recordatorios, para el resultado de una tarea programada o para "
        "una alerta importante. No lo uses para contestar en una conversación abierta: la respuesta ya le llega. "
        "Devuelve sent (número de móviles avisados)."
    ),
)
async def notify(
    message: Annotated[str, Field(min_length=1, max_length=2000, description="Texto del aviso, breve y claro")],
    title: Annotated[str | None, Field(max_length=120, description="Título corto (opcional)")] = None,
    ctx: Context | None = None,
) -> dict:
    if not INTERNAL_KEY:
        raise ToolError("unavailable: GATEWAY_INTERNAL_KEY no configurada")
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{GATEWAY_URL}/internal/v1/notify",
                headers={"X-Internal-Key": INTERNAL_KEY},
                json=_clean(message=message, title=title, agent=_agent(ctx)),
            )
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ToolError("unavailable: el gateway no responde") from exc
    if resp.status_code != 200:
        raise ToolError(f"{data.get('code', 'failed')}: {data.get('message', 'error del gateway')}")
    if not data.get("sent"):
        raise ToolError(f"unavailable: {data.get('error', 'no se pudo avisar')}")
    return {"sent": data["sent"]}


@mcp.tool(
    name="share_file",
    description=(
        "Envía un fichero al móvil del usuario, que lo verá en la conversación con un botón para descargarlo. "
        "Úsalo cuando el usuario pida un documento, una imagen, una hoja de cálculo, un informe o cualquier "
        "fichero que hayas generado: guárdalo antes en /workspace (en el terminal) y pasa su ruta absoluta. "
        "También vale para devolver un fichero que el usuario subió (rutas /movil/...). Devuelve shared, id, name y size."
    ),
)
async def share_file(
    path: Annotated[str, Field(min_length=2, max_length=1000, description="Ruta absoluta del fichero, p. ej. /workspace/informe.pdf")],
    title: Annotated[str | None, Field(max_length=200, description="Texto corto que acompaña al fichero (opcional)")] = None,
) -> dict:
    if not INTERNAL_KEY:
        raise ToolError("unavailable: GATEWAY_INTERNAL_KEY no configurada")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{GATEWAY_URL}/internal/v1/share-file",
                headers={"X-Internal-Key": INTERNAL_KEY},
                json=_clean(path=path, title=title),
            )
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ToolError("unavailable: el gateway no responde") from exc
    if resp.status_code != 200:
        raise ToolError(f"{data.get('code', 'failed')}: {data.get('message', 'error del gateway')}")
    if not data.get("shared"):
        raise ToolError(f"failed: {data.get('error', 'no se pudo compartir el fichero')}")
    return {"shared": True, "id": data["id"], "name": data["name"], "size": data["size"]}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
