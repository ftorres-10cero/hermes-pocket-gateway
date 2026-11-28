"""Variables de entorno del Gateway editables desde `/admin` (pestaña «Entorno», 2026-10-01).

El `.env` da los valores iniciales (lo rellena quien instala). Lo que se cambia en `/admin` se guarda en
`gateway.db` (`settings.env_overrides`, en el volumen del propio Gateway) y manda sobre el `.env`; se
aplica al reiniciar el Gateway. «Volver al .env» quita el cambio. Sin montar ficheros de otros servicios.

Los secretos se pueden escribir o vaciar, pero su valor nunca sale del Gateway: la página solo ve si
están puestos. La contraseña de `/admin` se escribe en claro y se guarda su hash.

No están aquí: `GATEWAY_DB_PATH` (hace falta para leer esto), `GATEWAY_DEVICE_TOKEN_HASHES` (obsoleta),
las que ya son ajustes de `/admin` (`RuntimeConfig`) y las de otros servicios (`NTFY_BASE_URL`).

Si un cambio deja el Gateway inservible:
    docker exec gateway python -m agentia_gateway.envconfig reset VARIABLE   (o --all)
y reiniciar el contenedor.
"""

import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from .runtime_config import _l

OVERRIDES_KEY = "env_overrides"


@dataclass(frozen=True)
class EnvVar:
    name: str
    group: str
    kind: str  # text | url | int | float | networks | list | choice | json | secret | password
    label: dict[str, str]
    help: dict[str, str]
    default: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    # Se aplica al momento (claves de consumo), sin reiniciar el Gateway.
    live: bool = False
    # Proveedor de Hermes al que pertenece (pestaña Proveedores) y dónde se crea la clave.
    provider: str = ""
    url: str = ""

    @property
    def secret(self) -> bool:
        return self.kind in ("secret", "password")


ENV_VARS: tuple[EnvVar, ...] = (
    # ─── Agente ────────────────────────────────────────────────────────
    EnvVar("GATEWAY_HERMES_URL", "agent", "url",
           _l("Dirección del agente", "Agent address", "Adresse de l’agent"),
           _l("URL interna de la API de Hermes (red de Docker).", "Internal URL of the Hermes API (Docker network).",
              "URL interne de l’API Hermes (réseau Docker)."), "http://hermes:8642"),
    EnvVar("GATEWAY_HERMES_KEY", "agent", "secret",
           _l("Clave de la API del agente", "Agent API key", "Clé de l’API de l’agent"),
           _l("La `API_SERVER_KEY` del .env de Hermes. Si se cambia en Hermes, hay que cambiarla aquí.",
              "Hermes’ `API_SERVER_KEY`. If it changes in Hermes, change it here too.",
              "La `API_SERVER_KEY` de Hermes. Si elle change dans Hermes, la changer ici.")),
    EnvVar("GATEWAY_HERMES_READ_TIMEOUT", "agent", "float",
           _l("Silencio máximo del agente", "Max agent silence", "Silence max. de l’agent"),
           _l("Segundos sin eventos de Hermes antes de dar el turno por caído. Mayor que el timeout MCP (170 s).",
              "Seconds without Hermes events before the turn is considered dead. Above the MCP timeout (170 s).",
              "Secondes sans événement de Hermes avant d’abandonner le tour. Supérieur au délai MCP (170 s)."),
           "190", minimum=30, maximum=3600),
    # ─── Modelos ───────────────────────────────────────────────────────
    EnvVar("GATEWAY_MODEL_SOURCE", "models", "choice",
           _l("Origen de la lista de modelos", "Model list source", "Source de la liste des modèles"),
           _l("`hermes`: los modelos de los proveedores con credencial en Hermes. `static`: solo los de la lista fija.",
              "`hermes`: models of providers with credentials in Hermes. `static`: only the fixed list.",
              "`hermes` : modèles des fournisseurs configurés dans Hermes. `static` : seulement la liste fixe."),
           "hermes", choices=("hermes", "static")),
    EnvVar("GATEWAY_EXCLUDED_PROVIDERS", "models", "list",
           _l("Proveedores que no se ofrecen", "Providers never offered", "Fournisseurs jamais proposés"),
           _l("Separados por comas (p. ej. `moa`, que es virtual).", "Comma-separated (e.g. `moa`, which is virtual).",
              "Séparés par des virgules (p. ex. `moa`, virtuel)."), "moa"),
    EnvVar("GATEWAY_MODELS", "models", "json",
           _l("Lista fija de modelos", "Fixed model list", "Liste fixe de modèles"),
           _l("JSON con `id`, `name` y `provider`. Nombres y descripciones, y lista de reserva si Hermes no responde. Vacío = la del código.",
              "JSON with `id`, `name` and `provider`. Names and descriptions, and fallback list if Hermes is down. Empty = built-in.",
              "JSON avec `id`, `name` et `provider`. Noms, descriptions et liste de secours. Vide = celle du code.")),
    # ─── Claves de consumo (saldo y gasto; se aplican al momento) ─────
    EnvVar("DEEPSEEK_API_KEY", "providers", "secret", _l("Clave de DeepSeek", "DeepSeek key", "Clé DeepSeek"), _l("La misma que usa Hermes; da el saldo.", "Same as Hermes’; gives the balance.", "La même que Hermes ; donne le solde."), live=True, provider="deepseek", url="https://platform.deepseek.com/api_keys"),
    EnvVar("OPENROUTER_MANAGEMENT_KEY", "providers", "secret", _l("Clave de gestión de OpenRouter", "OpenRouter management key", "Clé de gestion OpenRouter"), _l("Clave de gestión (Settings › Management keys): da el saldo de la cuenta. No sirve para llamar a modelos.", "Management key: gives the account balance. Cannot call models.", "Clé de gestion : donne le solde du compte. Ne peut pas appeler de modèles."), live=True, provider="openrouter", url="https://openrouter.ai/settings/management-keys"),
    EnvVar("OPENROUTER_API_KEY", "providers", "secret", _l("Clave normal de OpenRouter", "OpenRouter regular key", "Clé normale OpenRouter"), _l("Alternativa a la de gestión: solo sabe lo que le queda a la clave si tiene límite de gasto.", "Fallback: only knows what is left on the key if it has a credit limit.", "Alternative : ne connaît que le reste de la clé si elle a une limite."), live=True, provider="openrouter", url="https://openrouter.ai/settings/keys"),
    EnvVar("OPENAI_ADMIN_KEY", "providers", "secret", _l("Admin key de OpenAI", "OpenAI admin key", "Clé admin OpenAI"), _l("Solo lectura de uso (`sk-admin-…`, `api.usage.read`). Da el gasto; el saldo se estima con el que apuntes.", "Read-only usage (`sk-admin-…`). Gives spend; balance estimated from the one you record.", "Lecture seule (`sk-admin-…`). Donne les dépenses ; solde estimé."), live=True, provider="openai-api", url="https://platform.openai.com/settings/organization/admin-keys"),
    EnvVar("ANTHROPIC_ADMIN_KEY", "providers", "secret", _l("Admin key de Anthropic", "Anthropic admin key", "Clé admin Anthropic"), _l("Admin key (`sk-ant-admin…`, solo organizaciones). Da el gasto; el saldo se estima con el que apuntes.", "Admin key (`sk-ant-admin…`, organizations only). Gives spend; balance estimated.", "Clé admin (`sk-ant-admin…`). Donne les dépenses ; solde estimé."), live=True, provider="anthropic", url="https://console.anthropic.com/settings/admin-keys"),
    EnvVar("KIMI_API_KEY", "providers", "secret", _l("Clave de Kimi (Moonshot)", "Kimi (Moonshot) key", "Clé Kimi (Moonshot)"), _l("Clave de la plataforma internacional (`api.moonshot.ai`); da el saldo en USD.", "International platform key; gives the balance in USD.", "Clé de la plateforme internationale ; solde en USD."), live=True, provider="kimi-coding", url="https://platform.kimi.ai/console/api-keys"),
    EnvVar("KIMI_CN_API_KEY", "providers", "secret", _l("Clave de Kimi China", "Kimi China key", "Clé Kimi Chine"), _l("Clave de la plataforma china (`api.moonshot.cn`); saldo en CNY.", "China platform key; balance in CNY.", "Clé de la plateforme chinoise ; solde en CNY."), live=True, provider="kimi-coding-cn", url="https://platform.kimi.com/console/api-keys"),
    EnvVar("NOVITA_API_KEY", "providers", "secret", _l("Clave de Novita", "Novita key", "Clé Novita"), _l("La misma que usa Hermes; da el saldo.", "Same as Hermes’; gives the balance.", "La même que Hermes ; donne le solde."), live=True, provider="novita", url="https://novita.ai/settings/key-management"),
    EnvVar("XAI_MANAGEMENT_KEY", "providers", "secret", _l("Clave de gestión de xAI", "xAI management key", "Clé de gestion xAI"), _l("Clave de gestión (Management keys, lectura de facturación); necesita el id del equipo. El saldo baja al cerrar cada ciclo.", "Management key (billing read); needs the team id. Balance drops at cycle close.", "Clé de gestion ; nécessite l’id d’équipe. Le solde baisse à la clôture du cycle."), live=True, provider="xai", url="https://console.x.ai"),
    EnvVar("XAI_TEAM_ID", "providers", "text", _l("Id del equipo de xAI", "xAI team id", "Id d’équipe xAI"),
           _l("Aparece en la consola de xAI (Settings › Team).", "Shown in the xAI console (Settings › Team).", "Visible dans la console xAI."),
           live=True, provider="xai", url="https://console.x.ai"),
    # ─── Red y acceso ──────────────────────────────────────────────────
    EnvVar("GATEWAY_PUBLIC_URL", "access", "url",
           _l("Dirección pública del Gateway", "Gateway public address", "Adresse publique du Gateway"),
           _l("La que usa el móvil (va en el QR de emparejamiento). Vacía = la de esta página.",
              "The one the phone uses (goes in the pairing QR). Empty = this page’s address.",
              "Celle qu’utilise le téléphone (dans le QR d’appairage). Vide = celle de cette page.")),
    EnvVar("GATEWAY_ADMIN_NETWORKS", "access", "networks",
           _l("Redes que pueden abrir /admin", "Networks allowed to open /admin", "Réseaux autorisés pour /admin"),
           _l("Redes separadas por comas (`192.168.1.0/24, 10.0.0.5`). Desde fuera, /admin no existe. Vacío = redes privadas. Debe incluir tu IP actual.",
              "Comma-separated networks. From outside, /admin does not exist. Empty = private networks. Must include your current IP.",
              "Réseaux séparés par des virgules. Hors de ces réseaux, /admin n’existe pas. Vide = réseaux privés. Doit inclure votre IP."), ""),
    EnvVar("GATEWAY_TRUSTED_PROXIES", "access", "networks",
           _l("Proxies de confianza", "Trusted proxies", "Proxies de confiance"),
           _l("De estos se acepta `X-Forwarded-For` para saber la IP real del cliente. Vacío = redes privadas; mejor la IP del proxy inverso.",
              "`X-Forwarded-For` is accepted from these to know the real client IP. Empty = private networks; better the reverse proxy’s IP.",
              "`X-Forwarded-For` est accepté de ceux-ci. Vide = réseaux privés ; mieux vaut l’IP du proxy inverse."), ""),
    EnvVar("GATEWAY_ADMIN_PASSWORD_HASH", "access", "password",
           _l("Contraseña de /admin", "/admin password", "Mot de passe /admin"),
           _l("Se escribe en claro y se guarda su hash. Vale al reiniciar; no se puede vaciar desde aquí.",
              "Typed in clear, its hash is stored. Applies after restart; cannot be emptied from here.",
              "Saisi en clair, son hachage est stocké. Effectif au redémarrage ; ne peut pas être vidé d’ici.")),
    EnvVar("GATEWAY_INTERNAL_KEY", "access", "secret",
           _l("Clave interna con device-mcp", "Internal key with device-mcp", "Clé interne avec device-mcp"),
           _l("La usa `device-mcp` (su .env) para llamar al Gateway. Cambiarla aquí sin cambiarla allí rompe las herramientas del móvil.",
              "Used by `device-mcp` (its .env) to call the Gateway. Changing it here only breaks the phone tools.",
              "Utilisée par `device-mcp`. La changer seulement ici casse les outils du téléphone.")),
    # ─── Otros ─────────────────────────────────────────────────────────
    EnvVar("GATEWAY_AGENT_PANEL_URL", "other", "url",
           _l("Enlace al panel del agente", "Agent panel link", "Lien du panneau de l’agent"),
           _l("Se muestra en Ajustes. Vacío = sin enlace.", "Shown in Settings. Empty = no link.", "Affiché dans Réglages. Vide = aucun lien.")),
    EnvVar("GATEWAY_OUTBOX_LIMIT", "other", "int",
           _l("Mensajes pendientes por sesión", "Pending messages per session", "Messages en attente par session"),
           _l("Los que se guardan para reenviar al móvil si se reconecta.", "Kept to resend to the phone when it reconnects.",
              "Conservés pour renvoi au téléphone à la reconnexion."), "500", minimum=50, maximum=10_000),
)

ENV_GROUPS = {
    "agent": _l("Agente", "Agent", "Agent"),
    "models": _l("Modelos", "Models", "Modèles"),
    "providers": _l("Claves de consumo", "Usage keys", "Clés de consommation"),
    "access": _l("Red y acceso", "Network and access", "Réseau et accès"),
    "other": _l("Otros", "Other", "Autres"),
}

_BY_NAME = {v.name: v for v in ENV_VARS}


class EnvError(ValueError):
    pass


def read_overrides(db_path: str) -> dict[str, str]:
    """Cambios guardados, leídos directamente de `gateway.db` (antes de crear nada)."""
    if db_path == ":memory:" or not os.path.exists(db_path):
        return {}
    try:
        db = sqlite3.connect(db_path)
        try:
            row = db.execute("SELECT value FROM settings WHERE key = ?", (OVERRIDES_KEY,)).fetchone()
        finally:
            db.close()
        data = json.loads(row[0]) if row else {}
    except (sqlite3.Error, ValueError):
        return {}
    return {k: str(v) for k, v in (data or {}).items() if k in _BY_NAME}


def effective_environ(base: Mapping[str, str], db_path: str) -> dict[str, str]:
    return {**base, **read_overrides(db_path)}


def _validate(var: EnvVar, raw: str, client_ip: str | None) -> str:
    from .netguard import in_networks, parse_networks  # evita el ciclo con config

    value = raw.strip()
    if var.kind in ("secret",):
        return value
    if var.kind == "password":
        if len(value) < 10:
            raise EnvError("Mínimo 10 caracteres")
        from .admin import hash_password
        return hash_password(value)
    if not value:
        return value
    if var.kind == "url":
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise EnvError("Se esperaba una URL http(s)://…")
        return value.rstrip("/")
    if var.kind in ("int", "float"):
        try:
            number = float(value.replace(",", "."))
        except ValueError as exc:
            raise EnvError("Número no válido") from exc
        if var.kind == "int" and number != int(number):
            raise EnvError("Se esperaba un número entero")
        if (var.minimum is not None and number < var.minimum) or (var.maximum is not None and number > var.maximum):
            raise EnvError(f"Entre {var.minimum:g} y {var.maximum:g}")
        return str(int(number)) if var.kind == "int" else f"{number:g}"
    if var.kind == "networks":
        try:
            networks = parse_networks(value)
        except ValueError as exc:
            raise EnvError("Red no válida (p. ej. 192.168.1.0/24)") from exc
        if var.name == "GATEWAY_ADMIN_NETWORKS" and client_ip and not in_networks(client_ip, networks):
            raise EnvError(f"Tu IP ({client_ip}) quedaría fuera: no podrías volver a entrar en /admin")
        return ", ".join(str(n) for n in networks)
    if var.kind == "list":
        return ",".join(p.strip() for p in value.split(",") if p.strip())
    if var.kind == "choice":
        if value not in var.choices:
            raise EnvError("Valor no válido: " + " / ".join(var.choices))
        return value
    if var.kind == "json":
        from .config import _models_from_env
        try:
            _models_from_env(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise EnvError("JSON no válido: " + str(exc)[:120]) from exc
        return value
    return value


class EnvConfig:
    """Estado y cambios de las variables. [base] es el entorno del contenedor (el `.env`)."""

    def __init__(self, registry, base: Mapping[str, str], restart: Callable[[], None] | None = None,
                 on_live_change: Callable[[dict], None] | None = None):
        self._registry = registry
        self._base = dict(base)
        self._overrides: dict[str, str] = {
            k: str(v) for k, v in (registry.setting(OVERRIDES_KEY, {}) or {}).items() if k in _BY_NAME
        }
        # Lo que está en vigor desde el arranque, para saber qué cambios esperan un reinicio.
        self._loaded = {v.name: self.effective(v.name) for v in ENV_VARS}
        self._restart = restart
        # Se llama con el entorno efectivo al cambiar una variable `live`.
        self.on_live_change = on_live_change

    def environ(self) -> dict[str, str]:
        return {**self._base, **self._overrides}

    def effective(self, name: str) -> str:
        if name in self._overrides:
            return self._overrides[name]
        return self._base.get(name, "")

    def _pending(self, v: EnvVar) -> bool:
        return not v.live and self.effective(v.name) != self._loaded[v.name]

    def pending(self) -> list[str]:
        return [v.name for v in ENV_VARS if self._pending(v)]

    def describe(self) -> list[dict]:
        rows = []
        for v in ENV_VARS:
            value = self.effective(v.name)
            source = "admin" if v.name in self._overrides else ("env" if self._base.get(v.name, "") != "" else "default")
            row: dict[str, Any] = {
                "name": v.name, "group": v.group, "kind": v.kind, "label": v.label, "help": v.help,
                "choices": list(v.choices), "min": v.minimum, "max": v.maximum, "default": v.default,
                "source": source, "configured": value != "", "pending": self._pending(v), "live": v.live,
                "provider": v.provider, "url": v.url,
            }
            if not v.secret:
                row["value"] = value
                row["env_value"] = self._base.get(v.name, "")
            rows.append(row)
        return rows

    def set(self, name: str, raw: Any, client_ip: str | None = None) -> None:
        var = _BY_NAME.get(name)
        if var is None:
            raise EnvError("Variable desconocida")
        if not isinstance(raw, str):
            raise EnvError("Se esperaba texto")
        value = _validate(var, raw, client_ip)
        old = self.effective(name)
        self._overrides[name] = value
        self._save(var, old, value)

    def reset(self, name: str) -> None:
        var = _BY_NAME.get(name)
        if var is None:
            raise EnvError("Variable desconocida")
        if name in self._overrides:
            old = self._overrides.pop(name)
            self._save(var, old, None)

    def restart(self) -> None:
        if self._restart is not None:
            self._restart()

    def _save(self, var: EnvVar, old: str, new: str | None) -> None:
        self._registry.set_setting(OVERRIDES_KEY, self._overrides)
        if var.live and self.on_live_change is not None:
            self.on_live_change(self.environ())
        if var.secret:
            # Nunca el valor: solo si estaba puesto y cómo queda.
            def mask(v):
                return None if v is None else ("•••" if v else "")
            old, new_logged = mask(old), mask(new)
        else:
            new_logged = new
        self._registry.add_config_change(time.time(), "env:" + var.name, old, new_logged)


def _cli(argv: list[str]) -> int:
    """`python -m agentia_gateway.envconfig reset VARIABLE|--all` (recuperación sin /admin)."""
    if len(argv) != 2 or argv[0] != "reset":
        print(__doc__.strip().splitlines()[-2].strip())
        return 2
    from .storage import SessionRegistry
    registry = SessionRegistry(os.environ.get("GATEWAY_DB_PATH", "/data/gateway.db"))
    overrides = registry.setting(OVERRIDES_KEY, {}) or {}
    names = list(overrides) if argv[1] == "--all" else [argv[1]]
    for name in names:
        if overrides.pop(name, None) is not None:
            registry.add_config_change(time.time(), "env:" + name, "(consola)", None)
            print(f"{name}: vuelve al .env")
    registry.set_setting(OVERRIDES_KEY, overrides)
    registry.close()
    print("Reinicia el contenedor para aplicarlo.")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
