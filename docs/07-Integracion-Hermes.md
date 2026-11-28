# Integración con Hermes Agent
**Versión:** 0.1

## Objetivo
Definir el adaptador entre el backend del proyecto y Hermes Agent.

## Principio
Android no hablará directamente con Hermes. El backend actuará como intermediario y traducirá entre el protocolo del cliente y la interfaz disponible de Hermes.

## Flujo
`Android → Gateway → Hermes Adapter → Hermes → Modelo`

## Responsabilidades del adaptador
- crear y recuperar sesiones;
- enviar mensajes;
- recibir respuestas;
- traducir llamadas de herramientas;
- gestionar errores;
- aislar cambios de versión de Hermes.

## Herramientas
El adaptador presentará a Hermes las herramientas que el dispositivo haya declarado como disponibles.

## Seguridad
Hermes no recibirá credenciales privadas del dispositivo ni acceso directo a Android.

## Evolución
El adaptador deberá ser sustituible por otros conectores de agentes.
