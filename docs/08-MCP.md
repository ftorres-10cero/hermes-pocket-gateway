# Compatibilidad con MCP
**Versión:** 0.1

## Objetivo
Estudiar MCP como mecanismo estándar para describir y utilizar herramientas.

## Arquitectura propuesta
El cliente Android mantiene el control de permisos. El backend puede actuar como puente MCP cuando resulte conveniente.

`Agente → MCP/Adapter → Gateway → Android Tool Executor`

## Ventaja
La definición de herramientas puede reutilizar conceptos estándar y facilitar la integración con distintos agentes.

## Límite
MCP no sustituye el sistema de permisos de Android. Una herramienta declarada mediante MCP seguirá necesitando autorización local.

## Estrategia
La compatibilidad se implementará después de estabilizar el protocolo interno.
