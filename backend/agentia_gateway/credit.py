"""Saldo de los proveedores de modelos que permiten consultarlo (doc 39 §2).

Solo lectura y con la clave de API del propio proveedor, que nunca sale del gateway. Cada consulta
se reutiliza `credit_ttl` segundos. Un proveedor sin consulta conocida no tiene entrada: el móvil
muestra entonces solo si es gratuito o de pago.

OpenAI y Anthropic no dan el saldo por API, pero sí el gasto con una Admin key. El administrador apunta
en `/admin` el saldo que ve en la web (`budget`: importe y momento) y el saldo se estima como ese importe
menos el gasto desde entonces. El gasto va por días y con retraso: es aproximado.

Claves (`config.CREDIT_KEY_ENV`): DeepSeek, Kimi y Novita, la misma de la API; OpenRouter, la de gestión
(`/credits`) o, si no, la normal (solo sabe el restante si la clave tiene límite); xAI, una clave de
gestión y el id del equipo (`XAI_TEAM_ID`).
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation

import httpx

log = logging.getLogger("gateway.credit")

# Estados que ve el móvil.
OK, LOW, EMPTY, UNKNOWN = "ok", "low", "empty", "unknown"


def _decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _credit(balance: Decimal | None, currency: str | None, available: bool, low: float) -> dict:
    if balance is None:
        status = OK if available else EMPTY
    elif not available or balance <= 0:
        status = EMPTY
    elif balance < Decimal(str(low)):
        status = LOW
    else:
        status = OK
    credit: dict = {"status": status}
    if balance is not None:
        # `+ 0` quita el signo de un cero negativo (un resto de -0,00001 no debe verse como «-0.00»).
        credit["balance"] = f"{balance.quantize(Decimal('0.01')) + 0}"
    if currency:
        credit["currency"] = currency
    return credit


async def _deepseek(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                    extra: dict | None = None) -> dict:
    """`GET https://api.deepseek.com/user/balance` → `is_available` y un saldo por moneda."""
    resp = await client.get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    body = resp.json()
    infos = [i for i in body.get("balance_infos") or [] if isinstance(i, dict)]
    # Si hay varias monedas se muestra la de mayor saldo (normalmente solo hay una).
    best = max(infos, key=lambda i: _decimal(i.get("total_balance")) or Decimal(0), default=None)
    balance = _decimal(best.get("total_balance")) if best else None
    return _credit(balance, best.get("currency") if best else None, bool(body.get("is_available")), low)


async def _openrouter(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None) -> dict:
    """`GET https://openrouter.ai/api/v1/credits` → créditos comprados menos consumidos (USD)."""
    resp = await client.get("https://openrouter.ai/api/v1/credits", headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    data = resp.json().get("data") or {}
    total, used = _decimal(data.get("total_credits")), _decimal(data.get("total_usage"))
    balance = total - used if total is not None and used is not None else None
    return _credit(balance, "USD", balance is None or balance > 0, low)


async def _openrouter_any(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                          extra: dict | None = None) -> dict:
    """Clave de gestión → `/credits`. Clave normal (403) → `GET /api/v1/key`: lo que le queda a la clave
    si tiene límite de gasto (`limit_remaining`); sin límite no se sabe el saldo de la cuenta."""
    try:
        return await _openrouter(client, key, low)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (401, 403):
            raise
    resp = await client.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    data = resp.json().get("data") or {}
    remaining = _decimal(data.get("limit_remaining")) if data.get("limit_remaining") is not None else None
    if remaining is None:
        return {"status": UNKNOWN}
    return {**_credit(remaining, "USD", remaining > 0, low), "estimated": True}


async def _kimi(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                extra: dict | None = None, base: str = "https://api.moonshot.ai", currency: str = "USD") -> dict:
    """`GET /v1/users/me/balance` → `available_balance` (≤ 0: no se puede usar)."""
    resp = await client.get(f"{base}/v1/users/me/balance", headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    data = resp.json().get("data") or {}
    balance = _decimal(data.get("available_balance"))
    return _credit(balance, currency, balance is None or balance > 0, low)


async def _kimi_cn(client, key, low, budget=None, extra=None) -> dict:
    return await _kimi(client, key, low, base="https://api.moonshot.cn", currency="CNY")


async def _novita(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                  extra: dict | None = None) -> dict:
    """`GET /openapi/v1/billing/balance/detail` → `availableBalance` en diezmilésimas de USD."""
    resp = await client.get("https://api.novita.ai/openapi/v1/billing/balance/detail",
                            headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    raw = _decimal(resp.json().get("availableBalance"))
    balance = raw / 10_000 if raw is not None else None
    return _credit(balance, "USD", balance is None or balance > 0, low)


async def _xai(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
               extra: dict | None = None) -> dict:
    """Clave de gestión: `GET management-api.x.ai/v1/billing/teams/{team}/prepaid/balance`. `total.val` va en
    céntimos y en negativo (10 $ = "-1000"). xAI descuenta el gasto al cerrar el ciclo: puede ir por encima."""
    team = (extra or {}).get("XAI_TEAM_ID", "").strip()
    if not team:
        return {"status": UNKNOWN}
    resp = await client.get(f"https://management-api.x.ai/v1/billing/teams/{team}/prepaid/balance",
                            headers={"Authorization": f"Bearer {key}"})
    resp.raise_for_status()
    cents = _decimal(((resp.json().get("total") or {}).get("val")))
    balance = -cents / 100 if cents is not None else None
    return {**_credit(balance, "USD", balance is None or balance > 0, low), "estimated": True}


async def _spend_since(client: httpx.AsyncClient, url: str, headers: dict, params: dict, cents: bool) -> Decimal:
    """Suma `data[].results[].amount` de un informe de costes paginado (OpenAI: `{value}` en USD;
    Anthropic: texto en céntimos)."""
    spent, page = Decimal(0), None
    for _ in range(20):
        query = {**params, **({"page": page} if page else {})}
        resp = await client.get(url, headers=headers, params=query)
        resp.raise_for_status()
        body = resp.json()
        for bucket in body.get("data") or []:
            for result in bucket.get("results") or []:
                amount = result.get("amount")
                value = _decimal(amount.get("value") if isinstance(amount, dict) else amount) or Decimal(0)
                spent += value / 100 if cents else value
        page = body.get("next_page")
        if not body.get("has_more") or not page:
            break
    return spent


def _budget_credit(spent: Decimal, since: int, budget: dict | None, low: float) -> dict:
    spent_text = f"{spent.quantize(Decimal('0.01')) + 0}"
    amount = _decimal(budget.get("amount")) if budget else None
    if amount is None:
        return {"status": UNKNOWN, "currency": "USD", "spent": spent_text, "spent_since": since}
    balance = amount - spent
    return {**_credit(balance, "USD", balance > 0, low), "spent": spent_text, "spent_since": since, "estimated": True}


async def _anthropic(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                     extra: dict | None = None) -> dict:
    """Admin key (`sk-ant-admin…`): `GET /v1/organizations/cost_report` → gasto desde `budget["since"]`."""
    since = int(budget["since"]) if budget else int(time.time()) - 30 * 86_400
    start = time.strftime("%Y-%m-%dT00:00:00Z", time.gmtime(since))
    spent = await _spend_since(
        client, "https://api.anthropic.com/v1/organizations/cost_report",
        {"x-api-key": key, "anthropic-version": "2023-06-01"}, {"starting_at": start, "bucket_width": "1d", "limit": 31},
        cents=True)
    return _budget_credit(spent, since, budget, low)


async def _openai(client: httpx.AsyncClient, key: str, low: float, budget: dict | None = None,
                  extra: dict | None = None) -> dict:
    """`GET https://api.openai.com/v1/organization/costs` (Admin key) → gasto desde `budget["since"]`
    (o los últimos 30 días si no hay saldo apuntado). Saldo = `budget["amount"]` − gasto."""
    since = int(budget["since"]) if budget else int(time.time()) - 30 * 86_400
    spent = await _spend_since(
        client, "https://api.openai.com/v1/organization/costs", {"Authorization": f"Bearer {key}"},
        {"start_time": since, "bucket_width": "1d", "limit": 180}, cents=False)
    return _budget_credit(spent, since, budget, low)


CHECKERS: dict[str, Callable[..., Awaitable[dict]]] = {
    "deepseek": _deepseek,
    "openrouter": _openrouter_any,
    "openai-api": _openai,
    "anthropic": _anthropic,
    "kimi-coding": _kimi,
    "kimi-coding-cn": _kimi_cn,
    "novita": _novita,
    "xai": _xai,
}

# Proveedores cuyo saldo se estima con el gasto y un saldo apuntado en /admin.
BUDGET_PROVIDERS = frozenset({"openai-api", "anthropic"})


class CreditMonitor:
    def __init__(
        self,
        keys: dict[str, str],
        ttl: "float | Callable[[], float]" = 120.0,
        low_threshold: "float | Callable[[], float]" = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        extras: dict[str, str] | None = None,
    ):
        self._keys = {p: k for p, k in keys.items() if p in CHECKERS and k}
        self._extras = dict(extras or {})
        self._ttl = ttl
        self._low = low_threshold
        self._clock = clock
        self._cache: dict[str, tuple[float, dict]] = {}
        self._budgets: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0), transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    def invalidate(self) -> None:
        """Olvida los saldos guardados: la próxima consulta va al proveedor."""
        self._cache.clear()

    def supports(self, provider: str) -> bool:
        return provider in self._keys

    def set_keys(self, keys: dict[str, str], extras: dict[str, str] | None = None) -> None:
        """Cambia las claves en caliente (pestaña Proveedores de /admin)."""
        self._keys = {p: k for p, k in keys.items() if p in CHECKERS and k}
        self._extras = dict(extras or {})
        self.invalidate()

    def set_budgets(self, budgets: dict[str, dict]) -> None:
        """Saldos apuntados a mano (`{"amount": "50.00", "since": epoch}`) de los proveedores sin consulta de saldo."""
        self._budgets = {p: b for p, b in budgets.items() if isinstance(b, dict)}
        self.invalidate()

    @property
    def budgets(self) -> dict[str, dict]:
        return dict(self._budgets)

    async def credits(self, providers: list[str]) -> dict[str, dict]:
        """Saldo de los [providers] que se sabe consultar; los fallos quedan como `unknown`."""
        wanted = [p for p in providers if p in self._keys]
        async with self._lock:
            now = self._clock()
            ttl = self._ttl() if callable(self._ttl) else self._ttl
            stale = [p for p in wanted if p not in self._cache or now - self._cache[p][0] >= ttl]
            results = await asyncio.gather(*(self._check(p) for p in stale))
            for provider, credit in zip(stale, results):
                self._cache[provider] = (now, credit)
            return {p: self._cache[p][1] for p in wanted}

    async def _check(self, provider: str) -> dict:
        try:
            low = self._low() if callable(self._low) else self._low
            return await CHECKERS[provider](self._client, self._keys[provider], low, self._budgets.get(provider),
                                            extra=self._extras)
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
            # Sin detalles de la respuesta: podría contener datos de la cuenta.
            log.warning("no se pudo consultar el saldo de %s: %s", provider, type(exc).__name__)
            return {"status": UNKNOWN}
