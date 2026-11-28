# API
**Versión:** 0.1

## Endpoints conceptuales

### Salud
`GET /api/v1/health`

### Sesiones
`POST /api/v1/sessions`
`GET /api/v1/sessions/{id}`

### Mensajes
`POST /api/v1/sessions/{id}/messages`

### Herramientas
`GET /api/v1/devices/{id}/tools`

### WebSocket
`GET /api/v1/sessions/{id}/stream`

Los nombres son una propuesta inicial y podrán ajustarse durante la implementación.

## Autenticación
Todos los endpoints privados requerirán autenticación del dispositivo.

## Errores
Las respuestas deberán incluir código estable, mensaje legible y un identificador de diagnóstico.

## Versionado
La API se versionará mediante `/api/v1`.
