# Gateway API

El Gateway será el único punto de entrada del cliente Android.

REST inicial: `POST /api/v1/devices/register`, `POST /api/v1/auth/refresh`, `GET /api/v1/tools`.

WebSocket: `GET /api/v1/ws`.

El Gateway autentica, mantiene sesiones y enruta mensajes; no actúa como agente.