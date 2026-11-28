"""Saldo de más proveedores (credit.py): OpenRouter, Anthropic, Kimi, Novita y xAI."""

import asyncio
import json

import httpx

from agentia_gateway.credit import CreditMonitor


def monitor(routes: dict, keys: dict, **kw) -> CreditMonitor:
    def handler(request: httpx.Request) -> httpx.Response:
        for prefix, response in routes.items():
            if str(request.url).startswith(prefix):
                return response(request) if callable(response) else response
        return httpx.Response(404)
    return CreditMonitor(keys, transport=httpx.MockTransport(handler), **kw)


def consultar(m: CreditMonitor, provider: str) -> dict:
    return asyncio.run(m.credits([provider]))[provider]


def test_openrouter_con_clave_de_gestion():
    m = monitor({"https://openrouter.ai/api/v1/credits": httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 2.5}})},
                {"openrouter": "k"})
    assert consultar(m, "openrouter") == {"status": "ok", "balance": "7.50", "currency": "USD"}


def test_openrouter_con_clave_normal_usa_su_limite():
    m = monitor({
        "https://openrouter.ai/api/v1/credits": httpx.Response(403),
        "https://openrouter.ai/api/v1/key": httpx.Response(200, json={"data": {"limit": 5, "limit_remaining": 0}}),
    }, {"openrouter": "k"})
    assert consultar(m, "openrouter")["status"] == "empty"


def test_openrouter_clave_normal_sin_limite_no_se_sabe():
    m = monitor({
        "https://openrouter.ai/api/v1/credits": httpx.Response(403),
        "https://openrouter.ai/api/v1/key": httpx.Response(200, json={"data": {"limit": None, "limit_remaining": None}}),
    }, {"openrouter": "k"})
    assert consultar(m, "openrouter") == {"status": "unknown"}


def test_anthropic_gasto_en_centimos_con_saldo_apuntado():
    vistos = []

    def cost(request):
        vistos.append(request)
        return httpx.Response(200, json={"data": [{"results": [{"amount": "123.45", "currency": "USD"}]},
                                                  {"results": [{"amount": "76.55", "currency": "USD"}]}],
                                         "has_more": False, "next_page": None})
    m = monitor({"https://api.anthropic.com/v1/organizations/cost_report": cost}, {"anthropic": "sk-ant-admin-x"})
    m.set_budgets({"anthropic": {"amount": "10.00", "since": 1790726400}})
    credit = consultar(m, "anthropic")
    assert credit["balance"] == "8.00" and credit["spent"] == "2.00" and credit["estimated"]
    assert vistos[0].headers["x-api-key"] == "sk-ant-admin-x" and "starting_at=2026-09-30" in str(vistos[0].url)


def test_kimi_y_novita():
    m = monitor({
        "https://api.moonshot.ai/v1/users/me/balance": httpx.Response(200, json={"data": {"available_balance": 0.4}}),
        "https://api.novita.ai/openapi/v1/billing/balance/detail": httpx.Response(200, json={"availableBalance": "1000000"}),
    }, {"kimi-coding": "k", "novita": "n"})
    assert consultar(m, "kimi-coding") == {"status": "low", "balance": "0.40", "currency": "USD"}
    assert consultar(m, "novita") == {"status": "ok", "balance": "100.00", "currency": "USD"}


def test_xai_necesita_equipo_y_niega_el_libro():
    ruta = "https://management-api.x.ai/v1/billing/teams/eq1/prepaid/balance"
    m = monitor({ruta: httpx.Response(200, json={"total": {"val": "-1000"}})}, {"xai": "k"})
    assert consultar(m, "xai") == {"status": "unknown"}
    m.set_keys({"xai": "k"}, {"XAI_TEAM_ID": "eq1"})
    assert consultar(m, "xai") == {"status": "ok", "balance": "10.00", "currency": "USD", "estimated": True}


def test_clave_de_consumo_desde_admin_vale_al_momento(hermes, tmp_path):
    from agentia_gateway.admin import hash_password

    from .conftest import make_client
    from .test_admin import basic

    auth = basic("clave-admin")
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=hash_password("clave-admin"), environ={}) as c:
        resp = c.post("/admin/api/env", headers={**auth, "X-Admin": "1"}, json={"name": "NOVITA_API_KEY", "value": "clave-novita-secreta"})
        assert resp.json()["pending"] == []  # no hace falta reiniciar
        v = next(x for x in resp.json()["vars"] if x["name"] == "NOVITA_API_KEY")
        assert v["configured"] and v["live"] and v["provider"] == "novita" and "value" not in v
        assert json.dumps(resp.json()).count("clave-novita-secreta") == 0
