"""Emparejamiento por QR y tokens de acceso firmados (auth.py, doc 39 §1)."""

import base64
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agentia_gateway.admin import hash_password
from agentia_gateway.auth import signed_message

from .conftest import HEADERS, make_client
from .test_admin import basic

PASSWORD = "clave-admin"
MUT = {**basic(PASSWORD), "X-Admin": "1"}


class Movil:
    """Lo que hace la app: clave P-256, alta con el código y firma de retos."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        spki = self.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.public = base64.b64encode(spki).decode()
        self.device_id = None

    def firmar(self, nonce: str, device_id: str | None = None) -> str:
        sig = self.key.sign(signed_message(device_id or self.device_id, nonce), ec.ECDSA(hashes.SHA256()))
        return base64.b64encode(sig).decode()

    def token(self, c) -> str:
        nonce = c.post("/api/v1/auth/challenge", json={"device_id": self.device_id}).json()["nonce"]
        resp = c.post("/api/v1/auth/token", json={"device_id": self.device_id, "nonce": nonce, "signature": self.firmar(nonce)})
        assert resp.status_code == 200, resp.text
        return resp.json()["access_token"]


@pytest.fixture
def c(hermes, tmp_path):
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=hash_password(PASSWORD)) as client:
        yield client


def codigo(c, name="Móvil de prueba") -> str:
    body = c.post("/admin/api/devices/pair", headers=MUT, json={"name": name}).json()
    assert body["qr_svg"].startswith("<svg") and body["expires_in"] == 600
    query = parse_qs(urlparse(body["uri"]).query)
    assert body["uri"].startswith("agentia://pair?") and query["code"] == [body["code"]]
    return body["code"]


def emparejar(c, movil: Movil) -> str:
    resp = c.post("/api/v1/devices/pair", json={"code": codigo(c), "public_key": movil.public, "name": "Pixel"})
    assert resp.status_code == 200, resp.text
    movil.device_id = resp.json()["device_id"]
    return movil.device_id


def test_emparejar_y_usar_el_token(c):
    movil = Movil()
    emparejar(c, movil)
    token = movil.token(c)
    auth = {"Authorization": f"Bearer {token}", "X-Protocol-Version": "1"}
    assert c.get("/api/v1/models", headers=auth).status_code == 200
    sid = c.post("/api/v1/sessions", headers=auth).json()["id"]
    with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=auth) as ws:
        assert ws.receive_json()["type"] == "session.state"
    dispositivos = c.get("/admin/api/state", headers=basic(PASSWORD)).json()["devices"]
    assert [(d["name"], d["kind"]) for d in dispositivos if d["id"] == movil.device_id] == [("Móvil de prueba", "key")]


def test_el_codigo_solo_vale_una_vez(c):
    code = codigo(c)
    a, b = Movil(), Movil()
    assert c.post("/api/v1/devices/pair", json={"code": code, "public_key": a.public}).status_code == 200
    resp = c.post("/api/v1/devices/pair", json={"code": code, "public_key": b.public})
    assert resp.status_code == 401 and resp.json()["code"] == "invalid_pairing_code"


def test_clave_que_no_es_p256(c):
    rsa_like = base64.b64encode(b"no es una clave").decode()
    resp = c.post("/api/v1/devices/pair", json={"code": codigo(c), "public_key": rsa_like})
    assert resp.status_code == 401 and resp.json()["code"] == "invalid_public_key"


def test_firma_de_otra_clave_o_reto_reutilizado(c):
    movil, intruso = Movil(), Movil()
    emparejar(c, movil)
    nonce = c.post("/api/v1/auth/challenge", json={"device_id": movil.device_id}).json()["nonce"]
    falsa = intruso.firmar(nonce, movil.device_id)
    resp = c.post("/api/v1/auth/token", json={"device_id": movil.device_id, "nonce": nonce, "signature": falsa})
    assert resp.status_code == 401
    # El reto ya se gastó: ni con la firma buena.
    resp = c.post("/api/v1/auth/token", json={"device_id": movil.device_id, "nonce": nonce, "signature": movil.firmar(nonce)})
    assert resp.status_code == 401 and resp.json()["code"] == "invalid_challenge"


def test_el_token_de_acceso_caduca(hermes, tmp_path):
    reloj = [1000.0]
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=hash_password(PASSWORD)) as c:
        c.app.state.auth._clock = lambda: reloj[0]
        movil = Movil()
        emparejar(c, movil)
        auth = {"Authorization": f"Bearer {movil.token(c)}"}
        assert c.get("/api/v1/models", headers=auth).status_code == 200
        reloj[0] += 901
        assert c.get("/api/v1/models", headers=auth).status_code == 401
        # Firmando otro reto se consigue otro.
        assert c.get("/api/v1/models", headers={"Authorization": f"Bearer {movil.token(c)}"}).status_code == 200


def test_eliminar_el_dispositivo_anula_sus_tokens(c):
    movil = Movil()
    emparejar(c, movil)
    auth = {"Authorization": f"Bearer {movil.token(c)}"}
    assert c.post("/admin/api/devices/delete", headers=MUT, json={"id": movil.device_id}).status_code == 200
    assert c.get("/api/v1/models", headers=auth).status_code == 401
    nonce = c.post("/api/v1/auth/challenge", json={"device_id": movil.device_id}).json()["nonce"]
    resp = c.post("/api/v1/auth/token", json={"device_id": movil.device_id, "nonce": nonce, "signature": movil.firmar(nonce)})
    assert resp.status_code == 401


def test_eliminar_el_dispositivo_borra_sus_avisos(c):
    movil = Movil()
    emparejar(c, movil)
    c.app.state.auth._registry.set_push_subscription(movil.device_id, "gateway", "", "")
    c.post("/admin/api/devices/delete", headers=MUT, json={"id": movil.device_id})
    assert c.app.state.auth._registry.push_subscriptions() == []


def test_desactivar_tokens_fijos(c):
    assert c.get("/api/v1/models", headers=HEADERS).status_code == 200
    c.post("/admin/api/config", headers=MUT, json={"key": "legacy_tokens", "value": False})
    assert c.get("/api/v1/models", headers=HEADERS).status_code == 401
    movil = Movil()
    emparejar(c, movil)
    assert c.get("/api/v1/models", headers={"Authorization": f"Bearer {movil.token(c)}"}).status_code == 200


def test_la_clave_publica_no_sirve_como_token(c):
    """El hash guardado de un móvil emparejado es el de su clave: no debe valer como token fijo."""
    movil = Movil()
    emparejar(c, movil)
    der = base64.b64decode(movil.public)
    for intento in (movil.public, der.hex()):
        assert c.get("/api/v1/models", headers={"Authorization": f"Bearer {intento}"}).status_code == 401
