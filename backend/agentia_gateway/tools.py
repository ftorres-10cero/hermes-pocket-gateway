"""Puente de herramientas del dispositivo: `device-mcp` -> gateway -> móvil (`tool.call` / `tool.result`).

Hermes no informa al servidor MCP de qué sesión hace la llamada, así que el gateway elige el móvil por
estado: la sesión con un turno en curso; si no hay ninguna, la conectada más recientemente.
Limitación conocida del MVP: un usuario / un móvil activo a la vez.
"""

import asyncio
from collections.abc import Callable
import logging
import uuid

from . import protocol
from .sessions import Session, SessionStore

log = logging.getLogger("gateway.tools")


def _failure(code: str, message: str) -> dict:
    return {"success": False, "error": {"code": code, "message": message}}


class ToolBridge:
    def __init__(self, store: SessionStore, timeout: "float | Callable[[], float]"):
        self._store = store
        self._timeout = timeout

    def pick(self) -> Session | None:
        """La sesión a la que va una petición del agente (herramienta del móvil o fichero compartido)."""
        return self._pick()

    def _pick(self) -> Session | None:
        sessions = self._store.all()
        running = [s for s in sessions if s.turn_active]
        if running:
            return max(running, key=lambda s: s.connected_at)
        connected = [s for s in sessions if s.connected]
        return max(connected, key=lambda s: s.connected_at) if connected else None

    async def call(self, tool: str, arguments: dict, version: str = "1") -> dict:
        """Devuelve `{"success": true, "result": {...}}` o `{"success": false, "error": {code, message}}`."""
        session = self._pick()
        if session is None:
            return _failure("unavailable", "No hay ningún móvil conectado")
        # El móvil solo declara las herramientas activas (doc 39 §5): las demás no se le envían.
        enabled = {t.get("name") for t in session.tools_catalog}
        if tool not in enabled:
            return _failure("tool_disabled", f"La herramienta {tool} no está activa en el móvil")

        call = protocol.tool_call("tool_" + uuid.uuid4().hex[:12], tool, arguments, version)
        fut = session.register_tool(call)
        try:
            await session.send(call)
            log.info("sesión %s: tool.call %s (%s)", session.id, call["id"], tool)
            timeout = self._timeout() if callable(self._timeout) else self._timeout  # editable desde /admin
            result = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return _failure("timeout", "El móvil no respondió a tiempo")
        finally:
            session.finish_tool(call["id"])

        if result.get("success") is True:
            return {"success": True, "result": result.get("result") or {}}
        err = result.get("error") if isinstance(result.get("error"), dict) else {}
        return _failure(str(err.get("code", "failed")), str(err.get("message", "La herramienta falló")))
