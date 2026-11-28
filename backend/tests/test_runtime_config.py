"""Ajustes editables desde /admin (runtime_config.py)."""

import pytest

from agentia_gateway.config import Settings
from agentia_gateway.runtime_config import ConfigError, RuntimeConfig

from .conftest import HEADERS, make_client
from .test_catalog import ERROR_403, OPTIONS, SIN_SALDO, _respuesta, providers  # noqa: F401 (fixture)
from .test_metrics import ADMIN, ADMIN_HASH
from .test_websocket import recibir_hasta_idle, user_msg

MUT = {**ADMIN, "X-Admin": "1"}


def test_origen_validacion_y_restablecer(tmp_path):
    from agentia_gateway.storage import SessionRegistry
    reg = SessionRegistry(str(tmp_path / "gw.db"))
    rc = RuntimeConfig(Settings(context_threshold=40_000), reg)
    assert (rc.get("context_threshold"), rc.source("context_threshold")) == (40_000, "env")
    assert (rc.get("model_attempts"), rc.source("model_attempts")) == (3, "default")
    assert rc.set("model_attempts", "2") == 2 and rc.source("model_attempts") == "admin"
    assert rc.set("trace_enabled", "no") is False
    assert rc.set("rate_limit_max_wait", "12,5") == 12.5
    for key, bad in (("model_attempts", "0"), ("model_attempts", "1.5"), ("trace_enabled", "quizá"),
                     ("compact_prompt", "corto"), ("desconocido", 1)):
        with pytest.raises(ConfigError):
            rc.set(key, bad)
    # Persisten y sobreviven a un reinicio.
    assert RuntimeConfig(Settings(), reg).get("model_attempts") == 2
    rc.reset("model_attempts")
    assert RuntimeConfig(Settings(), reg).source("model_attempts") == "default"
    cambios = reg.config_changes()
    assert cambios[0] == {"ts": cambios[0]["ts"], "key": "model_attempts", "old": 2, "new": None, "reset": True}
    assert [c["key"] for c in cambios][:3] == ["model_attempts", "rate_limit_max_wait", "trace_enabled"]
    reg.close()


def test_el_cambio_se_aplica_sin_reiniciar(hermes, providers, tmp_path):
    hermes.model_options = OPTIONS
    providers.balance = SIN_SALDO
    hermes.stream_body = _respuesta(ERROR_403, deltas=False)
    import httpx
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=ADMIN_HASH,
                     provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        r = c.post("/admin/api/config", headers=MUT, json={"key": "model_attempts", "value": 1})
        assert r.status_code == 200
        assert next(o for o in r.json()["options"] if o["key"] == "model_attempts")["source"] == "admin"
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibir_hasta_idle(ws)
    assert len(hermes.chat_calls()) == 1  # un solo modelo, no 3


def test_admin_config_no_muestra_secretos(hermes, tmp_path):
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=ADMIN_HASH,
                     hermes_key="clave-super-secreta") as c:
        assert c.get("/admin/api/config").status_code == 401
        assert c.post("/admin/api/config", headers=ADMIN, json={"key": "model_attempts", "value": 2}).status_code == 403  # sin X-Admin
        body = c.get("/admin/api/config", headers=ADMIN)
        assert c.post("/admin/api/config", headers=MUT, json={"key": "model_attempts", "value": "mucho"}).status_code == 400
    texto = body.text
    assert "clave-super-secreta" not in texto
    assert {o["group"] for o in body.json()["options"]} == {"models", "context", "push", "tools", "agents", "security"}
