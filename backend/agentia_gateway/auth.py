"""Credenciales de dispositivo (doc 39 §1).

**Móvil emparejado (2026-10-01, lo normal):** en `/admin` se genera un código de un solo uso (QR, 10 min).
La app crea un par de claves P-256 en el Keystore de Android (la privada no sale del móvil) y manda la
pública con el código (`POST /api/v1/devices/pair`). Para conectarse pide un reto (`/auth/challenge`), lo
firma y recibe un token de acceso corto (`/auth/token`, 15 min). Un token copiado caduca enseguida y sin la
clave del móvil no se consigue otro. El id del dispositivo son los 12 primeros caracteres del SHA-256 de su
clave pública.

**Token fijo (anterior):** token opaco creado en `/admin`; el gateway solo guarda su hash y el id son sus 12
primeros caracteres. Solo vale mientras el ajuste `legacy_tokens` esté activo. `GATEWAY_DEVICE_TOKEN_HASHES`
(`.env`) se importa a `gateway.db` una única vez (marca `env_devices_imported`) y después se ignora.

Los códigos, retos y tokens de acceso viven en memoria: un reinicio obliga a la app a firmar otro reto
(lo hace sola) y anula los códigos sin usar.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

# Lo que firma la app: prefijo de versión, id del dispositivo y reto, separados por saltos de línea.
SIGNATURE_PREFIX = "agentia-auth-v1"
CHALLENGE_TTL = 60.0
MAX_PENDING = 1000  # retos y códigos pendientes como mucho (que una avalancha no agote la memoria)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def device_id_of(token_hash: str) -> str:
    return token_hash.lower()[:12]


def parse_bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value:
        return None
    return value


def signed_message(device_id: str, nonce: str) -> bytes:
    return f"{SIGNATURE_PREFIX}\n{device_id}\n{nonce}".encode()


def _b64decode(value: str) -> bytes:
    """Base64 estándar o URL-safe, con o sin relleno."""
    v = value.strip().replace("-", "+").replace("_", "/")
    return base64.b64decode(v + "=" * (-len(v) % 4), validate=True)


def load_public_key(spki_b64: str) -> ec.EllipticCurvePublicKey:
    """Clave pública P-256 en SPKI DER (base64). `ValueError` si no lo es."""
    try:
        key = serialization.load_der_public_key(_b64decode(spki_b64))
    except (ValueError, binascii.Error, TypeError) as exc:
        raise ValueError("Clave pública no válida") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise ValueError("Se esperaba una clave P-256")
    return key


def spki_hash(spki_b64: str) -> str:
    return hashlib.sha256(_b64decode(spki_b64)).hexdigest()


class AuthError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class DeviceAuth:
    def __init__(self, hashes: frozenset[str], registry=None, config=None, clock: Callable[[], float] = time.monotonic):
        self._registry = registry  # `SessionRegistry`; sin él (pruebas), valen directamente [hashes]
        self._config = config  # `RuntimeConfig`: `legacy_tokens`, `access_token_ttl`, `pairing_ttl`
        self._clock = clock
        env = sorted(h.lower() for h in hashes)
        if registry is None:
            self._stored = set(env)
            self._keys: dict[str, str] = {}
        else:
            if not registry.setting("env_devices_imported", False):
                known = registry.device_hashes()
                for i, h in enumerate(env, start=1):
                    if h not in known:
                        registry.add_device(h, "Importado de .env" + (f" {i}" if len(env) > 1 else ""))
                registry.set_setting("env_devices_imported", True)
            self._stored = registry.device_hashes()
            self._keys = registry.device_keys()  # hash de la clave → clave pública (base64)
        self._pairings: dict[str, tuple[str, float]] = {}  # hash del código → (nombre, caduca)
        self._challenges: dict[str, tuple[str, float]] = {}  # reto → (dispositivo, caduca)
        self._access: dict[str, tuple[str, float]] = {}  # hash del token de acceso → (dispositivo, caduca)
        # Último uso de cada dispositivo (en memoria: se pierde al reiniciar).
        self.last_seen: dict[str, float] = {}

    def _opt(self, key: str, fallback):
        return self._config.get(key) if self._config is not None else fallback

    # ─── Verificación de cada petición ──────────────────────────────────

    def verify(self, token: str | None) -> str | None:
        """Devuelve un identificador estable del dispositivo, o `None` si el token no es válido."""
        if not token:
            return None
        digest = hash_token(token)
        access = self._access.get(digest)
        if access is not None:
            device, expires = access
            if self._clock() < expires and device in self._key_devices():
                self.last_seen[device] = time.time()
                return device
            self._access.pop(digest, None)
            return None
        if not self._opt("legacy_tokens", True):
            return None
        found = None
        for known in self.active_hashes():  # sin salida anticipada: tiempo constante respecto al acierto
            if hmac.compare_digest(digest, known):
                found = known
        if found is None:
            return None
        device = device_id_of(found)
        self.last_seen[device] = time.time()
        return device

    def active_hashes(self) -> set[str]:
        return set(self._stored)

    def _key_devices(self) -> dict[str, str]:
        """`{id: clave pública}` de los móviles emparejados."""
        return {device_id_of(h): k for h, k in self._keys.items()}

    # ─── Emparejamiento y tokens de acceso ──────────────────────────────

    def _prune(self) -> None:
        now = self._clock()
        for store in (self._pairings, self._challenges, self._access):
            for k in [k for k, (_, exp) in store.items() if exp <= now]:
                store.pop(k, None)

    def create_pairing(self, name: str) -> tuple[str, float]:
        """Código de un solo uso para emparejar un móvil con [name]. Devuelve `(código, segundos de validez)`."""
        self._prune()
        if len(self._pairings) >= MAX_PENDING:
            raise AuthError("too_many", "Demasiados códigos pendientes")
        ttl = float(self._opt("pairing_ttl", 600))
        code = secrets.token_urlsafe(18)
        self._pairings[hash_token(code)] = (name, self._clock() + ttl)
        return code, ttl

    def pair(self, code: str, public_key: str, name: str | None = None) -> str:
        """Registra la clave pública del móvil con un código válido. Devuelve el id del dispositivo."""
        self._prune()
        entry = self._pairings.pop(hash_token(code or ""), None) if isinstance(code, str) else None
        if entry is None:
            raise AuthError("invalid_pairing_code", "Código de emparejamiento no válido o caducado")
        admin_name, _ = entry
        try:
            load_public_key(public_key)
        except ValueError as exc:
            raise AuthError("invalid_public_key", str(exc)) from exc
        key_hash = spki_hash(public_key)
        device_name = admin_name or (name or "Móvil")[:60]
        if self._registry is not None:
            self._registry.add_device(key_hash, device_name, public_key)
        self._keys[key_hash] = public_key
        return device_id_of(key_hash)

    def challenge(self, device_id: str) -> tuple[str, float]:
        """Reto de un solo uso para [device_id]. Se da aunque el dispositivo no exista (no revela cuáles hay)."""
        self._prune()
        if len(self._challenges) >= MAX_PENDING:
            raise AuthError("too_many", "Demasiados retos pendientes")
        nonce = secrets.token_urlsafe(32)
        self._challenges[nonce] = (str(device_id)[:64], self._clock() + CHALLENGE_TTL)
        return nonce, CHALLENGE_TTL

    def issue_token(self, device_id: str, nonce: str, signature: str) -> tuple[str, float]:
        """Comprueba la firma del reto y da un token de acceso. Devuelve `(token, segundos de validez)`."""
        entry = self._challenges.pop(nonce, None) if isinstance(nonce, str) else None
        if entry is None or entry[0] != device_id or entry[1] <= self._clock():
            raise AuthError("invalid_challenge", "Reto no válido o caducado")
        key_b64 = self._key_devices().get(device_id)
        if key_b64 is None:
            raise AuthError("invalid_credential", "Dispositivo no emparejado")
        try:
            load_public_key(key_b64).verify(_b64decode(signature), signed_message(device_id, nonce),
                                            ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError, binascii.Error, TypeError) as exc:
            raise AuthError("invalid_credential", "Firma no válida") from exc
        self._prune()
        ttl = float(self._opt("access_token_ttl", 900))
        token = new_token()
        self._access[hash_token(token)] = (device_id, self._clock() + ttl)
        self.last_seen[device_id] = time.time()
        return token, ttl

    # ─── Gestión (página de administración) ─────────────────────────────

    def create(self, name: str) -> tuple[str, str]:
        """Crea un token fijo con [name]. Devuelve `(token, id)`; el token no se vuelve a poder ver."""
        token = new_token()
        digest = hash_token(token)
        self._registry.add_device(digest, name)
        self._stored.add(digest)
        return token, device_id_of(digest)

    def devices(self) -> list[dict]:
        """Dispositivos dados de alta: `kind` es `key` (emparejado) o `token` (token fijo)."""
        if self._registry is None:
            return []
        return [
            {
                "id": device_id_of(d["token_hash"]),
                "name": d["name"],
                "created_at": d["created_at"],
                "last_seen": self.last_seen.get(device_id_of(d["token_hash"])),
                "kind": "key" if d.get("public_key") else "token",
            }
            for d in self._registry.devices()
        ]

    def _hash_of(self, device_id: str) -> str | None:
        return next((h for h in set(self._stored) | set(self._keys) if device_id_of(h) == device_id), None)

    def rename(self, device_id: str, name: str) -> bool:
        h = self._hash_of(device_id)
        return h is not None and self._registry.rename_device(h, name)

    def delete(self, device_id: str) -> bool:
        """Elimina el dispositivo: su token o su clave dejan de valer al momento y para siempre."""
        h = self._hash_of(device_id)
        if h is None:
            return False
        self._registry.delete_device(h)
        # Sus avisos push también: si no, seguirían llegando a un móvil que ya no tiene acceso.
        self._registry.delete_push_subscription(device_id)
        self._stored.discard(h)
        self._keys.pop(h, None)
        for k in [k for k, (dev, _) in self._access.items() if dev == device_id]:
            self._access.pop(k, None)
        self.last_seen.pop(device_id, None)
        return True


if __name__ == "__main__":
    token = new_token()
    print(f"token (pegar en la app, no guardar en el servidor): {token}")
    print(f"hash  (GATEWAY_DEVICE_TOKEN_HASHES):                {hash_token(token)}")
