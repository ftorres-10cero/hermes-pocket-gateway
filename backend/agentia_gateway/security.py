"""Vigilancia del acceso (paso 3 del refuerzo, 2026-10-01).

Guarda en `gateway.db` los sucesos de seguridad (credenciales no válidas, IP bloqueadas, emparejamientos,
dispositivos eliminados, redes nuevas) y avisa por push al administrador:

- `paired`: se emparejó un móvil nuevo.
- `new_network`: un dispositivo entró desde una red que no había usado (misma /24 en IPv4, /48 en IPv6).
- `ip_blocked` (opcional): una IP quedó bloqueada por credenciales no válidas.

Los avisos van a todos los móviles con avisos activados (`push.notify(None, …)`). Qué se avisa se decide
en Ajustes › Seguridad (`notify_new_device`, `notify_new_network`, `notify_ip_blocked`).
"""

import asyncio
import ipaddress
import logging
import time

log = logging.getLogger("gateway.security")

KINDS = ("auth_failed", "ip_blocked", "paired", "device_deleted", "new_network")


def network_of(ip: str) -> str:
    """Red a la que pertenece [ip] para detectar redes nuevas: /24 (IPv4) o /48 (IPv6)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip or "?"
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


class SecurityLog:
    def __init__(self, registry, push=None, config=None, names=None):
        self._registry = registry
        self._push = push
        self._config = config
        self._names = names or (lambda device_id: device_id)  # id → nombre legible del dispositivo
        # (dispositivo, red) ya vistos: evita escribir en la base en cada petición.
        self._seen: dict[tuple[str, str], float] = {}
        self._tasks: set[asyncio.Task] = set()

    def _opt(self, key: str, fallback):
        return self._config.get(key) if self._config is not None else fallback

    def record(self, kind: str, ip: str | None = None, device_id: str | None = None, detail: str | None = None) -> None:
        try:
            self._registry.add_security_event(time.time(), kind, ip, device_id, detail)
        except Exception:  # noqa: BLE001 — la vigilancia nunca debe tumbar una petición
            log.exception("no se pudo guardar el suceso %s", kind)

    def _notify(self, text: str) -> None:
        if self._push is None or not getattr(self._push, "enabled", False):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._push.notify(None, "security", text, title="Seguridad del Gateway"))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ─── Sucesos ────────────────────────────────────────────────────────

    def auth_failed(self, ip: str, reason: str) -> None:
        self.record("auth_failed", ip, None, reason)

    def ip_blocked(self, ip: str, seconds: float) -> None:
        self.record("ip_blocked", ip, None, f"{int(seconds)} s")
        if self._opt("notify_ip_blocked", False):
            self._notify(f"IP {ip} bloqueada {int(seconds) // 60} min por credenciales no válidas.")

    def paired(self, device_id: str, ip: str) -> None:
        self.record("paired", ip, device_id, self._names(device_id))
        self.seen(device_id, ip, announce=False)
        if self._opt("notify_new_device", True):
            self._notify(f"Nuevo dispositivo emparejado: «{self._names(device_id)}» desde {ip}.")

    def device_deleted(self, device_id: str, name: str | None, ip: str | None) -> None:
        self.record("device_deleted", ip, device_id, name)
        self._registry.forget_device_networks(device_id)
        self._seen = {k: v for k, v in self._seen.items() if k[0] != device_id}

    def seen(self, device_id: str, ip: str, announce: bool = True) -> None:
        """El dispositivo ha usado una credencial válida desde [ip]; avisa si es una red nueva para él."""
        if not device_id or not ip:
            return
        network = network_of(ip)
        key = (device_id, network)
        now = time.time()
        last = self._seen.get(key)
        if last is not None and now - last < 300:  # como mucho una escritura cada 5 min por red
            return
        self._seen[key] = now
        try:
            new = self._registry.touch_device_network(device_id, network, ip, now)
        except Exception:  # noqa: BLE001
            log.exception("no se pudo anotar la red de %s", device_id)
            return
        if new and announce:
            self.record("new_network", ip, device_id, network)
            log.warning("dispositivo %s desde una red nueva: %s", device_id, network)
            if self._opt("notify_new_network", True):
                self._notify(f"«{self._names(device_id)}» ha entrado desde una red nueva: {ip}.")

    def describe(self, limit: int = 200, kind: str | None = None) -> dict:
        return {
            "events": self._registry.security_events(limit, kind if kind in KINDS else None),
            "networks": self._registry.device_networks(),
        }
