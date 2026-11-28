"""Página de administración: acceso, estado, ajustes y prueba de modelos."""

import base64

import httpx
import pytest

from agentia_gateway.admin import hash_password

from .conftest import HEADERS, make_client, sse
from .test_catalog import ERROR_403, OPTIONS, _respuesta

PASSWORD = "clave-admin"


def basic(password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


ADMIN = {**basic(PASSWORD), "X-Admin": "1"}


@pytest.fixture
def admin(hermes):
    hermes.model_options = OPTIONS
    with make_client(hermes, admin_password_hash=hash_password(PASSWORD)) as c:
        yield c


def test_sin_hash_no_hay_pagina(client):
    assert client.get("/admin").status_code == 404


def test_pide_contrasena(admin):
    resp = admin.get("/admin")
    assert resp.status_code == 401 and "Basic" in resp.headers["www-authenticate"]
    assert admin.get("/admin", headers=basic("mala")).status_code == 401
    # La credencial de dispositivo no sirve para la administración.
    assert admin.get("/admin/api/state", headers=HEADERS).status_code == 401


def test_pagina_y_estado(admin):
    page = admin.get("/admin", headers=basic(PASSWORD))
    assert page.status_code == 200 and "Gateway · Administración" in page.text
    state = admin.get("/admin/api/state", headers=basic(PASSWORD)).json()
    assert state["hermes_ok"] is True
    assert {m["id"] for m in state["models"]} >= {"deepseek-v4-flash", "nemotron-3-ultra-free"}
    assert state["sessions"] == {"registered": 0, "connected": 0}


def test_cambios_exigen_cabecera(admin):
    resp = admin.post("/admin/api/settings", headers=basic(PASSWORD), json={"preferred": []})
    assert resp.status_code == 403


def test_guardar_preferidos_ocultos_y_predeterminado(admin):
    body = {"preferred": ["nemotron-3-ultra-free"], "hidden": ["deepseek-v4-flash-free"], "default_model": "nemotron-3-ultra-free"}
    state = admin.post("/admin/api/settings", headers=ADMIN, json=body).json()
    assert state["preferred"] == ["nemotron-3-ultra-free"] and state["hidden"] == ["deepseek-v4-flash-free"]
    listing = admin.get("/api/v1/models", headers=HEADERS).json()
    assert listing["default"] == "nemotron-3-ultra-free"
    assert "deepseek-v4-flash-free" not in [m["id"] for m in listing["models"]]
    bad = admin.post("/admin/api/settings", headers=ADMIN, json={"default_model": "no-existe"})
    assert bad.status_code == 400


def test_probar_modelo_marca_y_reactiva(admin, hermes):
    hermes.stream_by_model = {"nemotron-3-ultra-free": _respuesta(ERROR_403), "deepseek-v4-flash": _respuesta("pong")}
    r = admin.post("/admin/api/test", headers=ADMIN, json={"model": "nemotron-3-ultra-free"}).json()
    assert r["ok"] is False and "403" in r["reply"]
    row = next(m for m in r["state"]["models"] if m["id"] == "nemotron-3-ultra-free")
    assert row["state"] == "down" and row["down"]["status"] == 403
    # La sesión de prueba se borra en Hermes.
    assert any(c[0] == "DELETE" for c in hermes.calls)
    ok = admin.post("/admin/api/test", headers=ADMIN, json={"model": "deepseek-v4-flash"}).json()
    assert ok["ok"] is True and ok["reply"] == "pong"
    state = admin.post("/admin/api/reset", headers=ADMIN, json={"model": "nemotron-3-ultra-free"}).json()
    assert next(m for m in state["models"] if m["id"] == "nemotron-3-ultra-free")["state"] == "ok"


def test_crear_usar_renombrar_y_eliminar_tokens(admin, tmp_path):
    r = admin.post("/admin/api/devices", headers=ADMIN, json={"name": "  Tablet   salón "}).json()
    token, device = r["token"], r["id"]
    dev = next(d for d in r["state"]["devices"] if d["id"] == device)
    assert dev["name"] == "Tablet salón" and dev["last_seen"] is None
    # El token nuevo sirve para la app, a la vez que el de `.env`.
    nuevo = {"Authorization": f"Bearer {token}", "X-Protocol-Version": "1"}
    assert admin.get("/api/v1/models", headers=nuevo).status_code == 200
    assert admin.get("/api/v1/models", headers=HEADERS).status_code == 200
    # Nunca se vuelve a mostrar en claro.
    assert token not in admin.get("/admin/api/state", headers=basic(PASSWORD)).text
    state = admin.post("/admin/api/devices/rename", headers=ADMIN, json={"id": device, "name": "Tablet"}).json()
    assert next(d for d in state["devices"] if d["id"] == device)["name"] == "Tablet"
    # Eliminar corta la conexión abierta y el token deja de valer.
    sid = admin.post("/api/v1/sessions", headers=nuevo).json()["id"]
    with admin.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=nuevo) as ws:
        assert ws.receive_json()["state"] == "ready"
        admin.post("/admin/api/devices/delete", headers=ADMIN, json={"id": device})
        with pytest.raises(Exception):
            ws.receive_json()
    assert admin.get("/api/v1/models", headers=nuevo).status_code == 401
    assert admin.post("/admin/api/devices", headers=ADMIN, json={"name": "  "}).status_code == 400


def test_el_token_del_env_se_importa_una_vez_y_despues_se_ignora(hermes, tmp_path):
    db = str(tmp_path / "gw.db")
    with make_client(hermes, db_path=db, admin_password_hash=hash_password(PASSWORD)) as c:
        devices = c.get("/admin/api/state", headers=basic(PASSWORD)).json()["devices"]
        assert [d["name"] for d in devices] == ["Importado de .env"]
        assert c.get("/api/v1/models", headers=HEADERS).status_code == 200  # sin corte
        c.post("/admin/api/devices/delete", headers=ADMIN, json={"id": devices[0]["id"]})
        assert c.get("/api/v1/models", headers=HEADERS).status_code == 401
    # Aunque el hash siga en `.env`, no se vuelve a importar.
    with make_client(hermes, db_path=db) as c:
        assert c.get("/api/v1/models", headers=HEADERS).status_code == 401
