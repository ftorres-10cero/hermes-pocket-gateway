# WebSocket y Streaming

Estados: `DISCONNECTED → CONNECTING → CONNECTED → STREAMING → CONNECTED`.

El canal transportará conversación, herramientas, resultados, audio y errores. Se usarán heartbeats, reconexión con backoff e identificadores únicos para evitar duplicados.