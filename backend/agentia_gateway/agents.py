"""Agentes que el móvil puede elegir (doc 39 §2.1): cada uno es un profile de Hermes servido por el mismo
gateway multiplexado, al que se llega con el prefijo `/p/<id>/`. `default` es el profile principal (sin prefijo).

La lista se gestiona en /admin › Agentes (`AgentDirectory`): alta, edición, orden, visibilidad e icono de
cada agente. Con la sincronización automática activada, los profiles nuevos de Hermes se añaden solos y los
que se borran en Hermes desaparecen. Hermes no expone sus profiles por la API que usa el gateway; los
publica el host en una carpeta (infra/agents-export: `profiles.json` + avatares, sin secretos) que el
gateway monta en solo lectura.

Iconos: el subido en /admin manda; si no hay, el avatar del profile en Hermes (Bot Mode); si tampoco, la
app dibuja la inicial.
"""

import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

log = logging.getLogger("gateway.agents")

DEFAULT_AGENT = "default"
DEFAULT_AGENTS = "default | Hermes | Asistente general"
# Si la exportación del host tiene más de esto, no se fía de ella para borrar agentes.
EXPORT_MAX_AGE = 15 * 60
ICON_MAX_BYTES = 512 * 1024
ICON_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SETTING = "agents_directory"


def parse_agents(raw: str) -> list[dict]:
    """Lista `[{id, name, description}]` sin repetidos; `default` va siempre (primero si no se nombra).

    Formato antiguo del ajuste `agents` («id | nombre | descripción» por línea); se usa para migrarlo."""
    agents: list[dict] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        agent_id = parts[0].lower()
        if not _ID.fullmatch(agent_id) or agent_id in seen:
            continue
        seen.add(agent_id)
        agents.append({
            "id": agent_id,
            "name": (parts[1] if len(parts) > 1 and parts[1] else agent_id)[:60],
            "description": (parts[2] if len(parts) > 2 else "")[:300],
        })
    if DEFAULT_AGENT not in seen:
        agents.insert(0, {"id": DEFAULT_AGENT, "name": "Hermes", "description": "Asistente general"})
    return agents


def profile_prefix(agent: str | None) -> str:
    """Prefijo de ruta de la API de Hermes para [agent] (`""` para el principal)."""
    return "" if not agent or agent == DEFAULT_AGENT else f"/p/{agent}"


def icon_type(data: bytes) -> str | None:
    """Tipo MIME de una imagen PNG, JPEG o WebP por su firma; None si no es ninguna."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class AgentError(ValueError):
    pass


class AgentDirectory:
    """Agentes elegibles, guardados en el registro (`settings.agents_directory`).

    Cada entrada: `id`, `name`, `description`, `enabled` (visible en la app), `source` (`hermes` si viene de
    un profile, `manual` si se dio de alta a mano) y `follow` (nombre y descripción siguen a Hermes hasta
    que se editan en /admin). El orden de la lista es el de la app.
    """

    def __init__(self, registry, export_dir: str = "", icons_dir: str = "", legacy_agents: str | None = None):
        self._registry = registry
        self._export = Path(export_dir) if export_dir else None
        self._icons = Path(icons_dir) if icons_dir else None
        self._mem_icons: dict[str, tuple[bytes, str]] = {}  # sin carpeta (pruebas)
        self._lock = threading.Lock()
        self._export_cache: tuple[tuple, dict] | None = None
        stored = registry.setting(_SETTING) if registry is not None else None
        if isinstance(stored, dict) and isinstance(stored.get("entries"), list):
            self._entries = [e for e in (self._clean(x) for x in stored["entries"]) if e]
            self._autosync = bool(stored.get("autosync", True))
        else:
            # Migración del ajuste de texto `agents` (una línea por agente).
            self._entries = [
                {**a, "enabled": True, "source": "manual", "follow": False}
                for a in parse_agents(legacy_agents if legacy_agents is not None else DEFAULT_AGENTS)
            ]
            self._autosync = True
        self._ensure_default()

    # ─── Lectura ─────────────────────────────────────────────────────────────────────────────────

    @property
    def autosync(self) -> bool:
        return self._autosync

    def public(self) -> list[dict]:
        """Lo que ve la app: agentes visibles, en orden, con la URL de su icono si lo tienen."""
        self.maybe_sync()
        out = []
        for e in self._entries:
            if not e["enabled"]:
                continue
            item = {"id": e["id"], "name": e["name"], "description": e["description"]}
            version = self.icon_version(e["id"])
            if version:
                item["icon_url"] = f"/api/v1/agents/{e['id']}/icon?v={version}"
            out.append(item)
        return out

    def ids(self) -> set[str]:
        return {e["id"] for e in self._entries if e["enabled"]}

    def describe(self) -> dict:
        """Estado completo para /admin › Agentes."""
        self.maybe_sync()
        export = self.export()
        profiles = export.get("profiles", {})
        rows = []
        for e in self._entries:
            p = profiles.get(e["id"])
            rows.append({
                **e,
                "in_hermes": p is not None if export["ok"] else None,
                "hermes_name": p.get("name") if p else None,
                "hermes_description": p.get("description") if p else None,
                "icon": "custom" if self._custom_icon(e["id"]) else ("hermes" if p and p.get("avatar") else None),
                "icon_version": self.icon_version(e["id"]),
            })
        known = {e["id"] for e in self._entries}
        new = [
            {"id": pid, "name": p.get("name") or pid, "description": p.get("description") or "",
             "has_avatar": bool(p.get("avatar"))}
            for pid, p in profiles.items() if pid not in known
        ]
        return {
            "autosync": self._autosync,
            "entries": rows,
            "new": new,
            "export": {k: export[k] for k in ("configured", "ok", "exported_at", "count", "error")},
        }

    # ─── Exportación de Hermes ───────────────────────────────────────────────────────────────────

    def export(self) -> dict:
        """`profiles.json` del host: `{ok, exported_at, count, error, profiles: {id: {name, description, avatar}}}`.
        `ok` solo si existe, se puede leer y es reciente (EXPORT_MAX_AGE)."""
        result = {"configured": self._export is not None, "ok": False, "exported_at": None, "count": 0,
                  "error": None, "profiles": {}}
        if self._export is None:
            result["error"] = "sin carpeta de exportación"
            return result
        path = self._export / "profiles.json"
        try:
            st = path.stat()
        except OSError:
            result["error"] = "no hay profiles.json (¿falta el exportador del host?)"
            return result
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        if self._export_cache and self._export_cache[0] == sig:
            data = self._export_cache[1]
        else:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                result["error"] = f"profiles.json ilegible: {exc}"
                return result
            self._export_cache = (sig, data)
        profiles = {}
        for p in data.get("profiles", []) if isinstance(data, dict) else []:
            pid = str(p.get("id", "")).lower()
            if _ID.fullmatch(pid):
                profiles[pid] = {
                    "name": " ".join(str(p.get("name") or "").split())[:60] or None,
                    "description": " ".join(str(p.get("description") or "").split())[:300],
                    "avatar": p.get("avatar") if isinstance(p.get("avatar"), str) else None,
                }
        exported_at = data.get("exported_at") if isinstance(data, dict) else None
        result.update(exported_at=exported_at, count=len(profiles), profiles=profiles)
        if not isinstance(exported_at, (int, float)) or time.time() - exported_at > EXPORT_MAX_AGE:
            result["error"] = "la exportación del host está desactualizada"
            return result
        if DEFAULT_AGENT not in profiles:
            result["error"] = "la exportación no incluye el profile principal"
            return result
        result["ok"] = True
        return result

    def maybe_sync(self) -> None:
        if self._autosync:
            self.sync()

    def sync(self) -> dict:
        """Añade los profiles nuevos de Hermes, quita los que ya no existen y actualiza nombre y descripción de
        los que siguen a Hermes. Sin una exportación válida no toca nada (nunca vacía la lista por un fallo)."""
        export = self.export()
        if not export["ok"]:
            return {"ok": False, "error": export["error"], "added": [], "removed": []}
        profiles = export["profiles"]
        added, removed, changed = [], [], False
        with self._lock:
            kept = []
            for e in self._entries:
                p = profiles.get(e["id"])
                if p is None and e["id"] != DEFAULT_AGENT:
                    removed.append(e["id"])
                    changed = True
                    continue
                if p is not None:
                    if e["source"] != "hermes":
                        e["source"] = "hermes"
                        changed = True
                    if e["follow"]:
                        name = p["name"] or e["name"]
                        desc = p["description"] or e["description"]
                        if (name, desc) != (e["name"], e["description"]):
                            e["name"], e["description"] = name, desc
                            changed = True
                kept.append(e)
            known = {e["id"] for e in kept}
            for pid, p in profiles.items():
                if pid not in known:
                    kept.append({"id": pid, "name": p["name"] or pid, "description": p["description"],
                                 "enabled": True, "source": "hermes", "follow": True})
                    added.append(pid)
                    changed = True
            self._entries = kept
            if changed:
                self._save()
        for pid in removed:
            self.delete_icon(pid)
        if added or removed:
            log.info("agentes sincronizados con Hermes: +%s -%s", added, removed)
        return {"ok": True, "error": None, "added": added, "removed": removed}

    # ─── Escritura ───────────────────────────────────────────────────────────────────────────────

    def replace(self, entries: list, autosync: bool | None = None) -> None:
        """Guarda la lista completa editada en /admin (orden incluido)."""
        if not isinstance(entries, list):
            raise AgentError("Se esperaba una lista de agentes")
        old = {e["id"]: e for e in self._entries}
        clean, seen = [], set()
        for raw in entries:
            if not isinstance(raw, dict):
                raise AgentError("Agente mal formado")
            agent_id = str(raw.get("id", "")).strip().lower()
            if not _ID.fullmatch(agent_id):
                raise AgentError(f"Id no válido: «{agent_id}» (minúsculas, números, - y _; es el profile de Hermes)")
            if agent_id in seen:
                raise AgentError(f"Agente repetido: {agent_id}")
            seen.add(agent_id)
            prev = old.get(agent_id)
            name = " ".join(str(raw.get("name") or "").split())[:60] or agent_id
            desc = " ".join(str(raw.get("description") or "").split())[:300]
            # Editar el texto a mano deja de seguir a Hermes. Para volver a seguirlo se marca `follow` sin tocar
            # el texto (o en un agente que no lo seguía), y la siguiente sincronización trae el de Hermes.
            if prev is None:
                follow = bool(raw.get("follow", False))
            elif (name, desc) != (prev["name"], prev["description"]):
                follow = bool(raw.get("follow")) and not prev["follow"]
            else:
                follow = bool(raw.get("follow", prev["follow"]))
            clean.append({
                "id": agent_id, "name": name, "description": desc,
                "enabled": bool(raw.get("enabled", True)),
                "source": prev["source"] if prev else "manual",
                "follow": follow,
            })
        if DEFAULT_AGENT not in seen:
            raise AgentError("El agente principal (default) no se puede quitar; ocúltalo si no lo quieres en la app")
        with self._lock:
            self._entries = clean
            if autosync is not None:
                self._autosync = bool(autosync)
            self._save()
        for gone in set(old) - seen:
            self.delete_icon(gone)

    # ─── Iconos ──────────────────────────────────────────────────────────────────────────────────

    def set_icon(self, agent_id: str, data: bytes) -> None:
        if agent_id not in {e["id"] for e in self._entries}:
            raise AgentError("Agente desconocido")
        if len(data) > ICON_MAX_BYTES:
            raise AgentError(f"Icono de más de {ICON_MAX_BYTES // 1024} KB")
        mime = icon_type(data)
        if mime is None:
            raise AgentError("El icono debe ser PNG, JPEG o WebP")
        self.delete_icon(agent_id)
        if self._icons is None:
            self._mem_icons[agent_id] = (data, mime)
            return
        self._icons.mkdir(parents=True, exist_ok=True)
        tmp = self._icons / f".{agent_id}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, self._icons / f"{agent_id}{ICON_TYPES[mime]}")

    def delete_icon(self, agent_id: str) -> None:
        self._mem_icons.pop(agent_id, None)
        if self._icons is not None:
            for ext in ICON_TYPES.values():
                (self._icons / f"{agent_id}{ext}").unlink(missing_ok=True)

    def icon(self, agent_id: str) -> tuple[bytes, str] | None:
        """`(bytes, mime)` del icono: el subido en /admin o, si no hay, el avatar de Hermes."""
        custom = self._custom_icon(agent_id)
        if custom:
            return custom
        if self._export is None:
            return None
        p = self.export()["profiles"].get(agent_id)
        if not p or not p.get("avatar"):
            return None
        path = (self._export / p["avatar"]).resolve()
        if self._export.resolve() not in path.parents:
            return None  # la exportación no puede apuntar fuera de su carpeta
        try:
            data = path.read_bytes()[: ICON_MAX_BYTES + 1]
        except OSError:
            return None
        mime = icon_type(data)
        return (data, mime) if mime and len(data) <= ICON_MAX_BYTES else None

    def icon_version(self, agent_id: str) -> str | None:
        found = self.icon(agent_id)
        return hashlib.sha256(found[0]).hexdigest()[:12] if found else None

    def _custom_icon(self, agent_id: str) -> tuple[bytes, str] | None:
        if agent_id in self._mem_icons:
            return self._mem_icons[agent_id]
        if self._icons is None:
            return None
        for mime, ext in ICON_TYPES.items():
            path = self._icons / f"{agent_id}{ext}"
            if path.is_file():
                try:
                    return path.read_bytes(), mime
                except OSError:
                    return None
        return None

    # ─── Interno ─────────────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _clean(raw) -> dict | None:
        if not isinstance(raw, dict) or not _ID.fullmatch(str(raw.get("id", ""))):
            return None
        return {
            "id": raw["id"],
            "name": str(raw.get("name") or raw["id"])[:60],
            "description": str(raw.get("description") or "")[:300],
            "enabled": bool(raw.get("enabled", True)),
            "source": raw.get("source") if raw.get("source") in ("hermes", "manual") else "manual",
            "follow": bool(raw.get("follow", False)),
        }

    def _ensure_default(self) -> None:
        if DEFAULT_AGENT not in {e["id"] for e in self._entries}:
            self._entries.insert(0, {"id": DEFAULT_AGENT, "name": "Hermes", "description": "Asistente general",
                                     "enabled": True, "source": "manual", "follow": True})

    def _save(self) -> None:
        if self._registry is not None:
            self._registry.set_setting(_SETTING, {"autosync": self._autosync, "entries": self._entries})
