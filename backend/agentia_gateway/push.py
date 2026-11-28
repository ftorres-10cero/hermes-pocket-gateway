"""Avisos con la app cerrada (doc 39 §9), entregados por el propio Gateway (paso 4, 2026-10-01).

La app activa los avisos con `PUT /api/v1/push` y los escucha con un servicio en segundo plano por el
WebSocket `GET /api/v1/notifications/stream?since=<id>`, con la misma credencial que el chat. Cada aviso
se guarda 24 h por dispositivo en `gateway.db` (tabla `notifications`): al reconectar, la app recibe los
que se perdió (id mayor que `since`) y después los nuevos en directo. Van por TLS directamente del Gateway
a la app, sin intermediarios (antes pasaban cifrados por un ntfy propio).
"""

import asyncio
import logging
import time

log = logging.getLogger("gateway.push")

# Texto máximo de un aviso (bytes UTF-8); el ajuste `push_max_bytes` de /admin lo cambia.
MAX_TEXT_BYTES = 3000
RETENTION_S = 24 * 3600
PER_DEVICE = 200  # avisos guardados como mucho por dispositivo


def clip(text: str, max_bytes: int = MAX_TEXT_BYTES) -> str:
    data = text.encode()
    if len(data) <= max_bytes:
        return text
    return data[: max_bytes - 3].decode(errors="ignore") + "…"


class PushHub:
    def __init__(self, registry, config=None, clock=time.time):
        self._registry = registry
        self._config = config  # `RuntimeConfig` (ajustes de /admin) o `None`
        self._clock = clock
        self._listeners: dict[str, set[asyncio.Event]] = {}  # dispositivo → conexiones que esperan
        # Nombre visible de un agente (lo pone app.py con el directorio de agentes); sin él, el id.
        self.agent_name = lambda agent_id: None

    # Siempre disponible: no depende de ningún servicio externo.
    enabled = True

    async def aclose(self) -> None:
        for events in self._listeners.values():
            for event in events:
                event.set()

    def listen(self, device_id: str) -> asyncio.Event:
        """Una conexión de avisos de [device_id]: el evento se activa cuando hay avisos nuevos."""
        event = asyncio.Event()
        self._listeners.setdefault(device_id, set()).add(event)
        return event

    def unlisten(self, device_id: str, event: asyncio.Event) -> None:
        listeners = self._listeners.get(device_id)
        if listeners is not None:
            listeners.discard(event)
            if not listeners:
                self._listeners.pop(device_id, None)

    def listening(self, device_id: str) -> bool:
        return bool(self._listeners.get(device_id))

    def pending(self, device_id: str, since: int) -> list[dict]:
        return self._registry.notifications(device_id, since, self._clock() - RETENTION_S)

    async def notify(self, device_ids: list[str] | None, kind: str, text: str, title: str | None = None,
                     session_id: str | None = None, extra: dict | None = None, agent: str | None = None) -> int:
        """Aviso a [device_ids] (todos los que tienen los avisos activados si es `None`). Devuelve a cuántos.
        [agent]: profile que lo genera; el aviso lleva `agent`/`agent_name` y su nombre delante del título, para
        que en el móvil se vea quién avisa (también con apps que no conocen esos campos)."""
        if agent:
            name = self.agent_name(agent) or agent
            title = f"{name} · {title}" if title and not title.startswith(name) else (title or name)
            extra = {**(extra or {}), "agent": agent, "agent_name": name}
        subscribed = self._registry.push_devices()
        targets = [d for d in subscribed if device_ids is None or d in device_ids]
        if not targets:
            return 0
        max_bytes = self._config.get("push_max_bytes") if self._config else MAX_TEXT_BYTES
        now = self._clock()
        payload = {"v": 1, "type": kind, "title": title, "text": clip(text, max_bytes), "session_id": session_id,
                   "ts": int(now)}
        payload = {k: v for k, v in payload.items() if v is not None}
        if extra:
            payload.update({k: v for k, v in extra.items() if k not in payload})
        live = 0
        for device in targets:
            self._registry.add_notification(device, payload, now, now - RETENTION_S, PER_DEVICE)
            listeners = self._listeners.get(device, ())
            live += 1 if listeners else 0
            for event in listeners:
                event.set()
        # «en directo»: el móvil tenía abierta la escucha de avisos; si no, lo recibe al reconectar.
        log.info("aviso %s para %d dispositivo(s), %d en directo", kind, len(targets), live)
        return len(targets)
