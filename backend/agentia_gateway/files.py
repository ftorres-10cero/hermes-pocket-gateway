"""Ficheros entre el móvil y el agente (doc 39 §11).

- **Subida** (`POST /api/v1/sessions/{id}/files`): el Gateway guarda el fichero en `files_dir/<sesión>/` y el
  sandbox de los agentes lo ve, solo lectura, en `agent_files_dir/<sesión>/` (`/movil/...`). El mensaje del
  usuario que lo adjunta lleva esa ruta para el agente.
- **Descarga** (herramienta MCP `share_file` → `POST /internal/v1/share-file`): el agente nombra un fichero
  de su `/workspace` (o uno subido); el Gateway comprueba que la ruta no se sale de esas carpetas, lo
  registra y avisa al móvil con `file.shared`; el móvil lo baja con `GET /api/v1/files/{id}`.

Las rutas del Gateway nunca salen hacia el móvil: solo el id, el nombre, el tipo y el tamaño.
"""

import mimetypes
import os
import re
import secrets
from pathlib import Path

_UNSAFE = re.compile(r"[^\w.\- ()\[\]áéíóúüñÁÉÍÓÚÜÑ]+")


class FileError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def new_file_id() -> str:
    return "f_" + secrets.token_urlsafe(12)


def safe_name(name: str) -> str:
    """Nombre de fichero sin rutas ni caracteres raros, como mucho 120 caracteres (conserva la extensión)."""
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = _UNSAFE.sub("_", base).strip(" .") or "fichero"
    stem, ext = os.path.splitext(base)
    ext = ext[:16]
    return stem[: 120 - len(ext)] + ext


def guess_mime(name: str, declared: str | None = None) -> str:
    declared = (declared or "").split(";")[0].strip().lower()
    if declared and declared != "application/octet-stream" and "/" in declared:
        return declared
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def human_size(size: int) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} MB"


class FileStore:
    def __init__(self, files_dir: str, agent_files_dir: str, workspace_dir: str):
        self.files_dir = Path(files_dir) if files_dir else None
        self.agent_files_dir = agent_files_dir.rstrip("/") or "/movil"
        self.workspace_dir = Path(workspace_dir) if workspace_dir else None

    @property
    def uploads_enabled(self) -> bool:
        return self.files_dir is not None

    @property
    def shares_enabled(self) -> bool:
        return self.files_dir is not None or self.workspace_dir is not None

    def upload_target(self, session_id: str, name: str) -> tuple[Path, str]:
        """`(ruta en el Gateway, ruta para el agente)` libres para un fichero subido a [session_id]."""
        if self.files_dir is None:
            raise FileError(503, "files_unavailable", "El servidor no tiene activado el intercambio de ficheros")
        folder = safe_name(session_id)
        directory = self.files_dir / folder
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o755)  # el sandbox lee con otro usuario
        name = safe_name(name)
        stem, ext = os.path.splitext(name)
        candidate, n = name, 1
        while (directory / candidate).exists():
            n += 1
            candidate = f"{stem} ({n}){ext}"
        return directory / candidate, f"{self.agent_files_dir}/{folder}/{candidate}"

    def resolve_share(self, agent_path: str, max_bytes: int) -> Path:
        """Ruta real en el Gateway del fichero que el agente quiere compartir. Solo valen ficheros normales
        dentro de su `/workspace` o de los subidos; nada de `..` ni enlaces que salgan de ahí."""
        if not isinstance(agent_path, str) or not agent_path.startswith("/"):
            raise FileError(400, "invalid_path", "Indica la ruta absoluta del fichero (en /workspace)")
        candidates: list[tuple[Path, Path]] = []
        # El Gateway monta el `/workspace` del sandbox en la misma ruta: la del agente vale tal cual.
        if self.workspace_dir is not None and agent_path.startswith(f"{self.workspace_dir}/"):
            candidates.append((self.workspace_dir, Path(agent_path)))
        if self.files_dir is not None and agent_path.startswith(self.agent_files_dir + "/"):
            candidates.append((self.files_dir, self.files_dir / agent_path[len(self.agent_files_dir) + 1:]))
        for root, path in candidates:
            try:
                real, real_root = path.resolve(strict=True), root.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if real_root not in real.parents:
                raise FileError(403, "path_not_allowed", "Solo se pueden compartir ficheros de /workspace")
            if not real.is_file():
                raise FileError(400, "not_a_file", "La ruta no es un fichero")
            if real.stat().st_size > max_bytes:
                raise FileError(413, "file_too_large", f"El fichero pasa de {max_bytes // 1_048_576} MB")
            return real
        if not self.shares_enabled:
            raise FileError(503, "files_unavailable", "El servidor no tiene activado el intercambio de ficheros")
        raise FileError(404, "file_not_found", "No existe ese fichero en /workspace")


def attachments_note(files: list[dict]) -> str:
    """Texto que se añade al mensaje del usuario para que el agente sepa dónde están sus adjuntos."""
    lines = [f"- {f['agent_path']} ({f['mime']}, {human_size(f['size'])})" for f in files]
    return (
        "[Ficheros adjuntos por el usuario, disponibles en el terminal (solo lectura):\n"
        + "\n".join(lines)
        + "\nPara devolverle un fichero, guárdalo en /workspace y usa la herramienta share_file.]"
    )
