"""Vigilancia (security.py): historial persistente y avisos de dispositivo y red nuevos."""

import time

from agentia_gateway.admin import hash_password
from agentia_gateway.security import network_of

from .conftest import HEADERS
from .test_admin import basic
from .test_pairing import Movil as MovilClave
from .conftest import make_client

PASSWORD = "clave-admin"
ADMIN = basic(PASSWORD)
MUT = {**ADMIN, "X-Admin": "1"}
NPM = ("10.200.3.2", 40000)


def desde(ip: str) -> dict:
    return {"X-Forwarded-For": ip}


def cliente(hermes, tmp_path):
    return make_client(hermes, db_path=str(tmp_path / "gw.db"), peer=NPM, admin_password_hash=hash_password(PASSWORD))


def avisos(c) -> list[dict]:
    time.sleep(0.2)  # los avisos se generan en segundo plano
    registry = c.app.state.auth._registry
    return [n for d in registry.push_devices() for n in registry.notifications(d, 0, 0)]


def test_red_de_un_dispositivo():
    assert network_of("203.0.113.77") == "203.0.113.0/24"
    assert network_of("2001:db8:1:2::5") == "2001:db8:1::/48"


def test_red_nueva_avisa_la_primera_no(hermes, tmp_path):
    with cliente(hermes, tmp_path) as c:
        assert c.put("/api/v1/push", headers={**HEADERS, **desde("192.168.1.20")}, json={}).status_code == 200
        c.get("/api/v1/models", headers={**HEADERS, **desde("192.168.1.30")})  # misma /24: nada
        assert avisos(c) == []
        c.get("/api/v1/models", headers={**HEADERS, **desde("203.0.113.7")})
        recibidos = avisos(c)
        assert len(recibidos) == 1 and recibidos[0]["type"] == "security" and "203.0.113.7" in recibidos[0]["text"]
        estado = c.get("/admin/api/state", headers={**ADMIN, **desde("192.168.1.20")}).json()
        eventos = estado["security"]["events"]
        assert [e["kind"] for e in eventos] == ["new_network"] and eventos[0]["detail"] == "203.0.113.0/24"
        dispositivo = estado["devices"][0]
        assert dispositivo["last_ip"] == "203.0.113.7" and dispositivo["networks"] == 2


def test_emparejar_avisa_y_queda_en_el_historial(hermes, tmp_path):
    with cliente(hermes, tmp_path) as c:
        c.put("/api/v1/push", headers=HEADERS, json={})
        code = c.post("/admin/api/devices/pair", headers=MUT, json={"name": "Tablet"}).json()["code"]
        nuevo = MovilClave()
        assert c.post("/api/v1/devices/pair", headers=desde("198.51.100.9"),
                      json={"code": code, "public_key": nuevo.public}).status_code == 200
        textos = [a["text"] for a in avisos(c)]
        assert any("Tablet" in t and "198.51.100.9" in t for t in textos)
        historial = c.get("/admin/api/security?kind=paired", headers=ADMIN).json()["events"]
        assert historial[0]["detail"] == "Tablet" and historial[0]["ip"] == "198.51.100.9"


def test_fallos_y_bloqueos_persisten(hermes, tmp_path):
    with cliente(hermes, tmp_path) as c:
        c.put("/api/v1/push", headers=HEADERS, json={})
        c.post("/admin/api/config", headers=MUT, json={"key": "auth_fail_limit", "value": 3})
        for _ in range(3):
            c.get("/api/v1/models", headers={"Authorization": "Bearer malo", **desde("203.0.113.66")})
    # Otro arranque con la misma base: el historial sigue ahí.
    with cliente(hermes, tmp_path) as c:
        tipos = [e["kind"] for e in c.get("/admin/api/security", headers=ADMIN).json()["events"]]
        assert avisos(c) == []  # avisar de bloqueos está desactivado por defecto
    assert tipos.count("auth_failed") == 3 and "ip_blocked" in tipos


def test_borrar_dispositivo_queda_registrado(hermes, tmp_path):
    with cliente(hermes, tmp_path) as c:
        c.get("/api/v1/models", headers=HEADERS)
        device = c.get("/admin/api/state", headers=ADMIN).json()["devices"][0]["id"]
        c.post("/admin/api/devices/delete", headers=MUT, json={"id": device})
        evento = c.get("/admin/api/security?kind=device_deleted", headers=ADMIN).json()["events"][0]
        assert evento["device_id"] == device
        assert c.get("/admin/api/security", headers=ADMIN).json()["networks"] == []
