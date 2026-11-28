# Protocolo de Comunicación
**Versión:** 0.2

## Objetivo
Definir la comunicación entre Android y el backend sin convertir Hermes en parte del protocolo del cliente.

## Canales
- **HTTPS/REST:** autenticación, configuración, operaciones puntuales y archivos.
- **WebSocket:** conversación interactiva, streaming, eventos y llamadas de herramientas.

## Eventos
- `message.user`
- `message.agent`
- `audio.input`
- `audio.output`
- `tool.call`
- `tool.result`
- `error`
- `session.state`

## Mensaje de usuario
```json
{
  "type": "message.user",
  "id": "msg_001",
  "session_id": "session_001",
  "content": {
    "format": "text",
    "text": "¿Dónde estoy?"
  }
}
```

## Solicitud de herramienta
```json
{
  "type": "tool.call",
  "id": "tool_001",
  "tool": "device.location",
  "version": "1",
  "arguments": {
    "accuracy": "balanced"
  }
}
```

## Resultado
```json
{
  "type": "tool.result",
  "id": "tool_001",
  "success": true,
  "result": {}
}
```

## Idempotencia
Los mensajes y llamadas tendrán identificadores únicos para evitar duplicaciones después de una reconexión.

## Versionado
El protocolo tendrá versión explícita y manejará incompatibilidades de forma controlada.

## Seguridad
Todo acceso remoto utilizará TLS. Las credenciales del dispositivo no se enviarán al modelo.

## Reconexión
El cliente detectará desconexión, aplicará reintentos con backoff, recuperará la sesión cuando sea posible y evitará repetir acciones ya ejecutadas.
