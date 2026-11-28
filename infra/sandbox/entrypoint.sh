#!/bin/sh
# Claves de host persistentes (volumen /sshd), clave autorizada de Hermes desde SANDBOX_AUTHORIZED_KEY y
# ~/.ssh del agente desde AGENT_SSH_BUNDLE (opcional).
set -eu
if [ -z "${SANDBOX_AUTHORIZED_KEY:-}" ]; then
    echo "Falta SANDBOX_AUTHORIZED_KEY (la genera infra/sandbox/setup.sh)" >&2
    exit 1
fi
[ -f /sshd/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /sshd/ssh_host_ed25519_key
printf '%s\n' "$SANDBOX_AUTHORIZED_KEY" > /sshd/authorized_keys
chmod 600 /sshd/ssh_host_ed25519_key /sshd/authorized_keys
# ~/.ssh del agente (opcional): lo regenera AGENT_SSH_BUNDLE en cada arranque.
if [ -n "${AGENT_SSH_BUNDLE:-}" ]; then
    rm -rf /workspace/.ssh
    mkdir -m 700 /workspace/.ssh
    printf '%s' "$AGENT_SSH_BUNDLE" | base64 -d | tar -xzf - -C /workspace/.ssh
    chmod 700 /workspace/.ssh
    chmod 600 /workspace/.ssh/*
fi
# Ficheros extra del agente (p. ej. credenciales de la API de WordPress en ~/.config): AGENT_FILES_BUNDLE.
if [ -n "${AGENT_FILES_BUNDLE:-}" ]; then
    umask 077
    printf '%s' "$AGENT_FILES_BUNDLE" | base64 -d | tar -xzf - -C /workspace --no-same-owner
fi
exec /usr/sbin/sshd -D -e -f /etc/ssh/sandbox_sshd_config
