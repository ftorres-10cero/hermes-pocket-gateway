"""Aplicación FastAPI del gateway (protocolo cliente v1, doc 39).

REST:      POST /api/v1/sessions                      -> {"id": "...", "model": "...", "agent": "..."}
           GET  /api/v1/models                        -> {"models": [...], "default": "...", "providers": [...]}
           GET  /api/v1/agents                        -> {"agents": [...], "default": "default"}
           GET  /api/v1/agents/{id}/icon              -> icono del agente (PNG, JPEG o WebP)
Interno:   POST /internal/v1/approvals                 -> permiso del usuario para una puerta del servidor
           PUT  /api/v1/sessions/{id}/model           -> {"model": "..."}
           POST /api/v1/sessions/{id}/files           -> {"id", "name", "mime", "size"}   (subida, doc 39 §11)
           GET  /api/v1/files/{id}                    -> contenido del fichero
WebSocket: GET  /api/v1/sessions/{id}/stream
"""

import asyncio
import hmac
import json
import logging
import os
import signal
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import unquote

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

from . import protocol
from .agents import DEFAULT_AGENT, AgentDirectory
from .approvals import ApprovalBroker, ApprovalError
from .auth import AuthError, DeviceAuth, parse_bearer
from .admin import register_admin
from .catalog import (
    RATE_LIMITED, ModelCatalog, failed_turn_status, may_be_provider_error, provider_error,
    retry_after_seconds,
)
from .config import Settings, credit_keys
from .credit import CreditMonitor
from .envconfig import EnvConfig, effective_environ
from .files import FileError, FileStore, attachments_note, guess_mime, new_file_id, safe_name
from .hermes_adapter import HermesAdapter, HermesError
from .metrics import TurnRecord
from .netguard import CLIENT_IP, Limiter, NetGuard, parse_networks
from .push import PushHub
from .security import SecurityLog
from .runtime_config import DEFAULT_COMPACT_PROMPT, RuntimeConfig
from .sessions import Session, SessionStore
from .storage import SessionRegistry
from .tools import ToolBridge
from .trace import TraceEmitter

log = logging.getLogger("gateway")

# Eventos de Hermes que indican fallo del turno (los nombres exactos no están verificados: doc 40).
_HERMES_ERROR_EVENTS = {"error", "run.failed", "run.error"}

# Modelos distintos que se prueban en un mismo turno si el proveedor los va rechazando.
MAX_MODEL_ATTEMPTS = 3

# Límite de uso del proveedor (p. ej. TPM de OpenAI): se espera lo que pide y se repite con el
# mismo modelo, como mucho `RATE_LIMIT_RETRIES` veces por turno y si la espera no pasa de
# `RATE_LIMIT_MAX_WAIT` s. Si no, se pasa a otro modelo como con cualquier otro fallo.
RATE_LIMIT_RETRIES = 2
RATE_LIMIT_MAX_WAIT = 60.0
_RATE_LIMIT_MARGIN = 1.0

# Latido del canal de avisos (s) para que proxies y móvil no den la conexión por muerta.
PUSH_PING_S = 25.0

# Espera entre reintentos; sustituible en las pruebas.
_sleep = asyncio.sleep


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def create_app(
    settings: Settings | None = None,
    hermes_transport: httpx.AsyncBaseTransport | None = None,
    provider_transport: httpx.AsyncBaseTransport | None = None,
    environ: dict[str, str] | None = None,
    restart=None,
) -> FastAPI:
    """[environ]: entorno base (el `.env`; por defecto `os.environ`). [restart]: cómo se reinicia el Gateway
    desde /admin (por defecto, terminando el proceso para que Docker lo vuelva a arrancar)."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    base_env = dict(os.environ if environ is None else environ)
    if settings is None:
        try:
            settings = Settings.from_env(effective_environ(base_env, base_env.get("GATEWAY_DB_PATH", Settings.db_path)))
        except ValueError as exc:
            # Un cambio de /admin no válido no debe impedir arrancar: se usa solo el .env.
            log.error("los cambios de entorno de /admin no son válidos (%s): se arranca solo con el .env", exc)
            settings = Settings.from_env(base_env)
    registry = SessionRegistry(settings.db_path)
    env_config = EnvConfig(registry, base_env, restart or _terminate_soon)
    config = RuntimeConfig(settings, registry)  # ajustes editables desde /admin
    # Agentes elegibles (/admin › Agentes). Migra el antiguo ajuste de texto `agents` si no hay lista guardada.
    agent_dir = AgentDirectory(
        registry, settings.hermes_export_dir, settings.agent_icons_dir,
        legacy_agents=(registry.setting("runtime_overrides", {}) or {}).get("agents"),
    )
    auth = DeviceAuth(settings.device_token_hashes, registry, config)
    trusted, admin_networks = parse_networks(settings.trusted_proxies), parse_networks(settings.admin_networks)
    limiter = Limiter(config, admin_networks)
    store = SessionStore(settings.outbox_limit)
    bridge = ToolBridge(store, lambda: config.get("tool_timeout"))
    hermes = HermesAdapter(
        settings.hermes_url, settings.hermes_key, settings.hermes_read_timeout, hermes_transport
    )
    credit = CreditMonitor(
        settings.provider_keys, lambda: config.get("credit_ttl"), lambda: config.get("credit_low_threshold"), provider_transport,
        extras=settings.credit_extras,
    )
    credit.set_budgets(registry.setting("credit_budgets", {}))
    catalog = ModelCatalog(settings, hermes, credit, store=registry, config=config)
    push = PushHub(registry, config)
    push.agent_name = lambda agent_id: next((e["name"] for e in agent_dir.public() if e["id"] == agent_id), None)
    security = SecurityLog(
        registry, push, config,
        names=lambda device_id: next((d["name"] for d in auth.devices() if d["id"] == device_id), device_id),
    )
    limiter.on_fail = security.auth_failed
    limiter.on_block = security.ip_blocked
    approvals = ApprovalBroker(hermes, push, config)
    files = FileStore(settings.files_dir, settings.agent_files_dir, settings.workspace_dir)
    env = TurnEnv(hermes, registry, push=push, config=config, approvals=approvals, files=files)

    def agents() -> list[dict]:
        return agent_dir.public()

    def active_model(model_id: str | None) -> str:
        """El elegido si sigue en la lista permitida; si no (o nunca se eligió), el predeterminado."""
        return catalog.resolve(model_id)["id"]

    async def switch_model(session: Session, entry: dict) -> None:
        """Cambia el modelo de la sesión y lo anuncia con `session.state=ready`. La conversación de
        Hermes es la misma, así que el nuevo modelo recibe todo el historial."""
        registry.set_model(session.id, entry["id"])
        session.model = entry["id"]
        await session.send(protocol.session_state("ready", session.id, entry["id"]))

    class TurnModels:
        """Elección del modelo de cada turno (doc 39 §2): el de la sesión si se puede usar; si no, o si
        el proveedor lo rechaza a mitad de turno, el siguiente que funcione."""

        def __init__(self, session: Session):
            self.session = session
            self.tried: set[str] = set()

        async def first(self) -> dict:
            await catalog.refresh()
            await catalog.refresh_credits()
            entry = catalog.resolve(self.session.model)
            chosen = catalog.fallback_for(entry)
            if chosen["id"] != entry["id"]:
                log.info("sesión %s: %s no se puede usar, pasa a %s", self.session.id, entry["id"], chosen["id"])
                await switch_model(self.session, chosen)
            self.tried.add(chosen["id"])
            return chosen

        async def after_failure(self, entry: dict, status: int, reason: str) -> dict | None:
            """Marca [entry] como caído y devuelve el siguiente a probar, o `None` si no queda ninguno."""
            catalog.mark_failed(entry["id"], status, reason)
            if len(self.tried) >= config.get("model_attempts"):
                return None
            nxt = catalog.fallback_for(entry, exclude=self.tried)
            if nxt["id"] in self.tried:
                return None
            log.info("sesión %s: %s falló (HTTP %s), se reintenta con %s", self.session.id, entry["id"], status, nxt["id"])
            self.tried.add(nxt["id"])
            await switch_model(self.session, nxt)
            # `ready` saca al móvil del estado «ocupado»; el turno sigue con el nuevo modelo.
            await self.session.send(protocol.session_state("busy", self.session.id))
            return nxt

        def succeeded(self, entry: dict) -> None:
            catalog.mark_ok(entry["id"])

    def require_device(request: Request) -> str:
        device_id = auth.verify(parse_bearer(request.headers.get("authorization")))
        if device_id is None:
            limiter.fail(request.scope.get(CLIENT_IP, "?"), request.url.path)
            raise ApiError(401, "invalid_credential", "Credencial de dispositivo no válida")
        security.seen(device_id, request.scope.get(CLIENT_IP, ""))
        return device_id

    async def requested_model(body) -> str | None:
        model = body.get("model") if isinstance(body, dict) else None
        if model is None:
            return None
        await catalog.refresh()
        entry = catalog.get(model) if isinstance(model, str) else None
        if entry is None or catalog.hidden(entry):
            raise ApiError(400, "unknown_model", "Modelo no disponible")
        return entry["id"]

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # La lista de Hermes se pide ya para no hacer esperar a la primera sesión.
        warmup = asyncio.create_task(catalog.refresh())
        yield
        warmup.cancel()
        await hermes.aclose()
        await credit.aclose()
        await push.aclose()
        registry.close()

    app = FastAPI(title="hermes-pocket-gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.auth = auth  # para las pruebas (reloj de los tokens)
    app.state.config = config  # para las pruebas (ajustes de /admin)
    app.state.agents = agent_dir  # para las pruebas (lista de agentes)
    app.add_middleware(NetGuard, trusted=trusted, admin_networks=admin_networks, limiter=limiter, config=config)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"code": exc.code, "message": exc.message, "diagnostic_id": protocol.diagnostic_id()},
            status_code=exc.status,
        )

    register_admin(app, settings.admin_password_hash, catalog, credit, hermes, registry, store, auth, config, settings,
                   limiter, env_config, security, agent_dir)
    # Las claves de consumo que se cambian en /admin valen al momento, sin reiniciar.
    env_config.on_live_change = lambda environ: credit.set_keys(*credit_keys(environ))

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/v1/models")
    async def list_models(request: Request) -> dict:
        require_device(request)
        return await catalog.listing()

    @app.post("/api/v1/sessions")
    async def create_session(request: Request) -> dict:
        device_id = require_device(request)
        try:
            body = await request.json()
        except ValueError:
            body = None  # cuerpo vacío o no JSON: sesión con el modelo predeterminado
        agent = (body or {}).get("agent") if isinstance(body, dict) else None
        if agent is None:
            agent = DEFAULT_AGENT
        # `default` vale siempre (versiones de la app que no eligen agente), aunque esté oculto en la lista.
        if not isinstance(agent, str) or (agent != DEFAULT_AGENT and agent not in agent_dir.ids()):
            raise ApiError(400, "unknown_agent", "Agente no disponible")
        # Continuar una conversación cuya sesión ya no existe (doc 39 §2.2): el texto anterior acompaña al
        # primer mensaje, como el resumen de una compactación.
        context = body.get("context") if isinstance(body, dict) else None
        if context is not None and (not isinstance(context, str) or len(context) > MAX_RESUME_CONTEXT):
            raise ApiError(400, "invalid_request", f"context: texto de hasta {MAX_RESUME_CONTEXT} caracteres")
        await catalog.refresh_credits()
        model = active_model(await requested_model(body))
        # Una preferencia guardada en el móvil no impide abrir sesión: si no tiene saldo, se usa otro.
        model = catalog.fallback_for(catalog.resolve(model))["id"]
        try:
            session_id = await hermes.create_session(agent)
        except HermesError as exc:
            raise ApiError(502, exc.code, exc.message) from exc
        registry.add(session_id, device_id, model, None if agent == DEFAULT_AGENT else agent)
        if context and context.strip():
            registry.set_carry(session_id, RESUME_TEMPLATE.format(context=context.strip()))
        log.info("sesión %s creada para el dispositivo %s con %s (agente %s%s)", session_id, device_id, model, agent,
                 ", continúa una conversación" if context else "")
        return {"id": session_id, "model": model, "agent": agent}

    @app.get("/api/v1/agents")
    async def list_agents(request: Request) -> dict:
        """Agentes que se pueden elegir al abrir una sesión (doc 39 §2.1)."""
        require_device(request)
        return {"agents": agents(), "default": DEFAULT_AGENT}

    @app.get("/api/v1/agents/{agent_id}/icon")
    async def agent_icon(agent_id: str, request: Request) -> Response:
        """Icono del agente: el subido en /admin o el avatar de su profile en Hermes. La URL lleva `?v=` con
        la versión, así que se puede guardar en caché sin caducidad."""
        require_device(request)
        found = agent_dir.icon(agent_id) if agent_id in agent_dir.ids() else None
        if found is None:
            raise ApiError(404, "not_found", "Este agente no tiene icono")
        data, mime = found
        return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    def own_session(session_id: str, device_id: str) -> None:
        if registry.owner(session_id) != device_id:
            raise ApiError(404, "session_not_found", "Sesión no encontrada")

    @app.post("/api/v1/sessions/{session_id}/files")
    async def upload_file(session_id: str, request: Request) -> dict:
        """Doc 39 §11: el móvil sube un fichero (cuerpo binario; nombre en `X-File-Name`, URL-codificado)."""
        device_id = require_device(request)
        own_session(session_id, device_id)
        name = safe_name(unquote(request.headers.get("x-file-name", "")))
        limit = config.get("upload_max_mb") * 1_048_576
        try:
            target, agent_path = files.upload_target(session_id, name)
        except FileError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from exc
        size = 0
        try:
            with open(target, "wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise ApiError(413, "file_too_large", f"El fichero pasa de {limit // 1_048_576} MB")
                    out.write(chunk)
            if size == 0:
                raise ApiError(400, "empty_file", "El fichero está vacío")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        os.chmod(target, 0o644)  # el sandbox lo lee con otro usuario
        file_id, mime = new_file_id(), guess_mime(target.name, request.headers.get("content-type"))
        registry.add_file(file_id, session_id, device_id, "up", target.name, mime, size, str(target))
        log.info("sesión %s: fichero subido %s (%s, %d bytes)", session_id, file_id, mime, size)
        log.debug("sesión %s: el agente lo verá en %s", session_id, agent_path)
        return {"id": file_id, "name": target.name, "mime": mime, "size": size}

    @app.get("/api/v1/files/{file_id}")
    async def download_file(file_id: str, request: Request):
        """Doc 39 §11: descarga de un fichero de una sesión del dispositivo (subido o compartido por el agente)."""
        device_id = require_device(request)
        entry = registry.file(file_id)
        if entry is None or entry["device_id"] != device_id or not os.path.isfile(entry["path"]):
            raise ApiError(404, "file_not_found", "Fichero no encontrado")
        return FileResponse(entry["path"], media_type=entry["mime"], filename=entry["name"])

    @app.put("/api/v1/sessions/{session_id}/model")
    async def set_session_model(session_id: str, request: Request) -> dict:
        """Cambia el modelo desde el siguiente turno; un turno en curso termina con el anterior."""
        device_id = require_device(request)
        if registry.owner(session_id) != device_id:
            raise ApiError(404, "session_not_found", "Sesión no encontrada")
        try:
            body = await request.json()
        except ValueError:
            body = None
        model = await requested_model(body)
        if model is None:
            raise ApiError(400, "invalid_request", "Se esperaba {model: str}")
        await catalog.refresh_credits()
        entry = catalog.resolve(model)
        if not catalog.has_credit(entry):
            raise ApiError(409, "no_credit", f"{entry['provider_name']} no tiene saldo")
        if catalog.down(entry) is not None:
            raise ApiError(409, "model_unavailable", f"{entry['name']} no está disponible ahora mismo")
        registry.set_model(session_id, model)
        session = store.find(session_id)
        if session is not None:
            session.model = model
        log.info("sesión %s: modelo %s", session_id, model)
        return {"model": model}

    async def json_body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            body = None
        return body if isinstance(body, dict) else {}

    def auth_failed(request: Request, exc: AuthError) -> ApiError:
        limiter.fail(request.scope.get(CLIENT_IP, "?"), f"{request.url.path} ({exc.code})")
        return ApiError(401 if exc.code != "too_many" else 429, exc.code, str(exc))

    @app.post("/api/v1/devices/pair")
    async def pair_device(request: Request) -> dict:
        """Doc 39 §1: alta del móvil con el código del QR de /admin y su clave pública (SPKI P-256, base64)."""
        body = await json_body(request)
        code, key, name = body.get("code"), body.get("public_key"), body.get("name")
        if not isinstance(code, str) or not isinstance(key, str) or len(key) > 1024:
            raise ApiError(400, "invalid_request", "Se esperaba {code, public_key}")
        try:
            device_id = auth.pair(code, key, name if isinstance(name, str) else None)
        except AuthError as exc:
            raise auth_failed(request, exc) from exc
        log.info("dispositivo %s emparejado desde %s", device_id, request.scope.get(CLIENT_IP))
        security.paired(device_id, request.scope.get(CLIENT_IP, ""))
        return {"device_id": device_id}

    @app.post("/api/v1/auth/challenge")
    async def auth_challenge(request: Request) -> dict:
        body = await json_body(request)
        device_id = body.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            raise ApiError(400, "invalid_request", "Se esperaba {device_id}")
        try:
            nonce, ttl = auth.challenge(device_id)
        except AuthError as exc:
            raise auth_failed(request, exc) from exc
        return {"nonce": nonce, "expires_in": int(ttl)}

    @app.post("/api/v1/auth/token")
    async def auth_token(request: Request) -> dict:
        """Firma ECDSA-SHA256 de `agentia-auth-v1\\n<device_id>\\n<nonce>` → token de acceso corto."""
        body = await json_body(request)
        device_id, nonce, signature = body.get("device_id"), body.get("nonce"), body.get("signature")
        if not all(isinstance(v, str) and v for v in (device_id, nonce, signature)):
            raise ApiError(400, "invalid_request", "Se esperaba {device_id, nonce, signature}")
        try:
            token, ttl = auth.issue_token(device_id, nonce, signature)
        except AuthError as exc:
            raise auth_failed(request, exc) from exc
        security.seen(device_id, request.scope.get(CLIENT_IP, ""))
        return {"access_token": token, "token_type": "Bearer", "expires_in": int(ttl), "device_id": device_id}

    @app.post("/api/v1/approvals/{approval_id}")
    async def answer_approval(approval_id: str, request: Request) -> dict:
        """Doc 39 §10: respuesta a una petición de permiso del agente (p. ej. desde la notificación)."""
        device_id = require_device(request)
        body = await json_body(request)
        choice = body.get("choice")
        if not isinstance(choice, str):
            raise ApiError(400, "invalid_request", "Se esperaba {choice}")
        try:
            applied = await approvals.respond(device_id, approval_id, choice)
        except ApprovalError as exc:
            raise ApiError(exc.status, exc.code, str(exc)) from exc
        return {"id": approval_id, "choice": applied}

    @app.get("/api/v1/push/config")
    async def push_config(request: Request) -> dict:
        """Cómo escuchar los avisos (doc 39 §9): WebSocket del propio Gateway."""
        require_device(request)
        return {"channel": "gateway", "stream": "/api/v1/notifications/stream"}

    @app.put("/api/v1/push")
    async def register_push(request: Request) -> dict:
        """Activa los avisos con la app cerrada para este dispositivo (doc 39 §9)."""
        device_id = require_device(request)
        registry.enable_push(device_id)
        log.info("dispositivo %s: avisos push activados", device_id)
        return {"enabled": True, "channel": "gateway"}

    @app.delete("/api/v1/push")
    async def unregister_push(request: Request) -> dict:
        device_id = require_device(request)
        registry.delete_push_subscription(device_id)
        log.info("dispositivo %s: avisos push desactivados", device_id)
        return {"enabled": False}

    @app.post("/internal/v1/notify")
    async def internal_notify(request: Request) -> dict:
        """Solo para `device-mcp` (herramienta `notify`): aviso push al móvil aunque la app esté cerrada."""
        key = request.headers.get("x-internal-key", "")
        if not settings.internal_key or not hmac.compare_digest(key, settings.internal_key):
            raise ApiError(403, "forbidden", "Acceso interno denegado")
        try:
            body = await request.json()
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        message, title = body.get("message"), body.get("title")
        if not isinstance(message, str) or not message.strip() or (title is not None and not isinstance(title, str)):
            raise ApiError(400, "invalid_request", "Se esperaba {message: str, title?: str, agent?: str}")
        if not push.enabled:
            return {"sent": 0, "error": "El servidor no tiene avisos push configurados"}
        # El móvil con un turno en curso; si no hay ninguno (p. ej. una tarea programada), todos los suscritos.
        running_sessions = [s for s in store.all() if s.turn_active]
        running = [s.device_id for s in running_sessions]
        # Quién avisa: el profile que llama (cabecera X-Agent de su MCP device) o el de la conversación en curso.
        agent = body.get("agent") if isinstance(body.get("agent"), str) and body.get("agent") else None
        if agent is None and len(running_sessions) == 1:
            agent = running_sessions[0].agent or "default"
        sent = await push.notify(running or None, "notify", message.strip(), title=(title or "").strip()[:120] or None,
                                 agent=agent)
        if not sent:
            return {"sent": 0, "error": "Ningún móvil tiene activados los avisos con la app cerrada"}
        return {"sent": sent}

    @app.post("/internal/v1/approvals")
    async def internal_approval(request: Request) -> dict:
        """Solo para las puertas del servidor (p. ej. una puerta propia): pide permiso al usuario en el móvil y
        espera su respuesta (hasta `timeout` s, 30–900). `{description, command, agent?, timeout?}` →
        `{id, status: approved|denied|expired, choice?}`."""
        key = request.headers.get("x-internal-key", "")
        if not settings.internal_key or not hmac.compare_digest(key, settings.internal_key):
            raise ApiError(403, "forbidden", "Acceso interno denegado")
        body = await json_body(request)
        description, command = body.get("description"), body.get("command")
        if not isinstance(description, str) or not description.strip() or not isinstance(command, str):
            raise ApiError(400, "invalid_request", "Se esperaba {description: str, command: str}")
        agent = body.get("agent") if isinstance(body.get("agent"), str) else None
        timeout = body.get("timeout") if isinstance(body.get("timeout"), (int, float)) else None
        connected = [s for s in store.all() if s.connected]
        # La conversación que la provoca: la sesión de ese agente con un turno en curso (la puerta la llama el agente).
        running = [s for s in store.all() if s.turn_active and agent and (s.agent or "") == agent]
        origin = max(running, key=lambda s: s.connected_at).id if running else None
        return await approvals.request_external(connected, description.strip(), command, agent=agent, timeout=timeout,
                                                origin=origin)

    @app.post("/internal/v1/tool-call")
    async def internal_tool_call(request: Request) -> dict:
        """Solo para `device-mcp` (red interna). El proxy público NO debe publicar `/internal/`."""
        key = request.headers.get("x-internal-key", "")
        if not settings.internal_key or not hmac.compare_digest(key, settings.internal_key):
            raise ApiError(403, "forbidden", "Acceso interno denegado")
        try:
            body = await request.json()
        except ValueError:
            body = None
        tool = body.get("tool") if isinstance(body, dict) else None
        args = body.get("arguments") if isinstance(body, dict) else None
        if not isinstance(tool, str) or not isinstance(args, dict):
            raise ApiError(400, "invalid_request", "Se esperaba {tool: str, arguments: objeto}")
        return await bridge.call(tool, args, str(body.get("version", "1")))

    @app.post("/internal/v1/share-file")
    async def internal_share_file(request: Request) -> dict:
        """Solo para `device-mcp` (herramienta `share_file`, doc 39 §11): el agente ofrece un fichero al móvil."""
        key = request.headers.get("x-internal-key", "")
        if not settings.internal_key or not hmac.compare_digest(key, settings.internal_key):
            raise ApiError(403, "forbidden", "Acceso interno denegado")
        body = await json_body(request)
        path, title = body.get("path"), body.get("title")
        if not isinstance(path, str) or (title is not None and not isinstance(title, str)):
            raise ApiError(400, "invalid_request", "Se esperaba {path: str, title?: str}")
        session = bridge.pick()  # como las herramientas del móvil: la sesión con turno en curso
        if session is None:
            return {"shared": False, "error": "No hay ningún móvil con una conversación abierta"}
        try:
            real = files.resolve_share(path, config.get("share_max_mb") * 1_048_576)
        except FileError as exc:
            return {"shared": False, "error": exc.message}
        entry = {"id": new_file_id(), "name": safe_name(real.name), "mime": guess_mime(real.name),
                 "size": real.stat().st_size}
        registry.add_file(entry["id"], session.id, session.device_id, "down", entry["name"], entry["mime"],
                          entry["size"], str(real))
        await session.send(protocol.file_shared(session.id, entry, (title or "").strip()[:200] or None))
        log.info("sesión %s: el agente comparte %s (%s, %d bytes)", session.id, entry["id"], entry["mime"], entry["size"])
        return {"shared": True, "id": entry["id"], "name": entry["name"], "size": entry["size"]}

    @app.websocket("/api/v1/notifications/stream")
    async def notifications_stream(ws: WebSocket) -> None:
        """Avisos del dispositivo (doc 39 §9): los pendientes con id > `since` y después los nuevos en directo.
        Mensajes `{"type": "notification", "id", "v", "kind", "title"?, "text", "session_id"?, "ts"}`; un
        `{"type": "ping"}` cada 25 s mantiene viva la conexión."""
        await ws.accept()
        device_id = auth.verify(parse_bearer(ws.headers.get("authorization")))
        if device_id is None:
            limiter.fail(ws.scope.get(CLIENT_IP, "?"), "avisos")
            await ws.close(code=protocol.CLOSE_INVALID_CREDENTIAL)
            return
        security.seen(device_id, ws.scope.get(CLIENT_IP, ""))
        try:
            since = max(0, int(ws.query_params.get("since", "0")))
        except ValueError:
            since = 0
        event = push.listen(device_id)
        receiver = asyncio.create_task(_drain(ws))
        try:
            while True:
                event.clear()
                for item in push.pending(device_id, since):
                    since = item["id"]
                    kind = item.pop("type", "notify")
                    await ws.send_json({"type": "notification", "kind": kind, **item})
                waiter = asyncio.create_task(event.wait())
                done, _ = await asyncio.wait({waiter, receiver}, timeout=PUSH_PING_S, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    waiter.cancel()
                    break
                if not done:
                    waiter.cancel()
                    await ws.send_json({"type": "ping"})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            receiver.cancel()
            push.unlisten(device_id, event)

    @app.websocket("/api/v1/sessions/{session_id}/stream")
    async def stream(ws: WebSocket, session_id: str) -> None:
        await ws.accept()
        device_id = auth.verify(parse_bearer(ws.headers.get("authorization")))
        if device_id is None:
            limiter.fail(ws.scope.get(CLIENT_IP, "?"), "websocket")
            await ws.close(code=protocol.CLOSE_INVALID_CREDENTIAL)
            return
        security.seen(device_id, ws.scope.get(CLIENT_IP, ""))
        if ws.headers.get("x-protocol-version") != protocol.PROTOCOL_VERSION:
            await ws.send_json(protocol.error("unsupported_protocol", "Versión de protocolo no soportada"))
            await ws.close(code=protocol.CLOSE_UNSUPPORTED_PROTOCOL)
            return
        if registry.owner(session_id) != device_id:
            await ws.close(code=protocol.CLOSE_SESSION_NOT_FOUND)
            return

        session = store.get_or_create(session_id, device_id)
        await catalog.refresh()
        session.model = active_model(registry.model(session_id))
        session.hermes_id = registry.hermes_id(session_id)
        session.agent = registry.agent(session_id)
        await session.attach(ws)
        log.info("sesión %s: conectada", session_id)
        # Doc 39 §8: el móvil recibe el tamaño del contexto conocido al conectar.
        last = registry.turn_metrics(session_id=session_id, limit=1)
        carry_pending = bool(registry.carry(session_id))
        if last or carry_pending:
            await session.send(context_message(session_id, last[0] if last else {}, config.get("context_threshold"), carry_pending))
        # Permisos de una puerta del servidor aún pendientes (p. ej. pedidos con la app cerrada): al chat.
        await approvals.on_attach(session)
        try:
            while True:
                raw = await ws.receive_text()
                await _dispatch(session, env, raw, lambda: TurnModels(session))
        except WebSocketDisconnect:
            pass
        finally:
            session.detach(ws)
            log.info("sesión %s: desconectada", session_id)
            if not session.connected:
                await approvals.on_detach(session_id)

    return app


async def _drain(ws: WebSocket) -> None:
    """Lee (y descarta) lo que mande el cliente por el canal de avisos; termina cuando se desconecta."""
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
    except (WebSocketDisconnect, RuntimeError):
        return


def _terminate_soon() -> None:
    """Termina el proceso tras responder; `restart: unless-stopped` de Docker lo arranca de nuevo."""
    asyncio.get_running_loop().call_later(0.5, os.kill, os.getpid(), signal.SIGTERM)


@dataclass
class TurnEnv:
    """Lo que necesitan los turnos además de la sesión: Hermes, persistencia y ajustes de `agent.trace`
    y `session.context` (doc 39 §8). Sin [registry] no hay métricas, contexto ni compactación."""

    hermes: HermesAdapter
    registry: SessionRegistry | None = None
    push: PushHub | None = None
    config: RuntimeConfig | None = None  # sin él (pruebas de bajo nivel), los valores por defecto
    approvals: ApprovalBroker | None = None
    files: FileStore | None = None

    def opt(self, key: str, fallback):
        return self.config.get(key) if self.config is not None else fallback

    @property
    def context_threshold(self) -> int | None:
        return self.opt("context_threshold", None)

    def tracer(self, session: Session) -> TraceEmitter:
        return TraceEmitter(session, self.opt("trace_enabled", True), self.opt("trace_max_chars", 2000))


# Petición de resumen al compactar desde la app (editable en /admin: `compact_prompt`).
COMPACT_PROMPT = DEFAULT_COMPACT_PROMPT
CARRY_TEMPLATE = (
    "[Contexto: resumen de la conversación anterior, compactada a petición del usuario]\n{summary}\n"
    "[Fin del resumen]\n\n{text}"
)
# Continuar una conversación del historial del móvil cuya sesión ya no existe (doc 39 §2.2). Se guarda ya
# envuelto como `carry` y va con el primer mensaje (CARRY_TEMPLATE solo lo antepone).
RESUME_TEMPLATE = (
    "[Contexto: la conversación anterior con el usuario, que quiere continuarla]\n{context}\n[Fin del contexto]"
)
MAX_RESUME_CONTEXT = 60_000


async def _dispatch(session: Session, env: TurnEnv, raw: str, turn_model) -> None:
    try:
        msg = json.loads(raw)
    except ValueError:
        return
    if not isinstance(msg, dict):
        return
    kind, msg_id = msg.get("type"), msg.get("id")

    if kind == "message.user":
        content = msg.get("content") if isinstance(msg.get("content"), dict) else {}
        text = content.get("text")
        attachments = content.get("attachments") or []
        if not isinstance(msg_id, str) or not isinstance(text, str) or not isinstance(attachments, list):
            await session.send(protocol.error("invalid_message", "message.user mal formado", ref_id=msg_id if isinstance(msg_id, str) else None))
            return
        await session.send(protocol.ack(msg_id))
        if not session.mark_seen(msg_id):
            return
        if attachments:
            # Doc 39 §11: ficheros subidos antes a esta sesión; el agente recibe sus rutas en el sandbox.
            found = []
            for item in attachments[:20]:
                file_id = item.get("id") if isinstance(item, dict) else None
                entry = env.registry.file(file_id) if env.registry is not None and isinstance(file_id, str) else None
                if entry is None or entry["session_id"] != session.id or entry["direction"] != "up":
                    await session.send(protocol.error("file_not_found", "Un fichero adjunto no existe", ref_id=msg_id))
                    return
                agent_path = f"{env.files.agent_files_dir}/{safe_name(session.id)}/{entry['name']}" if env.files else entry["name"]
                found.append({**entry, "agent_path": agent_path})
            text = f"{text}\n\n{attachments_note(found)}".strip()
        if not text.strip():
            await session.send(protocol.error("invalid_message", "Mensaje vacío", ref_id=msg_id))
            return
        _spawn(session, _run_turn(session, env, text, msg_id, turn_model))
    elif kind == "tool.result":
        if isinstance(msg_id, str):
            await session.send(protocol.ack(msg_id))
            if session.mark_seen(msg_id) and not session.resolve_tool(msg):
                log.info("sesión %s: tool.result %s sin llamada pendiente (tardío)", session.id, msg_id)
    elif kind == "tools.catalog":
        tools = msg.get("tools")
        if isinstance(tools, list):
            session.tools_catalog = [t for t in tools if isinstance(t, dict)]
    elif kind == "session.compact":
        if isinstance(msg_id, str):
            await session.send(protocol.ack(msg_id))
            if session.mark_seen(msg_id):
                _spawn(session, _compact(session, env, msg_id, turn_model))
    elif kind == "approval.response":
        # Doc 39 §10: {id, approval_id, choice}. Con `id` se confirma con `ack` y no se repite al reenviar.
        approval_id, choice = msg.get("approval_id"), msg.get("choice")
        if isinstance(msg_id, str):
            await session.send(protocol.ack(msg_id))
            if not session.mark_seen(msg_id):
                return
        if env.approvals is None or not isinstance(approval_id, str) or not isinstance(choice, str):
            return
        try:
            await env.approvals.respond(session.device_id, approval_id, choice)
        except ApprovalError as exc:
            await session.send(protocol.error(exc.code, str(exc), ref_id=msg_id if isinstance(msg_id, str) else None))
    # Tipos desconocidos: se ignoran (doc 39 §3).


def _spawn(session: Session, coro) -> None:
    task = asyncio.create_task(coro)
    session.tasks.add(task)
    task.add_done_callback(session.tasks.discard)


async def _run_turn(session: Session, env: TurnEnv, text: str, ref_id: str, turn_models) -> None:
    """Un turno: `session.state` busy → mensajes del agente → idle. Traduce el SSE de Hermes.

    El modelo se elige al empezar el turno (`turn_models().first()`), así un cambio en cola se aplica
    al siguiente. Si el proveedor rechaza el modelo, Hermes lo cuenta como texto de la respuesta
    («HTTP 403: …»): ese texto no llega al móvil, el modelo se marca como caído y se repite el mensaje
    con el siguiente que funcione (hasta `MAX_MODEL_ATTEMPTS`). Un límite de uso (429) primero se
    espera y se repite con el mismo modelo (`RATE_LIMIT_RETRIES`).

    El proceso interno va al móvil como `agent.trace`; con `env.registry`, el turno deja una fila de
    métricas (`metrics.py`), termina con `session.context` y, si hay un resumen de compactación
    pendiente, lo antepone al mensaje.
    """
    hermes, registry = env.hermes, env.registry
    async with session.turn_lock:
        models = turn_models()
        tracer = env.tracer(session)
        record = TurnRecord(session.id, session.device_id, len(text))
        carry = registry.carry(session.id) if registry is not None else None
        if carry and carry.startswith("[Contexto:"):
            message = f"{carry}\n\n{text}"
        else:
            message = CARRY_TEMPLATE.format(summary=carry, text=text) if carry else text
        before = await hermes.session_info(session.hermes_id, session.agent) if registry is not None else None
        try:
            # Antes de `busy`: si hay cambio de modelo, su `ready` no debe cortar el «escribiendo».
            model = await models.first()
            await session.send(protocol.session_state("busy", session.id))
            rate_limit_retries = 0
            while True:
                failure = await _stream_attempt(session, hermes, message, ref_id, model, record, tracer, env.approvals)
                if failure is None:
                    record.attempt(model["id"])
                    models.succeeded(model)
                    if carry:
                        registry.set_carry(session.id, None)
                    break
                status, reason = failure
                record.attempt(model["id"], status)
                max_retries = env.opt("rate_limit_retries", RATE_LIMIT_RETRIES)
                if status == RATE_LIMITED and rate_limit_retries < max_retries:
                    wait = retry_after_seconds(reason)
                    if wait is not None and wait <= env.opt("rate_limit_max_wait", RATE_LIMIT_MAX_WAIT):
                        rate_limit_retries += 1
                        log.info("sesión %s: %s con límite de uso, se repite en %.1f s (%d/%d)",
                                 session.id, model["id"], wait + _RATE_LIMIT_MARGIN,
                                 rate_limit_retries, max_retries)
                        await tracer.status(f"{model['name']}: límite de uso del proveedor; se repite en "
                                            f"{wait + _RATE_LIMIT_MARGIN:.0f} s")
                        record.waited(wait + _RATE_LIMIT_MARGIN)
                        await _sleep(wait + _RATE_LIMIT_MARGIN)
                        continue
                log.warning("sesión %s: %s falló (HTTP %s): %s", session.id, model["id"], status or "?", reason[:300])
                nxt = await models.after_failure(model, status, reason)
                if nxt is None:
                    record.status = "model_unavailable"
                    await session.send(protocol.error(
                        "model_unavailable",
                        f"{model['name']} no está disponible y los otros modelos probados tampoco respondieron; "
                        f"repite el mensaje o elige otro modelo ({reason[:120]})",
                        ref_id=ref_id,
                    ))
                    break
                await tracer.status(f"{model['name']} falló (HTTP {status or '?'}); se repite con {nxt['name']}")
                model = nxt
        except HermesError as exc:
            record.status = exc.code
            log.warning("sesión %s: %s (%s)", session.id, exc.message, exc.code)
            await session.send(protocol.error(exc.code, exc.message, ref_id=ref_id))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - un turno roto no debe tumbar la conexión
            record.status = "internal_error"
            log.exception("sesión %s: fallo inesperado en el turno", session.id)
            await session.send(protocol.error("internal_error", "Error interno del gateway", ref_id=ref_id))
        finally:
            if registry is not None:
                row = await _save_metrics(session, env, record, before)
                if row is not None:
                    await session.send(context_message(session.id, row, env.context_threshold))
            await session.send(protocol.session_state("idle", session.id))
            # Doc 39 §9: si el móvil ya no está conectado, la respuesta se avisa por push.
            if env.push is not None and record.last_reply and not session.connected and env.opt("push_replies", True):
                try:
                    await env.push.notify([session.device_id], "reply", record.last_reply, session_id=session.id,
                                          agent=session.agent or "default")
                except Exception:  # noqa: BLE001 - el aviso no debe romper el turno
                    log.exception("sesión %s: no se pudo enviar el aviso push", session.id)


async def _compact(session: Session, env: TurnEnv, ref_id: str, turn_models) -> None:
    """Compactación pedida desde la app (`session.compact`, doc 39 §8): el modelo resume la conversación
    en la sesión de Hermes actual, la del móvil pasa a una sesión de Hermes nueva y el resumen se
    antepone al siguiente mensaje. El id de sesión del móvil no cambia."""
    hermes, registry = env.hermes, env.registry
    if registry is None:
        await session.send(protocol.error("unsupported", "Compactación no disponible", ref_id=ref_id))
        return
    async with session.turn_lock:
        tracer = env.tracer(session)
        record = TurnRecord(session.id, session.device_id, 0)
        record.status = "compaction"
        old_hid = session.hermes_id
        before = await hermes.session_info(old_hid, session.agent)
        try:
            if registry.carry(session.id):
                await tracer.status("La conversación ya está compactada; el resumen irá con tu próximo mensaje")
                await session.send(protocol.session_context(session.id, None, env.context_threshold, compacted=True))
                return
            model = await turn_models().first()
            await session.send(protocol.session_state("busy", session.id))
            await tracer.status("Compactando: el modelo resume la conversación…")
            summary, failed = "", False
            events = hermes.stream_chat(old_hid, env.opt("compact_prompt", COMPACT_PROMPT), model, session.agent)
            try:
                async for event, data in events:
                    if event.startswith("run."):
                        record.run_completed(data)
                    if event == "assistant.completed" and isinstance(data.get("content"), str):
                        summary = data["content"].strip()
                        failed = data.get("completed") is False or provider_error(summary) is not None
                    elif event in _HERMES_ERROR_EVENTS:
                        failed = True
            finally:
                await events.aclose()
            record.attempt(model["id"], 0 if failed or not summary else None)
            if failed or not summary:
                record.status = "compaction_failed"
                await session.send(protocol.error("compact_failed", "No se pudo resumir la conversación; sigue la sesión actual", ref_id=ref_id))
                return
            new_hid = await hermes.create_session(session.agent)
            registry.set_hermes_id(session.id, new_hid)
            registry.set_carry(session.id, summary)
            session.hermes_id = new_hid
            log.info("sesión %s: compactada (Hermes %s → %s, resumen de %d car.)", session.id, old_hid, new_hid, len(summary))
            await tracer.status(f"Conversación compactada: resumen de {len(summary)} caracteres, que acompañará a tu próximo mensaje")
            await session.send(protocol.session_context(session.id, None, env.context_threshold, compacted=True))
        except HermesError as exc:
            record.status = exc.code
            await session.send(protocol.error(exc.code, exc.message, ref_id=ref_id))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            record.status = "internal_error"
            log.exception("sesión %s: fallo al compactar", session.id)
            await session.send(protocol.error("internal_error", "Error interno del gateway", ref_id=ref_id))
        finally:
            try:
                registry.add_turn_metrics(record.row(before, await hermes.session_info(old_hid, session.agent)))
            except Exception:  # noqa: BLE001
                log.exception("sesión %s: no se pudieron guardar las métricas de la compactación", session.id)
            await session.send(protocol.session_state("idle", session.id))


def context_message(session_id: str, row: dict, threshold: int | None, carry_pending: bool = False) -> dict:
    """`session.context` a partir de la última fila de métricas de la sesión."""
    return protocol.session_context(
        session_id,
        None if carry_pending else row.get("prompt_tokens_per_call"),
        threshold,
        compacted=carry_pending or bool(row.get("compacted")),
        turn={k: row.get(k) for k in ("api_calls", "output_tokens", "cost_usd", "duration_s", "tool_calls")},
    )


async def _save_metrics(session: Session, env: TurnEnv, record: TurnRecord, before: dict | None) -> dict | None:
    """Guarda la fila de métricas del turno; un fallo aquí no afecta a la conversación."""
    try:
        row = record.row(before, await env.hermes.session_info(session.hermes_id, session.agent))
        env.registry.add_turn_metrics(row)
        log.info(
            "turno %s: %s %s, %s llamadas, prompt ~%s tok/llamada, %s herramientas (%s car.), %.1f s",
            session.id, row["model"], row["status"], row["api_calls"], row["prompt_tokens_per_call"],
            row["tool_calls"], row["tool_result_chars"], row["duration_s"],
        )
        return row
    except Exception:  # noqa: BLE001
        log.exception("sesión %s: no se pudieron guardar las métricas del turno", session.id)
        return None


async def _stream_attempt(
    session: Session, hermes: HermesAdapter, text: str, ref_id: str, model: dict,
    record: TurnRecord | None = None, tracer: TraceEmitter | None = None, approvals: ApprovalBroker | None = None,
) -> tuple[int, str] | None:
    """Envía el turno a Hermes con [model] y reenvía la respuesta al móvil. Devuelve `(código, texto)`
    si la respuesta es un error del proveedor (y entonces no se reenvía nada de ella)."""
    streamed: dict[str, str] = {}
    released: set[str] = set()  # mensajes que ya se sabe que no son un error y se están reenviando
    completed: set[str] = set()
    failure: tuple[int, str] | None = None
    events = hermes.stream_chat(session.hermes_id, text, model, session.agent)
    try:
        async for event, data in events:
            mid = data.get("message_id")
            if event.startswith("run.") and record is not None:
                record.run_completed(data)  # `run.completed` / `run.failed` traen la transcripción del turno
            if tracer is not None:
                await tracer.on_event(event, data)
            if event == "approval.request" and approvals is not None:
                # Doc 39 §10: el agente pide permiso; la respuesta llega aparte y Hermes sigue el turno.
                await approvals.request(session, data)
                continue
            if event == "assistant.delta" and isinstance(mid, str) and data.get("delta"):
                streamed[mid] = streamed.get(mid, "") + data["delta"]
                if mid in released:
                    await session.send(protocol.agent_message(mid, session.id, data["delta"], partial=True))
                elif not may_be_provider_error(streamed[mid]):
                    # Se retiene solo mientras el principio podría ser «HTTP 4xx:»; luego sale todo junto.
                    released.add(mid)
                    await session.send(protocol.agent_message(mid, session.id, streamed[mid], partial=True))
            elif event == "assistant.completed" and isinstance(mid, str):
                final = data.get("content")
                final = final if isinstance(final, str) else streamed.get(mid, "")
                if mid not in released:
                    status = provider_error(final)
                    if status is None and data.get("completed") is False and not data.get("interrupted"):
                        # Hermes ≥ 0.21.5: el fallo llega como texto explicativo y `completed: false`.
                        status = failed_turn_status(final)
                    if status is not None:
                        # Se sigue leyendo (sin reenviar nada) para que `run.completed` dé las métricas.
                        failure = status, final.strip()
                        continue
                completed.add(mid)
                if record is not None:
                    record.reply_chars += len(final)
                    record.last_reply = final
                await session.send(protocol.agent_message(mid, session.id, final, partial=False))
            elif event in _HERMES_ERROR_EVENTS and failure is None:
                detail = data.get("message") or data.get("error") or "El agente falló"
                await session.send(protocol.error("agent_error", str(detail), ref_id=ref_id))
            # Resto (run.*, tool.*, _thinking, tool_describe, done): no se reenvían al móvil (salvo como traza).
    finally:
        await events.aclose()
        if approvals is not None:
            await approvals.finish_turn(session.id)
        # Doc 39 §4: cada respuesta termina con `partial:false`, aunque el turno se cortara.
        for mid, acc in streamed.items():
            if mid not in completed and (mid in released or provider_error(acc) is None):
                await session.send(protocol.agent_message(mid, session.id, acc, partial=False))
    return failure
