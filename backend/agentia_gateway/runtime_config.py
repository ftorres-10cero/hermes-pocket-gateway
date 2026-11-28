"""Ajustes del Gateway editables desde `/admin` sin reiniciar (2026-09-30).

Cada opción tiene un valor por defecto (el del `.env` si lo fija, si no el del código). Lo que se cambia
en `/admin` se guarda en `gateway.db` (`settings.runtime_overrides`) y manda sobre el `.env`; «Restablecer»
lo quita. Cada cambio queda en `config_changes` (qué, cuándo, antes y después).

Los secretos (claves, tokens, contraseñas) no están aquí a propósito: siguen en el `.env`.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Settings

DEFAULT_COMPACT_PROMPT = (
    "Vamos a continuar esta conversación en una sesión nueva, con el contexto compactado. Escribe un "
    "resumen completo pero conciso (máximo 400 palabras) de todo lo necesario para seguir: qué quiere el "
    "usuario, decisiones tomadas, datos y resultados importantes (rutas, nombres, cifras, identificadores), "
    "tareas pendientes y preferencias expresadas. No uses herramientas. Responde solo con el resumen."
)


@dataclass(frozen=True)
class Option:
    key: str
    kind: str  # int | float | bool | text
    group: str
    default: Callable[[Settings], Any]
    label: dict[str, str]
    help: dict[str, str] = field(default_factory=dict)
    minimum: float | None = None
    maximum: float | None = None
    unit: str = ""
    # Campo de `Settings` del que sale el valor por defecto (para saber si lo fija el `.env`).
    settings_field: str | None = None


def _l(es: str, en: str, fr: str) -> dict[str, str]:
    return {"es": es, "en": en, "fr": fr}


OPTIONS: tuple[Option, ...] = (
    # ─── Modelos ───────────────────────────────────────────────────────
    Option("model_attempts", "int", "models", lambda s: 3,
           _l("Modelos que se prueban en un turno", "Models tried per turn", "Modèles essayés par tour"),
           _l("Si el proveedor rechaza el modelo, se repite el turno con otro hasta este número de modelos distintos.",
              "If the provider rejects the model, the turn is retried with another one, up to this many different models.",
              "Si le fournisseur refuse le modèle, le tour est relancé avec un autre, jusqu’à ce nombre de modèles."),
           1, 10),
    Option("rate_limit_retries", "int", "models", lambda s: 2,
           _l("Reintentos por límite de uso", "Retries on rate limit", "Nouvelles tentatives sur limite d’usage"),
           _l("Ante un límite de uso (429), cuántas veces se espera y se repite con el mismo modelo antes de cambiar.",
              "On a rate limit (429), how many times to wait and retry the same model before switching.",
              "Sur une limite d’usage (429), combien de fois attendre et réessayer le même modèle avant de changer."),
           0, 10),
    Option("rate_limit_max_wait", "float", "models", lambda s: 60.0,
           _l("Espera máxima por límite de uso", "Max wait on rate limit", "Attente max. sur limite d’usage"),
           _l("Si el proveedor pide esperar más, se pasa directamente a otro modelo.",
              "If the provider asks to wait longer, switch to another model straight away.",
              "Si le fournisseur demande d’attendre plus, on passe directement à un autre modèle."),
           0, 600, "s"),
    Option("down_auth_s", "int", "models", lambda s: 86_400,
           _l("Fuera tras 401/403", "Out after 401/403", "Écarté après 401/403"),
           _l("Tiempo que un modelo queda fuera tras un error de credencial o de acceso.",
              "How long a model stays out after a credential or access error.",
              "Durée pendant laquelle un modèle est écarté après une erreur d’accès."), 0, 604_800, "s"),
    Option("down_bad_request_s", "int", "models", lambda s: 21_600,
           _l("Fuera tras 400/404", "Out after 400/404", "Écarté après 400/404"),
           _l("Modelo inexistente o petición rechazada.", "Unknown model or rejected request.", "Modèle inconnu ou requête refusée."),
           0, 604_800, "s"),
    Option("down_rate_limit_s", "int", "models", lambda s: 120,
           _l("Fuera tras límite de uso", "Out after rate limit", "Écarté après limite d’usage"),
           _l("Tras agotar los reintentos por 429.", "After retries on 429 run out.", "Après épuisement des tentatives sur 429."),
           0, 86_400, "s"),
    Option("down_other_s", "int", "models", lambda s: 900,
           _l("Fuera tras otros errores", "Out after other errors", "Écarté après d’autres erreurs"),
           _l("Errores del proveedor sin código conocido (5xx, sin respuesta…).", "Provider errors without a known code (5xx, no answer…).",
              "Erreurs du fournisseur sans code connu (5xx, pas de réponse…)."), 0, 86_400, "s"),
    Option("models_ttl", "float", "models", lambda s: s.models_ttl,
           _l("Caché de la lista de modelos", "Model list cache", "Cache de la liste des modèles"),
           _l("Cada cuánto se vuelve a pedir la lista a Hermes.", "How often the list is fetched again from Hermes.",
              "Fréquence de rechargement de la liste depuis Hermes."), 10, 86_400, "s", "models_ttl"),
    Option("credit_ttl", "float", "models", lambda s: s.credit_ttl,
           _l("Caché del saldo", "Credit cache", "Cache du crédit"),
           _l("Cada cuánto se vuelve a consultar el saldo a cada proveedor.", "How often each provider’s credit is queried again.",
              "Fréquence d’interrogation du crédit de chaque fournisseur."), 10, 86_400, "s", "credit_ttl"),
    Option("credit_low_threshold", "float", "models", lambda s: s.credit_low_threshold,
           _l("Umbral de «saldo bajo»", "«Low credit» threshold", "Seuil « crédit faible »"),
           _l("Por debajo de este saldo (en la moneda del proveedor) se avisa en la app y en /admin.",
              "Below this credit (in the provider’s currency) the app and /admin warn.",
              "Sous ce crédit (dans la devise du fournisseur), l’app et /admin avertissent."), 0, 10_000, "", "credit_low_threshold"),
    # ─── Contexto y proceso ────────────────────────────────────────────
    Option("context_threshold", "int", "context", lambda s: s.context_threshold,
           _l("Umbral de contexto que ve la app", "Context threshold shown in the app", "Seuil de contexte affiché dans l’app"),
           _l("Debe coincidir con compression.threshold_tokens de Hermes (es lo que muestra el indicador «tokens / umbral»).",
              "Should match Hermes compression.threshold_tokens (it is what the «tokens / threshold» indicator shows).",
              "Doit correspondre à compression.threshold_tokens de Hermes (affiché par l’indicateur « jetons / seuil »)."),
           1_000, 2_000_000, "tokens", "context_threshold"),
    Option("trace_enabled", "bool", "context", lambda s: s.trace_enabled,
           _l("Enviar el proceso interno a la app", "Send the internal process to the app", "Envoyer le processus interne à l’app"),
           _l("Subconversación plegable con herramientas, argumentos y resultados.", "Collapsible sub-conversation with tools, arguments and results.",
              "Sous-conversation repliable avec outils, arguments et résultats."), settings_field="trace_enabled"),
    Option("trace_max_chars", "int", "context", lambda s: s.trace_max_chars,
           _l("Texto máximo por paso del proceso", "Max text per process step", "Texte max. par étape"),
           _l("Argumentos y resultados más largos se recortan.", "Longer arguments and results are trimmed.", "Les textes plus longs sont tronqués."),
           200, 20_000, "car.", "trace_max_chars"),
    Option("compact_prompt", "text", "context", lambda s: DEFAULT_COMPACT_PROMPT,
           _l("Petición de resumen al compactar", "Summary request when compacting", "Demande de résumé au compactage"),
           _l("Lo que se le pide al modelo cuando el usuario pulsa «Compactar».", "What the model is asked when the user taps «Compact».",
              "Ce qui est demandé au modèle quand l’utilisateur touche « Compacter »."), 20, 4_000),
    # ─── Avisos ────────────────────────────────────────────────────────
    Option("push_replies", "bool", "push", lambda s: True,
           _l("Avisar de respuestas con la app cerrada", "Notify replies with the app closed", "Notifier les réponses avec l’app fermée"),
           _l("Si un turno termina con el móvil desconectado, la respuesta llega como aviso push.",
              "If a turn ends with the phone disconnected, the reply arrives as a push notification.",
              "Si un tour se termine avec le téléphone déconnecté, la réponse arrive en notification push.")),
    Option("push_max_bytes", "int", "push", lambda s: 3_000,
           _l("Tamaño máximo del texto de un aviso", "Max notification text size", "Taille max. du texte d’un avis"),
           _l("Los textos más largos se recortan; la respuesta completa está en el chat.", "Longer texts are trimmed; the full reply is in the chat.",
              "Les textes plus longs sont tronqués ; la réponse complète est dans le chat."), 200, 20_000, "bytes"),
    # ─── Herramientas del móvil ────────────────────────────────────────
    Option("tool_timeout", "float", "tools", lambda s: s.tool_timeout,
           _l("Espera máxima de una herramienta del móvil", "Max wait for a phone tool", "Attente max. d’un outil du téléphone"),
           _l("Incluye la confirmación del usuario (hasta 120 s) y la ejecución (30 s). Debe ser menor que el timeout MCP de Hermes (170 s).",
              "Includes user confirmation (up to 120 s) and execution (30 s). Must be below Hermes’ MCP timeout (170 s).",
              "Inclut la confirmation (jusqu’à 120 s) et l’exécution (30 s). Doit rester sous le délai MCP de Hermes (170 s)."),
           10, 165, "s", "tool_timeout"),
    Option("approval_timeout", "int", "tools", lambda s: 300,
           _l("Espera de un permiso del agente", "Wait for an agent permission", "Attente d’une autorisation de l’agent"),
           _l("Cuánto espera la petición de permiso en la app. Debe coincidir con `approvals.timeout` de Hermes (300 s).",
              "How long the permission request waits in the app. Must match Hermes’ `approvals.timeout` (300 s).",
              "Durée d’attente de la demande dans l’app. Doit correspondre à `approvals.timeout` de Hermes (300 s)."),
           30, 3_600, "s"),
    Option("approval_session_minutes", "int", "tools", lambda s: 120,
           _l("Duración de «permitir en esta conversación» (puertas)", "Duration of “allow in this conversation” (gates)",
              "Durée de « autoriser dans cette conversation » (portes)"),
           _l("Una puerta del servidor (p. ej. la de una base de datos) deja de pedir permiso en esa conversación durante este tiempo. Al empezar otra conversación o reiniciar el Gateway se vuelve a pedir.",
              "A server gate (e.g. a database gate) stops asking in that conversation for this long. A new conversation or a Gateway restart asks again.",
              "Une porte du serveur (p. ex. celle d'une base de données) ne redemande plus dans cette conversation pendant ce temps. Une nouvelle conversation ou un redémarrage du Gateway redemande."),
           5, 1_440, "min"),
    # ─── Ficheros (la lista de agentes se gestiona en /admin › Agentes) ──
    Option("upload_max_mb", "int", "agents", lambda s: 25,
           _l("Tamaño máximo de un fichero subido", "Max uploaded file size", "Taille max. d’un fichier envoyé"),
           _l("Ficheros que el móvil envía al agente.", "Files the phone sends to the agent.", "Fichiers que le téléphone envoie à l’agent."),
           1, 500, "MB"),
    Option("share_max_mb", "int", "agents", lambda s: 100,
           _l("Tamaño máximo de un fichero compartido", "Max shared file size", "Taille max. d’un fichier partagé"),
           _l("Ficheros que el agente ofrece al móvil (herramienta `share_file`).",
              "Files the agent offers to the phone (`share_file` tool).",
              "Fichiers que l’agent propose au téléphone (outil `share_file`)."), 1, 1_000, "MB"),
    # ─── Seguridad (filtro de red, netguard.py) ────────────────────────
    Option("legacy_tokens", "bool", "security", lambda s: True,
           _l("Aceptar tokens fijos", "Accept fixed tokens", "Accepter les jetons fixes"),
           _l("Tokens creados antes del emparejamiento por QR. Desactívalo cuando todos los móviles estén emparejados: un token fijo copiado vale desde cualquier sitio.",
              "Tokens created before QR pairing. Turn it off once every phone is paired: a copied fixed token works from anywhere.",
              "Jetons créés avant l’appairage par QR. À désactiver quand tous les téléphones sont appairés.")),
    Option("access_token_ttl", "int", "security", lambda s: 900,
           _l("Duración del token de acceso", "Access token lifetime", "Durée du jeton d’accès"),
           _l("Los móviles emparejados firman un reto para conseguir otro al caducar.",
              "Paired phones sign a challenge to get a new one when it expires.",
              "Les téléphones appairés signent un défi pour en obtenir un autre."), 60, 86_400, "s"),
    Option("pairing_ttl", "int", "security", lambda s: 600,
           _l("Validez del código de emparejamiento", "Pairing code validity", "Validité du code d’appairage"),
           _l("Tiempo para escanear el QR; el código solo sirve una vez.", "Time to scan the QR; the code works once.",
              "Temps pour scanner le QR ; le code ne sert qu’une fois."), 60, 3_600, "s"),
    Option("notify_new_device", "bool", "security", lambda s: True,
           _l("Avisar al emparejar un dispositivo", "Notify when a device is paired", "Avertir à l’appairage d’un appareil"),
           _l("Aviso push a los móviles con avisos activados.", "Push notification to phones with notifications on.",
              "Avis push aux téléphones avec les avis activés.")),
    Option("notify_new_network", "bool", "security", lambda s: True,
           _l("Avisar de conexiones desde una red nueva", "Notify connections from a new network", "Avertir des connexions depuis un nouveau réseau"),
           _l("La primera vez que un dispositivo entra desde una red (misma /24) que no había usado.",
              "The first time a device connects from a network (same /24) it had not used.",
              "La première fois qu’un appareil se connecte depuis un réseau (même /24) jamais utilisé.")),
    Option("notify_ip_blocked", "bool", "security", lambda s: False,
           _l("Avisar al bloquear una IP", "Notify when an IP is blocked", "Avertir au blocage d’une IP"),
           _l("Puede ser ruidoso si hay robots probando credenciales.", "Can be noisy if bots are probing credentials.",
              "Peut être bruyant si des robots testent des identifiants.")),
    Option("auth_fail_limit", "int", "security", lambda s: 10,
           _l("Credenciales inválidas antes de bloquear", "Invalid credentials before blocking", "Identifiants invalides avant blocage"),
           _l("Intentos fallidos desde una misma IP (fuera de las redes de administración) dentro de la ventana.",
              "Failed attempts from one IP (outside the admin networks) within the window.",
              "Tentatives échouées depuis une même IP (hors réseaux d’administration) dans la fenêtre."), 3, 100),
    Option("auth_fail_window", "int", "security", lambda s: 600,
           _l("Ventana de intentos fallidos", "Failed attempts window", "Fenêtre des tentatives échouées"),
           _l("Periodo en el que se cuentan los fallos.", "Period in which failures are counted.", "Période de décompte des échecs."),
           60, 86_400, "s"),
    Option("auth_block_s", "int", "security", lambda s: 900,
           _l("Duración del bloqueo", "Block duration", "Durée du blocage"),
           _l("Tiempo que una IP queda bloqueada (se puede desbloquear antes desde aquí).",
              "How long an IP stays blocked (it can be unblocked earlier from here).",
              "Durée de blocage d’une IP (déblocable plus tôt d’ici)."), 60, 604_800, "s"),
    Option("requests_per_minute", "int", "security", lambda s: 120,
           _l("Peticiones por minuto y por IP", "Requests per minute per IP", "Requêtes par minute et par IP"),
           _l("Por encima se responde 429. No se aplica a las redes de administración.",
              "Above this, 429 is returned. Not applied to admin networks.",
              "Au-delà, réponse 429. Ne s’applique pas aux réseaux d’administration."), 10, 10_000),
    Option("max_body_bytes", "int", "security", lambda s: 262_144,
           _l("Tamaño máximo de una petición", "Max request size", "Taille max. d’une requête"),
           _l("Cuerpo HTTP máximo; más grande responde 413.", "Maximum HTTP body; larger returns 413.", "Corps HTTP max. ; au-delà, 413."),
           4_096, 10_485_760, "bytes"),
    Option("ws_max_bytes", "int", "security", lambda s: 1_048_576,
           _l("Tamaño máximo de un mensaje del móvil", "Max phone message size", "Taille max. d’un message du téléphone"),
           _l("Mensaje WebSocket máximo; más grande cierra la conexión (1009).",
              "Maximum WebSocket message; larger closes the connection (1009).",
              "Message WebSocket max. ; au-delà, la connexion est fermée (1009)."), 16_384, 16_777_216, "bytes"),
)

GROUPS = {
    "models": _l("Modelos y fallos", "Models and failures", "Modèles et échecs"),
    "context": _l("Contexto y proceso interno", "Context and internal process", "Contexte et processus interne"),
    "push": _l("Avisos", "Notifications", "Avis"),
    "tools": _l("Herramientas del móvil", "Phone tools", "Outils du téléphone"),
    "agents": _l("Ficheros", "Files", "Fichiers"),
    "security": _l("Seguridad", "Security", "Sécurité"),
}

_BY_KEY = {o.key: o for o in OPTIONS}
_ENV_DEFAULTS = Settings()


class ConfigError(ValueError):
    pass


class RuntimeConfig:
    def __init__(self, settings: Settings, registry=None):
        self._settings = settings
        self._registry = registry
        self._overrides: dict[str, Any] = {}
        if registry is not None:
            stored = registry.setting("runtime_overrides", {})
            self._overrides = {k: v for k, v in (stored or {}).items() if k in _BY_KEY}

    def default(self, key: str) -> Any:
        return _BY_KEY[key].default(self._settings)

    def get(self, key: str) -> Any:
        if key in self._overrides:
            return self._overrides[key]
        return self.default(key)

    def source(self, key: str) -> str:
        """`admin` (cambiado en /admin), `env` (lo fija el .env) o `default` (valor del código)."""
        if key in self._overrides:
            return "admin"
        option = _BY_KEY[key]
        if option.settings_field and getattr(self._settings, option.settings_field) != getattr(_ENV_DEFAULTS, option.settings_field):
            return "env"
        return "default"

    def set(self, key: str, raw: Any) -> Any:
        option = _BY_KEY.get(key)
        if option is None:
            raise ConfigError("Ajuste desconocido")
        value = _coerce(option, raw)
        old = self.get(key)
        self._overrides[key] = value
        self._save(key, old, value)
        return value

    def reset(self, key: str) -> None:
        if key not in _BY_KEY:
            raise ConfigError("Ajuste desconocido")
        if key in self._overrides:
            old = self._overrides.pop(key)
            self._save(key, old, None)

    def describe(self) -> list[dict]:
        return [
            {
                "key": o.key, "kind": o.kind, "group": o.group, "label": o.label, "help": o.help,
                "min": o.minimum, "max": o.maximum, "unit": o.unit,
                "value": self.get(o.key), "default": self.default(o.key), "source": self.source(o.key),
            }
            for o in OPTIONS
        ]

    def _save(self, key: str, old: Any, new: Any) -> None:
        if self._registry is None:
            return
        self._registry.set_setting("runtime_overrides", self._overrides)
        self._registry.add_config_change(time.time(), key, old, new)


def _coerce(option: Option, raw: Any) -> Any:
    try:
        if option.kind == "bool":
            if isinstance(raw, bool):
                value: Any = raw
            elif str(raw).strip().lower() in ("1", "true", "sí", "si", "yes", "on"):
                value = True
            elif str(raw).strip().lower() in ("0", "false", "no", "off"):
                value = False
            else:
                raise ConfigError("Se esperaba sí o no")
            return value
        if option.kind == "text":
            value = " ".join(str(raw).split()) if "\n" not in str(raw) else str(raw).strip()
            if option.minimum is not None and len(value) < option.minimum:
                raise ConfigError(f"Mínimo {int(option.minimum)} caracteres")
            if option.maximum is not None and len(value) > option.maximum:
                raise ConfigError(f"Máximo {int(option.maximum)} caracteres")
            return value
        number = float(str(raw).strip().replace(",", "."))
        if number != number:  # NaN
            raise ConfigError("Número no válido")
        value = int(number) if option.kind == "int" else number
        if option.kind == "int" and number != int(number):
            raise ConfigError("Se esperaba un número entero")
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError("Valor no válido") from exc
    if option.minimum is not None and value < option.minimum:
        raise ConfigError(f"Mínimo {option.minimum:g}")
    if option.maximum is not None and value > option.maximum:
        raise ConfigError(f"Máximo {option.maximum:g}")
    return value
