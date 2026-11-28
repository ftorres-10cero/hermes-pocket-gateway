"""Aprobaciones de comandos del agente desde la app (doc 39 §10, 2026-10-01).

Hermes (modo de aprobaciones `smart`) pide permiso antes de ejecutar un comando delicado: en el SSE del
turno llega `approval.request` (`run_id`, `command`, `description`, `choices`, a veces `request_id`) y
espera la respuesta en `POST /v1/runs/{run_id}/approval` hasta su `approvals.timeout` (300 s). El Gateway:

1. Guarda la petición con un id propio y la manda al móvil como `approval.request` (va por el buzón de la
   sesión si el móvil está desconectado) y, si no está conectado, también como aviso push `approval`
   con botones.
2. Recibe la respuesta del móvil (`approval.response` por el WebSocket o `POST /api/v1/approvals/{id}`
   desde la notificación), comprueba que es del dispositivo dueño de la sesión y que la opción es de
   las ofrecidas, y se la pasa a Hermes.
3. Avisa a la app con `approval.resolved` (respondida, caducada o terminada con el turno).

Aprobaciones externas (2026-10-06): una puerta del servidor (p. ej. la de una base de datos) pide permiso
antes de escribir en una base de datos o en un FTP. No pertenecen a un turno de Hermes: se mandan a todas
las sesiones conectadas y por push a todos los móviles, cualquiera de ellos puede responder, y la puerta
espera la decisión (`/internal/v1/approvals`). Se ofrecen «una vez» y «denegar» y, si se sabe qué conversación
la provoca (la sesión de ese agente con un turno en curso), también «en esta conversación»: durante
`approval_session_minutes` las peticiones de ese agente desde esa sesión se aprueban sin preguntar. El permiso
vive en memoria: otra conversación o un reinicio del Gateway vuelven a preguntar.
"""

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field

log = logging.getLogger("gateway.approvals")

CHOICES = ("once", "session", "always", "deny")
DEFAULT_TIMEOUT = 300.0
DEFAULT_SESSION_GRANT = 120 * 60.0
EXTERNAL_MIN_TIMEOUT = 30.0  # una puerta no puede pedir menos: da tiempo a sacar el móvil


@dataclass
class Approval:
    id: str
    run_id: str
    session_id: str
    device_id: str
    command: str
    description: str
    choices: tuple[str, ...]
    expires_at: float
    request_id: str | None = None
    agent: str | None = None  # profile de Hermes de la sesión (doc 39 §2.1)
    pushed: bool = False
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    # Externa: sin turno de Hermes; la decisión se entrega en [future] y se avisa a [targets] (sesiones).
    external: bool = False
    future: asyncio.Future | None = field(default=None, repr=False)
    targets: list = field(default_factory=list, repr=False)
    origin: str | None = None  # externa: sesión cuya conversación la provoca (para «en esta conversación»)


class ApprovalError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


class ApprovalBroker:
    def __init__(self, hermes, push=None, config=None, clock=time.time):
        self._hermes = hermes
        self._push = push
        self._config = config
        self._clock = clock
        self._pending: dict[str, Approval] = {}
        self._sessions: dict[str, object] = {}  # id de sesión → `Session`, para avisar al resolver
        self._grants: dict[tuple[str, str], float] = {}  # (sesión, agente) → caducidad de «en esta conversación»

    def _timeout(self) -> float:
        return float(self._config.get("approval_timeout")) if self._config is not None else DEFAULT_TIMEOUT

    def _grant_seconds(self) -> float:
        if self._config is None:
            return DEFAULT_SESSION_GRANT
        return float(self._config.get("approval_session_minutes")) * 60

    def granted(self, session_id: str | None, agent: str | None) -> bool:
        """¿Aprobó el usuario «en esta conversación» las peticiones externas de [agent] en [session_id]?"""
        if session_id is None:
            return False
        key = (session_id, agent or "")
        until = self._grants.get(key)
        if until is not None and until <= self._clock():
            self._grants.pop(key, None)
            return False
        return until is not None

    def pending_for(self, session_id: str) -> list[Approval]:
        return [a for a in self._pending.values() if a.session_id == session_id and not a.external]

    async def request_external(self, sessions: list, description: str, command: str, agent: str | None = None,
                               timeout: float | None = None, origin: str | None = None) -> dict:
        """Pide permiso fuera de un turno y espera la respuesta: `{status, choice?}` con `status`
        `approved`, `denied` o `expired`. [sessions]: las sesiones a las que avisar (las conectadas).
        [origin]: la sesión cuya conversación la provoca, si se sabe (permite «en esta conversación»)."""
        if self.granted(origin, agent):
            log.info("aprobación externa (%s) sin preguntar: permitida en la conversación %s: %s",
                     agent or "-", origin, description or "operación")
            return {"id": None, "status": "approved", "choice": "session"}
        wait = min(max(float(timeout or self._timeout()), EXTERNAL_MIN_TIMEOUT), 900.0)
        loop = asyncio.get_running_loop()
        approval = Approval(
            id="apr_" + secrets.token_urlsafe(12), run_id="", session_id="", device_id="",
            command=str(command or "")[:4000], description=str(description or "")[:500],
            choices=("once", "session", "deny") if origin else ("once", "deny"),
            expires_at=self._clock() + wait, agent=agent,
            external=True, future=loop.create_future(), targets=list(sessions), origin=origin,
        )
        self._pending[approval.id] = approval
        log.info("aprobación externa %s (%s): %s", approval.id, agent or "-", approval.description or "operación")
        for session in approval.targets:
            try:
                await session.send({**self._message(approval), "session_id": session.id})
            except Exception:  # noqa: BLE001
                log.debug("no se pudo mandar %s a la sesión %s", approval.id, session.id)
        if self._push is not None:
            approval.pushed = True
            await self._push.notify(None, "approval", f"{approval.description}\n{approval.command}".strip(),
                                    title="Permiso" if agent else "Permiso de una puerta del servidor",
                                    extra={"approval_id": approval.id, "choices": list(approval.choices)}, agent=agent)
        try:
            choice = await asyncio.wait_for(asyncio.shield(approval.future), wait)
        except asyncio.TimeoutError:
            await self._resolve(approval, None, "expired")
            return {"id": approval.id, "status": "expired"}
        return {"id": approval.id, "status": "denied" if choice == "deny" else "approved", "choice": choice}

    async def request(self, session, data: dict) -> Approval | None:
        """`approval.request` de Hermes durante un turno de [session]."""
        run_id = data.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            return None
        offered = data.get("choices") if isinstance(data.get("choices"), list) else ["once", "deny"]
        choices = tuple(c for c in offered if c in CHOICES) or ("once", "deny")
        request_id = data.get("request_id") if isinstance(data.get("request_id"), str) else None
        now = self._clock()
        approval = Approval(
            id="apr_" + secrets.token_urlsafe(12), run_id=run_id, session_id=session.id, device_id=session.device_id,
            command=str(data.get("command") or "")[:4000], description=str(data.get("description") or "")[:500],
            choices=choices, expires_at=now + self._timeout(), request_id=request_id,
            agent=getattr(session, "agent", None),
        )
        self._pending[approval.id] = approval
        self._sessions[session.id] = session
        try:
            approval.timer = asyncio.get_running_loop().call_later(
                self._timeout() + 5, lambda: asyncio.ensure_future(self._expire(approval.id)))
        except RuntimeError:
            pass
        log.info("sesión %s: el agente pide permiso (%s)", session.id, approval.description or "comando")
        await session.send(self._message(approval))
        if not session.connected:
            await self._notify(approval)
        return approval

    async def _notify(self, approval: Approval) -> None:
        """Aviso push con botones para responder con la app cerrada (una vez por petición)."""
        if self._push is None or approval.pushed:
            return
        approval.pushed = True
        text = approval.description or "El agente quiere ejecutar un comando"
        await self._push.notify([approval.device_id], "approval", f"{text}\n{approval.command}".strip(),
                                title="Permiso", session_id=approval.session_id, agent=approval.agent or "default",
                                extra={"approval_id": approval.id, "choices": list(approval.choices)})

    async def on_attach(self, session) -> None:
        """Una sesión se conecta: recibe los permisos externos pendientes que aún no tenía (los pedidos con la
        app cerrada o con otra conversación abierta)."""
        for approval in [a for a in self._pending.values() if a.external]:
            if any(t is session for t in approval.targets):
                continue
            approval.targets.append(session)
            try:
                await session.send({**self._message(approval), "session_id": session.id})
            except Exception:  # noqa: BLE001
                log.debug("no se pudo mandar %s a la sesión %s", approval.id, session.id)

    async def on_detach(self, session_id: str) -> None:
        """El móvil se desconectó con permisos pendientes: se le avisan por push."""
        for approval in self.pending_for(session_id):
            await self._notify(approval)

    @staticmethod
    def _message(approval: Approval) -> dict:
        return {
            "type": "approval.request", "id": approval.id, "session_id": approval.session_id,
            "command": approval.command, "description": approval.description,
            "choices": list(approval.choices), "expires_at": int(approval.expires_at),
        }

    async def respond(self, device_id: str, approval_id: str, choice: str) -> str:
        """Respuesta del móvil. Devuelve la opción aplicada; `ApprovalError` si no se puede."""
        approval = self._pending.get(approval_id)
        if approval is None or (not approval.external and approval.device_id != device_id):
            raise ApprovalError(404, "approval_not_found", "Esa petición ya no está pendiente")
        if choice not in approval.choices:
            raise ApprovalError(400, "invalid_choice", "Opción no válida: " + ", ".join(approval.choices))
        if approval.external:
            log.info("aprobación externa %s: %s (dispositivo %s)", approval_id, choice, device_id)
            if choice == "session" and approval.origin:
                self._grants[(approval.origin, approval.agent or "")] = self._clock() + self._grant_seconds()
            await self._resolve(approval, choice, "denied" if choice == "deny" else "approved")
            return choice
        try:
            await self._hermes.approve(approval.run_id, choice, approval.request_id, agent=approval.agent)
        except Exception as exc:  # noqa: BLE001 — Hermes ya no la espera (caducó o terminó el turno)
            log.warning("aprobación %s no aplicada en Hermes: %s", approval_id, exc)
            await self._resolve(approval, None, "expired")
            raise ApprovalError(409, "approval_expired", "El agente ya no espera esta respuesta") from exc
        log.info("sesión %s: permiso %s", approval.session_id, choice)
        await self._resolve(approval, choice, "denied" if choice == "deny" else "approved")
        return choice

    async def _expire(self, approval_id: str) -> None:
        approval = self._pending.get(approval_id)
        if approval is not None:
            await self._resolve(approval, None, "expired")

    async def finish_turn(self, session_id: str) -> None:
        """Al terminar el turno, lo que quede pendiente ya no se puede responder."""
        for approval in self.pending_for(session_id):
            await self._resolve(approval, None, "expired")

    async def _resolve(self, approval: Approval, choice: str | None, status: str) -> None:
        if self._pending.pop(approval.id, None) is None:
            return
        if approval.timer is not None:
            approval.timer.cancel()
        if approval.external:
            if approval.future is not None and not approval.future.done():
                approval.future.set_result(choice)
            for target in approval.targets:
                msg = {"type": "approval.resolved", "id": approval.id, "session_id": target.id, "status": status}
                if choice is not None:
                    msg["choice"] = choice
                try:
                    await target.send(msg)
                except Exception:  # noqa: BLE001
                    log.debug("no se pudo avisar de la resolución de %s", approval.id)
            return
        session = self._sessions.get(approval.session_id)
        if not self.pending_for(approval.session_id):
            self._sessions.pop(approval.session_id, None)
        if session is not None:
            msg = {"type": "approval.resolved", "id": approval.id, "session_id": approval.session_id, "status": status}
            if choice is not None:
                msg["choice"] = choice
            try:
                await session.send(msg)
            except Exception:  # noqa: BLE001
                log.debug("no se pudo avisar de la resolución de %s", approval.id)

