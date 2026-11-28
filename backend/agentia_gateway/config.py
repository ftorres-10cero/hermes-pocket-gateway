import json
import os
from dataclasses import dataclass, field
from typing import Mapping

# Modelos conocidos (doc 39 §2): con `GATEWAY_MODEL_SOURCE=hermes` (por defecto) solo aportan nombre y
# descripción a los que anuncie Hermes y sirven de lista de reserva si Hermes no responde; con `static`
# son la lista permitida completa. `id` y `provider` son los de Hermes (`/api/model/options`).
DEFAULT_MODELS: tuple[dict, ...] = (
    {
        "id": "deepseek-v4-flash",
        "name": "DeepSeek V4 Flash",
        "provider": "deepseek",
        "provider_name": "DeepSeek",
        "description": "Rápido y económico; el predeterminado.",
        "capabilities": ["tools"],
    },
    {
        "id": "deepseek-v4-pro",
        "name": "DeepSeek V4 Pro",
        "provider": "deepseek",
        "provider_name": "DeepSeek",
        "description": "Más capaz y más lento.",
        "capabilities": ["tools"],
    },
)


@dataclass(frozen=True)
class Settings:
    hermes_url: str = "http://hermes:8642"
    hermes_key: str = ""
    # Hashes SHA-256 (hex) de los tokens de dispositivo válidos. Nunca el token en claro.
    device_token_hashes: frozenset[str] = frozenset()
    # Máximo de silencio entre eventos de Hermes antes de darlo por caído (s).
    hermes_read_timeout: float = 190.0
    outbox_limit: int = 500
    # Secreto compartido con `device-mcp` para el endpoint interno de herramientas. Vacío = desactivado.
    internal_key: str = ""
    # Espera máxima de un tool.result: 120 s de confirmación + 30 s de ejecución (doc 39 §5) + margen.
    tool_timeout: float = 155.0
    db_path: str = "/data/gateway.db"
    models: tuple[dict, ...] = DEFAULT_MODELS
    default_model: str = "deepseek-v4-flash"
    # `hermes`: la lista permitida son los modelos de los proveedores con credencial en Hermes (incluidos
    # los gratuitos); `static`: solo `models`.
    model_source: str = "hermes"
    # Proveedores de Hermes que nunca se ofrecen (p. ej. `moa`, que es virtual).
    excluded_providers: frozenset[str] = frozenset({"moa"})
    # Segundos que se reutiliza la lista de Hermes y el saldo consultado a cada proveedor.
    models_ttl: float = 300.0
    credit_ttl: float = 120.0
    # Por debajo de este saldo (en la moneda del proveedor) se avisa de «saldo bajo».
    credit_low_threshold: float = 1.0
    # Orden de preferencia al cambiar de modelo (sin saldo o caído). La página de administración lo sustituye.
    preferred_models: tuple[str, ...] = ()
    # Hash SHA-256 (hex) de la contraseña de `/admin`. Vacío = página de administración desactivada.
    admin_password_hash: str = ""
    # Claves para consultar el saldo (solo lectura; nunca salen del gateway). Clave: proveedor de Hermes.
    provider_keys: dict[str, str] = field(default_factory=dict)
    # Datos extra de esas consultas (p. ej. `XAI_TEAM_ID`).
    credit_extras: dict[str, str] = field(default_factory=dict)
    # Enviar al móvil el proceso interno del agente (`agent.trace`, doc 39 §8) y su tope de texto por paso.
    trace_enabled: bool = True
    trace_max_chars: int = 2000
    # Umbral de compactación automática de Hermes (`compression.threshold_tokens`), para `session.context`.
    context_threshold: int = 50_000
    # Enlace al panel propio del agente (Hermes) que /admin muestra; vacío = sin enlace.
    agent_panel_url: str = ""
    # Filtro de red (netguard.py). Proxies de los que se acepta `X-Forwarded-For` y redes desde las que se
    # puede abrir /admin; listas de redes separadas por comas, vacías = redes privadas.
    trusted_proxies: str = ""
    admin_networks: str = ""
    # Dirección pública del gateway que va en el QR de emparejamiento; vacía = la de la página de /admin.
    public_url: str = ""
    # Ficheros (doc 39 §11): [files_dir] guarda lo que sube el móvil (el sandbox de los agentes lo monta en
    # [agent_files_dir], solo lectura) y [workspace_dir] es el `/workspace` del sandbox, de donde salen los
    # ficheros que comparte el agente (montado aquí en la misma ruta, solo lectura). Vacíos = sin ficheros.
    files_dir: str = ""
    agent_files_dir: str = "/movil"
    workspace_dir: str = ""
    # Agentes (doc 39 §2.1): carpeta que exporta el host con los profiles de Hermes (profiles.json y sus
    # avatares; infra/agents-export) y carpeta donde se guardan los iconos subidos en /admin. Vacías = sin
    # sincronización con Hermes / iconos solo en memoria (pruebas).
    hermes_export_dir: str = ""
    agent_icons_dir: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        """[environ]: entorno del contenedor con los cambios de /admin (`envconfig`); por defecto, `os.environ`."""
        environ = os.environ if environ is None else environ
        hashes = environ.get("GATEWAY_DEVICE_TOKEN_HASHES", "")
        return cls(
            hermes_url=environ.get("GATEWAY_HERMES_URL", cls.hermes_url),
            hermes_key=environ.get("GATEWAY_HERMES_KEY", ""),
            device_token_hashes=frozenset(h.strip().lower() for h in hashes.split(",") if h.strip()),
            hermes_read_timeout=float(environ.get("GATEWAY_HERMES_READ_TIMEOUT", cls.hermes_read_timeout)),
            outbox_limit=int(environ.get("GATEWAY_OUTBOX_LIMIT", cls.outbox_limit)),
            internal_key=environ.get("GATEWAY_INTERNAL_KEY", ""),
            tool_timeout=float(environ.get("GATEWAY_TOOL_TIMEOUT", cls.tool_timeout)),
            db_path=environ.get("GATEWAY_DB_PATH", cls.db_path),
            models=_models_from_env(environ.get("GATEWAY_MODELS", "")),
            default_model=environ.get("GATEWAY_DEFAULT_MODEL", cls.default_model),
            # Una lista fija en GATEWAY_MODELS implica origen estático salvo que se pida otra cosa.
            model_source=environ.get(
                "GATEWAY_MODEL_SOURCE", "static" if environ.get("GATEWAY_MODELS", "").strip() else cls.model_source
            ),
            excluded_providers=frozenset(
                p.strip() for p in environ.get("GATEWAY_EXCLUDED_PROVIDERS", "moa").split(",") if p.strip()
            ),
            models_ttl=float(environ.get("GATEWAY_MODELS_TTL", cls.models_ttl)),
            credit_ttl=float(environ.get("GATEWAY_CREDIT_TTL", cls.credit_ttl)),
            credit_low_threshold=float(environ.get("GATEWAY_CREDIT_LOW", cls.credit_low_threshold)),
            preferred_models=tuple(
                m.strip() for m in environ.get("GATEWAY_PREFERRED_MODELS", "").split(",") if m.strip()
            ),
            admin_password_hash=environ.get("GATEWAY_ADMIN_PASSWORD_HASH", "").strip().lower(),
            trace_enabled=environ.get("GATEWAY_TRACE", "1").strip().lower() not in ("0", "false", "no", "off"),
            trace_max_chars=int(environ.get("GATEWAY_TRACE_MAX_CHARS", cls.trace_max_chars)),
            context_threshold=int(environ.get("GATEWAY_CONTEXT_THRESHOLD", cls.context_threshold)),
            agent_panel_url=environ.get("GATEWAY_AGENT_PANEL_URL", "").strip(),
            trusted_proxies=environ.get("GATEWAY_TRUSTED_PROXIES", "").strip(),
            admin_networks=environ.get("GATEWAY_ADMIN_NETWORKS", "").strip(),
            public_url=environ.get("GATEWAY_PUBLIC_URL", "").strip().rstrip("/"),
            files_dir=environ.get("GATEWAY_FILES_DIR", "").strip().rstrip("/"),
            agent_files_dir=environ.get("GATEWAY_AGENT_FILES_DIR", cls.agent_files_dir).strip().rstrip("/") or cls.agent_files_dir,
            workspace_dir=environ.get("GATEWAY_WORKSPACE_DIR", "").strip().rstrip("/"),
            hermes_export_dir=environ.get("GATEWAY_HERMES_EXPORT_DIR", "").strip().rstrip("/"),
            agent_icons_dir=environ.get("GATEWAY_AGENT_ICONS_DIR", "").strip().rstrip("/"),
            provider_keys=credit_keys(environ)[0],
            credit_extras=credit_keys(environ)[1],
        )

    def __post_init__(self) -> None:
        ids = [m["id"] for m in self.models]
        if len(set(ids)) != len(ids) or self.default_model not in ids:
            raise ValueError("GATEWAY_MODELS debe tener ids únicos e incluir GATEWAY_DEFAULT_MODEL")
        from .netguard import parse_networks  # valida las listas de redes al arrancar
        parse_networks(self.trusted_proxies)
        parse_networks(self.admin_networks)
        if self.model_source not in ("hermes", "static"):
            raise ValueError("GATEWAY_MODEL_SOURCE debe ser «hermes» o «static»")


# Claves de consumo: variables de entorno de cada proveedor cuyo saldo o gasto sabe consultar el gateway
# (`credit.py`), en orden de preferencia (la primera con valor). Las normales llevan el mismo nombre que en
# Hermes, para poder copiar la línea de su `.env`.
CREDIT_KEY_ENV: dict[str, tuple[str, ...]] = {
    "deepseek": ("DEEPSEEK_API_KEY",),
    # La de gestión da el saldo de la cuenta; la normal, solo lo que le queda a la clave si tiene límite.
    "openrouter": ("OPENROUTER_MANAGEMENT_KEY", "OPENROUTER_API_KEY"),
    # Admin keys de solo lectura de gasto, no las claves con las que Hermes llama al modelo.
    "openai-api": ("OPENAI_ADMIN_KEY",),
    "anthropic": ("ANTHROPIC_ADMIN_KEY",),
    "kimi-coding": ("KIMI_API_KEY",),
    "kimi-coding-cn": ("KIMI_CN_API_KEY",),
    "novita": ("NOVITA_API_KEY",),
    "xai": ("XAI_MANAGEMENT_KEY",),
}
CREDIT_EXTRA_ENV: tuple[str, ...] = ("XAI_TEAM_ID",)
# Compatibilidad: primera variable de cada proveedor.
PROVIDER_KEY_ENV: dict[str, str] = {p: envs[0] for p, envs in CREDIT_KEY_ENV.items()}


def credit_keys(environ: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """`(claves por proveedor, datos extra)` a partir del entorno."""
    keys = {}
    for provider, names in CREDIT_KEY_ENV.items():
        value = next((environ.get(n, "").strip() for n in names if environ.get(n, "").strip()), "")
        if value:
            keys[provider] = value
    extras = {n: environ.get(n, "").strip() for n in CREDIT_EXTRA_ENV if environ.get(n, "").strip()}
    return keys, extras


def _models_from_env(raw: str) -> tuple[dict, ...]:
    """`GATEWAY_MODELS`: lista JSON con `id`, `name` y `provider` obligatorios. Vacía = `DEFAULT_MODELS`."""
    if not raw.strip():
        return DEFAULT_MODELS
    models = []
    for m in json.loads(raw):
        if not all(isinstance(m.get(k), str) and m[k] for k in ("id", "name", "provider")):
            raise ValueError("cada modelo de GATEWAY_MODELS necesita id, name y provider")
        models.append({
            "id": m["id"],
            "name": m["name"],
            "provider": m["provider"],
            "provider_name": str(m.get("provider_name") or m["provider"]),
            "description": str(m.get("description", "")),
            "capabilities": [str(c) for c in m.get("capabilities", [])],
        })
    return tuple(models)
