# Sistema de Herramientas

El agente solicita capacidades mediante `tool.call`; Android valida y ejecuta.

```text
tool.call → validar → permisos → confirmación → ejecutar → tool.result
```

Cada herramienta tendrá nombre, versión, argumentos, resultado, permisos y nivel de riesgo.