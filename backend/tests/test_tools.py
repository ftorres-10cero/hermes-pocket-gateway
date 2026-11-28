"""Puente de herramientas: internal/tool-call -> tool.call al móvil -> tool.result."""

from concurrent.futures import ThreadPoolExecutor

from .conftest import HEADERS, INTERNAL_HEADERS, make_client

CATALOG = {"type": "tools.catalog", "tools": [{"name": "device.battery", "version": "1", "description": "x", "risk": "low", "requires_confirmation": False, "parameters": {"type": "object"}}]}
BODY = {"tool": "device.battery", "arguments": {}}


def conectar(client, session_id, catalog=CATALOG):
    ws = client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS)
    return ws


def sincronizar(ws, n=0):
    """El bucle del gateway procesa en orden: al recibir este ack, lo enviado antes ya está aplicado."""
    ws.send_json({"type": "tool.result", "id": f"sync_{n}", "success": True, "result": {}})
    assert ws.receive_json() == {"type": "ack", "id": f"sync_{n}"}


def llamar(client, body=BODY):
    return client.post("/internal/v1/tool-call", headers=INTERNAL_HEADERS, json=body)


def test_endpoint_interno_exige_clave(client):
    assert client.post("/internal/v1/tool-call", json=BODY).status_code == 403
    assert client.post("/internal/v1/tool-call", json=BODY, headers={"X-Internal-Key": "mal"}).status_code == 403


def test_endpoint_interno_desactivado_sin_clave_configurada(hermes):
    from agentia_gateway.app import create_app
    from agentia_gateway.config import Settings
    import httpx
    from fastapi.testclient import TestClient

    app = create_app(Settings(db_path=":memory:"), hermes_transport=httpx.MockTransport(hermes.handler))
    with TestClient(app) as c:
        assert c.post("/internal/v1/tool-call", json=BODY, headers={"X-Internal-Key": ""}).status_code == 403


def test_peticion_mal_formada(client):
    assert llamar(client, {"tool": 3}).status_code == 400


def test_sin_movil_conectado(client):
    assert llamar(client).json()["error"]["code"] == "unavailable"


def test_herramienta_no_declarada_en_el_catalogo(client, session_id):
    with conectar(client, session_id) as ws:
        ws.receive_json()
        sincronizar(ws)  # el catálogo está vacío: nada activo
        r = llamar(client).json()
    assert r == {"success": False, "error": {"code": "tool_disabled", "message": "La herramienta device.battery no está activa en el móvil"}}


def test_llamada_completa(client, session_id):
    with conectar(client, session_id) as ws, ThreadPoolExecutor(1) as pool:
        ws.receive_json()
        ws.send_json(CATALOG)
        sincronizar(ws)
        fut = pool.submit(llamar, client)
        call = ws.receive_json()
        assert call["type"] == "tool.call" and call["tool"] == "device.battery" and call["version"] == "1"
        assert call["id"].startswith("tool_") and call["arguments"] == {}
        ws.send_json({"type": "tool.result", "id": call["id"], "success": True, "result": {"level": 55, "charging": True, "plugged": "usb"}})
        assert ws.receive_json() == {"type": "ack", "id": call["id"]}
        resp = fut.result(10)
    assert resp.json() == {"success": True, "result": {"level": 55, "charging": True, "plugged": "usb"}}


def test_error_del_movil_se_propaga(client, session_id):
    with conectar(client, session_id) as ws, ThreadPoolExecutor(1) as pool:
        ws.receive_json()
        ws.send_json(CATALOG)
        sincronizar(ws)
        fut = pool.submit(llamar, client)
        call = ws.receive_json()
        ws.send_json({"type": "tool.result", "id": call["id"], "success": False, "error": {"code": "user_rejected", "message": "El usuario canceló la acción"}})
        ws.receive_json()
        resp = fut.result(10)
    assert resp.json() == {"success": False, "error": {"code": "user_rejected", "message": "El usuario canceló la acción"}}


def test_tool_result_duplicado_no_rompe(client, session_id):
    with conectar(client, session_id) as ws, ThreadPoolExecutor(1) as pool:
        ws.receive_json()
        ws.send_json(CATALOG)
        sincronizar(ws)
        fut = pool.submit(llamar, client)
        call = ws.receive_json()
        res = {"type": "tool.result", "id": call["id"], "success": True, "result": {"level": 1}}
        ws.send_json(res)
        ws.send_json(res)
        assert ws.receive_json()["type"] == "ack"
        assert ws.receive_json()["type"] == "ack"  # el duplicado también se reconoce
        assert fut.result(10).json()["success"] is True


def test_reconexion_reenvia_la_llamada_con_el_mismo_id(client, session_id):
    with ThreadPoolExecutor(1) as pool:
        with conectar(client, session_id) as ws1:
            ws1.receive_json()
            ws1.send_json(CATALOG)
            sincronizar(ws1)
            fut = pool.submit(llamar, client)
            call = ws1.receive_json()
        # ws1 cerrada sin responder: el móvil reconecta
        with conectar(client, session_id) as ws2:
            assert ws2.receive_json()["state"] == "ready"
            again = ws2.receive_json()
            assert again == call  # mismo id y mismos argumentos (doc 39 §4)
            ws2.send_json({"type": "tool.result", "id": call["id"], "success": True, "result": {"level": 9}})
            ws2.receive_json()
            assert fut.result(10).json()["result"] == {"level": 9}


def test_timeout_no_deja_la_llamada_caducada_en_el_buzon(hermes):
    with make_client(hermes, tool_timeout=0.3) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with conectar(c, sid) as ws:
            ws.receive_json()
            ws.send_json(CATALOG)
            sincronizar(ws)
            # el móvil recibe la llamada pero no contesta
            with ThreadPoolExecutor(1) as pool:
                fut = pool.submit(llamar, c)
                assert ws.receive_json()["type"] == "tool.call"
                assert fut.result(10).json()["error"]["code"] == "timeout"
        # tras el timeout, una reconexión no debe recibir la llamada caducada
        with conectar(c, sid) as ws2:
            assert ws2.receive_json()["state"] == "ready"
            sincronizar(ws2, 1)  # si hubiera una llamada reenviada, el ack no sería lo siguiente
