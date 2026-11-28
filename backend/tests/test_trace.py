"""Proceso interno (`agent.trace`), tamaño del contexto (`session.context`) y compactación desde la app
(`session.compact`), doc 39 §8."""

import asyncio
import json

from agentia_gateway.sessions import Session

from .conftest import HEADERS, make_client, sse
from .test_websocket import recibir_hasta_idle, user_msg


def _turno_con_herramientas() -> bytes:
    transcripcion = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}},
            {"id": "c2", "function": {"name": "terminal", "arguments": '{"command": "pwd"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "a.txt\nb.txt"},
        {"role": "tool", "tool_call_id": "c2", "content": "/home/x" * 1000},
        {"role": "assistant", "content": "Hay dos ficheros."},
    ]
    return sse(
        ("tool.progress", {"message_id": "m1", "tool_name": "_thinking", "delta": "Voy a mirar el directorio"}),
        ("tool.started", {"message_id": "m1", "tool_name": "terminal", "args": {"command": "ls"}}),
        ("tool.started", {"message_id": "m1", "tool_name": "terminal", "args": {"command": "pwd"}}),
        ("tool.completed", {"message_id": "m1", "tool_name": "terminal"}),
        ("tool.failed", {"message_id": "m1", "tool_name": "terminal"}),
        ("assistant.commentary", {"message_id": "m1", "text": "Ya lo tengo", "already_streamed": False}),
        ("tool.progress", {"message_id": "m1", "tool_name": "_thinking", "delta": "Hay dos ficheros."}),
        ("assistant.completed", {"message_id": "m1", "content": "Hay dos ficheros.", "completed": True}),
        ("run.completed", {"message_id": "m1", "messages": transcripcion}),
        ("done", {}),
    )


def _turno(c, sid, texto="hola", msg_id="msg_1"):
    with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json(user_msg(msg_id, texto, sid))
        return recibir_hasta_idle(ws)


def _pasos(msgs: list[dict]) -> dict[str, dict]:
    """Funde los `agent.trace` por id como lo haría el móvil."""
    pasos: dict[str, dict] = {}
    for m in msgs:
        if m["type"] != "agent.trace":
            continue
        paso = pasos.setdefault(m["id"], {})
        if m["append"]:
            paso["text"] = paso.get("text", "") + m.get("text", "")
        else:
            paso.update({k: v for k, v in m.items() if k not in ("append", "type")})
    return pasos


def test_proceso_interno_llega_como_pasos(client, hermes, session_id):
    hermes.stream_body = _turno_con_herramientas()
    msgs = _turno(client, session_id)
    pasos = list(_pasos(msgs).values())
    assert [(p["kind"], p.get("title")) for p in pasos] == [
        ("thinking", None), ("tool", "terminal"), ("tool", "terminal"), ("commentary", None)]
    assert pasos[0]["text"] == "Voy a mirar el directorio"  # el texto de la respuesta final no se repite
    assert json.loads(pasos[1]["text"]) == {"command": "ls"}
    assert (pasos[1]["state"], pasos[1]["result"], pasos[1]["result_chars"]) == ("done", "a.txt\nb.txt", 11)
    assert pasos[2]["state"] == "failed" and pasos[2]["result_chars"] == 7000
    assert pasos[2]["result"].endswith("… (+5000 car.)")  # GATEWAY_TRACE_MAX_CHARS
    assert all(p["message_id"] == "m1" and p["session_id"] == session_id for p in pasos)


def test_sin_trazas_si_se_desactivan(hermes):
    hermes.stream_body = _turno_con_herramientas()
    with make_client(hermes, trace_enabled=False) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        msgs = _turno(c, sid)
    assert not [m for m in msgs if m["type"] == "agent.trace"]


def test_contexto_tras_el_turno_y_al_conectar(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "ok"}), ("done", {}))
    hermes.session_infos = [
        {"api_call_count": 0, "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "message_count": 0},
        {"api_call_count": 2, "input_tokens": 10000, "cache_read_tokens": 20000, "cache_write_tokens": 0, "message_count": 4},
    ]
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), context_threshold=40000) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        msgs = _turno(c, sid)
        contexto = [m for m in msgs if m["type"] == "session.context"]
        assert contexto[0]["tokens"] == 15000 and contexto[0]["threshold"] == 40000 and not contexto[0]["compacted"]
        assert contexto[0]["turn"]["api_calls"] == 2
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            assert ws.receive_json()["state"] == "ready"
            assert ws.receive_json()["tokens"] == 15000  # el último conocido, al conectar


def test_compactar_resume_cambia_de_sesion_de_hermes_y_antepone_el_resumen(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "RESUMEN: quiere X", "completed": True}), ("done", {}))
    with make_client(hermes, db_path=str(tmp_path / "gw.db")) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        assert sid == "api_1_abc"
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json({"type": "session.compact", "id": "cmp_1"})
            msgs = recibir_hasta_idle(ws)
        assert msgs[0] == {"type": "ack", "id": "cmp_1"}
        assert not [m for m in msgs if m["type"] == "message.agent"]  # el resumen no se muestra como respuesta
        assert [m for m in msgs if m["type"] == "session.context"][-1]["compacted"] is True
        assert any("compactada" in m.get("text", "") for m in msgs if m["type"] == "agent.trace")
        assert hermes.chat_paths() == ["/api/sessions/api_1_abc/chat/stream"]

        hermes.stream_body = sse(("assistant.completed", {"message_id": "m2", "content": "vale"}), ("done", {}))
        _turno(c, sid, "sigue", "msg_2")
        _turno(c, sid, "y ahora", "msg_3")
    # Mismo id para el móvil; detrás, la sesión nueva de Hermes. El resumen solo va en el primer mensaje.
    assert hermes.chat_paths()[1:] == ["/api/sessions/api_2_abc/chat/stream"] * 2
    enviados = [call["message"] for call in hermes.chat_calls()]
    assert "RESUMEN: quiere X" in enviados[1] and enviados[1].endswith("\n\nsigue")
    assert enviados[2] == "y ahora"


def test_compactacion_fallida_no_cambia_de_sesion(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "HTTP 500: caído"}), ("done", {}))
    with make_client(hermes, db_path=str(tmp_path / "gw.db")) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json({"type": "session.compact", "id": "cmp_1"})
            msgs = recibir_hasta_idle(ws)
        assert [m["code"] for m in msgs if m["type"] == "error"] == ["compact_failed"]
        hermes.stream_body = sse(("assistant.completed", {"message_id": "m2", "content": "vale"}), ("done", {}))
        _turno(c, sid, "sigue", "msg_2")
    assert hermes.chat_paths()[-1] == "/api/sessions/api_1_abc/chat/stream"
    assert hermes.chat_calls()[-1]["message"] == "sigue"


def test_buzon_funde_los_pasos():
    s = Session("s", "d", 100)

    async def enviar():
        await s.send({"type": "agent.trace", "id": "t1", "kind": "tool", "append": False, "state": "running", "text": "{}"})
        await s.send({"type": "agent.trace", "id": "t1", "kind": "tool", "append": False, "state": "done"})
        await s.send({"type": "agent.trace", "id": "t2", "kind": "thinking", "append": False, "text": "a"})
        await s.send({"type": "agent.trace", "id": "t2", "kind": "thinking", "append": True, "text": "b"})

    asyncio.run(enviar())
    assert [(m["id"], m.get("state"), m.get("text")) for m in s._outbox] == [("t1", "done", "{}"), ("t2", None, "ab")]
