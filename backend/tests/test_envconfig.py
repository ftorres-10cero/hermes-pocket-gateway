"""Pestaña «Entorno» de /admin (envconfig.py): valores del .env, cambios guardados y secretos."""

from agentia_gateway.admin import hash_password, verify_password
from agentia_gateway.config import Settings
from agentia_gateway.envconfig import effective_environ

from .conftest import make_client
from .test_admin import basic

PASSWORD = "clave-admin"
AUTH = basic(PASSWORD)
MUT = {**AUTH, "X-Admin": "1"}
ENV = {"GATEWAY_HERMES_KEY": "clave-hermes-secreta", "GATEWAY_HERMES_URL": "http://hermes:8642"}


def cliente(hermes, db, **kw):
    return make_client(hermes, db_path=str(db), admin_password_hash=hash_password(PASSWORD), environ=ENV, **kw)


def variables(resp) -> dict:
    return {v["name"]: v for v in resp.json()["vars"]}


def test_muestra_valores_pero_nunca_secretos(hermes, tmp_path):
    with cliente(hermes, tmp_path / "gw.db") as c:
        assert c.get("/admin/api/env").status_code == 401
        resp = c.get("/admin/api/env", headers=AUTH)
    assert "clave-hermes-secreta" not in resp.text
    v = variables(resp)
    assert v["GATEWAY_HERMES_KEY"]["configured"] and "value" not in v["GATEWAY_HERMES_KEY"]
    assert v["GATEWAY_HERMES_URL"]["value"] == "http://hermes:8642" and v["GATEWAY_HERMES_URL"]["source"] == "env"
    assert not v["OPENAI_ADMIN_KEY"]["configured"] and v["OPENAI_ADMIN_KEY"]["source"] == "default"


def test_cambio_pendiente_de_reinicio_y_se_aplica_al_arrancar(hermes, tmp_path):
    db = tmp_path / "gw.db"
    with cliente(hermes, db) as c:
        assert c.post("/admin/api/env", headers=AUTH, json={"name": "GATEWAY_OUTBOX_LIMIT", "value": "800"}).status_code == 403
        resp = c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_OUTBOX_LIMIT", "value": "800"})
        assert resp.json()["pending"] == ["GATEWAY_OUTBOX_LIMIT"]
        resp = c.post("/admin/api/env", headers=MUT, json={"name": "OPENAI_ADMIN_KEY", "value": "sk-admin-nueva"})
        assert "sk-admin-nueva" not in resp.text
        cambios = c.get("/admin/api/config", headers=AUTH).text
        assert "sk-admin-nueva" not in cambios and "env:OPENAI_ADMIN_KEY" in cambios
    # Al arrancar, los cambios mandan sobre el .env.
    settings = Settings.from_env(effective_environ(ENV, str(db)))
    assert settings.outbox_limit == 800 and settings.provider_keys["openai-api"] == "sk-admin-nueva"
    assert settings.hermes_key == "clave-hermes-secreta"


def test_volver_al_env(hermes, tmp_path):
    db = tmp_path / "gw.db"
    with cliente(hermes, db) as c:
        c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_HERMES_URL", "value": "http://otro:1"})
        v = variables(c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_HERMES_URL", "reset": True}))
    assert v["GATEWAY_HERMES_URL"]["value"] == "http://hermes:8642" and not v["GATEWAY_HERMES_URL"]["pending"]
    assert effective_environ(ENV, str(db))["GATEWAY_HERMES_URL"] == "http://hermes:8642"


def test_validaciones(hermes, tmp_path):
    with cliente(hermes, tmp_path / "gw.db") as c:
        def poner(name, value):
            return c.post("/admin/api/env", headers=MUT, json={"name": name, "value": value})
        assert poner("GATEWAY_HERMES_URL", "ftp://x").status_code == 400
        assert poner("GATEWAY_OUTBOX_LIMIT", "3").status_code == 400
        assert poner("GATEWAY_MODEL_SOURCE", "otro").status_code == 400
        assert poner("GATEWAY_MODELS", "[{\"id\": 1}]").status_code == 400
        assert poner("GATEWAY_TRUSTED_PROXIES", "no-es-red").status_code == 400
        assert poner("GATEWAY_DB_PATH", "/tmp/x").status_code == 400
        assert poner("GATEWAY_ADMIN_PASSWORD_HASH", "corta").status_code == 400
        assert poner("GATEWAY_TRUSTED_PROXIES", "10.200.3.2").json()["vars"]


def test_no_deja_fuera_al_administrador(hermes, tmp_path):
    with cliente(hermes, tmp_path / "gw.db", peer=("192.168.1.20", 5000)) as c:
        resp = c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_ADMIN_NETWORKS", "value": "10.0.0.0/8"})
        assert resp.status_code == 400 and "192.168.1.20" in resp.json()["message"]
        resp = c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_ADMIN_NETWORKS", "value": "192.168.1.0/24"})
        assert resp.status_code == 200


def test_contrasena_se_guarda_como_hash(hermes, tmp_path):
    db = tmp_path / "gw.db"
    with cliente(hermes, db) as c:
        resp = c.post("/admin/api/env", headers=MUT, json={"name": "GATEWAY_ADMIN_PASSWORD_HASH", "value": "nueva-clave-larga"})
        assert resp.status_code == 200 and "nueva-clave-larga" not in resp.text
    assert verify_password("nueva-clave-larga", Settings.from_env(effective_environ(ENV, str(db))).admin_password_hash)


def test_reinicio(hermes, tmp_path):
    llamadas = []
    with cliente(hermes, tmp_path / "gw.db", restart=lambda: llamadas.append(1)) as c:
        assert c.post("/admin/api/restart", headers=AUTH).status_code == 403
        assert c.post("/admin/api/restart", headers=MUT).json() == {"restarting": True}
    assert llamadas == [1]


def test_cambio_invalido_no_impide_arrancar(tmp_path):
    from agentia_gateway.app import create_app
    from agentia_gateway.envconfig import OVERRIDES_KEY
    from agentia_gateway.storage import SessionRegistry

    db = str(tmp_path / "gw.db")
    reg = SessionRegistry(db)
    reg.set_setting(OVERRIDES_KEY, {"GATEWAY_TRUSTED_PROXIES": "esto-no-es-una-red"})
    reg.close()
    app = create_app(environ={"GATEWAY_DB_PATH": db})
    assert app is not None
