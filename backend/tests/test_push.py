"""Avisos con la app cerrada por el canal del propio Gateway (doc 39 §9)."""

import asyncio
import time

import httpx

from agentia_gateway.push import clip

from .conftest import HEADERS, INTERNAL_HEADERS, make_client, sse
from .test_websocket import user_msg

STREAM = "/api/v1/notifications/stream"


def _client(hermes, tmp_path, **kw):
    return make_client(hermes, db_path=str(tmp_path / "gw.db"), **kw)


def _activar(c, headers=HEADERS):
    return c.put("/api/v1/push", headers=headers, json={"channel": "gateway"})


def avisos(c, since: int = 0, headers=HEADERS, cuantos: int = 1) -> list[dict]:
    """Abre el canal de avisos y lee [cuantos] avisos (los pendientes llegan al conectar)."""
    with c.websocket_connect(f"{STREAM}?since={since}", headers=headers) as ws:
        return [ws.receive_json() for _ in range(cuantos)]


def test_recorte_del_texto():
    assert clip("á" * 2000, 100).endswith("…") and len(clip("á" * 2000, 100).encode()) <= 100


def test_activar_y_desactivar(hermes, tmp_path):
    with _client(hermes, tmp_path) as c:
        assert c.put("/api/v1/push", json={}).status_code == 401
        assert _activar(c).json() == {"enabled": True, "channel": "gateway"}
        assert c.get("/api/v1/push/config", headers=HEADERS).json()["channel"] == "gateway"
        assert c.delete("/api/v1/push", headers=HEADERS).json() == {"enabled": False}
        sin = c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "hola"}).json()
        assert sin["sent"] == 0 and "error" in sin


def test_notify_queda_pendiente_y_llega_al_conectar(hermes, tmp_path):
    with _client(hermes, tmp_path) as c:
        _activar(c)
        assert c.post("/internal/v1/notify", json={"message": "x"}).status_code == 403
        r = c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "Tarea hecha", "title": "Copias"})
        assert r.json() == {"sent": 1}
        aviso = avisos(c)[0]
        assert (aviso["type"], aviso["kind"], aviso["title"], aviso["text"], aviso["v"]) == (
            "notification", "notify", "Copias", "Tarea hecha", 1)
        # Con `since` = el último recibido ya no se repite: solo llegan latidos o avisos nuevos.
        c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "segundo"})
        siguiente = avisos(c, since=aviso["id"])[0]
        assert siguiente["text"] == "segundo" and siguiente["id"] > aviso["id"]


def test_notify_indica_el_agente(hermes, tmp_path):
    """El aviso dice qué agente lo genera: campos agent/agent_name y su nombre delante del título."""
    with _client(hermes, tmp_path) as c:
        _activar(c)
        c.post("/internal/v1/notify", headers=INTERNAL_HEADERS,
               json={"message": "3 productos", "title": "Clasificar", "agent": "tienda"})
        c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "sin título", "agent": "tienda"})
        con_titulo, sin_titulo = avisos(c, cuantos=2)
        assert con_titulo["agent"] == "tienda" and con_titulo["title"] == f"{con_titulo['agent_name']} · Clasificar"
        assert sin_titulo["title"] == sin_titulo["agent_name"]


def test_aviso_en_directo(hermes, tmp_path):
    with _client(hermes, tmp_path) as c:
        _activar(c)
        with c.websocket_connect(STREAM, headers=HEADERS) as ws:
            time.sleep(0.1)
            c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "ahora"})
            assert ws.receive_json()["text"] == "ahora"


def test_canal_sin_credencial(hermes, tmp_path):
    import pytest
    from starlette.websockets import WebSocketDisconnect
    with _client(hermes, tmp_path) as c:
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect(STREAM, headers={"Authorization": "Bearer malo"}) as ws:
                ws.receive_json()
        assert exc.value.code == 4401


def test_latido(hermes, tmp_path, monkeypatch):
    from agentia_gateway import app as app_module
    monkeypatch.setattr(app_module, "PUSH_PING_S", 0.1)
    with _client(hermes, tmp_path) as c:
        with c.websocket_connect(STREAM, headers=HEADERS) as ws:
            assert ws.receive_json() == {"type": "ping"}


class SlowHermes(httpx.AsyncBaseTransport):
    """Hermes que tarda en responder: da tiempo a que el móvil se desconecte a mitad de turno."""

    def __init__(self, hermes, delay: float):
        self.hermes, self.delay = hermes, delay

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/stream"):
            await asyncio.sleep(self.delay)
        response = self.hermes.handler(request)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)


def test_respuesta_con_el_movil_desconectado_llega_por_push(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "Ya está: 3 ficheros."}), ("done", {}))
    with _client(hermes, tmp_path, hermes_transport=SlowHermes(hermes, 0.5)) as c:
        _activar(c)
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "cuenta", sid))
            ws.receive_json()  # ack
        registry = c.app.state.auth._registry
        deadline = time.time() + 5
        while not registry.notifications(registry.push_devices()[0], 0, 0) and time.time() < deadline:
            time.sleep(0.05)
        aviso = avisos(c)[0]
    assert (aviso["kind"], aviso["text"], aviso["session_id"]) == ("reply", "Ya está: 3 ficheros.", sid)


def test_respuesta_con_el_movil_conectado_no_avisa(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "ok"}), ("done", {}))
    with _client(hermes, tmp_path) as c:
        _activar(c)
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        from .test_websocket import recibir_hasta_idle
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibir_hasta_idle(ws)
        registry = c.app.state.auth._registry
        assert registry.notifications(registry.push_devices()[0], 0, 0) == []
