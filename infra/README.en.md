# infra

[Español](README.md) · **English**

Docker Compose deployment: `gateway`, `device-mcp` and `agentia-sandbox`.

Full guide: [../docs/HERMES-INTEGRATION.md](../docs/HERMES-INTEGRATION.md). Security: [../SECURITY.md](../SECURITY.md).

| File | What it is |
|---|---|
| `agentia-server.compose.yml` | Services on the `hermes_net` network (external, shared with Hermes) |
| `.env.example` | Variable template; copy to `.env` (`chmod 600`, never commit it). Comments are in Spanish |
| `sandbox/` | The agent's isolated terminal: image, `setup.sh`, `firewall.sh` firewall and systemd service |

## Sandbox

Unprivileged user, read-only filesystem except `/workspace`, no capabilities, CPU/memory/process limits, and its own
`agentia_sandbox` network (not on `hermes_net`: it can't reach the gateway or `device-mcp`). It can reach the Internet;
`sudo sandbox/firewall.sh` cuts it off from your LAN and the server itself.

To undo: `docker exec hermes hermes config set terminal.backend local` and restart Hermes.

---
Built by [10.Cero](https://10cero.es/en/custom-web-applications/).
