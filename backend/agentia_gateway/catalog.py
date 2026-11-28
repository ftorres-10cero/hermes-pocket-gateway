"""Lista permitida de modelos que el móvil puede elegir (doc 39 §2).

Con `model_source=hermes` sale de `GET /api/model/options` de Hermes: los modelos de los proveedores
con credencial (clave de API) y los gratuitos que Hermes ya puede usar, sin los de `excluded_providers`.
Se refresca cada `models_ttl` segundos; si Hermes no responde se mantiene la última lista buena o,
si nunca la hubo, la de `Settings.models`. Con `static` la lista es solo `Settings.models`.

Cada entrada lleva `id` (el que ve el móvil), `name`, `provider`, `provider_name`, `description`,
`capabilities` y `free`, más `_model` (id en Hermes) para uso interno. El `id` es el de Hermes salvo
que dos proveedores repitan nombre: entonces es `proveedor:modelo`.

Disponibilidad (doc 39 §2): un modelo deja de ofrecerse si el administrador lo oculta, si su proveedor
está sin saldo o si falló hace poco con un error del proveedor ([mark_failed]; 24 h si fue 401/403,
6 h si 400/404, 15 min en otro caso). Al fallar el modelo de una sesión se pasa al primero que
funcione de los preferidos (`GATEWAY_PREFERRED_MODELS` o la página de administración), después al
gratuito equivalente (`<modelo>-free`) y después a cualquier otro.
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable

from .config import Settings
from .credit import EMPTY, CreditMonitor
from .hermes_adapter import HermesAdapter, HermesError

log = logging.getLogger("gateway.catalog")

_FREE_ID = re.compile(r"(^|[-:_/])free$")

# Texto de respuesta con el que Hermes devuelve un fallo del proveedor en lugar de una respuesta real.
_PROVIDER_ERROR = re.compile(r"^\s*(?:API call failed after \d+ retries:\s*)?HTTP (\d{3}):|^\s*API call failed after \d+ retries")
_ERROR_PREFIXES = ("HTTP ", "API call failed")

# Límite de uso del proveedor (TPM/RPM) en el texto de un turno fallido de Hermes (v0.21.5:
# «OpenAI rate-limited every one of 3 attempts … Provider said: … Please try again in 1.8s»).
_RATE_LIMIT = re.compile(r"rate[- ]?limit|too many requests|tokens per min|requests per min", re.I)
_RETRY_IN = re.compile(r"(?:try again in|retry after|resets in)\s*(\d+(?:\.\d+)?)\s*(ms|s|m)?\b", re.I)

# Código que el gateway usa para un límite de uso (Hermes no envía el HTTP real en el texto).
RATE_LIMITED = 429

# Tiempo que un modelo queda fuera tras fallar, según el código HTTP del proveedor.
_DOWN_SECONDS = {401: 86_400, 403: 86_400, 400: 21_600, 404: 21_600, RATE_LIMITED: 120}
_DOWN_DEFAULT = 900


def provider_error(text: str) -> int | None:
    """Código HTTP (o 0) si [text] es un error del proveedor en vez de una respuesta; si no, `None`."""
    match = _PROVIDER_ERROR.match(text or "")
    if match is None:
        return None
    return int(match.group(1)) if match.group(1) else 0


def failed_turn_status(text: str) -> int | None:
    """Para un turno que Hermes da por fallido (`completed: false`): el código del error del
    proveedor, `RATE_LIMITED` si es un límite de uso, o `None` si falló por otra causa (límite de
    iteraciones, etc.), que no es culpa del modelo."""
    status = provider_error(text)
    if status is not None:
        return status
    return RATE_LIMITED if _RATE_LIMIT.search(text or "") else None


def retry_after_seconds(text: str) -> float | None:
    """Espera que pide el proveedor («try again in 11.768s», «retry after 20 ms»), si la dice."""
    match = _RETRY_IN.search(text or "")
    if match is None:
        return None
    value, unit = float(match.group(1)), (match.group(2) or "s").lower()
    return value / 1000 if unit == "ms" else value * 60 if unit == "m" else value


def may_be_provider_error(text: str) -> bool:
    """`True` mientras el principio de [text] aún podría ser un error del proveedor."""
    head = text.lstrip()[:len(_ERROR_PREFIXES[1])]
    return any(p.startswith(head) or head.startswith(p) for p in _ERROR_PREFIXES)


def is_free(provider: str, model: str) -> bool:
    """Gratuito: proveedor gratuito (p. ej. `opencode-free`) o modelo marcado `-free` / `:free`."""
    return provider.endswith("-free") or provider == "free" or bool(_FREE_ID.search(model.lower()))


def pretty_name(model: str) -> str:
    """`deepseek-v4-flash-free` → `DeepSeek V4 Flash`; `anthropic/claude-x` → `Claude X`."""
    base = model.rsplit("/", 1)[-1]
    base = _FREE_ID.sub("", base.lower()) if _FREE_ID.search(base.lower()) else base
    words = [w for w in re.split(r"[-_\s]+", base) if w]
    special = {"deepseek": "DeepSeek", "gpt": "GPT", "glm": "GLM", "qwen": "Qwen", "mimo": "MiMo"}
    out = []
    for w in words:
        low = w.lower()
        if low in special:
            out.append(special[low])
        elif re.fullmatch(r"v?\d+(\.\d+)*[a-z]?", low):
            out.append(low.upper() if low.startswith("v") else low)
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out) or model


def _capabilities(raw) -> list[str]:
    if not isinstance(raw, dict):
        return []
    return [name for name in ("reasoning", "fast") if raw.get(name)]


class ModelCatalog:
    def __init__(
        self,
        settings: Settings,
        hermes: HermesAdapter,
        credit: CreditMonitor,
        clock: Callable[[], float] = time.monotonic,
        store=None,
        wall_clock: Callable[[], float] = time.time,
        config=None,
    ):
        self._settings = settings
        self._config = config  # `RuntimeConfig` (ajustes de /admin) o `None`
        self._store = store  # `SessionRegistry` (ajustes persistentes) o `None`
        self._wall = wall_clock
        self._hermes = hermes
        self._credit = credit
        self._clock = clock
        self._known = {m["id"]: m for m in settings.models}
        self._static = [self._from_known(m) for m in settings.models]
        self._models: list[dict] = self._static
        self._providers: list[dict] = self._providers_of(self._static, {})
        self._hermes_default: str | None = None
        self._credit_status: dict[str, str] = {}
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()
        # Ajustes del administrador y modelos caídos ({id: {"until", "status", "reason"}}), persistentes.
        self._preferred: list[str] = self._load("preferred_models", list(settings.preferred_models))
        self._hidden: set[str] = set(self._load("hidden_models", []))
        self._default_override: str | None = self._load("default_model", None)
        self._down: dict[str, dict] = self._load("model_health", {})

    def _load(self, key: str, default):
        return self._store.setting(key, default) if self._store is not None else default

    def _save(self, key: str, value) -> None:
        if self._store is not None:
            self._store.set_setting(key, value)

    # ─── Lectura ────────────────────────────────────────────────────────

    async def refresh(self, force: bool = False) -> None:
        """Vuelve a pedir la lista a Hermes si caducó (o si [force])."""
        if self._settings.model_source != "hermes":
            return
        async with self._lock:
            now = self._clock()
            if not force and self._loaded_at is not None and now - self._loaded_at < self._models_ttl():
                return
            try:
                payload = await self._hermes.model_options()
                models, providers = self._parse(payload)
            except HermesError as exc:
                log.warning("sin lista de modelos de Hermes (%s); se usa la anterior", exc.message)
                # Se reintenta en el próximo uso, pero no en cada petición.
                self._loaded_at = now - self._models_ttl() + 30
                return
            if not models:
                log.warning("Hermes no anuncia modelos utilizables; se mantiene la lista anterior")
                self._loaded_at = now
                return
            self._models, self._providers = models, providers
            self._hermes_default = payload.get("model") if isinstance(payload.get("model"), str) else None
            self._loaded_at = now
            log.info("lista de modelos: %d de %d proveedores", len(models), len(providers))

    def get(self, model_id: str | None) -> dict | None:
        """Entrada de la lista actual con ese id (o su forma `proveedor:modelo`)."""
        if model_id is None:
            return None
        for m in self._models:
            if m["id"] == model_id or f"{m['provider']}:{m['_model']}" == model_id:
                return m
        return None

    @property
    def source(self) -> str:
        return self._settings.model_source

    @property
    def configured_default(self) -> str:
        """Predeterminado elegido (página de administración, si no `GATEWAY_DEFAULT_MODEL`)."""
        return self._default_override or self._settings.default_model

    @property
    def default_id(self) -> str:
        """El predeterminado configurado si está en la lista (si no, el actual de Hermes o el primero),
        cambiado por otro si no se puede usar (oculto, sin saldo o caído)."""
        for candidate in (self.configured_default, self._settings.default_model, self._hermes_default):
            entry = self.get(candidate)
            if entry is not None:
                return self.fallback_for(entry)["id"]
        return self.fallback_for(self._models[0])["id"]

    def resolve(self, model_id: str | None) -> dict:
        """El elegido si sigue permitido; si no (o nunca se eligió), el predeterminado."""
        return self.get(model_id) or self.get(self.default_id)

    def has_credit(self, entry: dict) -> bool:
        """`False` solo si se sabe que su proveedor no tiene saldo (un saldo desconocido no bloquea)."""
        return entry["free"] or self._credit_status.get(entry["provider"]) != EMPTY

    def down(self, entry: dict) -> dict | None:
        """Fallo reciente del modelo (`until`, `status`, `reason`) o `None` si no hay o ya caducó."""
        info = self._down.get(entry["id"])
        return info if info is not None and info.get("until", 0) > self._wall() else None

    def hidden(self, entry: dict) -> bool:
        return entry["id"] in self._hidden

    def usable(self, entry: dict) -> bool:
        """Se puede usar: no está oculto, su proveedor tiene saldo y no ha fallado hace poco."""
        return not self.hidden(entry) and self.has_credit(entry) and self.down(entry) is None

    def fallback_for(self, entry: dict, exclude: set[str] = frozenset()) -> dict:
        """[entry] si se puede usar; si no, el primer preferido que funcione, el gratuito equivalente
        (`<modelo>-free`), otro gratuito u otro cualquiera, por ese orden. Sin alternativa, [entry]."""
        if self.usable(entry) and entry["id"] not in exclude:
            return entry
        candidates = [m for m in self._models if self.usable(m) and m["id"] not in exclude and m["id"] != entry["id"]]
        for model_id in self._preferred:
            m = next((c for c in candidates if c["id"] == model_id), None)
            if m is not None:
                return m
        base = _FREE_ID.sub("", entry["_model"].rsplit("/", 1)[-1].lower())
        free = [m for m in candidates if m["free"]]
        for m in free:
            if _FREE_ID.sub("", m["_model"].rsplit("/", 1)[-1].lower()) == base:
                return m
        return (free or candidates or [entry])[0]

    # ─── Estado de los modelos ──────────────────────────────────────────

    def mark_failed(self, model_id: str, status: int, reason: str) -> None:
        """El proveedor rechazó el modelo: fuera de la lista un tiempo que depende del error."""
        seconds = self._down_seconds(status)
        self._down[model_id] = {"until": self._wall() + seconds, "status": status, "reason": reason[:300]}
        self._save("model_health", self._prune_down())
        log.warning("modelo %s no disponible %d s (HTTP %s)", model_id, seconds, status or "?")

    def _models_ttl(self) -> float:
        return self._config.get("models_ttl") if self._config else self._settings.models_ttl

    def _down_seconds(self, status: int) -> int:
        if self._config is None:
            return _DOWN_SECONDS.get(status, _DOWN_DEFAULT)
        key = {401: "down_auth_s", 403: "down_auth_s", 400: "down_bad_request_s", 404: "down_bad_request_s",
               RATE_LIMITED: "down_rate_limit_s"}.get(status, "down_other_s")
        return self._config.get(key)

    def mark_ok(self, model_id: str) -> None:
        if self._down.pop(model_id, None) is not None:
            self._save("model_health", self._prune_down())

    def _prune_down(self) -> dict:
        now = self._wall()
        self._down = {k: v for k, v in self._down.items() if v.get("until", 0) > now}
        return self._down

    # ─── Ajustes del administrador ──────────────────────────────────────

    @property
    def preferred(self) -> list[str]:
        return list(self._preferred)

    @property
    def hidden_ids(self) -> list[str]:
        return sorted(self._hidden)

    def configure(self, preferred: list[str], hidden: list[str], default_model: str | None) -> None:
        self._preferred = [p for p in dict.fromkeys(preferred) if isinstance(p, str) and p]
        self._hidden = {h for h in hidden if isinstance(h, str) and h}
        self._default_override = default_model or None
        self._save("preferred_models", self._preferred)
        self._save("hidden_models", sorted(self._hidden))
        self._save("default_model", self._default_override)

    def all_models(self) -> list[dict]:
        """Todos los modelos anunciados, también los no utilizables (para la administración)."""
        return list(self._models)

    @property
    def providers(self) -> list[dict]:
        return list(self._providers)

    @property
    def loaded_at_wall(self) -> float | None:
        """Hora (reloj de pared) de la última lista buena de Hermes."""
        if self._loaded_at is None:
            return None
        return self._wall() - (self._clock() - self._loaded_at)

    async def refresh_credits(self) -> dict[str, dict]:
        """Consulta (con caché) el saldo de los proveedores de pago y lo recuerda para [usable]."""
        credits = await self._credit.credits([p["id"] for p in self._providers if not p["free"]])
        self._credit_status = {provider: c.get("status", "") for provider, c in credits.items()}
        return credits

    async def listing(self) -> dict:
        """Cuerpo de `GET /api/v1/models`."""
        await self.refresh()
        credits = await self.refresh_credits()
        providers = [{**p, "credit": credits[p["id"]]} if p["id"] in credits else p for p in self._providers]
        return {
            # Sin ocultos ni caídos. `available: false` = de pago de un proveedor sin saldo (2026-10-01): el
            # móvil lo esconde con «Solo disponibles» o lo muestra sin poder elegirlo con «Todas»; el gateway
            # rechaza elegirlo con `409 no_credit`. Un saldo desconocido no lo marca.
            "models": [
                {**{k: v for k, v in m.items() if not k.startswith("_")}, "available": self.has_credit(m)}
                for m in self._models
                if not self.hidden(m) and self.down(m) is None
            ],
            "default": self.default_id,
            "providers": providers,
        }

    # ─── Construcción ───────────────────────────────────────────────────

    def _from_known(self, m: dict) -> dict:
        free = is_free(m["provider"], m["id"])
        return {
            "id": m["id"],
            "name": m["name"],
            "provider": m["provider"],
            "provider_name": m.get("provider_name") or m["provider"],
            "description": m.get("description", ""),
            "capabilities": list(m.get("capabilities", [])),
            "free": free,
            "_model": m["id"],
        }

    def _parse(self, payload: dict) -> tuple[list[dict], list[dict]]:
        rows = payload.get("providers")
        if not isinstance(rows, list):
            raise HermesError("agent_unavailable", "Respuesta de Hermes sin proveedores")
        raw: list[tuple[str, str, str, list[str]]] = []  # (proveedor, nombre del proveedor, modelo, capacidades)
        names: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict) or not row.get("authenticated"):
                continue
            slug = str(row.get("slug") or "")
            if not slug or slug in self._settings.excluded_providers or row.get("source") == "virtual":
                continue
            names[slug] = str(row.get("name") or slug)
            caps = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
            for model in row.get("models") or []:
                if isinstance(model, str) and model:
                    raw.append((slug, names[slug], model, _capabilities(caps.get(model))))

        counts: dict[str, int] = {}
        for _, _, model, _ in raw:
            counts[model] = counts.get(model, 0) + 1
        models = []
        for slug, provider_name, model, caps in raw:
            public_id = model if counts[model] == 1 else f"{slug}:{model}"
            known = self._known.get(model)
            if known is not None and known["provider"] != slug:
                known = None
            models.append({
                "id": public_id,
                "name": known["name"] if known else pretty_name(model),
                "provider": slug,
                "provider_name": provider_name,
                "description": known.get("description", "") if known else "",
                "capabilities": sorted(set(caps) | set(known.get("capabilities", []) if known else [])),
                "free": is_free(slug, model),
                "_model": model,
            })
        return models, self._providers_of(models, names)

    @staticmethod
    def _providers_of(models: list[dict], names: dict[str, str]) -> list[dict]:
        seen: dict[str, dict] = {}
        for m in models:
            p = seen.setdefault(m["provider"], {
                "id": m["provider"],
                "name": names.get(m["provider"], m["provider_name"]),
                "free": True,
            })
            p["free"] = p["free"] and m["free"]
        return list(seen.values())
