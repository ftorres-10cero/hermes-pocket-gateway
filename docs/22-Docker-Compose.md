# Docker Compose

Servicios previstos: `gateway`, `hermes`, `hermes-adapter`, base de datos opcional y proxy opcional. Los servicios internos estarán en una red privada. Solo gateway/proxy expondrá puertos públicos. Persistencia mediante volúmenes, secretos fuera de las imágenes y healthchecks.