import pytest
from starlette.websockets import WebSocketDisconnect

from .conftest import HEADERS, sse


def recibir_hasta_idle(ws) -> list[dict]:
    msgs = []
    while True:
        m = ws.receive_json()
        msgs.append(m)
        if m.get("type") == "session.state" and m["state"] == "idle":
            return msgs


def user_msg(msg_id: str, text: str, session_id: str) -> dict:
    return {"type": "message.user", "id": msg_id, "session_id": session_id, "content": {"format": "text", "text": text}}


def test_credencial_invalida_cierra_4401(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers={"Authorization": "Bearer mal", "X-Protocol-Version": "1"}) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4401


def test_sin_credencial_cierra_4401(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers={"X-Protocol-Version": "1"}) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4401


def test_protocolo_no_soportado(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers={**HEADERS, "X-Protocol-Version": "2"}) as ws:
        assert ws.receive_json()["code"] == "unsupported_protocol"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4400


def test_sesion_desconocida(client):
    with client.websocket_connect("/api/v1/sessions/api_no_existe/stream", headers=HEADERS) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4404


def test_ready_es_lo_primero(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        assert ws.receive_json() == {"type": "session.state", "state": "ready", "session_id": session_id, "protocol": "1", "model": "deepseek-v4-flash"}


def test_turno_completo(client, hermes, session_id):
    hermes.stream_body = sse(
        ("run.started", {}),
        ("message.started", {"message": {"id": "msg_h1"}}),
        ("assistant.delta", {"message_id": "msg_h1", "delta": "Hola"}),
        ("tool.progress", {"message_id": "msg_h1", "tool_name": "_thinking", "delta": "pensando"}),
        ("tool.started", {"message_id": "msg_h1", "tool_name": "mcp__x__y"}),
        ("assistant.delta", {"message_id": "msg_h1", "delta": " mundo"}),
        ("assistant.completed", {"message_id": "msg_h1", "content": "Hola mundo", "completed": True}),
        ("run.completed", {"messages": [{"role": "assistant", "content": "x" * 50}]}),
        ("done", {}),
    )
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()  # ready
        ws.send_json(user_msg("msg_u1", "hola", session_id))
        msgs = recibir_hasta_idle(ws)

    assert msgs[0] == {"type": "ack", "id": "msg_u1"}
    assert msgs[1]["state"] == "busy"
    agent = [m for m in msgs if m["type"] == "message.agent"]
    assert [(m["content"]["text"], m["partial"]) for m in agent] == [("Hola", True), (" mundo", True), ("Hola mundo", False)]
    assert {m["id"] for m in agent} == {"msg_h1"}
    # Los eventos internos de Hermes solo llegan traducidos a `agent.trace` (doc 39 §8).
    assert {m["type"] for m in msgs} == {"ack", "session.state", "message.agent", "agent.trace", "session.context"}
    traces = [(m["kind"], m.get("title"), m.get("text"), m.get("state")) for m in msgs if m["type"] == "agent.trace"]
    assert traces == [("thinking", None, "pensando", None), ("tool", "mcp__x__y", "", "running")]
    assert msgs[-2]["type"] == "session.context" and msgs[-1] == {"type": "session.state", "state": "idle", "session_id": session_id}
    assert hermes.chat_calls() == [{"message": "hola", "model": "deepseek-v4-flash", "provider": "deepseek", "require_model_lock": True}]


def test_duplicado_se_reconoce_pero_no_se_reprocesa(client, hermes, session_id):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m", "content": "ok"}), ("done", {}))
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json(user_msg("msg_dup", "hola", session_id))
        recibir_hasta_idle(ws)
        ws.send_json(user_msg("msg_dup", "hola", session_id))
        assert ws.receive_json() == {"type": "ack", "id": "msg_dup"}  # vuelve a hacer ack
        ws.send_json(user_msg("msg_otro", "adiós", session_id))
        recibir_hasta_idle(ws)
    assert [c["message"] for c in hermes.chat_calls()] == ["hola", "adiós"]


def test_respuesta_cortada_se_cierra_con_partial_false(client, hermes, session_id):
    hermes.stream_body = sse(("assistant.delta", {"message_id": "m", "delta": "Par"}), ("assistant.delta", {"message_id": "m", "delta": "cial"}))
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json(user_msg("msg_u", "x", session_id))
        agent = [m for m in recibir_hasta_idle(ws) if m["type"] == "message.agent"]
    assert (agent[-1]["content"]["text"], agent[-1]["partial"]) == ("Parcial", False)


def test_hermes_caido_da_error_e_idle(client, hermes, session_id):
    hermes.stream_status = 500
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json(user_msg("msg_u", "x", session_id))
        msgs = recibir_hasta_idle(ws)
    err = next(m for m in msgs if m["type"] == "error")
    assert err["code"] == "agent_unavailable" and err["ref_id"] == "msg_u" and err["diagnostic_id"].startswith("d-")
    assert msgs[-1]["state"] == "idle"


def test_evento_de_error_de_hermes(client, hermes, session_id):
    hermes.stream_body = sse(("run.failed", {"message": "boom"}))
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json(user_msg("msg_u", "x", session_id))
        msgs = recibir_hasta_idle(ws)
    assert any(m["type"] == "error" and m["code"] == "agent_error" and m["message"] == "boom" for m in msgs)


def test_message_user_mal_formado(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_json({"type": "message.user", "id": "m1", "content": {}})
        assert ws.receive_json()["code"] == "invalid_message"


def test_tool_result_hace_ack_y_tipos_desconocidos_se_ignoran(client, session_id):
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_text("no es json")
        ws.send_json({"type": "algo.nuevo", "x": 1})
        ws.send_json({"type": "tools.catalog", "tools": [{"name": "device.battery"}]})
        ws.send_json({"type": "tool.result", "id": "tool_1", "success": True, "result": {}})
        assert ws.receive_json() == {"type": "ack", "id": "tool_1"}


def test_otro_dispositivo_no_accede_a_la_sesion(client, session_id):
    # Sesión creada por el dispositivo de `HEADERS`; otro token válido no debe entrar.
    from agentia_gateway.auth import hash_token
    from agentia_gateway.config import Settings
    import httpx
    from fastapi.testclient import TestClient
    from agentia_gateway.app import create_app
    from .conftest import TOKEN

    settings = Settings(device_token_hashes=frozenset({hash_token(TOKEN), hash_token("otro")}), db_path=":memory:")
    with TestClient(create_app(settings, hermes_transport=httpx.MockTransport(lambda r: httpx.Response(201, json={"session": {"id": "s1"}})))) as c2:
        sid = c2.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c2.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers={"Authorization": "Bearer otro", "X-Protocol-Version": "1"}) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
    assert exc.value.code == 4404
