"""Aprobaciones de comandos del agente desde la app (approvals.py, doc 39 §10)."""

import asyncio
import json
import threading
import time

import httpx

from .conftest import HEADERS, make_client
from .test_websocket import user_msg

APROBACION = {"event": "approval.request", "run_id": "run_1", "command": "rm -rf /workspace/tmp",
              "description": "borrado recursivo", "choices": ["once", "session", "always", "deny"],
              "request_id": "req_1", "message_id": "m1"}


class HermesQueEspera(httpx.AsyncBaseTransport):
    """Hermes que, a mitad de turno, pide permiso y espera la respuesta en /v1/runs/{id}/approval."""

    def __init__(self, hermes, espera: float = 5.0):
        self.hermes = hermes
        self.espera = espera
        self.respuesta: dict | None = None
        self.respondida = threading.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/runs/run_1/approval":
            self.respuesta = json.loads(request.content)
            self.respondida.set()
            return httpx.Response(200, json={"run_id": "run_1", "choice": self.respuesta["choice"], "resolved": 1})
        if request.url.path.endswith("/chat/stream"):
            self.hermes.handler(request)  # registra la llamada
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self._sse())
        response = self.hermes.handler(request)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    async def _sse(self):
        yield f"event: approval.request\ndata: {json.dumps(APROBACION)}\n\n".encode()
        deadline = time.monotonic() + self.espera
        while not self.respondida.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        texto = "Hecho." if self.respuesta and self.respuesta["choice"] != "deny" else "No lo he hecho."
        yield f"event: assistant.completed\ndata: {json.dumps({'message_id': 'm1', 'content': texto})}\n\n".encode()
        yield b"event: done\ndata: {}\n\n"


def hasta(ws, tipo: str) -> dict:
    while True:
        m = ws.receive_json()
        if m.get("type") == tipo:
            return m


def test_permitir_desde_la_app(hermes):
    transporte = HermesQueEspera(hermes)
    with make_client(hermes, hermes_transport=transporte) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "limpia", sid))
            peticion = hasta(ws, "approval.request")
            assert peticion["command"] == "rm -rf /workspace/tmp" and peticion["choices"] == ["once", "session", "always", "deny"]
            ws.send_json({"type": "approval.response", "id": "apr_msg_1", "approval_id": peticion["id"], "choice": "session"})
            resuelta = hasta(ws, "approval.resolved")
            assert (resuelta["id"], resuelta["status"], resuelta["choice"]) == (peticion["id"], "approved", "session")
            assert hasta(ws, "message.agent")["content"]["text"] == "Hecho."
    assert transporte.respuesta == {"choice": "session", "request_id": "req_1"}


def test_denegar_por_rest_desde_la_notificacion(hermes):
    transporte = HermesQueEspera(hermes)
    with make_client(hermes, hermes_transport=transporte) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "limpia", sid))
            peticion = hasta(ws, "approval.request")
            assert c.post(f"/api/v1/approvals/{peticion['id']}", headers=HEADERS, json={"choice": "quizas"}).status_code == 400
            resp = c.post(f"/api/v1/approvals/{peticion['id']}", headers=HEADERS, json={"choice": "deny"})
            assert resp.json() == {"id": peticion["id"], "choice": "deny"}
            assert hasta(ws, "approval.resolved")["status"] == "denied"
            # Ya no está pendiente.
            assert c.post(f"/api/v1/approvals/{peticion['id']}", headers=HEADERS, json={"choice": "once"}).status_code == 404
    assert transporte.respuesta["choice"] == "deny"


def test_sin_respuesta_caduca_al_terminar_el_turno(hermes):
    transporte = HermesQueEspera(hermes, espera=0.3)
    with make_client(hermes, hermes_transport=transporte) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "limpia", sid))
            peticion = hasta(ws, "approval.request")
            assert hasta(ws, "approval.resolved") == {"type": "approval.resolved", "id": peticion["id"],
                                                        "session_id": sid, "status": "expired"}


def test_movil_desconectado_recibe_aviso_con_botones(hermes, tmp_path):
    transporte = HermesQueEspera(hermes, espera=0.5)
    with make_client(hermes, hermes_transport=transporte, db_path=str(tmp_path / "gw.db")) as c:
        c.put("/api/v1/push", headers=HEADERS, json={})
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "limpia", sid))
            ws.receive_json()  # ack
        registry = c.app.state.auth._registry
        deadline = time.time() + 5
        avisos = []
        while not avisos and time.time() < deadline:
            avisos = [n for n in registry.notifications(registry.push_devices()[0], 0, 0) if n["type"] == "approval"]
            time.sleep(0.05)
    assert avisos[0]["approval_id"].startswith("apr_") and avisos[0]["choices"] == ["once", "session", "always", "deny"]
    assert "rm -rf /workspace/tmp" in avisos[0]["text"]


def test_otro_dispositivo_no_puede_responder(hermes):
    from agentia_gateway.auth import hash_token
    transporte = HermesQueEspera(hermes, espera=1.0)
    with make_client(hermes, hermes_transport=transporte,
                     device_token_hashes=frozenset({hash_token("token-de-prueba"), hash_token("otro")})) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "limpia", sid))
            peticion = hasta(ws, "approval.request")
            resp = c.post(f"/api/v1/approvals/{peticion['id']}", headers={"Authorization": "Bearer otro"}, json={"choice": "once"})
            assert resp.status_code == 404
    assert transporte.respuesta is None
