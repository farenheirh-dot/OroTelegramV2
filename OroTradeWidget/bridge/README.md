# Puente MT5 de solo lectura

Este puente opcional expone el estado de las posiciones y órdenes pendientes de MT5 para OroTradeWidget. No envía, modifica ni cierra operaciones. Si usas la conexión integrada de OroTelegramV2, no necesitas iniciar este puente.

## Conexión desde otra red

1. Abre MT5 e inicia sesión en la cuenta que quieras consultar.
2. Ejecuta `Iniciar Acceso Remoto.bat`. Preparará el entorno de Python, instalará `MetaTrader5` y descargará `cloudflared` verificando su SHA-256.
3. En la ventana del puente, copia el token de acceso. En la ventana del túnel, copia la URL HTTPS temporal.
4. En OroTradeWidget, guarda la URL base y el token en **Configuración** y conecta.

La URL temporal cambia cada vez que reinicias el túnel. El archivo `access.token` se genera localmente si no existe; no lo compartas ni lo subas al repositorio. `cloudflared.exe`, el entorno virtual y la configuración local tampoco forman parte del código fuente.

`Iniciar Bridge.bat` ejecuta solo la API local. El puente escucha en `127.0.0.1:8765`, exige el token como Bearer y solo ofrece `GET /api/status`. No incluye historial; para consultar operaciones cerradas, usa la API de OroTelegramV2.
