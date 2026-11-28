# Modelo de Datos
**Versión:** 0.1

## Entidades

### Device
Representa una instalación Android autorizada.

Campos conceptuales:
- `id`;
- `name`;
- `created_at`;
- `last_seen`;
- `status`.

### Session
Conversación entre usuario, cliente y agente.

- `id`;
- `device_id`;
- `agent`;
- `created_at`;
- `updated_at`.

### Message
Mensaje de una sesión.

- `id`;
- `session_id`;
- `role`;
- `content`;
- `created_at`.

### ToolExecution
Registro de una herramienta.

- `id`;
- `session_id`;
- `tool`;
- `status`;
- `created_at`.

## Privacidad
No se conservarán datos de ubicación, audio u otros datos sensibles más tiempo del necesario.
