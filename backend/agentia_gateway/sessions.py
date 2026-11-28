"""Estado en memoria de cada sesión: conexión WebSocket, buzón de salida y deduplicación."""

import asyncio
import logging
import time
from collections import OrderedDict

from fastapi import WebSocket

from . import protocol

log = logging.getLogger("gateway.sessions")

SEEN_LIMIT = 1000


class Session:
    def __init__(self, session_id: str, device_id: str, outbox_limit: int):
        self.id = session_id
        self.device_id = device_id
        self.tools_catalog: list[dict] = []
        self.model: str | None = None  # modelo activo; lo fija el gateway al conectar y con PUT .../model
        self.hermes_id = session_id  # sesión de Hermes detrás (cambia al compactar desde la app)
        self.agent: str | None = None  # profile de Hermes (doc 39 §2.1); `None` = el principal
        self.turn_lock = asyncio.Lock()  # los turnos de una sesión se ejecutan en orden
        self.tasks: set[asyncio.Task] = set()
        self._pending_tools: dict[str, tuple[dict, asyncio.Future]] = {}  # tool.call en vuelo, por id
        self.connected_at = 0.0
        self._ws: WebSocket | None = None
        self._send_lock = asyncio.Lock()
        self._outbox: list[dict] = []
        self._outbox_limit = outbox_limit
        self._seen: OrderedDict[str, None] = OrderedDict()

    @property
    def connected(self) -> bool:
        return self._ws is not None

    @property
    def turn_active(self) -> bool:
        return self.turn_lock.locked()

    def register_tool(self, call: dict) -> asyncio.Future:
        """Anota un tool.call en vuelo; se reenvía con el mismo id si el móvil reconecta (doc 39 §4)."""
        fut = asyncio.get_running_loop().create_future()
        self._pending_tools[call["id"]] = (call, fut)
        return fut

    def finish_tool(self, call_id: str) -> None:
        self._pending_tools.pop(call_id, None)
        self.drop_from_outbox(call_id)  # un tool.call caducado no debe ejecutarse tarde

    def resolve_tool(self, msg: dict) -> bool:
        """Entrega un `tool.result` a quien espera esa llamada. `False` si no había nadie (llegó tarde)."""
        entry = self._pending_tools.get(msg.get("id"))
        if entry is None or entry[1].done():
            return False
        entry[1].set_result(msg)
        return True

    def drop_from_outbox(self, message_id: str) -> None:
        """Retira un mensaje aún no entregado (p. ej. un tool.call caducado, que no debe ejecutarse tarde)."""
        self._outbox = [m for m in self._outbox if m.get("id") != message_id]

    def mark_seen(self, message_id: str) -> bool:
        """`True` si el id es nuevo; `False` si ya se procesó (doc 39 §7.2)."""
        if message_id in self._seen:
            return False
        self._seen[message_id] = None
        while len(self._seen) > SEEN_LIMIT:
            self._seen.popitem(last=False)
        return True

    async def attach(self, ws: WebSocket) -> None:
        """Registra la conexión: `session.state=ready` primero (doc 39 §7.1) y después el buzón."""
        async with self._send_lock:
            old, self._ws = self._ws, None
            if old is not None:
                try:
                    await old.close(code=1000, reason="replaced")
                except Exception:  # noqa: BLE001 - la conexión vieja puede estar ya rota
                    pass
            await ws.send_json(protocol.session_state("ready", self.id, self.model))
            queued = {m.get("id") for m in self._outbox}
            while self._outbox:
                await ws.send_json(self._outbox[0])
                self._outbox.pop(0)
            for call_id, (call, fut) in list(self._pending_tools.items()):
                if call_id not in queued and not fut.done():  # ya entregado antes: se reenvía igual
                    await ws.send_json(call)
            self._ws = ws
            self.connected_at = time.monotonic()

    async def close(self, code: int) -> None:
        """Cierra la conexión del móvil (p. ej. al eliminar su token desde `/admin`)."""
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close(code=code)
            except Exception:  # noqa: BLE001 - la conexión puede estar ya rota
                pass

    def detach(self, ws: WebSocket) -> None:
        if self._ws is ws:
            self._ws = None

    async def send(self, msg: dict) -> None:
        """Envía al móvil; si no está conectado o falla, guarda en el buzón (doc 39 §7.4)."""
        async with self._send_lock:
            if self._ws is not None:
                try:
                    await self._ws.send_json(msg)
                    return
                except Exception:  # noqa: BLE001
                    log.info("sesión %s: envío fallido, mensaje al buzón", self.id)
                    self._ws = None
            self._enqueue(msg)

    def _enqueue(self, msg: dict) -> None:
        last = self._outbox[-1] if self._outbox else None
        if (
            last is not None
            and msg.get("type") == "agent.trace"
            and last.get("type") == "agent.trace"
            and last.get("id") == msg.get("id")
        ):
            # Mismo paso: se funde como lo haría el móvil (doc 39 §8).
            if msg.get("append") and "text" in msg:
                last["text"] = last.get("text", "") + msg["text"]
            else:
                last.update({k: v for k, v in msg.items() if k != "append"})
            return
        if (
            last is not None
            and msg.get("type") == "message.agent"
            and last.get("type") == "message.agent"
            and last.get("id") == msg.get("id")
        ):
            if msg["partial"] and last["partial"]:
                last["content"]["text"] += msg["content"]["text"]
                return
            if not msg["partial"]:  # el texto final sustituye a lo acumulado
                self._outbox[-1] = msg
                return
        self._outbox.append(msg)
        if len(self._outbox) > self._outbox_limit:
            del self._outbox[0]


class SessionStore:
    def __init__(self, outbox_limit: int):
        self._sessions: dict[str, Session] = {}
        self._outbox_limit = outbox_limit

    def get_or_create(self, session_id: str, device_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None:
            session = Session(session_id, device_id, self._outbox_limit)
            self._sessions[session_id] = session
        return session

    def find(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def all(self) -> list[Session]:
        return list(self._sessions.values())
