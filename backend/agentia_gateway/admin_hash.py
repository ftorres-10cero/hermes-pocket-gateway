"""Genera el valor de GATEWAY_ADMIN_PASSWORD_HASH: python -m agentia_gateway.admin_hash"""
import getpass

from .admin import hash_password

if __name__ == "__main__":
    pw = getpass.getpass("Contraseña de /admin (mínimo 10 caracteres): ")
    if len(pw) < 10 or pw != getpass.getpass("Repite la contraseña: "):
        raise SystemExit("Contraseña demasiado corta o no coincide")
    print(hash_password(pw))
