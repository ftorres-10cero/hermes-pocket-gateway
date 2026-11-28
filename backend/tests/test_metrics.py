import json

from agentia_gateway.metrics import TurnRecord, summarize, to_csv

from .conftest import HEADERS, make_client, sse
from .test_websocket import recibir_hasta_idle, user_msg

ADMIN_HASH = "5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8"  # "password"
ADMIN = {"Authorization": "Basic OnBhc3N3b3Jk"}  # ":password"


def _sesion(calls, inp, cache, out, cost, msgs):
    return {"api_call_count": calls, "input_tokens": inp, "cache_read_tokens": cache, "cache_write_tokens": 0,
            "output_tokens": out, "reasoning_tokens": 0, "estimated_cost_usd": cost, "message_count": msgs}


def _transcripcion():
    """`run.completed.messages` de un turno con una llamada a `terminal` y otra por el puente `tool_call`."""
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "terminal", "arguments": json.dumps({"command": "echo hola"})}},
            {"id": "c2", "function": {"name": "tool_call", "arguments": json.dumps({"name": "mcp__obsidian__vault_read", "arguments": {"path": "a.md"}})}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"output": "hola"}'},
        {"role": "tool", "tool_call_id": "c2", "content": "x" * 5000},
        {"role": "assistant", "content": "pong"},
    ]


def test_el_turno_deja_una_fila_de_metricas(hermes, tmp_path):
    hermes.stream_body = sse(
        ("assistant.completed", {"message_id": "m1", "content": "pong", "completed": True}),
        ("run.completed", {"message_id": "m1", "messages": _transcripcion(), "usage": {"input_tokens": 30000}}),
        ("done", {}),
    )
    hermes.session_infos = [_sesion(4, 20000, 10000, 100, 0.01, 10), _sesion(7, 30000, 40000, 160, 0.02, 14)]
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=ADMIN_HASH) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            recibir_hasta_idle(ws)
        body = c.get("/admin/api/metrics?days=0", headers=ADMIN).json()
        csv_text = c.get("/admin/api/metrics.csv?days=0", headers=ADMIN).text
    assert body["count"] == 1
    fila = body["turns"][0]
    assert fila["status"] == "ok" and fila["api_calls"] == 3
    assert fila["input_tokens"] == 10000 and fila["cache_read_tokens"] == 30000
    assert fila["prompt_tokens_per_call"] == 13333  # (10000 + 30000) / 3
    assert fila["cost_usd"] == 0.01 and fila["compacted"] is False
    assert [t["name"] for t in fila["tools"]] == ["terminal", "tool_call→mcp__obsidian__vault_read"]
    assert fila["tool_result_chars"] == len('{"output": "hola"}') + 5000
    assert fila["reply_chars"] == 4 and fila["user_chars"] == 4
    herramientas = {t["name"]: t for t in body["summary"]["tools"]}
    assert herramientas["tool_call→mcp__obsidian__vault_read"]["result_chars"] == 5000
    assert body["summary"]["tools"][0]["name"] == "tool_call→mcp__obsidian__vault_read"  # la que más pesa, primero
    assert csv_text.splitlines()[0].startswith("ts,session_id,")


def test_sin_datos_de_hermes_la_fila_se_guarda_igual(hermes, tmp_path):
    hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "pong"}), ("done", {}))
    with make_client(hermes, db_path=str(tmp_path / "gw.db"), admin_password_hash=ADMIN_HASH) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json(user_msg("msg_1", "hola", sid))
            textos = [m for m in recibir_hasta_idle(ws) if m["type"] == "message.agent"]
        fila = c.get("/admin/api/metrics", headers=ADMIN).json()["turns"][0]
    assert textos and fila["api_calls"] is None and fila["prompt_tokens_per_call"] is None


def test_compactacion_y_resumen():
    rec = TurnRecord("s", "d", 3)
    rec.attempt("gpt-6-luna", 429)
    rec.waited(2.8)
    rec.attempt("gpt-6-luna")
    fila = rec.row(_sesion(10, 100, 0, 5, 0.0, 300), _sesion(12, 300, 50, 9, 0.001, 40))
    assert fila["compacted"] is True and fila["wait_s"] == 2.8
    assert fila["attempts"] == [{"model": "gpt-6-luna", "status": 429}, {"model": "gpt-6-luna", "status": None}]
    resumen = summarize([fila, {**fila, "status": "model_unavailable"}])
    assert resumen["total"]["turns"] == 2 and resumen["total"]["failed"] == 1 and resumen["total"]["compactions"] == 2
    assert resumen["models"][0]["prompt_tokens_per_call"] == 125  # (200 + 50) / 2 por turno
    assert to_csv([fila]).count("\n") == 2


def test_sesion_nueva_con_contadores_nulos():
    antes = {k: None for k in _sesion(0, 0, 0, 0, 0, 0)} | {"message_count": 0}
    fila = TurnRecord("s", "d", 1).row(antes, _sesion(2, 900, 100, 10, 0.003, 4))
    assert fila["cost_usd"] == 0.003 and fila["api_calls"] == 2 and fila["prompt_tokens_per_call"] == 500
