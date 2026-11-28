"""Mensajes del protocolo cliente v1 (doc 39) que emite el gateway."""

import secrets

PROTOCOL_VERSION = "1"

# Códigos de cierre WebSocket (doc 39 §3).
CLOSE_INVALID_CREDENTIAL = 4401
CLOSE_UNSUPPORTED_PROTOCOL = 4400
# No definido en el doc 39: sesión desconocida o de otro dispositivo (no se distinguen).
CLOSE_SESSION_NOT_FOUND = 4404


def diagnostic_id() -> str:
    return "d-" + secrets.token_hex(4)


def session_state(state: str, session_id: str | None = None, model: str | None = None) -> dict:
    msg: dict = {"type": "session.state", "state": state}
    if session_id is not None:
        msg["session_id"] = session_id
    if state == "ready":
        msg["protocol"] = PROTOCOL_VERSION
        if model is not None:
            msg["model"] = model
    return msg


def agent_message(message_id: str, session_id: str, text: str, partial: bool) -> dict:
    return {
        "type": "message.agent",
        "id": message_id,
        "session_id": session_id,
        "content": {"format": "text", "text": text},
        "partial": partial,
    }


def ack(message_id: str) -> dict:
    return {"type": "ack", "id": message_id}


def error(code: str, message: str, ref_id: str | None = None) -> dict:
    msg = {"type": "error", "code": code, "message": message, "diagnostic_id": diagnostic_id()}
    if ref_id is not None:
        msg["ref_id"] = ref_id
    return msg


def tool_call(call_id: str, tool: str, arguments: dict, version: str = "1") -> dict:
    return {"type": "tool.call", "id": call_id, "tool": tool, "version": version, "arguments": arguments}


# --- Extensiones compatibles con v1 (doc 39 §8): un cliente que no las conozca las ignora (§3). ---


def agent_trace(
    session_id: str,
    trace_id: str,
    kind: str,
    *,
    message_id: str | None = None,
    title: str | None = None,
    text: str | None = None,
    append: bool = False,
    state: str | None = None,
    result: str | None = None,
    result_chars: int | None = None,
) -> dict:
    """Paso del proceso interno del agente (razonamiento, herramienta, comentario, aviso). Los pasos con
    el mismo `id` se funden: `append` añade `text` al anterior; si no, cada campo presente lo sustituye."""
    msg: dict = {"type": "agent.trace", "id": trace_id, "session_id": session_id, "kind": kind, "append": append}
    for key, value in (("message_id", message_id), ("title", title), ("text", text), ("state", state),
                       ("result", result), ("result_chars", result_chars)):
        if value is not None:
            msg[key] = value
    return msg


def session_context(
    session_id: str,
    tokens: int | None,
    threshold: int | None,
    compacted: bool = False,
    turn: dict | None = None,
) -> dict:
    """Tamaño del contexto: tokens de prompt por llamada del último turno frente al umbral de compactación."""
    msg: dict = {"type": "session.context", "session_id": session_id, "tokens": tokens,
                 "threshold": threshold, "compacted": compacted}
    if turn is not None:
        msg["turn"] = turn
    return msg


def file_shared(session_id: str, file: dict, title: str | None = None) -> dict:
    """El agente ofrece un fichero (doc 39 §11); el móvil lo baja con `GET /api/v1/files/{id}`."""
    msg: dict = {
        "type": "file.shared", "id": file["id"], "session_id": session_id,
        "file": {k: file[k] for k in ("id", "name", "mime", "size")},
    }
    if title:
        msg["title"] = title
    return msg
