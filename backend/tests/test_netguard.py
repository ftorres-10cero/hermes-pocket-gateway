"""Filtro de red (netguard.py): qué se publica, IP real tras el proxy, bloqueos y tamaños."""

import pytest
from starlette.websockets import WebSocketDisconnect

from agentia_gateway.admin import hash_password
from agentia_gateway.netguard import client_ip, parse_networks

from .conftest import HEADERS, INTERNAL_HEADERS, make_client
from .test_admin import basic

PASSWORD = "clave-admin"
NPM = ("10.200.3.2", 40000)  # proxy inverso en la red de Docker
LAN = {"X-Forwarded-For": "192.168.1.20", "X-Real-IP": "192.168.1.20"}
WAN = {"X-Forwarded-For": "203.0.113.7", "X-Real-IP": "203.0.113.7"}
MALO = {"Authorization": "Bearer token-falso", "X-Protocol-Version": "1"}


@pytest.fixture
def proxied(hermes):
    with make_client(hermes, peer=NPM, admin_password_hash=hash_password(PASSWORD)) as c:
        yield c


def scope(peer: str, xff: str | None = None) -> dict:
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return {"client": (peer, 1), "headers": headers}


def test_ip_real_tras_el_proxy():
    trusted = parse_networks("")
    assert client_ip(scope("10.200.3.2", "203.0.113.7"), trusted) == "203.0.113.7"
    # Un cliente que se inventa la cabecera: cuenta el último salto que añadió el proxy.
    assert client_ip(scope("10.200.3.2", "192.168.1.1, 203.0.113.7"), trusted) == "203.0.113.7"
    # Sin proxy de confianza delante, la cabecera no vale.
    assert client_ip(scope("203.0.113.9", "192.168.1.1"), trusted) == "203.0.113.9"
    assert client_ip(scope("10.200.3.2", "no-es-ip"), trusted) == "10.200.3.2"
    assert client_ip(scope("10.200.3.2", "203.0.113.7"), parse_networks("172.16.0.0/12")) == "10.200.3.2"


def test_admin_solo_desde_la_lan(proxied):
    assert proxied.get("/admin", headers={**WAN, **basic(PASSWORD)}).status_code == 404
    assert proxied.get("/admin/api/state", headers={**WAN, **basic(PASSWORD)}).status_code == 404
    assert proxied.get("/admin", headers={**LAN, **basic(PASSWORD)}).status_code == 200


def test_api_publica_e_internal_cerrado(proxied):
    assert proxied.get("/health", headers=WAN).status_code == 200
    assert proxied.get("/api/v1/models", headers={**WAN, **HEADERS}).status_code == 200
    assert proxied.get("/docs", headers=WAN).status_code == 404
    # /internal por el proxy no existe, aunque sea desde la LAN y con la clave.
    resp = proxied.post("/internal/v1/notify", headers={**LAN, **INTERNAL_HEADERS}, json={"message": "hola"})
    assert resp.status_code == 404


def test_internal_desde_la_red_interna(hermes):
    with make_client(hermes, peer=("10.200.3.9", 5000)) as c:
        resp = c.post("/internal/v1/notify", headers=INTERNAL_HEADERS, json={"message": "hola"})
        assert resp.status_code == 200


def test_cabeceras_de_seguridad(proxied):
    resp = proxied.get("/health", headers=WAN)
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["cache-control"] == "no-store"
    page = proxied.get("/admin", headers={**LAN, **basic(PASSWORD)})
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_bloqueo_tras_fallos(proxied):
    proxied.post("/admin/api/config", headers={**LAN, **basic(PASSWORD), "X-Admin": "1"},
                 json={"key": "auth_fail_limit", "value": 3})
    for _ in range(3):
        assert proxied.get("/api/v1/models", headers={**WAN, **MALO}).status_code == 401
    # Bloqueada: ni siquiera con la credencial buena.
    assert proxied.get("/api/v1/models", headers={**WAN, **HEADERS}).status_code == 429
    # Otra IP sigue entrando.
    otra = {"X-Forwarded-For": "198.51.100.4"}
    assert proxied.get("/api/v1/models", headers={**otra, **HEADERS}).status_code == 200
    # La LAN nunca se bloquea.
    for _ in range(5):
        proxied.get("/api/v1/models", headers={**LAN, **MALO})
    assert proxied.get("/api/v1/models", headers={**LAN, **HEADERS}).status_code == 200
    state = proxied.get("/admin/api/state", headers={**LAN, **basic(PASSWORD)}).json()
    assert [b["ip"] for b in state["security"]["blocked"]] == ["203.0.113.7"]
    resp = proxied.post("/admin/api/unblock", headers={**LAN, **basic(PASSWORD), "X-Admin": "1"}, json={"ip": "203.0.113.7"})
    assert resp.status_code == 200
    assert proxied.get("/api/v1/models", headers={**WAN, **HEADERS}).status_code == 200


def test_websocket_con_credencial_mala_cuenta_como_fallo(proxied):
    proxied.post("/admin/api/config", headers={**LAN, **basic(PASSWORD), "X-Admin": "1"},
                 json={"key": "auth_fail_limit", "value": 3})
    for _ in range(3):
        with pytest.raises(WebSocketDisconnect):
            with proxied.websocket_connect("/api/v1/sessions/x/stream", headers={**WAN, **MALO}) as ws:
                ws.receive_text()
    assert proxied.get("/api/v1/models", headers={**WAN, **HEADERS}).status_code == 429


def test_limite_por_minuto(proxied):
    proxied.post("/admin/api/config", headers={**LAN, **basic(PASSWORD), "X-Admin": "1"},
                 json={"key": "requests_per_minute", "value": 10})
    codes = [proxied.get("/health", headers=WAN).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]


def test_peticion_demasiado_grande(proxied):
    grande = b"x" * 300_000
    resp = proxied.post("/api/v1/sessions", headers={**WAN, **HEADERS, "Content-Type": "application/json"}, content=grande)
    assert resp.status_code == 413


def test_mensaje_websocket_demasiado_grande(hermes):
    with make_client(hermes) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.send_text("x" * 1_100_000)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
                ws.receive_text()
        assert exc.value.code == 1009
