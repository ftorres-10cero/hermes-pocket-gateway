"""Aprobaciones externas: una puerta del servidor pide permiso al usuario (approvals.py, /internal/v1/approvals)."""

import threading
import time

from agentia_gateway import approvals as approvals_mod

from .conftest import HEADERS, INTERNAL_HEADERS, make_client
from .test_approvals import hasta

PETICION = {"description": "Tienda: UPDATE en socio (1 fila)", "command": "UPDATE socio SET cuota=40 WHERE id=7",
            "agent": "tienda", "timeout": 60}


def _pedir(c, resultado: dict, body=None):
    def run():
        resultado["resp"] = c.post("/internal/v1/approvals", headers=INTERNAL_HEADERS, json=body or PETICION)
    t = threading.Thread(target=run)
    t.start()
    return t


def test_aprobar_desde_el_chat_abierto(hermes):
    with make_client(hermes) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()  # ready
            resultado = {}
            hilo = _pedir(c, resultado)
            peticion = hasta(ws, "approval.request")
            assert peticion["session_id"] == sid and peticion["choices"] == ["once", "deny"]
            assert "UPDATE socio" in peticion["command"]
            ws.send_json({"type": "approval.response", "id": "r1", "approval_id": peticion["id"], "choice": "once"})
            resuelta = hasta(ws, "approval.resolved")
            hilo.join(5)
    assert resuelta["status"] == "approved"
    assert resultado["resp"].json() == {"id": peticion["id"], "status": "approved", "choice": "once"}


def test_denegar_desde_la_notificacion_sin_chat(hermes, tmp_path):
    with make_client(hermes, db_path=str(tmp_path / "gw.db")) as c:
        c.put("/api/v1/push", headers=HEADERS, json={})
        resultado = {}
        hilo = _pedir(c, resultado)
        registry = c.app.state.auth._registry
        avisos, deadline = [], time.time() + 5
        while not avisos and time.time() < deadline:
            avisos = [n for n in registry.notifications(registry.push_devices()[0], 0, 0) if n["type"] == "approval"]
            time.sleep(0.05)
        assert avisos and avisos[0]["choices"] == ["once", "deny"] and "UPDATE socio" in avisos[0]["text"]
        # «Una vez para la sesión» no se ofrece en las externas.
        mala = c.post(f"/api/v1/approvals/{avisos[0]['approval_id']}", headers=HEADERS, json={"choice": "session"})
        assert mala.status_code == 400
        ok = c.post(f"/api/v1/approvals/{avisos[0]['approval_id']}", headers=HEADERS, json={"choice": "deny"})
        assert ok.status_code == 200
        hilo.join(5)
    assert resultado["resp"].json()["status"] == "denied"


def test_sin_respuesta_caduca(hermes, monkeypatch):
    monkeypatch.setattr(approvals_mod, "EXTERNAL_MIN_TIMEOUT", 0.2)
    with make_client(hermes) as c:
        r = c.post("/internal/v1/approvals", headers=INTERNAL_HEADERS, json={**PETICION, "timeout": 0.2})
        assert r.json()["status"] == "expired"
        # Ya no se puede responder.
        assert c.post(f"/api/v1/approvals/{r.json()['id']}", headers=HEADERS, json={"choice": "once"}).status_code == 404


def test_solo_con_clave_interna_y_cuerpo_valido(hermes):
    with make_client(hermes) as c:
        assert c.post("/internal/v1/approvals", json=PETICION).status_code == 403
        assert c.post("/internal/v1/approvals", headers={"X-Internal-Key": "mala"}, json=PETICION).status_code == 403
        assert c.post("/internal/v1/approvals", headers=INTERNAL_HEADERS, json={"command": "x"}).status_code == 400


def test_al_abrir_el_chat_llega_la_peticion_pendiente(hermes):
    """Pedida con la app cerrada (sin sesiones conectadas): al conectar, aparece en el chat."""
    with make_client(hermes) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        resultado = {}
        hilo = _pedir(c, resultado)
        time.sleep(0.3)  # la petición ya está pendiente y nadie la ha visto
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()  # ready
            peticion = hasta(ws, "approval.request")
            assert peticion["session_id"] == sid and "UPDATE socio" in peticion["command"]
            ws.send_json({"type": "approval.response", "id": "r1", "approval_id": peticion["id"], "choice": "deny"})
            hasta(ws, "approval.resolved")
            hilo.join(5)
    assert resultado["resp"].json()["status"] == "denied"


class _Sesion:
    def __init__(self, sid):
        self.id, self.mensajes = sid, []

    async def send(self, msg):
        self.mensajes.append(msg)


def test_en_esta_conversacion_no_vuelve_a_preguntar():
    """«En esta conversación»: la misma sesión y agente se aprueban sin preguntar hasta que caduca."""
    import asyncio

    reloj = [1000.0]
    broker = approvals_mod.ApprovalBroker(hermes=None, clock=lambda: reloj[0])
    sesion = _Sesion("s1")

    async def pedir(origin="s1", agent="tienda"):
        tarea = asyncio.create_task(broker.request_external([sesion], "Tienda: subir x.php", "put x.php", agent=agent,
                                                            timeout=60, origin=origin))
        await asyncio.sleep(0)
        return tarea

    async def escenario():
        tarea = await pedir()
        peticion = sesion.mensajes[-1]
        assert peticion["choices"] == ["once", "session", "deny"]
        await broker.respond("dev", peticion["id"], "session")
        assert (await tarea)["choice"] == "session"

        n = len(sesion.mensajes)
        assert (await (await pedir()))["status"] == "approved"
        assert len(sesion.mensajes) == n  # no se ha preguntado

        otra = await pedir(origin="s2")  # otra conversación: pregunta
        assert sesion.mensajes[-1]["type"] == "approval.request"
        await broker.respond("dev", sesion.mensajes[-1]["id"], "deny")
        assert (await otra)["status"] == "denied"

        sin_origen = await pedir(origin=None)  # sin conversación conocida: solo una vez / denegar
        assert sesion.mensajes[-1]["choices"] == ["once", "deny"]
        await broker.respond("dev", sesion.mensajes[-1]["id"], "deny")
        await sin_origen

        reloj[0] += approvals_mod.DEFAULT_SESSION_GRANT + 1  # caducado: vuelve a preguntar
        caducado = await pedir()
        assert sesion.mensajes[-1]["type"] == "approval.request"
        await broker.respond("dev", sesion.mensajes[-1]["id"], "once")
        assert (await caducado)["choice"] == "once"

    asyncio.run(escenario())
