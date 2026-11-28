# Arquitectura Técnica

**Versión:** 0.1

## 1. Componentes

```mermaid
flowchart TB
    subgraph Android
        UI[Interfaz]
        Voice[Voz]
        Context[Context Provider]
        Tools[Tool Executor]
        Auth[Identity / Auth]
    end

    subgraph Server
        Gateway[API Gateway]
        Session[Session Manager]
        Adapter[Agent Adapter]
        Hermes[Hermes Agent]
        Model[Modelo IA]
    end

    UI --> Gateway
    Voice --> Gateway
    Gateway --> Session
    Session --> Adapter
    Adapter --> Hermes
    Hermes --> Model
    Hermes --> Adapter
    Adapter --> Gateway
    Gateway --> Tools
    Context --> Gateway
    Tools --> UI
    Auth --> Gateway
```

## 2. Comunicación

Se contemplan dos canales:

- **HTTPS/REST** para operaciones normales.
- **WebSocket** para conversación en tiempo real, streaming de eventos y notificaciones del agente.

El transporte deberá utilizar TLS.

## 3. Modelo de herramientas

El agente nunca ejecutará directamente código Android. Solicitará una herramienta con nombre, versión y parámetros.

Ejemplo conceptual:

```json
{
  "type": "tool_call",
  "id": "call_123",
  "tool": "device.location",
  "version": "1",
  "arguments": {
    "accuracy": "balanced"
  }
}
```

La aplicación valida:

1. que la herramienta existe;
2. que está habilitada;
3. que el permiso Android está concedido;
4. que los parámetros son válidos;
5. que la política de seguridad permite la operación.

Después devuelve el resultado:

```json
{
  "type": "tool_result",
  "id": "call_123",
  "result": {
    "latitude": 36.7,
    "longitude": -6.4,
    "accuracy_m": 25
  }
}
```

Los valores anteriores son únicamente ejemplos de formato, no una ubicación real.

## 4. Seguridad

La arquitectura debe asumir que el servidor y el agente pueden estar comprometidos o ser configurados incorrectamente.

Por ello:

- Android mantiene la autoridad final sobre las acciones.
- Las herramientas sensibles pueden requerir confirmación del usuario.
- La ubicación puede tener niveles de precisión.
- Los permisos se pueden revocar.
- Las credenciales del dispositivo no deben exponerse al modelo.
- Los registros deben evitar datos sensibles innecesarios.

## 5. Integración con Hermes

Hermes se integrará mediante una capa adaptadora:

`Android Client → Gateway → Hermes Adapter → Hermes`

Esto permite sustituir Hermes en el futuro por otro agente sin rediseñar la aplicación Android.

## 6. Compatibilidad futura

La arquitectura deberá permitir incorporar MCP como mecanismo estándar de descubrimiento y llamada de herramientas, siempre que sus requisitos encajen con el modelo de seguridad del dispositivo.

No se asumirá que MCP por sí solo resuelve los permisos de Android: la aplicación seguirá aplicando sus propias políticas.

## 7. Despliegue

La infraestructura prevista inicialmente:

- Docker;
- contenedor Hermes;
- gateway/API;
- proxy inverso;
- TLS;
- almacenamiento persistente cuando sea necesario;
- red privada para componentes internos.

El acceso desde el móvil podrá realizarse mediante dominio HTTPS y, preferiblemente para administración privada, mediante VPN o una red de confianza.

## 8. Principio clave

El servidor puede **solicitar** una capacidad, pero el teléfono decide si puede y debe ejecutarse.

Esta separación será uno de los elementos fundamentales del proyecto.
