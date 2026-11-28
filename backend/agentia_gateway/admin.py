"""Página de administración del gateway (`/admin`).

Protegida con autenticación HTTP Basic (cualquier usuario; la contraseña se compara con el hash SHA-256
de `GATEWAY_ADMIN_PASSWORD_HASH`). Sin ese hash la página no existe (404). Pensada para la LAN: el
proxy la publica con TLS junto a `/api/v1/`.

Permite ver el estado (Hermes, lista de modelos, saldo, sesiones), probar un modelo con un turno real
en una sesión de Hermes que se borra después, elegir preferidos, ocultos y el predeterminado, y ver
las métricas de consumo por turno (`metrics.py`; también en CSV). Las
peticiones que cambian algo exigen la cabecera `X-Admin: 1`, que un formulario de otra web no puede
enviar sin permiso CORS.
"""

import asyncio
import base64
import functools
import hashlib
import hmac
import os
import io
import logging
import time
from pathlib import Path
from urllib.parse import urlencode

import segno

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import protocol
from .agents import AgentDirectory, AgentError
from .auth import AuthError, DeviceAuth
from .catalog import ModelCatalog, provider_error
from .credit import BUDGET_PROVIDERS, CreditMonitor
from .hermes_adapter import HermesAdapter, HermesError
from .metrics import summarize, to_csv
from .envconfig import ENV_GROUPS, EnvConfig, EnvError
from .netguard import CLIENT_IP, Limiter
from .security import SecurityLog
from .sessions import SessionStore
from .config import Settings
from .runtime_config import GROUPS, ConfigError, RuntimeConfig
from .storage import SessionRegistry

# Proveedores sin consulta de saldo por API cuyo saldo se estima con un importe apuntado a mano.


log = logging.getLogger("gateway.admin")

_PAGE = Path(__file__).with_name("admin.html")
_TEST_PROMPT = "Responde solo con la palabra: pong"


def _public_base(request: Request) -> str:
    """Dirección con la que se abrió /admin (tras el proxy: `X-Forwarded-Proto` y `Host`)."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    """Hash con sal para `GATEWAY_ADMIN_PASSWORD_HASH`: `scrypt$<sal hex>$<hash hex>`."""
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


@functools.lru_cache(maxsize=32)
def _verify_cached(password: str, password_hash: str) -> bool:
    if password_hash.startswith("scrypt$"):
        try:
            _, salt_hex, digest_hex = password_hash.split("$")
            digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
        except ValueError:
            return False
        return hmac.compare_digest(digest.hex(), digest_hex)
    # Compatibilidad: SHA-256 hex sin sal (instalaciones antiguas). Mejor regenerar con scrypt.
    return hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), password_hash)


def verify_password(password: str, password_hash: str) -> bool:
    return bool(password) and bool(password_hash) and _verify_cached(password, password_hash)


def register_admin(
    app: FastAPI,
    password_hash: str,
    catalog: ModelCatalog,
    credit: CreditMonitor,
    hermes: HermesAdapter,
    registry: SessionRegistry,
    store: SessionStore,
    auth: DeviceAuth,
    config: RuntimeConfig | None = None,
    settings: Settings | None = None,
    limiter: Limiter | None = None,
    env_config: EnvConfig | None = None,
    security: "SecurityLog | None" = None,
    agents: AgentDirectory | None = None,
) -> None:
    if not password_hash:
        return  # desactivada

    failures: dict[str, float] = {}  # último fallo por IP, para frenar la fuerza bruta

    async def check(request: Request, mutating: bool = False) -> Response | None:
        """`None` si la petición está autorizada; si no, la respuesta que hay que devolver."""
        header = request.headers.get("authorization", "")
        password = ""
        if header.lower().startswith("basic "):
            try:
                password = base64.b64decode(header[6:]).decode().partition(":")[2]
            except (ValueError, UnicodeDecodeError):
                password = ""
        if not verify_password(password, password_hash):
            client = request.scope.get(CLIENT_IP) or (request.client.host if request.client else "?")
            if password:
                if limiter is not None:
                    limiter.fail(client, "admin")
                # Frena los intentos por fuerza bruta sin bloquear al usuario legítimo.
                last = failures.get(client, 0.0)
                failures[client] = time.monotonic()
                await asyncio.sleep(2.0 if time.monotonic() - last < 10 else 0.5)
                log.warning("admin: contraseña incorrecta desde %s", client)
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="hermes-pocket-gateway", charset="UTF-8"'})
        if mutating and request.headers.get("x-admin") != "1":
            return JSONResponse({"code": "forbidden", "message": "Falta la cabecera X-Admin"}, status_code=403)
        return None

    def model_row(m: dict) -> dict:
        down = catalog.down(m)
        if catalog.hidden(m):
            state = "hidden"
        elif not catalog.has_credit(m):
            state = "no_credit"
        elif down is not None:
            state = "down"
        else:
            state = "ok"
        return {
            **{k: v for k, v in m.items() if not k.startswith("_")},
            "hermes_id": m["_model"],
            "state": state,
            "down": down,
        }

    async def state() -> dict:
        await catalog.refresh()
        credits = await catalog.refresh_credits()
        return {
            "model_source": catalog.source,
            "hermes_ok": catalog.loaded_at_wall is not None,
            "models_loaded_at": catalog.loaded_at_wall,
            "default": catalog.default_id,
            "configured_default": catalog.configured_default,
            "preferred": catalog.preferred,
            "hidden": catalog.hidden_ids,
            "providers": [
                {**p, "credit": credits.get(p["id"]), "credit_supported": credit.supports(p["id"]),
                 "budget": credit.budgets.get(p["id"]), "budget_supported": p["id"] in BUDGET_PROVIDERS}
                for p in catalog.providers
            ],
            "models": [model_row(m) for m in catalog.all_models()],
            "sessions": {"registered": registry.count(), "connected": sum(1 for s in store.all() if s.connected)},
            "devices": devices(),
            "security": {
                "blocked": limiter.describe()["blocked"] if limiter is not None else [],
                **(security.describe(100) if security is not None else {"events": [], "networks": []}),
            },
            "now": time.time(),
        }

    def devices() -> list[dict]:
        per_device = registry.sessions_by_device()
        connected = {s.device_id for s in store.all() if s.connected}
        networks = registry.device_networks()  # de más a menos reciente
        last_network: dict[str, dict] = {}
        for n in networks:
            last_network.setdefault(n["device_id"], n)
        return [
            {**d, "sessions": per_device.get(d["id"], 0), "connected": d["id"] in connected,
             "last_ip": last_network.get(d["id"], {}).get("last_ip"),
             "networks": sum(1 for n in networks if n["device_id"] == d["id"])}
            for d in auth.devices()
        ]

    def clean_name(raw) -> str | None:
        name = " ".join(str(raw or "").split())[:60]
        return name or None

    @app.post("/admin/api/devices", include_in_schema=False)
    async def admin_create_device(request: Request) -> Response:
        """Nuevo token de dispositivo. Es la única vez que se devuelve en claro."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        name = clean_name((await _json(request)).get("name"))
        if name is None:
            return JSONResponse({"code": "invalid_request", "message": "Falta el nombre"}, status_code=400)
        token, device_id = auth.create(name)
        log.info("admin: token creado para «%s» (%s)", name, device_id)
        return JSONResponse({"token": token, "id": device_id, "state": await state()}, headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/devices/pair", include_in_schema=False)
    async def admin_pair_device(request: Request) -> Response:
        """Código de emparejamiento de un solo uso y su QR (`agentia://pair?url=…&code=…`) para la app."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        name = clean_name((await _json(request)).get("name"))
        if name is None:
            return JSONResponse({"code": "invalid_request", "message": "Falta el nombre"}, status_code=400)
        try:
            code, ttl = auth.create_pairing(name)
        except AuthError as exc:
            return JSONResponse({"code": exc.code, "message": str(exc)}, status_code=429)
        base = (settings.public_url if settings else "") or _public_base(request)
        uri = "agentia://pair?" + urlencode({"url": base, "code": code})
        qr = segno.make(uri, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff", xmldecl=False, svgns=True)
        log.info("admin: código de emparejamiento para «%s»", name)
        return JSONResponse({"code": code, "url": base, "uri": uri, "qr_svg": buf.getvalue().decode(), "expires_in": int(ttl)},
                            headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/devices/rename", include_in_schema=False)
    async def admin_rename_device(request: Request) -> Response:
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        body = await _json(request)
        name = clean_name(body.get("name"))
        if name is None or not auth.rename(str(body.get("id", "")), name):
            return JSONResponse({"code": "invalid_request", "message": "No se puede renombrar"}, status_code=400)
        return JSONResponse(await state())

    @app.post("/admin/api/devices/delete", include_in_schema=False)
    async def admin_delete_device(request: Request) -> Response:
        """Elimina (anula) un token y corta al momento las conexiones de ese dispositivo."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        device_id = str((await _json(request)).get("id", ""))
        name = next((d["name"] for d in auth.devices() if d["id"] == device_id), None)
        if not auth.delete(device_id):
            return JSONResponse({"code": "not_found", "message": "Dispositivo desconocido"}, status_code=404)
        if security is not None:
            security.device_deleted(device_id, name, request.scope.get(CLIENT_IP))
        for session in store.all():
            if session.device_id == device_id:
                await session.close(protocol.CLOSE_INVALID_CREDENTIAL)
        log.info("admin: token eliminado (%s)", device_id)
        return JSONResponse(await state())

    @app.get("/admin", include_in_schema=False)
    async def admin_page(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        return HTMLResponse(_PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    @app.get("/admin/api/state", include_in_schema=False)
    async def admin_state(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        return JSONResponse(await state(), headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/refresh", include_in_schema=False)
    async def admin_refresh(request: Request) -> Response:
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        credit.invalidate()
        await catalog.refresh(force=True)
        return JSONResponse(await state())

    @app.post("/admin/api/settings", include_in_schema=False)
    async def admin_settings(request: Request) -> Response:
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"code": "invalid_request", "message": "Se esperaba un objeto"}, status_code=400)
        known = {m["id"] for m in catalog.all_models()}
        preferred = [p for p in body.get("preferred") or [] if isinstance(p, str)]
        hidden = [h for h in body.get("hidden") or [] if isinstance(h, str)]
        default = body.get("default_model")
        if default is not None and (not isinstance(default, str) or default not in known):
            return JSONResponse({"code": "unknown_model", "message": "Predeterminado desconocido"}, status_code=400)
        catalog.configure(preferred, hidden, default)
        log.info("admin: preferidos=%s ocultos=%s predeterminado=%s", preferred, hidden, default)
        return JSONResponse(await state())

    def config_state() -> dict:
        return {
            "groups": GROUPS,
            "options": config.describe() if config else [],
            "changes": registry.config_changes(50),
            "agent_panel_url": (settings.agent_panel_url if settings else "") or None,
        }

    # ─── Agentes (/admin › Agentes) ──────────────────────────────────────────────────────────────

    def agents_unavailable() -> Response:
        return JSONResponse({"code": "unavailable", "message": "Sin lista de agentes"}, status_code=409)

    def audit_agents(what: str) -> None:
        registry.add_config_change(time.time(), "agents", None, what)

    @app.get("/admin/api/agents", include_in_schema=False)
    async def admin_agents(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        if agents is None:
            return agents_unavailable()
        return JSONResponse(agents.describe(), headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/agents", include_in_schema=False)
    async def admin_agents_save(request: Request) -> Response:
        """`{entries: [{id, name, description, enabled, follow?}], autosync?}`: lista completa, en el orden de la app."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if agents is None:
            return agents_unavailable()
        body = await _json(request)
        try:
            agents.replace(body.get("entries"), body.get("autosync") if "autosync" in body else None)
        except AgentError as exc:
            return JSONResponse({"code": "invalid_value", "message": str(exc)}, status_code=400)
        ids = [e["id"] for e in agents.describe()["entries"]]
        audit_agents(f"lista: {', '.join(ids)}; sincronización automática {'sí' if agents.autosync else 'no'}")
        log.info("admin: agentes = %s (autosync=%s)", ids, agents.autosync)
        return JSONResponse(agents.describe())

    @app.post("/admin/api/agents/sync", include_in_schema=False)
    async def admin_agents_sync(request: Request) -> Response:
        """Sincroniza ya con los profiles de Hermes (aunque la automática esté apagada)."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if agents is None:
            return agents_unavailable()
        result = agents.sync()
        if result["added"] or result["removed"]:
            audit_agents(f"sincronizados con Hermes: +{result['added']} -{result['removed']}")
        return JSONResponse({**agents.describe(), "sync": result})

    @app.get("/admin/api/agents/icon", include_in_schema=False)
    async def admin_agent_icon(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        found = agents.icon(request.query_params.get("id", "")) if agents else None
        if found is None:
            return Response(status_code=404)
        return Response(found[0], media_type=found[1], headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/agents/icon", include_in_schema=False)
    async def admin_agent_icon_set(request: Request) -> Response:
        """Cuerpo: la imagen (PNG, JPEG o WebP, hasta 512 KB). `?id=` el agente."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if agents is None:
            return agents_unavailable()
        agent_id = request.query_params.get("id", "")
        try:
            agents.set_icon(agent_id, await request.body())
        except AgentError as exc:
            return JSONResponse({"code": "invalid_value", "message": str(exc)}, status_code=400)
        audit_agents(f"icono propio para {agent_id}")
        return JSONResponse(agents.describe())

    @app.post("/admin/api/agents/icon/delete", include_in_schema=False)
    async def admin_agent_icon_delete(request: Request) -> Response:
        """Quita el icono subido: vuelve el avatar de Hermes, si lo hay."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if agents is None:
            return agents_unavailable()
        agent_id = str((await _json(request)).get("id", ""))
        agents.delete_icon(agent_id)
        audit_agents(f"icono propio retirado de {agent_id}")
        return JSONResponse(agents.describe())

    @app.get("/admin/api/config", include_in_schema=False)
    async def admin_config(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        return JSONResponse(config_state(), headers={"Cache-Control": "no-store"})

    @app.post("/admin/api/config", include_in_schema=False)
    async def admin_config_set(request: Request) -> Response:
        """`{key, value}` cambia un ajuste; `{key, reset: true}` lo devuelve al valor del .env o del código."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if config is None:
            return JSONResponse({"code": "unavailable", "message": "Sin ajustes editables"}, status_code=409)
        body = await _json(request)
        key = str(body.get("key", ""))
        try:
            if body.get("reset"):
                config.reset(key)
                log.info("admin: ajuste %s restablecido", key)
            else:
                value = config.set(key, body.get("value"))
                log.info("admin: ajuste %s = %r", key, value if not isinstance(value, str) else value[:60])
        except ConfigError as exc:
            return JSONResponse({"code": "invalid_value", "message": str(exc)}, status_code=400)
        return JSONResponse(config_state())

    @app.post("/admin/api/budget", include_in_schema=False)
    async def admin_budget(request: Request) -> Response:
        """Saldo actual de un proveedor, copiado de su web: `{provider, amount}`; `amount` vacío lo borra.
        El gateway descuenta desde este momento el gasto que da el proveedor."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        body = await _json(request)
        provider = str(body.get("provider", ""))
        if provider not in BUDGET_PROVIDERS:
            return JSONResponse({"code": "invalid_request", "message": "Proveedor sin saldo estimado"}, status_code=400)
        budgets = credit.budgets
        raw = str(body.get("amount") or "").strip().replace(",", ".")
        if raw:
            try:
                amount = float(raw)
            except ValueError:
                amount = -1
            if amount < 0:
                return JSONResponse({"code": "invalid_request", "message": "Importe no válido"}, status_code=400)
            budgets[provider] = {"amount": f"{amount:.2f}", "since": int(time.time())}
        else:
            budgets.pop(provider, None)
        credit.set_budgets(budgets)
        registry.set_setting("credit_budgets", budgets)
        log.info("admin: saldo apuntado de %s: %s", provider, budgets.get(provider, {}).get("amount", "—"))
        return JSONResponse(await state())

    def env_state(request: Request) -> dict:
        return {
            "groups": ENV_GROUPS,
            "vars": env_config.describe() if env_config else [],
            "pending": env_config.pending() if env_config else [],
            "client_ip": request.scope.get(CLIENT_IP),
        }

    @app.get("/admin/api/env", include_in_schema=False)
    async def admin_env(request: Request) -> Response:
        """Variables de entorno (pestaña «Entorno»); de los secretos, solo si están puestos."""
        if (denied := await check(request)) is not None:
            return denied
        return JSONResponse(env_state(request))

    @app.post("/admin/api/env", include_in_schema=False)
    async def admin_env_set(request: Request) -> Response:
        """`{name, value}` guarda un valor (se aplica al reiniciar); `{name, reset: true}` vuelve al .env."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if env_config is None:
            return JSONResponse({"code": "unavailable", "message": "Sin entorno editable"}, status_code=409)
        body = await _json(request)
        name = str(body.get("name", ""))
        try:
            if body.get("reset"):
                env_config.reset(name)
                log.info("admin: variable %s vuelve al .env", name)
            else:
                env_config.set(name, body.get("value"), request.scope.get(CLIENT_IP))
                log.info("admin: variable %s cambiada (se aplica al reiniciar)", name)
        except EnvError as exc:
            return JSONResponse({"code": "invalid_value", "message": str(exc)}, status_code=400)
        return JSONResponse(env_state(request))

    @app.post("/admin/api/restart", include_in_schema=False)
    async def admin_restart(request: Request) -> Response:
        """Reinicia el Gateway para aplicar el entorno. Corta las conexiones de los móviles unos segundos."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        if env_config is None:
            return JSONResponse({"code": "unavailable", "message": "Sin entorno editable"}, status_code=409)
        log.warning("admin: reinicio pedido desde %s", request.scope.get(CLIENT_IP))
        env_config.restart()
        return JSONResponse({"restarting": True})

    @app.get("/admin/api/security", include_in_schema=False)
    async def admin_security(request: Request) -> Response:
        """Historial de sucesos de seguridad (`?kind=` filtra; `?limit=` hasta 1000)."""
        if (denied := await check(request)) is not None:
            return denied
        try:
            limit = max(1, min(int(request.query_params.get("limit", 200)), 1000))
        except ValueError:
            limit = 200
        data = security.describe(limit, request.query_params.get("kind") or None) if security else {"events": [], "networks": []}
        return JSONResponse(data)

    @app.post("/admin/api/unblock", include_in_schema=False)
    async def admin_unblock(request: Request) -> Response:
        """Quita el bloqueo de una IP: `{ip}`."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        body = await _json(request)
        ip = str(body.get("ip", ""))
        if limiter is None or not limiter.unblock(ip):
            return JSONResponse({"code": "not_found", "message": "Esa IP no está bloqueada"}, status_code=404)
        log.info("admin: IP %s desbloqueada", ip)
        return JSONResponse(await state())

    @app.post("/admin/api/reset", include_in_schema=False)
    async def admin_reset(request: Request) -> Response:
        """Vuelve a dar por disponible un modelo marcado como caído."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        body = await _json(request)
        catalog.mark_ok(str(body.get("model", "")))
        return JSONResponse(await state())

    def metrics_query(request: Request) -> tuple[float, str | None]:
        """`?days=N` (por defecto 7; 0 = todo) y `?session=<id>`."""
        try:
            days = max(0.0, float(request.query_params.get("days", "7")))
        except ValueError:
            days = 7.0
        since = time.time() - days * 86_400 if days else 0.0
        return since, request.query_params.get("session") or None

    @app.get("/admin/api/metrics", include_in_schema=False)
    async def admin_metrics(request: Request) -> Response:
        """Resumen (total, por modelo, por herramienta) y los últimos turnos."""
        if (denied := await check(request)) is not None:
            return denied
        since, session_id = metrics_query(request)
        rows = registry.turn_metrics(since, session_id, limit=20_000)
        return JSONResponse(
            {"summary": summarize(rows), "turns": rows[:100], "count": len(rows)},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/admin/api/metrics.csv", include_in_schema=False)
    async def admin_metrics_csv(request: Request) -> Response:
        if (denied := await check(request)) is not None:
            return denied
        since, session_id = metrics_query(request)
        rows = registry.turn_metrics(since, session_id, limit=20_000)
        return Response(
            to_csv(list(reversed(rows))),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="turnos.csv"', "Cache-Control": "no-store"},
        )

    @app.post("/admin/api/test", include_in_schema=False)
    async def admin_test(request: Request) -> Response:
        """Un turno real con el modelo en una sesión nueva de Hermes, que se borra al terminar."""
        if (denied := await check(request, mutating=True)) is not None:
            return denied
        body = await _json(request)
        entry = catalog.get(str(body.get("model", "")))
        if entry is None:
            return JSONResponse({"code": "unknown_model", "message": "Modelo desconocido"}, status_code=400)
        started = time.monotonic()
        session_id = None
        text, deltas, error = "", "", None
        try:
            session_id = await hermes.create_session()
            async with asyncio.timeout(120):
                async for event, data in hermes.stream_chat(session_id, _TEST_PROMPT, entry):
                    if event == "assistant.completed" and isinstance(data.get("content"), str):
                        text = data["content"]
                    elif event == "assistant.delta" and isinstance(data.get("delta"), str):
                        deltas += data["delta"]
            text = text or deltas
        except (HermesError, TimeoutError) as exc:
            error = getattr(exc, "message", "Sin respuesta en 120 s")
        finally:
            if session_id is not None:
                await hermes.delete_session(session_id)
        status = provider_error(text) if error is None else None
        ok = error is None and status is None and bool(text.strip())
        if ok:
            catalog.mark_ok(entry["id"])
        elif status is not None:
            catalog.mark_failed(entry["id"], status, text.strip())
        log.info("admin: prueba de %s → %s", entry["id"], "ok" if ok else "fallo")
        return JSONResponse({
            "model": entry["id"],
            "ok": ok,
            "seconds": round(time.monotonic() - started, 1),
            "reply": (error or text or "(respuesta vacía)")[:300],
            "state": await state(),
        })


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
