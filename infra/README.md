# infra

**Español** · [English](README.en.md)

Despliegue con Docker Compose: `gateway`, `device-mcp` y `agentia-sandbox`.

Guía completa: [../docs/INTEGRACION-HERMES.md](../docs/INTEGRACION-HERMES.md). Seguridad: [../SECURITY.md](../SECURITY.md).

| Fichero | Qué es |
|---|---|
| `agentia-server.compose.yml` | Servicios en la red `hermes_net` (externa, compartida con Hermes) |
| `.env.example` | Plantilla de variables; copiar a `.env` (`chmod 600`, nunca al repositorio) |
| `sandbox/` | Terminal aislado del agente: imagen, `setup.sh`, cortafuegos `firewall.sh` y servicio systemd |

## Sandbox

Usuario sin privilegios, sistema de ficheros de solo lectura salvo `/workspace`, sin capacidades, límites de CPU,
memoria y procesos, y red propia `agentia_sandbox` (sin `hermes_net`: no llega al gateway ni a `device-mcp`).
Sale a Internet; `sudo sandbox/firewall.sh` le cierra la LAN y el propio servidor.

Volver atrás: `docker exec hermes hermes config set terminal.backend local` y reiniciar Hermes.

---
Desarrollado por [10.Cero](https://10cero.es/es/aplicaciones-web-a-medida/).
