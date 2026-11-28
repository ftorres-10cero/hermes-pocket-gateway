from .conftest import HEADERS


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_crear_sesion_sin_credencial(client):
    resp = client.post("/api/v1/sessions")
    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "invalid_credential" and body["diagnostic_id"].startswith("d-")


def test_crear_sesion_credencial_erronea(client):
    assert client.post("/api/v1/sessions", headers={"Authorization": "Bearer mal"}).status_code == 401


def test_crear_sesion(client, hermes):
    resp = client.post("/api/v1/sessions", headers=HEADERS)
    assert resp.status_code == 200 and resp.json() == {"id": "api_1_abc", "model": "deepseek-v4-flash", "agent": "default"}
    assert hermes.session_calls()[0][:2] == ("POST", "/api/sessions")


def test_crear_sesion_hermes_caido(client, hermes):
    hermes.create_status = 500
    resp = client.post("/api/v1/sessions", headers=HEADERS)
    assert resp.status_code == 502 and resp.json()["code"] == "agent_unavailable"
