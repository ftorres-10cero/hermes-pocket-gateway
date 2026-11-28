# Visión General

**Versión:** 0.1

## 1. Idea

El proyecto pretende convertir un teléfono Android en una extensión controlada de un agente de IA que se ejecuta en infraestructura propia.

La diferencia fundamental frente a un chatbot convencional es que el agente puede disponer de **contexto real del dispositivo** y solicitar acciones concretas mediante herramientas claramente definidas.

Ejemplo:

> Usuario: «¿Dónde estoy?»

La aplicación puede obtener la posición GPS con permiso y transmitir al agente unas coordenadas. El agente puede interpretarlas y responder con la ubicación aproximada o utilizar servicios de mapas.

Otro ejemplo:

> Usuario: «Llévame a casa».

El agente podría generar una acción `open_maps` con un destino previamente autorizado. Android mostraría Google Maps, pero la aplicación seguiría controlando qué acción se permite ejecutar.

## 2. Voz como interfaz principal

La aplicación debe considerar la conversación por voz como una capacidad de primera clase:

1. El usuario pulsa o activa el modo de conversación.
2. Android captura el audio.
3. El audio se envía al servidor o se procesa localmente.
4. El agente interpreta la petición.
5. Hermes puede solicitar herramientas del dispositivo.
6. La aplicación ejecuta únicamente acciones permitidas.
7. La respuesta vuelve al usuario mediante texto y/o voz.

## 3. Separación de responsabilidades

### Android

Responsable de:

- permisos;
- sensores y ubicación;
- captura y reproducción de audio;
- ejecución de acciones locales;
- interfaz;
- autenticación del dispositivo;
- validación final de acciones.

### Servidor

Responsable de:

- autenticación;
- sesión conversacional;
- conexión con Hermes;
- acceso al modelo;
- memoria y contexto;
- políticas del agente;
- registro y observabilidad.

### Hermes

Responsable de la orquestación del agente y de decidir qué herramientas necesita, dentro de las capacidades que el servidor y el cliente le permitan.

## 4. Evolución

La primera versión puede centrarse en:

- texto;
- voz;
- ubicación;
- batería;
- apertura de Maps.

Posteriormente:

- notificaciones;
- calendario;
- contactos, con permisos específicos;
- cámara;
- sensores;
- automatizaciones;
- funcionamiento con otros agentes.

## 5. Criterio de éxito

El sistema será satisfactorio cuando el usuario pueda mantener una conversación natural con su agente alojado en su servidor y el agente pueda utilizar, de forma segura y transparente, información y capacidades del móvil sin que el usuario tenga que copiar manualmente esos datos.
