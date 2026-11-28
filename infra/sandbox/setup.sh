#!/bin/sh
# Prepara el terminal aislado del agente (idempotente). Uso, desde infra/:
#   sandbox/setup.sh [--hermes-data DIR] [--hermes-container NOMBRE] [--configure-hermes]
#
# 1. Crea la clave SSH con la que Hermes entra al sandbox, dentro de los datos de Hermes
#    (DIR/sandbox/id_ed25519; en el contenedor, /opt/data/sandbox/id_ed25519). Si existe, la reutiliza.
# 2. Escribe su parte pública en SANDBOX_AUTHORIZED_KEY de infra/.env.
# 3. Con --configure-hermes, cambia Hermes a `terminal.backend: ssh` con `hermes config set` (copia antes
#    su config.yaml). Sin la opción, solo imprime los comandos.
# Después: `docker compose -f agentia-server.compose.yml up -d agentia-sandbox`, unir Hermes a la red
# `agentia_sandbox` (su stack; ver docs/38) y reiniciarlo. Para cerrarle la LAN: sandbox/firewall.sh (sudo).
set -eu
cd "$(dirname "$0")/.."
HERMES_DATA="${HOME}/hermes-data"
HERMES_CONTAINER=hermes
CONFIGURE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --hermes-data) HERMES_DATA="$2"; shift 2 ;;
        --hermes-container) HERMES_CONTAINER="$2"; shift 2 ;;
        --configure-hermes) CONFIGURE=1; shift ;;
        *) echo "Opción desconocida: $1" >&2; exit 2 ;;
    esac
done
[ -f .env ] || { echo "Falta infra/.env (copia .env.example)" >&2; exit 1; }
[ -d "$HERMES_DATA" ] || { echo "No existe $HERMES_DATA (--hermes-data)" >&2; exit 1; }

KEY="$HERMES_DATA/sandbox/id_ed25519"
if [ ! -f "$KEY" ]; then
    mkdir -p "$HERMES_DATA/sandbox"
    chmod 700 "$HERMES_DATA/sandbox"
    ssh-keygen -q -t ed25519 -N "" -C "hermes@agentia-sandbox" -f "$KEY"
    echo "Clave creada: $KEY"
fi
chmod 600 "$KEY"
PUB="$(cat "$KEY.pub")"

if grep -q '^SANDBOX_AUTHORIZED_KEY=' .env; then
    grep -v '^SANDBOX_AUTHORIZED_KEY=' .env > .env.tmp && cat .env.tmp > .env && rm -f .env.tmp
fi
printf 'SANDBOX_AUTHORIZED_KEY=%s\n' "$PUB" >> .env
echo "SANDBOX_AUTHORIZED_KEY escrita en infra/.env"

set -- \
    "terminal.backend ssh" \
    "terminal.ssh_host agentia-sandbox" \
    "terminal.ssh_user agent" \
    "terminal.ssh_port 2222" \
    "terminal.ssh_key /opt/data/sandbox/id_ed25519" \
    "terminal.cwd ."
if [ "$CONFIGURE" = 1 ]; then
    STAMP="$(date +%Y%m%d-%H%M%S)"
    cp "$HERMES_DATA/config.yaml" "$HERMES_DATA/config.yaml.bak-$STAMP-sandbox"
    for kv in "$@"; do
        # shellcheck disable=SC2086
        docker exec "$HERMES_CONTAINER" hermes config set $kv >/dev/null
        echo "hermes config set $kv"
    done
    echo "Hermes configurado (copia: config.yaml.bak-$STAMP-sandbox). Reinícialo para aplicarlo."
else
    echo "Para configurar Hermes:"
    for kv in "$@"; do echo "  docker exec $HERMES_CONTAINER hermes config set $kv"; done
fi
