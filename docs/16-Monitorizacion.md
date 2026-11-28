# Monitorización
**Versión:** 0.1

## Objetivo
Detectar fallos sin registrar información privada innecesaria.

## Métricas
- conexiones activas;
- latencia;
- errores API;
- sesiones;
- llamadas de herramientas;
- consumo de recursos.

## Logs
Cada operación tendrá un identificador de correlación.

Nunca se registrarán tokens, contraseñas ni contenido sensible sin una razón explícita.

## Healthchecks
Cada servicio Docker deberá ofrecer un estado de salud.

## Alertas
Se podrán configurar alertas para caída del gateway, errores elevados o pérdida de conectividad con Hermes.
