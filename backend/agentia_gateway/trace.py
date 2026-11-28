"""Proceso interno del agente para el móvil (`agent.trace`, doc 39 §8).

Traduce los eventos SSE de Hermes a pasos que la app muestra en una subconversación plegable junto a
cada respuesta:

- `thinking`: lo que escribe el modelo antes de pedir herramientas. Hermes lo manda como
  `tool.progress` con `_thinking` (los primeros 500 caracteres del texto de cada llamada al modelo,
  también el de la respuesta final); se retiene y solo se envía si detrás llega una herramienta, para
  no repetir la respuesta.
- `tool`: una llamada a herramienta. Se abre con `tool.started` (argumentos), se cierra con
  `tool.completed`/`tool.failed` y, al final del turno, recibe un extracto del resultado sacado de la
  transcripción de `run.completed` (Hermes no lo manda antes).
- `commentary`: texto intermedio del modelo junto a las herramientas.
- `status`: avisos del gateway (reintentos, cambio de modelo, compactación).

Los eventos de Hermes no traen id de llamada: `tool.completed` se empareja con la llamada abierta más
antigua de la misma herramienta y los resultados de la transcripción, por orden.
"""

import json
import uuid

from . import protocol
from .metrics import _tool_name


class TraceEmitter:
    def __init__(self, session, enabled: bool = True, max_chars: int = 2000):
        self._session = session
        self._enabled = enabled
        self._max = max_chars
        self._prefix = "tr_" + uuid.uuid4().hex[:8]
        self._n = 0
        self._running: dict[str, list[str]] = {}  # herramienta de Hermes → pasos abiertos, en orden
        self._tools: list[str] = []  # pasos de herramienta, en orden de inicio
        self._with_result = 0  # cuántos de `_tools` tienen ya resultado
        self._pending_thinking: str | None = None  # texto de la última llamada, hasta saber si pide herramientas
        self.message_id: str | None = None  # respuesta en curso: a ella se asocian los avisos

    async def on_event(self, event: str, data: dict) -> None:
        if not self._enabled:
            return
        mid = data.get("message_id") if isinstance(data.get("message_id"), str) else None
        if mid is not None:
            self.message_id = mid
        if event == "tool.progress" and data.get("tool_name") == "_thinking":
            delta = data.get("delta")
            if isinstance(delta, str) and delta.strip():
                self._pending_thinking = delta
        elif event == "tool.started":
            if self._pending_thinking is not None:
                await self._send(self._new_id(), "thinking", mid, text=self._pending_thinking)
                self._pending_thinking = None
            name = str(data.get("tool_name") or "?")
            args = data.get("args")
            raw_args = json.dumps(args, ensure_ascii=False) if args is not None else ""
            trace_id = self._new_id()
            self._running.setdefault(name, []).append(trace_id)
            self._tools.append(trace_id)
            await self._send(trace_id, "tool", mid, title=_tool_name(name, raw_args),
                             text=self._clip(raw_args or data.get("preview") or ""), state="running")
        elif event in ("tool.completed", "tool.failed"):
            opened = self._running.get(str(data.get("tool_name") or "?")) or []
            if opened:
                await self._send(opened.pop(0), "tool", mid, state="done" if event == "tool.completed" else "failed")
        elif event == "assistant.commentary" and not data.get("already_streamed"):
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                await self._send(self._new_id(), "commentary", mid, text=self._clip(text))
        elif event.startswith("run.") and isinstance(data.get("messages"), list):
            self._pending_thinking = None  # era el texto de la respuesta final
            await self._results(data["messages"], mid)

    async def status(self, text: str) -> None:
        if self._enabled:
            await self._send(self._new_id(), "status", self.message_id, text=text)

    async def _results(self, messages: list, mid: str | None) -> None:
        """Extracto del resultado de cada herramienta, en el orden de la transcripción."""
        results: dict[str, str] = {}
        order: list[str] = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "assistant":
                for call in msg.get("tool_calls") or []:
                    if isinstance(call, dict) and isinstance(call.get("id"), str):
                        order.append(call["id"])
            elif msg.get("role") == "tool" and isinstance(msg.get("tool_call_id"), str):
                content = msg.get("content")
                results[msg["tool_call_id"]] = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        for call_id in order:
            if self._with_result >= len(self._tools):
                break
            trace_id = self._tools[self._with_result]
            self._with_result += 1
            content = results.get(call_id)
            if content is not None:
                await self._send(trace_id, "tool", mid, result=self._clip(content), result_chars=len(content))

    async def _send(self, trace_id: str, kind: str, mid: str | None, **fields) -> None:
        await self._session.send(protocol.agent_trace(self._session.id, trace_id, kind, message_id=mid, **fields))

    def _new_id(self) -> str:
        self._n += 1
        return f"{self._prefix}_{self._n}"

    def _clip(self, text: str) -> str:
        if len(text) <= self._max:
            return text
        return text[: self._max] + f"… (+{len(text) - self._max} car.)"
