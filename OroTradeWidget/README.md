# OroTradeWidget

Proyecto Android independiente de OroTelegramV2. Recibe desde su API de solo lectura el estado de las señales de Visionarios administradas en OroTelegramV2 y muestra una tarjeta estilo OroLink.

## Qué incluye

- Widgets de inicio horizontal y cuadrado, pantalla de operaciones en la app y notificación persistente.
- Operaciones abiertas y pendientes con cotización, beneficio flotante, símbolo, lote y fase de protección de la estrategia.
- Tras BE +3, conserva el TP original como referencia y oculta el precio de entrada. Al activar Crucero con piso +90, cambia a un medidor dinámico mercado–piso y muestra los pips de distancia.
- Estado en vivo, sin conexión o con datos desactualizados; signo y flecha indican dirección del P/L sin depender solo del color.
- Personalización del fondo de los dos widgets con vista previa en la app y texto que cambia automáticamente entre claro y oscuro para mantener contraste.
- Notificación compacta y expandida, con fase, P/L, precio y piso de protección; configurada para mostrar el contenido en la pantalla bloqueada cuando HiOS lo permite.
- Actualización cada 3 segundos mientras el seguimiento permanece activo.
- Servicio foreground con reinicio solicitado al sistema si Android detiene el proceso.
- Actualizaciones manuales desde GitHub Releases, con verificación SHA-256 e instalación confirmada por Android.
- Dirección del Bridge y token guardados desde el diálogo de Configuración, fuera de la pantalla principal.
- Ningún comando para enviar, modificar o cerrar operaciones.
- Seguimiento visual por fases: SL/BE inicial, BE/TP protegido y piso dinámico de Crucero.

## Inicio desde cualquier red (sin VPN ni Wi-Fi compartida)

### En el PC

1. Abre MT5 y confirma que la cuenta esté conectada.
2. Abre OroTelegramV2 con `Iniciar OroTelegramV2.bat`. La API y el túnel se inician junto con el programa.
3. En el panel **Conexión APK · solo lectura**, copia la dirección HTTPS y el token.

Se requiere Python 3 de 64 bits. MT5 debe estar instalado y abierto en el PC.

### En Android

1. Instala el APK adjunto a la Release más reciente de OroTelegramV2.
2. En la app, pega la dirección `https://....trycloudflare.com` y el token mostrado por OroTelegramV2; pulsa **Conectar · cada 3 s**.
3. Acepta las notificaciones y permite que OroTradeWidget se muestre en la pantalla bloqueada.
4. Mantén pulsada la pantalla de inicio, abre **Widgets** y añade **OroTradeWidget · Cuadrado** o **OroTradeWidget · Horizontal**.
5. En la app, pulsa **Personalizar widgets**, prueba los fondos y pulsa **Aplicar** para actualizar ambos formatos.
6. En HiOS, permite mostrar contenido de notificaciones en la pantalla bloqueada y deja OroTradeWidget sin restricciones de batería.
7. La versión instalada aparece al final de la pantalla principal. Para actualizar, pulsa **Buscar actualización** y confirma la instalación cuando Android lo solicite.

El celular puede estar en datos móviles o en otra Wi-Fi. El PC, MT5 y OroTelegramV2 deben permanecer activos y con Internet.

Este es un **Quick Tunnel temporal para pruebas**: el enlace cambia al reiniciar el túnel y deja de funcionar cuando cierras la consola. Cloudflare permite usarlo sin cuenta ni dominio, pero lo destina a pruebas/desarrollo y no garantiza disponibilidad continua. [Documentación oficial de Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

El enlace es público, pero la API de operaciones exige el token aleatorio generado por el puente. No compartas el token. La conexión HTTPS termina en Cloudflare y el túnel lleva la solicitud al PC. Detén el túnel cuando no lo uses. No abras puertos del router ni compartas credenciales de MT5.

## Pantalla bloqueada

La app publica una notificación persistente con el estado de la señal. HiOS puede cambiar cómo la presenta o pedir expandirla; se debe comprobar en el teléfono. El widget resume la primera operación e indica cuántas más hay; dentro de la app se muestran todas. El punto verde/rojo indica si la API recibe estado válido del MT5 del PC.

## Compilar

Abre el proyecto en Android Studio o ejecuta `gradlew.bat assembleDebug` con JDK 17 y Android SDK 35. El APK se crea en `app\build\outputs\apk\debug\app-debug.apk`. Las actualizaciones publicadas deben conservar la misma clave de firma y aumentar `versionCode`; el manifiesto `OroTradeWidget-update.json` debe incluir `versionName`, `versionCode`, `apkAsset` y `sha256` como archivo adjunto de la GitHub Release.
