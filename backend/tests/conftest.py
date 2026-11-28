import json

import httpx
import pytest
from fastapi.testclient import TestClient

from agentia_gateway.app import create_app
from agentia_gateway.auth import hash_token
from agentia_gateway.config import Settings

TOKEN = "token-de-prueba"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Protocol-Version": "1"}


def sse(*events: tuple[str, dict]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


class FakeHermes:
    """Sustituye a Hermes con `httpx.MockTransport`: guarda las llamadas y devuelve `stream_body`."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.created = 0  # sesiones creadas: la n-ésima es `api_<n>_abc`
        self.stream_body: bytes = sse(("done", {}))
        self.stream_status = 200
        self.create_status = 201
        # Respuesta SSE según el `model` pedido (si no está, `stream_body`). Si es una lista, una
        # respuesta por llamada, en orden (la última se repite).
        self.stream_by_model: dict[str, bytes | list[bytes]] = {}
        # `GET /api/model/options`: `None` → 404 (el gateway usa su lista de reserva).
        self.model_options: dict | None = None
        # `GET /api/sessions/{id}`: una respuesta por llamada, en orden; vacía → 404.
        self.session_infos: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if path.startswith("/p/"):  # profile de Hermes (doc 39 §2.1): mismas rutas tras el prefijo
            path = "/" + path.split("/", 3)[3]
            request = httpx.Request(request.method, request.url.copy_with(path=path), content=request.content)
        if request.method == "POST" and request.url.path == "/api/sessions":
            if self.create_status != 201:
                return httpx.Response(self.create_status)
            self.created += 1
            return httpx.Response(201, json={"object": "hermes.session", "session": {"id": f"api_{self.created}_abc"}})
        if request.method == "GET" and request.url.path.startswith("/api/sessions/") and request.url.path.count("/") == 3:
            if not self.session_infos:
                return httpx.Response(404)
            return httpx.Response(200, json={"object": "hermes.session", "session": self.session_infos.pop(0)})
        if request.method == "DELETE" and request.url.path.startswith("/api/sessions/"):
            return httpx.Response(200, json={"deleted": True})
        if request.url.path == "/api/model/options":
            if self.model_options is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.model_options)
        if request.url.path.endswith("/chat/stream"):
            content = self.stream_by_model.get(body.get("model"), self.stream_body)
            if isinstance(content, list):
                content = content.pop(0) if len(content) > 1 else content[0]
            return httpx.Response(self.stream_status, headers={"content-type": "text/event-stream"}, content=content)
        return httpx.Response(404)

    def session_calls(self) -> list[tuple[str, str, dict]]:
        """Llamadas salvo las de la lista de modelos."""
        return [c for c in self.calls if c[1] != "/api/model/options"]

    def chat_paths(self) -> list[str]:
        return [path for method, path, _ in self.calls if path.endswith("/chat/stream")]

    def chat_calls(self) -> list[dict]:
        return [c[2] for c in self.calls if c[1].endswith("/chat/stream")]


@pytest.fixture
def hermes() -> FakeHermes:
    return FakeHermes()


INTERNAL_KEY = "clave-interna"
INTERNAL_HEADERS = {"X-Internal-Key": INTERNAL_KEY}


def make_client(hermes: FakeHermes, provider_transport: httpx.AsyncBaseTransport | None = None,
                hermes_transport: httpx.AsyncBaseTransport | None = None, peer: tuple[str, int] | None = None,
                environ: dict | None = None, restart=None, **overrides) -> TestClient:
    """[peer]: IP y puerto con los que conecta el cliente (por defecto, sin IP: como la red interna)."""
    settings = Settings(
        **{
            "hermes_url": "http://hermes.test",
            "device_token_hashes": frozenset({hash_token(TOKEN)}),
            "db_path": ":memory:",
            "internal_key": INTERNAL_KEY,
            **overrides,
        }
    )
    return TestClient(create_app(
        settings, hermes_transport=hermes_transport or httpx.MockTransport(hermes.handler),
        provider_transport=provider_transport,
        environ=environ if environ is not None else {}, restart=restart,
    ), **({"client": peer} if peer else {}))


@pytest.fixture
def client(hermes: FakeHermes):
    with make_client(hermes, tool_timeout=5.0) as c:
        yield c


@pytest.fixture
def session_id(client: TestClient) -> str:
    resp = client.post("/api/v1/sessions", headers=HEADERS)
    assert resp.status_code == 200
    return resp.json()["id"]
