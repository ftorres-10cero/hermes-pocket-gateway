#!/bin/sh
# Cierra la red local al terminal aislado del agente (idempotente; necesita root). Uso:
#   sudo sandbox/firewall.sh [IP_DEL_SANDBOX]     (por defecto SANDBOX_IP de infra/.env o 10.201.0.10)
#   sudo sandbox/firewall.sh --remove
# Filtra solo la IP fija del contenedor sandbox, no toda su red: Hermes también está en ella y puede salir por
# ella (su ruta por defecto), y no debe perder el acceso a la LAN (p. ej. el MCP de Obsidian).
# Reglas en la cadena DOCKER-USER: el sandbox habla con su propia red (Hermes) y sale a Internet, pero no
# llega a redes privadas (LAN, otras redes Docker), a direcciones locales ni al propio servidor (INPUT). No persisten solas tras
# reiniciar: instala sandbox/agentia-sandbox-firewall.service (ver infra/README.md).
set -eu
cd "$(dirname "$0")/.."
TAG="agentia-sandbox"
remove() {
    for chain in DOCKER-USER INPUT; do
        iptables -S "$chain" 2>/dev/null | grep -- "--comment $TAG" | sed 's/^-A/-D/' | while read -r rule; do
            # shellcheck disable=SC2086
            iptables $rule
        done
    done
}
if [ "${1:-}" = "--remove" ]; then
    remove
    echo "Reglas del sandbox eliminadas"
    exit 0
fi
SANDBOX="${1:-$(sed -n 's/^SANDBOX_IP=//p' .env 2>/dev/null | tail -1)}"
SANDBOX="${SANDBOX:-10.201.0.10}"
# Sandboxes adicionales (SCOPED_SANDBOXES="NOMBRE=IP …"): mismas reglas para cada IP.
SCOPED_IPS="$(sed -n 's/^SCOPED_SANDBOXES=//p' .env 2>/dev/null | tail -1 | tr ' ' '\n' | sed -n 's/^[^=]*=//p')"
# Otros sandboxes (EXTRA_SANDBOX_IPS="IP1 IP2 …"): mismas reglas.
SCOPED_IPS="$SCOPED_IPS $(sed -n 's/^EXTRA_SANDBOX_IPS=//p' .env 2>/dev/null | tail -1 | tr -d '"')"
# Salidas a Internet cerradas por sandbox: "IP|host1,host2|puerto1,puerto2 …" (SANDBOX_EGRESS_BLOCK). Para que un
# bot no use credenciales que pudiera encontrar (p. ej. en el historial de un repo) contra un servidor externo
# que solo debe tocar su puerta. Los nombres se resuelven al aplicar las reglas.
EGRESS_BLOCK="$(sed -n 's/^SANDBOX_EGRESS_BLOCK=//p' .env 2>/dev/null | tail -1 | tr -d '"')"
SUBNET="$(sed -n 's/^SANDBOX_SUBNET=//p' .env 2>/dev/null | tail -1)"
SUBNET="${SUBNET:-10.201.0.0/24}"
# Puerto SSH del servidor que se le abre al sandbox (claves restringidas del agente); vacío = ninguno.
HOST_SSH="$(sed -n 's/^SANDBOX_HOST_SSH_PORT=//p' .env 2>/dev/null | tail -1)"
iptables -N DOCKER-USER 2>/dev/null || true
# Quitar las anteriores para no duplicarlas.
remove
for IP in $SANDBOX $SCOPED_IPS; do
    # Al propio servidor (su SSH, Portainer, puertos publicados…) se llega por INPUT, no por DOCKER-USER.
    iptables -I INPUT -s "$IP" -m conntrack --ctstate NEW -j DROP -m comment --comment "$TAG"
    # Excepción (va encima del DROP): solo el SSH del servidor, donde las claves del agente solo abren la puerta.
    if [ -n "$HOST_SSH" ]; then
        iptables -I INPUT -s "$IP" -p tcp --dport "$HOST_SSH" -m conntrack --ctstate NEW -j ACCEPT -m comment --comment "$TAG"
    fi
    # Se insertan en orden inverso (cada -I va arriba): queda permitir → bloquear.
    for dst in 169.254.0.0/16 100.64.0.0/10 192.168.0.0/16 172.16.0.0/12 10.0.0.0/8; do
        iptables -I DOCKER-USER -s "$IP" -d "$dst" -j DROP -m comment --comment "$TAG"
    done
    iptables -I DOCKER-USER -s "$IP" -d "$SUBNET" -j RETURN -m comment --comment "$TAG"
    # Entre sandboxes, nada (va encima del permiso a su red: cada uno solo habla con Hermes).
    # Ojo: el tráfico dentro del mismo puente solo pasa por iptables con br_netfilter cargado
    # (net.bridge.bridge-nf-call-iptables=1). Sin él, esta regla no actúa y el aislamiento entre
    # sandboxes depende de que su sshd solo acepte la clave de Hermes, que no está en ningún sandbox.
    for PEER in $SANDBOX $SCOPED_IPS; do
        [ "$PEER" = "$IP" ] || iptables -I DOCKER-USER -s "$IP" -d "$PEER" -j DROP -m comment --comment "$TAG"
    done
    iptables -I DOCKER-USER -s "$IP" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN -m comment --comment "$TAG"
done
for rule in $EGRESS_BLOCK; do
    ip="${rule%%|*}"; rest="${rule#*|}"; hosts="${rest%%|*}"; ports="${rest#*|}"
    for h in $(echo "$hosts" | tr ',' ' '); do
        for addr in $(getent ahostsv4 "$h" | awk '{print $1}' | sort -u); do
            # Va arriba del todo (encima incluso de ESTABLISHED): corta también conexiones ya abiertas.
            iptables -I DOCKER-USER -s "$ip" -d "$addr" -p tcp -m multiport --dports "$ports" -j REJECT \
                -m comment --comment "$TAG"
            echo "Bloqueado $ip → $h ($addr) puertos $ports"
        done
    done
done
echo "Sandbox $SANDBOX${SCOPED_IPS:+ y $(echo $SCOPED_IPS)}: sin acceso a redes privadas ni al servidor${HOST_SSH:+ (salvo su SSH, puerto $HOST_SSH)}; Internet permitido"
iptables -S DOCKER-USER | grep -- "$TAG"
iptables -S INPUT | grep -- "$TAG"
