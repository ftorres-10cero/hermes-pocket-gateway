"""Métricas de consumo por turno, para optimizar lo que se envía al modelo (doc 40, 2026-09-30).

Cada turno del móvil deja una fila en `turn_metrics` de `gateway.db`: modelo e intentos, duración,
esperas por límite de uso, llamadas al modelo, tokens (entrada, caché leída/escrita, salida,
razonamiento), coste estimado, tamaño medio del prompt por llamada, mensajes de la sesión antes y
después (una bajada indica compactación) y, por herramienta, el tamaño de los argumentos y del
resultado que vuelve al contexto.

Los tokens y el coste salen de la diferencia de los contadores acumulados de la sesión de Hermes
(`GET /api/sessions/{id}`) antes y después del turno; las herramientas, de la transcripción que
Hermes envía en `run.completed`. No se guarda texto de mensajes ni de herramientas, solo tamaños.
"""

import csv
import io
import json
import time

# Contadores acumulados de `GET /api/sessions/{id}` que se restan antes/después del turno.
_COUNTERS = {
    "api_calls": "api_call_count",
    "input_tokens": "input_tokens",
    "cache_read_tokens": "cache_read_tokens",
    "cache_write_tokens": "cache_write_tokens",
    "output_tokens": "output_tokens",
    "reasoning_tokens": "reasoning_tokens",
    "cost_usd": "estimated_cost_usd",
}

# Herramientas puente de la carga bajo demanda de Hermes (`tools.tool_search`): la real va en los argumentos.
_BRIDGE_TOOLS = {"tool_call", "tool_describe"}

COLUMNS = (
    "ts", "session_id", "device_id", "model", "status", "attempts", "duration_s", "wait_s",
    "api_calls", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens",
    "reasoning_tokens", "cost_usd", "prompt_tokens_per_call", "messages_before", "messages_after",
    "compacted", "tool_calls", "tool_result_chars", "tools", "user_chars", "reply_chars",
)


class TurnRecord:
    """Lo que se sabe de un turno mientras transcurre."""

    def __init__(self, session_id: str, device_id: str, user_chars: int):
        self.session_id, self.device_id, self.user_chars = session_id, device_id, user_chars
        self.ts = time.time()
        self._t0 = time.monotonic()
        self.status = "ok"
        self.model: str | None = None
        self.attempts: list[dict] = []
        self.wait_s = 0.0
        self.tools: list[dict] = []
        self.reply_chars = 0
        self.last_reply = ""  # texto de la última respuesta (no va a la fila: solo para el aviso push)

    def attempt(self, model_id: str, status: int | None = None) -> None:
        """Un intento con [model_id]; [status] es el código del fallo del proveedor, o `None` si fue bien."""
        self.model = model_id
        self.attempts.append({"model": model_id, "status": status})

    def waited(self, seconds: float) -> None:
        self.wait_s += seconds

    def run_completed(self, data: dict) -> None:
        """Herramientas de la transcripción del turno (`run.completed.messages`)."""
        messages = data.get("messages")
        if not isinstance(messages, list):
            return
        by_id: dict[str, dict] = {}
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "assistant":
                for call in msg.get("tool_calls") or []:
                    fn = call.get("function") if isinstance(call, dict) else None
                    if not isinstance(fn, dict):
                        continue
                    args = fn.get("arguments") or ""
                    entry = {"name": _tool_name(str(fn.get("name") or "?"), args),
                             "args_chars": len(args), "result_chars": 0}
                    self.tools.append(entry)
                    if isinstance(call.get("id"), str):
                        by_id[call["id"]] = entry
            elif msg.get("role") == "tool":
                entry = by_id.get(msg.get("tool_call_id"))
                content = msg.get("content")
                if entry is not None:
                    entry["result_chars"] += len(content) if isinstance(content, str) else len(json.dumps(content))

    def row(self, before: dict | None, after: dict | None) -> dict:
        diff = {}
        for col, key in _COUNTERS.items():
            a, b = _num((after or {}).get(key)), _num((before or {}).get(key))
            if before is not None and b is None:
                b = 0  # sesión recién creada: Hermes da `null` hasta la primera llamada
            diff[col] = (a - b) if a is not None and b is not None else None
        prompt = [diff[c] for c in ("input_tokens", "cache_read_tokens", "cache_write_tokens")]
        per_call = (round(sum(prompt) / diff["api_calls"]) if None not in prompt and diff["api_calls"] else None)
        m_before, m_after = _num((before or {}).get("message_count")), _num((after or {}).get("message_count"))
        return {
            "ts": self.ts,
            "session_id": self.session_id,
            "device_id": self.device_id,
            "model": self.model,
            "status": self.status,
            "attempts": self.attempts,
            "duration_s": round(time.monotonic() - self._t0, 2),
            "wait_s": round(self.wait_s, 2),
            **{k: (round(v, 6) if k == "cost_usd" and v is not None else v) for k, v in diff.items()},
            "prompt_tokens_per_call": per_call,
            "messages_before": m_before,
            "messages_after": m_after,
            # Hermes resume el historial al compactar: la sesión acaba con menos mensajes que antes.
            "compacted": m_before is not None and m_after is not None and m_after < m_before,
            "tool_calls": len(self.tools),
            "tool_result_chars": sum(t["result_chars"] for t in self.tools),
            "tools": self.tools,
            "user_chars": self.user_chars,
            "reply_chars": self.reply_chars,
        }


def summarize(rows: list[dict]) -> dict:
    """Totales, por modelo y por herramienta, de las filas dadas."""
    def add(acc: dict, row: dict) -> None:
        acc["turns"] += 1
        for key in ("api_calls", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "cost_usd"):
            acc[key] += row.get(key) or 0
        acc["failed"] += row.get("status") != "ok"
        acc["compactions"] += bool(row.get("compacted"))

    def empty() -> dict:
        return dict.fromkeys(("turns", "api_calls", "input_tokens", "cache_read_tokens", "cache_write_tokens",
                              "output_tokens", "cost_usd", "failed", "compactions"), 0)

    total, models, tools = empty(), {}, {}
    for row in rows:
        add(total, row)
        add(models.setdefault(row.get("model") or "?", empty()), row)
        for tool in row.get("tools") or []:
            acc = tools.setdefault(tool["name"], {"calls": 0, "args_chars": 0, "result_chars": 0, "max_result_chars": 0})
            acc["calls"] += 1
            acc["args_chars"] += tool.get("args_chars", 0)
            acc["result_chars"] += tool.get("result_chars", 0)
            acc["max_result_chars"] = max(acc["max_result_chars"], tool.get("result_chars", 0))
    for acc in (total, *models.values()):
        prompt = acc["input_tokens"] + acc["cache_read_tokens"] + acc["cache_write_tokens"]
        acc["prompt_tokens"] = prompt
        acc["prompt_tokens_per_call"] = round(prompt / acc["api_calls"]) if acc["api_calls"] else None
        acc["cost_usd"] = round(acc["cost_usd"], 4)
    return {
        "total": total,
        "models": [{"model": k, **v} for k, v in sorted(models.items(), key=lambda kv: -kv[1]["turns"])],
        "tools": [{"name": k, **v} for k, v in sorted(tools.items(), key=lambda kv: -kv[1]["result_chars"])],
    }


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["ts"])) if col == "ts"
            else json.dumps(row[col], ensure_ascii=False) if col in ("attempts", "tools")
            else row[col]
            for col in COLUMNS
        ])
    return out.getvalue()


def _tool_name(name: str, raw_args: str) -> str:
    """`tool_call` → `tool_call→mcp__obsidian__vault_read`: el nombre de la herramienta real."""
    if name not in _BRIDGE_TOOLS:
        return name
    try:
        args = json.loads(raw_args)
    except ValueError:
        return name
    inner = _first_name(args)
    return f"{name}→{inner}" if inner else name


def _first_name(value, depth: int = 0) -> str | None:
    if depth > 3:
        return None
    if isinstance(value, dict):
        for key in ("name", "tool", "tool_name"):
            if isinstance(value.get(key), str):
                return value[key]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            if (found := _first_name(item, depth + 1)) is not None:
                return found
    return None


def _num(value) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
