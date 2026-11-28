# Docker y Servidor
**Versión:** 0.1

## Objetivo
Desplegar el backend junto a Hermes utilizando contenedores.

## Componentes iniciales
- gateway;
- adaptador Hermes;
- Hermes;
- almacenamiento persistente cuando sea necesario;
- proxy inverso;
- red Docker privada.

## Principio
Los servicios internos no deberán exponerse directamente a Internet cuando no sea necesario.

## Acceso móvil
El cliente utilizará HTTPS. Para instalaciones privadas se recomienda complementar el acceso con VPN.

## Persistencia
Los datos que deban sobrevivir a la recreación de contenedores utilizarán volúmenes.

## Operación
Se documentarán:
- variables de entorno;
- secretos;
- backups;
- actualización de imágenes;
- logs;
- healthchecks;
- recuperación ante fallos.

## Configuración
Los secretos no se incluirán en el repositorio.
