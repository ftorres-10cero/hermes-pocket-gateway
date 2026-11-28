# Seguridad y Permisos
**Versión:** 0.1

## Principios
- mínimo privilegio;
- consentimiento explícito;
- autoridad final en Android;
- credenciales protegidas;
- cifrado en tránsito;
- auditoría;
- revocación sencilla.

## Permisos
Cada capacidad se asociará a permisos Android concretos y a una política propia del proyecto.

## Confirmaciones
Las acciones potencialmente destructivas o externas podrán requerir confirmación visible.

## Identidad
Cada instalación tendrá una identidad de dispositivo independiente. La autenticación deberá permitir revocar un dispositivo sin afectar a los demás.

## Ubicación
La aplicación distinguirá ubicación aproximada y precisa y evitará compartirla automáticamente salvo configuración expresa.

## Datos
Se almacenará el mínimo contexto necesario. Los logs no deberán contener tokens, credenciales ni información sensible innecesaria.

## Amenazas
Se considerarán robo del teléfono, servidor comprometido, agente mal configurado, interceptación de tráfico y abuso de herramientas.
