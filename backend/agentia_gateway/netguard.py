"""Filtro de red del Gateway (refuerzo para publicarlo en Internet, 2026-10-01).

Middleware ASGI (HTTP y WebSocket) que decide antes que las rutas:

- **IP del cliente:** si quien conecta es un proxy de confianza (`GATEWAY_TRUSTED_PROXIES`), se toma
  de `X-Forwarded-For` (de derecha a izquierda, saltando proxies de confianza); si no, la del socket.
- **Qué se publica:** `/health` y `/api/v1/*` para todos; `/admin` solo desde `GATEWAY_ADMIN_NETWORKS`
  (por defecto, redes privadas); `/internal/*` solo sin pasar por un proxy (red interna de Docker). El
  resto, 404. Lo prohibido responde 404, como si no existiera.
- **Bloqueo por IP:** tras `auth_fail_limit` credenciales inválidas en `auth_fail_window` s, la IP queda
  bloqueada `auth_block_s` s (429). Límite de peticiones por minuto. Las redes de administración no se
  bloquean nunca (para no dejar fuera al propio administrador), pero sus fallos se registran.
- **Tamaños:** cuerpo HTTP máximo y mensaje WebSocket máximo (se cierra con 1009).
- **Cabeceras de seguridad** en todas las respuestas HTTP.

Los umbrales son ajustes de `/admin` (`RuntimeConfig`, grupo «Seguridad»); las redes, del entorno.
"""

import ipaddress
import re
import logging
import time
from collections import deque
from typing import Callable

log = logging.getLogger("gateway.netguard")

PRIVATE_NETWORKS = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")

# Clave del `scope` ASGI donde queda la IP del cliente para las rutas.
CLIENT_IP = "agentia.client_ip"

_PUBLIC_PREFIXES = ("/api/v1/",)
_PUBLIC_PATHS = ("/health",)

_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]
_ADMIN_CSP = (b"content-security-policy",
              b"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
              b"img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def parse_networks(raw: str | None, default: tuple[str, ...] = PRIVATE_NETWORKS) -> tuple:
    """Lista de redes separadas por comas (`10.0.0.0/8, 192.168.1.5`). Vacía → [default]."""
    items = [p.strip() for p in (raw or "").split(",") if p.strip()] or list(default)
    return tuple(ipaddress.ip_network(p, strict=False) for p in items)


def _ip(value: str | None):
    try:
        return ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None


def in_networks(ip: str | None, networks) -> bool:
    addr = _ip(ip)
    if addr is None:
        # Sin IP (socket Unix o cliente de pruebas en proceso): no viene de la red.
        return True
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in n for n in networks)


def _header(scope, name: bytes) -> str | None:
    for k, v in scope.get("headers") or ():
        if k == name:
            return v.decode("latin-1")
    return None


def client_ip(scope, trusted) -> str:
    """IP real del cliente según la cadena de proxies de confianza."""
    peer = (scope.get("client") or ("", 0))[0] or ""
    if not in_networks(peer, trusted) or _ip(peer) is None:
        return peer
    forwarded = _header(scope, b"x-forwarded-for")
    if not forwarded:
        return peer
    chain = [h.strip() for h in forwarded.split(",") if h.strip()]
    for hop in reversed(chain):
        if _ip(hop) is None:
            return peer  # cabecera manipulada: se ignora
        if not in_networks(hop, trusted):
            return hop
    return chain[0] if chain else peer


def proxied(scope) -> bool:
    return _header(scope, b"x-forwarded-for") is not None or _header(scope, b"x-real-ip") is not None


class Limiter:
    """Fallos de credencial y peticiones por IP (en memoria: se pierde al reiniciar)."""

    def __init__(self, config, admin_networks, clock: Callable[[], float] = time.monotonic):
        self._config = config
        self._admin = admin_networks
        self._clock = clock
        self._fails: dict[str, deque] = {}
        self._hits: dict[str, deque] = {}
        self.blocked: dict[str, float] = {}  # ip → hasta (reloj monotónico)
        self.recent: deque = deque(maxlen=100)  # (hora, ip, motivo) para /admin
        # Vigilancia (security.py): se llaman con cada fallo y cada bloqueo.
        self.on_fail: Callable[[str, str], None] | None = None
        self.on_block: Callable[[str, float], None] | None = None

    def _opt(self, key: str, fallback):
        return self._config.get(key) if self._config is not None else fallback

    def exempt(self, ip: str) -> bool:
        return in_networks(ip, self._admin)

    def is_blocked(self, ip: str) -> bool:
        until = self.blocked.get(ip)
        if until is None:
            return False
        if self._clock() >= until:
            self.blocked.pop(ip, None)
            return False
        return True

    def fail(self, ip: str, reason: str) -> None:
        """Credencial inválida desde [ip]."""
        now = self._clock()
        self.recent.append((time.time(), ip, reason))
        log.warning("credencial no válida desde %s (%s)", ip, reason)
        if self.on_fail is not None:
            self.on_fail(ip, reason)
        if self.exempt(ip):
            return
        window = self._opt("auth_fail_window", 600)
        q = self._fails.setdefault(ip, deque())
        q.append(now)
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= self._opt("auth_fail_limit", 10):
            self.blocked[ip] = now + self._opt("auth_block_s", 900)
            q.clear()
            log.warning("IP %s bloqueada %ss por credenciales no válidas", ip, self._opt("auth_block_s", 900))
            if self.on_block is not None:
                self.on_block(ip, self._opt("auth_block_s", 900))

    def hit(self, ip: str) -> bool:
        """Cuenta una petición; `False` si [ip] pasa del límite por minuto."""
        if self.exempt(ip):
            return True
        now = self._clock()
        q = self._hits.setdefault(ip, deque())
        q.append(now)
        while q and now - q[0] > 60:
            q.popleft()
        if len(self._hits) > 10_000:  # que una avalancha de IPs no agote la memoria
            self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] <= 60}
        return len(q) <= self._opt("requests_per_minute", 120)

    def unblock(self, ip: str) -> bool:
        self._fails.pop(ip, None)
        return self.blocked.pop(ip, None) is not None

    def describe(self) -> dict:
        now, wall = self._clock(), time.time()
        return {
            "blocked": [{"ip": ip, "until": wall + (until - now)} for ip, until in self.blocked.items() if until > now],
            "recent": [{"ts": ts, "ip": ip, "reason": reason} for ts, ip, reason in reversed(self.recent)],
        }


_UPLOAD_PATH = re.compile(r"/api/v1/sessions/[^/]+/files")


class NetGuard:
    def __init__(self, app, trusted, admin_networks, limiter: Limiter, config=None):
        self.app = app
        self._trusted = trusted
        self._admin = admin_networks
        self._limiter = limiter
        self._config = config

    def _opt(self, key: str, fallback):
        return self._config.get(key) if self._config is not None else fallback

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        ip = client_ip(scope, self._trusted)
        scope[CLIENT_IP] = ip

        if path == "/admin" or path.startswith("/admin/"):
            allowed = in_networks(ip, self._admin)
        elif path.startswith("/internal/"):
            allowed = not proxied(scope)
        else:
            allowed = path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES)
        if not allowed:
            return await self._deny(scope, receive, send, 404)
        if self._limiter.is_blocked(ip) or not self._limiter.hit(ip):
            return await self._deny(scope, receive, send, 429)

        if scope["type"] == "websocket":
            return await self.app(scope, self._ws_receive(receive, send), send)
        length = _header(scope, b"content-length")
        limit = self._opt("max_body_bytes", 262_144)
        if scope.get("method") == "POST" and _UPLOAD_PATH.fullmatch(path):
            limit = self._opt("upload_max_mb", 25) * 1_048_576  # subida de ficheros del móvil (doc 39 §11)
        if length is not None and (not length.isdigit() or int(length) > limit):
            return await self._deny(scope, receive, send, 413)
        return await self.app(scope, self._http_receive(receive, limit), self._http_send(send, path))

    def _ws_receive(self, receive, send):
        limit = self._opt("ws_max_bytes", 1_048_576)

        async def wrapped():
            message = await receive()
            if message["type"] == "websocket.receive":
                size = len(message.get("text") or "") + len(message.get("bytes") or b"")
                if size > limit:
                    log.warning("mensaje WebSocket de %s bytes rechazado (máximo %s)", size, limit)
                    await send({"type": "websocket.close", "code": 1009})
                    return {"type": "websocket.disconnect", "code": 1009}
            return message
        return wrapped

    @staticmethod
    def _http_receive(receive, limit: int):
        seen = 0

        async def wrapped():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > limit:
                    # Cuerpo sin Content-Length que pasa del máximo: se corta como si el cliente se fuera.
                    return {"type": "http.disconnect"}
            return message
        return wrapped

    @staticmethod
    def _http_send(send, path: str):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                headers += [h for h in _SECURITY_HEADERS if h[0] not in present]
                if b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                if path == "/admin" or path.startswith("/admin/"):
                    headers.append(_ADMIN_CSP)
                message = {**message, "headers": headers}
            await send(message)
        return wrapped

    @staticmethod
    async def _deny(scope, receive, send, status: int):
        if scope["type"] == "websocket":
            # Antes de aceptar: el cliente recibe un 403 del handshake.
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"code":"%s"}' % {404: b"not_found", 413: b"too_large", 429: b"too_many_requests"}[status]
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                   *_SECURITY_HEADERS, (b"cache-control", b"no-store")]
        if status == 429:
            headers.append((b"retry-after", b"60"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
