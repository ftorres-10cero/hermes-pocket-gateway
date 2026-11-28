"""Selección de modelo: lista permitida, modelo por sesión y aplicación en cada turno (doc 39 §2)."""

import pytest

from agentia_gateway.config import Settings

from .conftest import HEADERS, make_client, sse
from .test_websocket import recibir_hasta_idle, user_msg


def test_listar_modelos(client):
    resp = client.get("/api/v1/models", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["default"] == "deepseek-v4-flash"
    assert [m["id"] for m in body["models"]] == ["deepseek-v4-flash", "deepseek-v4-pro"]
    assert set(body["models"][0]) == {"id", "name", "provider", "provider_name", "description", "capabilities", "free", "available"}
    assert body["providers"] == [{"id": "deepseek", "name": "DeepSeek", "free": False}]


def test_listar_modelos_sin_credencial(client):
    assert client.get("/api/v1/models").status_code == 401


def test_crear_sesion_con_modelo(client, hermes):
    resp = client.post("/api/v1/sessions", headers=HEADERS, json={"model": "deepseek-v4-pro"})
    assert resp.json() == {"id": "api_1_abc", "model": "deepseek-v4-pro", "agent": "default"}


def test_crear_sesion_con_modelo_desconocido(client, hermes):
    resp = client.post("/api/v1/sessions", headers=HEADERS, json={"model": "gpt-4o"})
    assert resp.status_code == 400 and resp.json()["code"] == "unknown_model"
    assert hermes.session_calls() == []  # no se crea sesión en Hermes


def test_cambiar_modelo_aplica_al_siguiente_turno(client, hermes, session_id):
    hermes.stream_body = sse(("done", {}))
    url = f"/api/v1/sessions/{session_id}/model"
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        assert ws.receive_json()["model"] == "deepseek-v4-flash"
        resp = client.put(url, headers=HEADERS, json={"model": "deepseek-v4-pro"})
        assert resp.status_code == 200 and resp.json() == {"model": "deepseek-v4-pro"}
        ws.send_json(user_msg("msg_1", "hola", session_id))
        recibir_hasta_idle(ws)
    assert hermes.chat_calls()[-1] == {"message": "hola", "model": "deepseek-v4-pro", "provider": "deepseek", "require_model_lock": True}
    # Al reconectar, `ready` anuncia el modelo guardado.
    with client.websocket_connect(f"/api/v1/sessions/{session_id}/stream", headers=HEADERS) as ws:
        assert ws.receive_json()["model"] == "deepseek-v4-pro"


@pytest.mark.parametrize("body, code", [({"model": "gpt-4o"}, "unknown_model"), ({}, "invalid_request")])
def test_cambiar_modelo_invalido(client, session_id, body, code):
    resp = client.put(f"/api/v1/sessions/{session_id}/model", headers=HEADERS, json=body)
    assert resp.status_code == 400 and resp.json()["code"] == code


def test_cambiar_modelo_sesion_ajena_o_desconocida(client, session_id):
    assert client.put("/api/v1/sessions/api_no_existe/model", headers=HEADERS, json={"model": "deepseek-v4-pro"}).status_code == 404
    assert client.put(f"/api/v1/sessions/{session_id}/model", json={"model": "deepseek-v4-pro"}).status_code == 401


def test_modelo_retirado_de_la_lista_vuelve_al_predeterminado(hermes, tmp_path):
    db = str(tmp_path / "gw.db")
    with make_client(hermes, db_path=db) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS, json={"model": "deepseek-v4-pro"}).json()["id"]
    solo_flash = (Settings().models[0],)
    with make_client(hermes, db_path=db, models=solo_flash) as c:
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            assert ws.receive_json()["model"] == "deepseek-v4-flash"


def test_lista_sin_el_predeterminado_es_un_error():
    with pytest.raises(ValueError):
        Settings(models=(Settings().models[1],))



def test_migra_registro_sin_columna_model(tmp_path):
    import sqlite3

    from agentia_gateway.storage import SessionRegistry

    db = str(tmp_path / "viejo.db")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, device_id TEXT NOT NULL, created_at REAL NOT NULL)")
    con.execute("INSERT INTO sessions VALUES ('api_viejo', 'dev_1', 0)")
    con.commit()
    con.close()
    reg = SessionRegistry(db)
    assert reg.owner("api_viejo") == "dev_1" and reg.model("api_viejo") is None
    reg.set_model("api_viejo", "deepseek-v4-pro")
    assert reg.model("api_viejo") == "deepseek-v4-pro"
