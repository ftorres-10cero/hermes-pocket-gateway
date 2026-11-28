# Docker MVP

Servicios mínimos: `gateway`, `hermes` y `hermes-adapter`.

Los servicios internos estarán en una red Docker privada. Hermes no se expondrá directamente a Internet. Los servicios críticos tendrán healthchecks y reinicio automático.