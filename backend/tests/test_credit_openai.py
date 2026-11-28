"""Saldo estimado de OpenAI: importe apuntado en /admin menos el gasto de `/v1/organization/costs`."""

import asyncio

import httpx

from agentia_gateway.credit import CreditMonitor

from .conftest import make_client
from .test_metrics import ADMIN, ADMIN_HASH


class FakeCosts:
    def __init__(self, pages: list[list[float]]):
        self.pages = pages
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        n = int(request.url.params.get("page") or 0)
        buckets = [{"object": "bucket", "results": [{"amount": {"value": v, "currency": "usd"}}]} for v in self.pages[n]]
        more = n + 1 < len(self.pages)
        return httpx.Response(200, json={"object": "page", "data": buckets, "has_more": more,
                                         "next_page": str(n + 1) if more else None})


def _saldo(costs: FakeCosts, budget: dict | None) -> dict:
    monitor = CreditMonitor({"openai-api": "sk-admin-x"}, low_threshold=5, transport=httpx.MockTransport(costs.handler))
    if budget:
        monitor.set_budgets({"openai-api": budget})

    async def consultar():
        try:
            return (await monitor.credits(["openai-api"]))["openai-api"]
        finally:
            await monitor.aclose()

    return asyncio.run(consultar())


def test_saldo_estimado_con_paginas():
    costs = FakeCosts([[1.25, 2.5], [0.25]])
    credit = _saldo(costs, {"amount": "10.00", "since": 1_790_000_000})
    assert credit == {"status": "ok", "balance": "6.00", "currency": "USD", "spent": "4.00",
                      "spent_since": 1_790_000_000, "estimated": True}
    assert costs.requests[0].url.params["start_time"] == "1790000000"
    assert costs.requests[0].headers["authorization"] == "Bearer sk-admin-x"
    assert len(costs.requests) == 2


def test_saldo_bajo_y_agotado():
    assert _saldo(FakeCosts([[7.0]]), {"amount": "10", "since": 1})["status"] == "low"
    assert _saldo(FakeCosts([[12.0]]), {"amount": "10", "since": 1})["status"] == "empty"


def test_sin_saldo_apuntado_solo_gasto():
    credit = _saldo(FakeCosts([[3.0]]), None)
    assert credit["status"] == "unknown" and credit["spent"] == "3.00" and "balance" not in credit


def test_apuntar_saldo_desde_admin(hermes, tmp_path):
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=ADMIN_HASH,
                     provider_keys={"openai-api": "sk-admin-x"},
                     provider_transport=httpx.MockTransport(FakeCosts([[2.0]]).handler)) as c:
        headers = {**ADMIN, "X-Admin": "1"}
        assert c.post("/admin/api/budget", headers=headers, json={"provider": "deepseek", "amount": "5"}).status_code == 400
        assert c.post("/admin/api/budget", headers=headers, json={"provider": "openai-api", "amount": "-1"}).status_code == 400
        state = c.post("/admin/api/budget", headers=headers, json={"provider": "openai-api", "amount": "25,5"}).json()
        from agentia_gateway.storage import SessionRegistry
    reg = SessionRegistry(str(tmp_path / "gw.db"))
    assert reg.setting("credit_budgets")["openai-api"]["amount"] == "25.50"
    reg.close()
    assert "providers" in state
