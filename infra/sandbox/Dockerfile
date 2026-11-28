# Terminal aislado del agente (paso 5 del refuerzo, 2026-10-01). Hermes ejecuta aquí, por SSH, el terminal,
# las herramientas de ficheros y el código (`terminal.backend: ssh`). Sin secretos: solo /workspace.
FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        openssh-server bash ca-certificates curl wget git jq less procps tar gzip unzip xz-utils file \
        python3 python3-pip python3-venv nodejs npm ripgrep \
        python3-pil python3-numpy python3-cairosvg fonts-dejavu-core fonts-liberation librsvg2-bin \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10002 --create-home --home-dir /workspace --shell /bin/bash agent \
    && mkdir -p /sshd /run/sshd && chown agent:agent /sshd && chmod 700 /sshd

COPY sshd_config /etc/ssh/sandbox_sshd_config
COPY entrypoint.sh /usr/local/bin/sandbox-entrypoint
RUN chmod 755 /usr/local/bin/sandbox-entrypoint && chmod 644 /etc/ssh/sandbox_sshd_config

# Todo como `agent`: sshd sin root en el 2222; solo puede entrar ese usuario.
USER agent
WORKDIR /workspace
EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/sandbox-entrypoint"]
