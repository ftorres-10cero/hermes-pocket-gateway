# Arquitectura Detallada

Android → Gateway → Hermes Adapter → Hermes → Modelo.

El modelo nunca tendrá acceso directo al teléfono. Android mantiene la autoridad sobre permisos y herramientas. Las sesiones vinculan dispositivo, conversación y agente. Los componentes se comunican mediante contratos versionados y deben tolerar reconexiones y fallos.