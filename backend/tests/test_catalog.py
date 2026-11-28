"""Lista de modelos desde Hermes (proveedores con clave y gratuitos) y saldo por proveedor (doc 39 §2)."""

import httpx
import pytest

from agentia_gateway.catalog import is_free, pretty_name

from .conftest import HEADERS, make_client, sse
from .test_websocket import recibir_hasta_idle, user_msg

OPTIONS = {
    "model": "deepseek-v4-flash",
    "provider": "deepseek",
    "providers": [
        {"slug": "moa", "name": "Mixture of Agents", "authenticated": True, "source": "virtual", "models": ["default"]},
        {"slug": "anthropic", "name": "Anthropic", "authenticated": False, "models": []},
        {
            "slug": "deepseek", "name": "DeepSeek", "authenticated": True, "source": "built-in",
            "models": ["deepseek-v4-pro", "deepseek-v4-flash"],
            "capabilities": {"deepseek-v4-pro": {"fast": False, "reasoning": True}},
        },
        {
            "slug": "opencode-free", "name": "OpenCode Free", "authenticated": True, "source": "hermes",
            "models": ["deepseek-v4-flash-free", "nemotron-3-ultra-free", "deepseek-v4-pro"],
        },
    ],
}


class FakeProviders:
    def __init__(self):
        self.balance = {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "4.2100"}]}
        self.status = 200
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        assert request.headers["authorization"] == "Bearer sk-deepseek"
        if request.url.path == "/user/balance":
            return httpx.Response(self.status, json=self.balance)
        return httpx.Response(404)


@pytest.fixture
def providers() -> FakeProviders:
    return FakeProviders()


@pytest.fixture
def dyn(hermes, providers):
    hermes.model_options = OPTIONS
    with make_client(
        hermes,
        provider_keys={"deepseek": "sk-deepseek"},
        provider_transport=httpx.MockTransport(providers.handler),
    ) as c:
        yield c


def test_lista_de_hermes_con_proveedores_de_pago_y_gratuitos(dyn):
    body = dyn.get("/api/v1/models", headers=HEADERS).json()
    ids = [m["id"] for m in body["models"]]
    # Sin proveedores sin credencial ni virtuales; el nombre repetido lleva el proveedor delante.
    assert ids == ["deepseek:deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v4-flash-free",
                   "nemotron-3-ultra-free", "opencode-free:deepseek-v4-pro"]
    assert body["default"] == "deepseek-v4-flash"
    flash = next(m for m in body["models"] if m["id"] == "deepseek-v4-flash")
    assert flash["name"] == "DeepSeek V4 Flash" and flash["free"] is False and "_model" not in flash
    free = next(m for m in body["models"] if m["id"] == "nemotron-3-ultra-free")
    assert free == {
        "id": "nemotron-3-ultra-free", "name": "Nemotron 3 Ultra", "provider": "opencode-free",
        "provider_name": "OpenCode Free", "description": "", "capabilities": [], "free": True, "available": True,
    }
    pro = next(m for m in body["models"] if m["id"] == "deepseek:deepseek-v4-pro")
    assert pro["capabilities"] == ["reasoning", "tools"]


def test_saldo_del_proveedor(dyn, providers):
    body = dyn.get("/api/v1/models", headers=HEADERS).json()
    assert body["providers"] == [
        {"id": "deepseek", "name": "DeepSeek", "free": False, "credit": {"status": "ok", "balance": "4.21", "currency": "USD"}},
        {"id": "opencode-free", "name": "OpenCode Free", "free": True},
    ]
    dyn.get("/api/v1/models", headers=HEADERS)
    assert providers.calls == 1  # se reutiliza durante `credit_ttl`


@pytest.mark.parametrize("balance, status, expected", [
    ({"is_available": False, "balance_infos": [{"currency": "CNY", "total_balance": "0.00"}]}, 200,
     {"status": "empty", "balance": "0.00", "currency": "CNY"}),
    ({"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "0.35"}]}, 200,
     {"status": "low", "balance": "0.35", "currency": "USD"}),
    ({"is_available": False, "balance_infos": [{"currency": "USD", "total_balance": "-0.000012"}]}, 200,
     {"status": "empty", "balance": "0.00", "currency": "USD"}),
    ({}, 401, {"status": "unknown"}),
])
def test_estados_de_saldo(hermes, providers, balance, status, expected):
    hermes.model_options = OPTIONS
    providers.balance, providers.status = balance, status
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        body = c.get("/api/v1/models", headers=HEADERS).json()
    assert body["providers"][0]["credit"] == expected


def test_sin_clave_no_hay_saldo(hermes):
    hermes.model_options = OPTIONS
    with make_client(hermes) as c:
        body = c.get("/api/v1/models", headers=HEADERS).json()
    assert all("credit" not in p for p in body["providers"])


def test_modelo_gratuito_se_usa_con_su_id_de_hermes(dyn, hermes):
    sid = dyn.post("/api/v1/sessions", headers=HEADERS, json={"model": "opencode-free:deepseek-v4-pro"}).json()
    assert sid["model"] == "opencode-free:deepseek-v4-pro"
    hermes.stream_body = sse(("done", {}))
    with dyn.websocket_connect(f"/api/v1/sessions/{sid['id']}/stream", headers=HEADERS) as ws:
        assert ws.receive_json()["model"] == "opencode-free:deepseek-v4-pro"
        ws.send_json(user_msg("msg_1", "hola", sid["id"]))
        recibir_hasta_idle(ws)
    assert hermes.chat_calls()[-1] == {
        "message": "hola", "model": "deepseek-v4-pro", "provider": "opencode-free", "require_model_lock": True,
    }


def test_modelo_fuera_de_hermes_no_se_acepta(dyn):
    resp = dyn.post("/api/v1/sessions", headers=HEADERS, json={"model": "claude-opus"})
    assert resp.status_code == 400 and resp.json()["code"] == "unknown_model"


def test_hermes_sin_lista_usa_la_de_reserva(client):
    body = client.get("/api/v1/models", headers=HEADERS).json()
    assert [m["id"] for m in body["models"]] == ["deepseek-v4-flash", "deepseek-v4-pro"]


def test_origen_estatico_no_consulta_hermes(hermes):
    hermes.model_options = OPTIONS
    with make_client(hermes, model_source="static") as c:
        body = c.get("/api/v1/models", headers=HEADERS).json()
    assert [m["id"] for m in body["models"]] == ["deepseek-v4-flash", "deepseek-v4-pro"]
    assert all(call[1] != "/api/model/options" for call in hermes.calls)


def test_nombres_y_gratuidad():
    assert pretty_name("deepseek-v4-flash-free") == "DeepSeek V4 Flash"
    assert pretty_name("mimo-v2.6-flash-free") == "MiMo V2.6 Flash"
    assert pretty_name("anthropic/claude-sonnet-4") == "Claude Sonnet 4"
    assert is_free("opencode-free", "jev-1.13")
    assert is_free("openrouter", "meta-llama/llama-3:free")
    assert not is_free("deepseek", "deepseek-v4-flash")


SIN_SALDO = {"is_available": False, "balance_infos": [{"currency": "USD", "total_balance": "0.00"}]}


@pytest.fixture
def sin_saldo(hermes, providers):
    hermes.model_options = OPTIONS
    providers.balance = SIN_SALDO
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        yield c


def test_sin_saldo_el_predeterminado_pasa_al_gratuito_equivalente(sin_saldo):
    assert sin_saldo.get("/api/v1/models", headers=HEADERS).json()["default"] == "deepseek-v4-flash-free"
    # También si el móvil pide su preferencia guardada, de un proveedor sin saldo.
    resp = sin_saldo.post("/api/v1/sessions", headers=HEADERS, json={"model": "deepseek-v4-flash"})
    assert resp.json()["model"] == "deepseek-v4-flash-free"


def test_sin_saldo_los_de_pago_no_estan_disponibles(sin_saldo):
    body = sin_saldo.get("/api/v1/models", headers=HEADERS).json()
    disponible = {m["id"]: m["available"] for m in body["models"]}
    assert disponible["deepseek-v4-flash"] is False and disponible["deepseek-v4-flash-free"] is True
    # El proveedor sigue en la lista, con su saldo, para que el móvil diga por qué faltan.
    assert next(p for p in body["providers"] if p["id"] == "deepseek")["credit"]["status"] == "empty"


def test_elegir_a_mano_un_modelo_sin_saldo_se_rechaza(sin_saldo):
    sid = sin_saldo.post("/api/v1/sessions", headers=HEADERS).json()["id"]
    resp = sin_saldo.put(f"/api/v1/sessions/{sid}/model", headers=HEADERS, json={"model": "deepseek-v4-flash"})
    assert resp.status_code == 409 and resp.json()["code"] == "no_credit"
    assert "DeepSeek" in resp.json()["message"]


def test_sesion_en_curso_pasa_al_gratuito_y_conserva_la_sesion_de_hermes(hermes, providers):
    hermes.model_options = OPTIONS
    hermes.stream_body = sse(("done", {}))
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"}, credit_ttl=0,
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            assert ws.receive_json()["model"] == "deepseek-v4-flash"
            providers.balance = SIN_SALDO  # se agota el saldo a mitad de la conversación
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
        cambio = [m for m in recibidos if m.get("type") == "session.state" and m.get("state") == "ready"]
        assert cambio and cambio[0]["model"] == "deepseek-v4-flash-free"
        # Misma sesión de Hermes (mismo historial), con el modelo gratuito.
        assert hermes.chat_calls()[-1] == {
            "message": "hola", "model": "deepseek-v4-flash-free", "provider": "opencode-free", "require_model_lock": True,
        }
        assert [c[1] for c in hermes.session_calls() if c[0] == "POST" and c[1] == "/api/sessions"] == ["/api/sessions"]
        # Se guarda: al reconectar, `ready` ya anuncia el gratuito.
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            assert ws.receive_json()["model"] == "deepseek-v4-flash-free"


def test_saldo_desconocido_no_cambia_de_modelo(hermes, providers):
    hermes.model_options = OPTIONS
    providers.status = 500
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        assert c.get("/api/v1/models", headers=HEADERS).json()["default"] == "deepseek-v4-flash"


def _respuesta(texto: str, deltas: bool = True) -> bytes:
    events = [("assistant.delta", {"message_id": "m1", "delta": texto[:10]}),
              ("assistant.delta", {"message_id": "m1", "delta": texto[10:]})] if deltas else []
    return sse(*events, ("assistant.completed", {"message_id": "m1", "content": texto}), ("done", {}))


ERROR_403 = "HTTP 403: Error from provider (Console): OpenCode's free tier can only be used from within OpenCode"


def test_error_del_proveedor_no_llega_al_movil_y_se_reintenta_con_otro(hermes, providers):
    hermes.model_options = OPTIONS
    providers.balance = SIN_SALDO
    hermes.stream_by_model = {
        "deepseek-v4-flash-free": _respuesta(ERROR_403),
        "nemotron-3-ultra-free": _respuesta("pong, ¿en qué te ayudo?"),
    }
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            assert ws.receive_json()["model"] == "deepseek-v4-flash-free"
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
        textos = [m["content"]["text"] for m in recibidos if m["type"] == "message.agent"]
        assert all("HTTP 403" not in t for t in textos)
        assert textos[-1] == "pong, ¿en qué te ayudo?"
        estados = [(m["state"], m.get("model")) for m in recibidos if m["type"] == "session.state"]
        assert ("ready", "nemotron-3-ultra-free") in estados and estados[-1] == ("idle", None)
        # El que falló sale de la lista del móvil y el predeterminado ya no lo usa.
        body = c.get("/api/v1/models", headers=HEADERS).json()
        assert "deepseek-v4-flash-free" not in [m["id"] for m in body["models"]]
        assert body["default"] == "nemotron-3-ultra-free"


def test_sin_modelos_que_funcionen_se_informa_con_un_error(hermes, providers):
    hermes.model_options = OPTIONS
    providers.balance = SIN_SALDO
    hermes.stream_body = _respuesta(ERROR_403, deltas=False)
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
    errores = [m for m in recibidos if m["type"] == "error"]
    assert len(errores) == 1 and errores[0]["code"] == "model_unavailable"
    assert not [m for m in recibidos if m["type"] == "message.agent"]
    assert len(hermes.chat_calls()) == 3  # MAX_MODEL_ATTEMPTS


def test_respuesta_normal_que_empieza_como_un_error_no_se_confunde():
    from agentia_gateway.catalog import may_be_provider_error, provider_error
    assert provider_error(ERROR_403) == 403
    assert provider_error("API call failed after 3 retries: HTTP 500: Internal server error") == 500
    assert provider_error("HTTP es el protocolo de la web") is None
    assert may_be_provider_error("HTT") and may_be_provider_error("HTTP 4")
    assert not may_be_provider_error("Hola, ")


def test_preferidos_y_ocultos_persisten(hermes, tmp_path):
    hermes.model_options = OPTIONS
    db = str(tmp_path / "gw.db")
    with make_client(hermes, db_path=db, preferred_models=("nemotron-3-ultra-free",)) as c:
        assert c.get("/api/v1/models", headers=HEADERS).status_code == 200
    from agentia_gateway.storage import SessionRegistry
    reg = SessionRegistry(db)
    reg.set_setting("hidden_models", ["nemotron-3-ultra-free"])
    reg.close()
    with make_client(hermes, db_path=db) as c:
        ids = [m["id"] for m in c.get("/api/v1/models", headers=HEADERS).json()["models"]]
        assert "nemotron-3-ultra-free" not in ids
        assert c.post("/api/v1/sessions", headers=HEADERS, json={"model": "nemotron-3-ultra-free"}).status_code == 400


RATE_LIMIT_FALLO = (
    "OpenAI rate-limited every one of 6 attempts — it looks temporarily unavailable. Wait a moment "
    "and try again. To avoid this in future, add a backup provider with `hermes fallback add`.\n\n"
    "Provider said: Rate limit reached for gpt-6-luna in organization org-x on tokens per min (TPM): "
    "Limit 200000, Used 123554, Requested 82449. Please try again in 1.8s."
)


def _turno_fallido(texto: str) -> bytes:
    """Turno que Hermes ≥ 0.21.5 da por fallido: texto explicativo y `completed: false`, sin deltas."""
    return sse(("assistant.completed", {"message_id": "m1", "content": texto, "completed": False,
                                        "partial": False, "interrupted": False}),
               ("run.failed", {"message_id": "m1"}), ("done", {}))


@pytest.fixture
def esperas(monkeypatch) -> list[float]:
    from agentia_gateway import app as app_module
    registro: list[float] = []

    async def _sleep(seconds: float) -> None:
        registro.append(seconds)

    monkeypatch.setattr(app_module, "_sleep", _sleep)
    return registro


def test_limite_de_uso_espera_y_repite_con_el_mismo_modelo(hermes, providers, esperas):
    hermes.model_options = OPTIONS
    hermes.stream_by_model = {"deepseek-v4-flash": [_turno_fallido(RATE_LIMIT_FALLO), _respuesta("pong")]}
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
        textos = [m["content"]["text"] for m in recibidos if m["type"] == "message.agent"]
        assert textos[-1] == "pong" and all("rate-limited" not in t for t in textos)
        assert esperas == [pytest.approx(2.8)]
        assert [call["model"] for call in hermes.chat_calls()] == ["deepseek-v4-flash"] * 2
        # Sin cambio de modelo ni modelo marcado como caído.
        assert not [m for m in recibidos if m["type"] == "session.state" and m["state"] == "ready"]
        assert c.get("/api/v1/models", headers=HEADERS).json()["default"] == "deepseek-v4-flash"


def test_limite_de_uso_persistente_pasa_a_otro_modelo(hermes, providers, esperas):
    hermes.model_options = OPTIONS
    hermes.stream_by_model = {
        "deepseek-v4-flash": _turno_fallido(RATE_LIMIT_FALLO),
        "deepseek-v4-flash-free": _respuesta("pong desde el gratuito"),
    }
    with make_client(hermes, provider_keys={"deepseek": "sk-deepseek"},
                     provider_transport=httpx.MockTransport(providers.handler)) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
    textos = [m["content"]["text"] for m in recibidos if m["type"] == "message.agent"]
    assert textos[-1] == "pong desde el gratuito"
    assert len(esperas) == 2  # RATE_LIMIT_RETRIES
    assert [call["model"] for call in hermes.chat_calls()] == ["deepseek-v4-flash"] * 3 + ["deepseek-v4-flash-free"]


def test_turno_fallido_por_otra_causa_llega_al_movil(hermes, esperas):
    hermes.model_options = OPTIONS
    hermes.stream_body = _turno_fallido("Se alcanzó el máximo de iteraciones.")
    with make_client(hermes) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibidos = recibir_hasta_idle(ws)
    assert [m["content"]["text"] for m in recibidos if m["type"] == "message.agent"] == ["Se alcanzó el máximo de iteraciones."]
    assert len(hermes.chat_calls()) == 1 and esperas == []


def test_espera_pedida_por_el_proveedor():
    from agentia_gateway.catalog import RATE_LIMITED, failed_turn_status, retry_after_seconds
    assert retry_after_seconds(RATE_LIMIT_FALLO) == pytest.approx(1.8)
    assert retry_after_seconds("Please try again in 250ms") == pytest.approx(0.25)
    assert retry_after_seconds("resets in 2m") == 120
    assert retry_after_seconds("sin espera") is None
    assert failed_turn_status(RATE_LIMIT_FALLO) == RATE_LIMITED
    assert failed_turn_status(ERROR_403) == 403
    assert failed_turn_status("Se alcanzó el máximo de iteraciones.") is None
