"""Cliente de la API de sesiones de Hermes v0.21.1 (verificada en el Spike 0, doc 40).

`POST /api/sessions` crea la sesión; `POST /api/sessions/{id}/chat/stream` devuelve SSE con eventos
nombrados (`assistant.delta`, `assistant.completed`, `run.completed`, `done`, ...).

[agent] (doc 39 §2.1): profile de Hermes. Con el gateway de Hermes multiplexado, las rutas de un profile
que no es el principal llevan el prefijo `/p/<profile>`.
"""

import json
from collections.abc import AsyncIterator

import httpx

from .agents import profile_prefix


class HermesError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class HermesAdapter:
    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        read_timeout: float = 190.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=httpx.Timeout(10.0, read=read_timeout),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def create_session(self, agent: str | None = None) -> str:
        try:
            resp = await self._client.post(f"{profile_prefix(agent)}/api/sessions", json={})
            resp.raise_for_status()
            return resp.json()["session"]["id"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise HermesError("agent_unavailable", "Hermes no responde") from exc

    async def delete_session(self, session_id: str, agent: str | None = None) -> None:
        """Borra una sesión de Hermes (las de prueba de la página de administración)."""
        try:
            await self._client.delete(f"{profile_prefix(agent)}/api/sessions/{session_id}")
        except httpx.HTTPError:
            pass

    async def session_info(self, session_id: str, agent: str | None = None) -> dict | None:
        """`GET /api/sessions/{id}`: contadores acumulados de la sesión (llamadas, tokens, coste,
        mensajes). `None` si Hermes no responde: solo se usa para las métricas."""
        try:
            resp = await self._client.get(f"{profile_prefix(agent)}/api/sessions/{session_id}", timeout=5.0)
            resp.raise_for_status()
            session = resp.json().get("session")
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        return session if isinstance(session, dict) else None

    async def model_options(self) -> dict:
        """`GET /api/model/options`: proveedores de Hermes, si tienen credencial y sus modelos."""
        try:
            # Hermes puede consultar catálogos de proveedores para responder: margen amplio.
            resp = await self._client.get("/api/model/options", timeout=httpx.Timeout(10.0, read=60.0))
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HermesError("agent_unavailable", "Hermes no devuelve la lista de modelos") from exc
        if not isinstance(body, dict):
            raise HermesError("agent_unavailable", "Lista de modelos de Hermes no válida")
        return body

    async def approve(self, run_id: str, choice: str, request_id: str | None = None, agent: str | None = None) -> dict:
        """`POST /v1/runs/{run_id}/approval`: responde a un `approval.request` del turno."""
        body: dict = {"choice": choice}
        if request_id:
            body["request_id"] = request_id
        try:
            resp = await self._client.post(f"{profile_prefix(agent)}/v1/runs/{run_id}/approval", json=body, timeout=15.0)
        except httpx.HTTPError as exc:
            raise HermesError("agent_unavailable", "Hermes no responde") from exc
        if resp.status_code >= 400:
            raise HermesError("approval_rejected", f"Hermes respondió {resp.status_code}")
        return resp.json()

    async def stream_chat(
        self, session_id: str, message: str, model: dict | None = None, agent: str | None = None
    ) -> AsyncIterator[tuple[str, dict]]:
        """Emite `(evento, datos)` por cada evento SSE de Hermes.

        `model` (entrada de la lista permitida: `_model` o `id`, y `provider`) va en cada turno con `require_model_lock`: sin
        él, Hermes prefiere el modelo que guardó en la sesión en el primer turno e ignora el cambio
        (verificado en v0.21.1, doc 40). El modelo global de Hermes no cambia.
        """
        body: dict = {"message": message}
        if model is not None:
            body.update(model=model.get("_model", model["id"]), provider=model["provider"], require_model_lock=True)
        try:
            async with self._client.stream(
                "POST", f"{profile_prefix(agent)}/api/sessions/{session_id}/chat/stream", json=body
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    code = "session_not_found" if resp.status_code == 404 else "agent_unavailable"
                    raise HermesError(code, f"Hermes respondió {resp.status_code}")
                event: str | None = None
                data_lines: list[str] = []
                async for line in resp.aiter_lines():
                    if line == "":
                        if event is not None or data_lines:
                            yield event or "message", _parse_data(data_lines)
                        event, data_lines = None, []
                    elif line.startswith(":"):
                        continue  # comentario / keep-alive
                    elif line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].removeprefix(" "))
                if event is not None or data_lines:
                    yield event or "message", _parse_data(data_lines)
        except httpx.HTTPError as exc:
            raise HermesError("agent_unavailable", "Hermes no responde") from exc


def _parse_data(lines: list[str]) -> dict:
    text = "\n".join(lines)
    try:
        value = json.loads(text)
    except ValueError:
        return {"raw": text}
    return value if isinstance(value, dict) else {"value": value}
