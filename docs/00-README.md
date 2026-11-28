# Cliente Android Universal para Agentes de IA

**Versión:** 0.1  
**Estado:** Diseño inicial

## 1. Propósito

Proyecto para crear una aplicación Android que actúe como puente seguro entre un dispositivo móvil y un agente de IA alojado en un servidor propio.

La aplicación permitirá conversar mediante texto y voz y, con permisos explícitos, proporcionar al agente contexto y herramientas del dispositivo: ubicación, batería, conectividad, apertura de aplicaciones, mapas, notificaciones y otras capacidades que se incorporen posteriormente.

El diseño será **agnóstico del agente**, de modo que Hermes Agent sea una integración inicial, pero no una dependencia arquitectónica permanente.

## 2. Objetivos

- Conversación por texto y voz.
- Envío de mensajes de voz al servidor.
- Recepción de respuestas de texto y, opcionalmente, audio.
- Compartir ubicación bajo demanda o según una política autorizada.
- Exponer herramientas del dispositivo al agente.
- Abrir aplicaciones como Google Maps mediante acciones autorizadas.
- Comunicación segura con un servidor propio.
- Arquitectura extensible para Hermes y otros agentes.
- Control granular de permisos y consentimiento.

## 3. Arquitectura conceptual

```mermaid
flowchart LR
    A[Usuario] --> B[App Android]
    B --> C[Gateway / API]
    C --> D[Agente Hermes]
    D --> E[Modelo de IA]
    D --> C
    C --> B
    B --> F[Herramientas Android]
    F --> B
```

La app no debería entregar acceso indiscriminado al teléfono. En su lugar, expondrá un catálogo de **herramientas** con permisos y parámetros definidos.

## 4. Principios

1. Privacidad por diseño.
2. Permisos mínimos.
3. Acciones sensibles requieren autorización.
4. El agente no recibe acceso directo al sistema Android.
5. Todas las acciones se validan en el cliente.
6. Protocolos documentados y versionados.
7. Hermes será un adaptador, no una dependencia del núcleo.

## 5. Documentación prevista

- `00-README.md` — Introducción y objetivos.
- `01-Vision-General.md` — Visión funcional.
- `02-Arquitectura.md` — Arquitectura técnica.
- `03-Cliente-Android.md` — Diseño de la aplicación.
- `04-Herramientas-Dispositivo.md` — Herramientas expuestas.
- `05-Voz-y-Audio.md` — Mensajes de voz, STT y TTS.
- `06-Protocolo-Comunicacion.md` — API y eventos.
- `07-Integracion-Hermes.md` — Adaptador para Hermes.
- `08-MCP.md` — Estrategia de compatibilidad con MCP.
- `09-Seguridad-y-Permisos.md` — Seguridad.
- `10-Docker-y-Servidor.md` — Despliegue.
- `11-API.md` — Especificación de API.
- `12-Modelo-de-Datos.md` — Datos y estados.
- `13-Interfaz-Usuario.md` — UX.
- `14-Desarrollo.md` — Entorno de desarrollo.
- `15-Pruebas.md` — Testing.
- `16-Monitorizacion.md` — Observabilidad.
- `17-Roadmap.md` — Hoja de ruta.
- `18-Licencia-y-Contribucion.md` — Proyecto abierto.

## 6. Estado

Esta documentación constituye la especificación inicial. Las decisiones técnicas podrán evolucionar durante la implementación.
