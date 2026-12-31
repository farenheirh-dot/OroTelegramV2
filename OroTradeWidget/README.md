# OroTradeWidget

Proyecto Android independiente de OroTelegramV2. Recibe desde su API de solo lectura el estado de las señales de Visionarios administradas en OroTelegramV2 y muestra una tarjeta estilo OroLink.

## Qué incluye

- Widgets de inicio horizontal y cuadrado, pantalla de operaciones en la app, historial de operaciones cerradas y notificación persistente.
- Operaciones abiertas y pendientes con cotización, beneficio flotante, símbolo, lote y fase de protección de la estrategia.
- Conserva el TP de senal en la barra hasta alcanzarlo. Crucero retira el TP de MT5 10 pips antes, protege el TP con el SL y continua con trailing ATR sin retroceder del objetivo; sin TP de senal, activa en +100 pips desde la ejecucion.
- Diseño Oro Obsidiana en la app, historial, widgets y notificaciones: tipografía sans, cifras tabulares, tarjetas degradadas y cifras/barra animadas dentro de la app.
- Icono adaptativo a color, símbolo de marca en el encabezado y silueta monocromática optimizada para el icono pequeño de notificación.
- Animación breve del logo al iniciar la app, reproducida una sola vez y omisible con un toque.
- Estado en vivo, sin conexión o con datos desactualizados; el signo y el color indican la dirección del P/L.
- Personalización del fondo de los dos widgets y la notificación, con paletas Obsidiana, Esmeralda, Oro y Claro, color libre, transparencia y contraste automático.
- Notificación compacta y expandida, con fase, P/L, cotización, entrada y niveles de protección; configurada para mostrar el contenido en la pantalla bloqueada cuando HiOS lo permite.
- Actualización cada 3 segundos mientras el seguimiento permanece activo.
- Servicio foreground con reinicio solicitado al sistema si Android detiene el proceso.
- Actualizaciones manuales desde GitHub Releases, con verificación SHA-256 e instalación confirmada por Android.
- Dirección del Bridge y token guardados desde el diálogo de Configuración, fuera de la pantalla principal.
- Historial paginado de operaciones cerradas con filtros visuales de día, semana y mes, resultado monetario y pips en cifras tabulares, etiquetas de cierre por color y expansión animada. Muestra lotaje, niveles de señal, patas ejecutadas y cronología registrada por el backend; conserva acumulados y avisos de sumatorias parciales. La sincronización guarda una copia local para consultarlo sin conexión.
- Ningún comando para enviar, modificar o cerrar operaciones.
- Seguimiento visual por fases: SL/BE inicial, BE/TP protegido y piso dinámico de Crucero.

## Inicio desde cualquier red (sin VPN ni Wi-Fi compartida)

### Configuración gratuita del punto de conexión estable

La dirección gratuita `workers.dev` funciona como intermediario: OroTelegramV2 publica en KV la URL temporal de Quick Tunnel al iniciar, y el Worker reenvía a esa URL las consultas de OroTradeWidget. Para el precio en vivo, el Worker entrega la dirección WebSocket vigente y el teléfono conecta directamente al túnel. El celular conserva una sola dirección; no necesita recibir el enlace nuevo del PC.

1. En Cloudflare, abre **Workers & Pages** y crea un Worker llamado, por ejemplo, `orotelegramv2-bridge`. Activa su subdominio `workers.dev`.
2. En el editor del Worker, reemplaza el contenido por [`worker/src/index.js`](worker/src/index.js) y despliega. Si ya tenías un Worker, vuelve a desplegar esta versión para habilitar `/api/history` y `/api/live-url`.
3. Crea un namespace de **Workers KV**, por ejemplo `OroBridgeState`.
4. En el Worker, abre **Settings → Bindings → Add → KV namespace**. Usa `BRIDGE_STATE` como variable y selecciona `OroBridgeState`; vuelve a desplegar.
5. Abre OroTelegramV2 en el PC y ve a **Ajustes → Configurar enlace automático**. Pulsa **COPIAR** junto a la clave `BRIDGE_PUBLISH_TOKEN`. Si aún no tenías una, el programa la genera y guarda localmente. Puedes cancelar el diálogo mientras terminas el Worker.
6. En el Worker, abre **Settings → Variables and Secrets** y añade estos dos secretos:
   - `MOBILE_API_TOKEN`: el token de acceso que OroTelegramV2 muestra en **Conexión APK · solo lectura**.
   - `BRIDGE_PUBLISH_TOKEN`: la clave copiada desde el panel del PC.
   Guarda y despliega el Worker. Nunca pongas estos valores en el código del Worker ni los compartas.
7. Copia la URL pública del Worker, con formato `https://orotelegramv2-bridge.<tu-subdominio>.workers.dev`. En OroTelegramV2, vuelve a **Configurar enlace automático**, pega esa URL en el campo **Host del Worker**, y pulsa **GUARDAR WORKER**.
8. El PC publicará automáticamente en el Worker su enlace de Quick Tunnel actual. El panel debe indicar **Conexión automática lista** y mostrar la URL estable `workers.dev`.

### En el PC

1. Abre MT5 y confirma que la cuenta esté conectada.
2. Abre OroTelegramV2 con `Iniciar OroTelegramV2.bat`. La API y el túnel se inician junto con el programa.
3. Mantén OroTelegramV2 abierto. Al iniciar, creará un Quick Tunnel y publicará su enlace vigente en el Worker configurado.
4. En el panel **Conexión APK · solo lectura**, copia la URL estable del Worker y el token de acceso de la API.

Se requiere Python 3 de 64 bits. MT5 debe estar instalado y abierto en el PC.

### En Android

1. Instala el APK adjunto a la Release más reciente de OroTelegramV2.
2. En **Configuración**, pega la dirección HTTPS estable `workers.dev` y el token `MOBILE_API_TOKEN`; pulsa **Conectar · cada 3 s**. Esta configuración se conserva aunque se cierre la app.
3. Pulsa **Historial completo** para descargar las operaciones cerradas registradas en el PC; queda una copia en el teléfono y puede consultarse sin conexión después de sincronizar.
4. Acepta las notificaciones y permite que OroTelegram se muestre en la pantalla bloqueada.
5. Mantén pulsada la pantalla de inicio, abre **Widgets** y añade **OroTelegram · Cuadrado** o **OroTelegram · Horizontal**.
6. En la app, pulsa **Personalizar widgets**, prueba los fondos y pulsa **Aplicar** para actualizar ambos formatos.
7. En HiOS, permite mostrar contenido de notificaciones en la pantalla bloqueada y deja OroTelegram sin restricciones de batería.
8. La versión instalada aparece al final de la pantalla principal. Para actualizar, pulsa **Buscar actualización** y confirma la instalación cuando Android lo solicite.

El celular puede estar en datos móviles o en otra Wi-Fi. El PC, MT5 y OroTelegramV2 deben permanecer activos y con Internet. Al reiniciar OroTelegramV2, el Worker recibe automáticamente la nueva URL temporal; no hay que cambiar la configuración del celular. KV puede tardar un poco en propagar el cambio.

Con una operación activa, el PC muestrea MT5 cada 0,5 s y envía al teléfono los cambios por WebSocket. No garantiza mostrar cada tick individual: depende de la frecuencia de MT5, la conexión y la red móvil. El sondeo HTTP de 3 s se mantiene como respaldo. Los mensajes WebSocket no generan una solicitud Worker por actualización; cada conexión o reconexión consulta `/api/live-url`. El sondeo de respaldo, si se mantiene activo todo el día, representa unas 28.800 solicitudes Worker y lecturas KV diarias por teléfono.

El intermediario y KV tienen límites gratuitos publicados por Cloudflare: actualmente 100.000 solicitudes Worker/día, 100.000 lecturas KV/día y 1.000 escrituras KV/día. Los límites pueden cambiar. [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/) · [KV pricing](https://developers.cloudflare.com/kv/platform/pricing/) · [`workers.dev`](https://developers.cloudflare.com/workers/configuration/routing/workers-dev/)

El Worker es público, pero exige `MOBILE_API_TOKEN` para el seguimiento y `BRIDGE_PUBLISH_TOKEN` para actualizar la dirección del PC. No compartas ninguno. El Worker y el túnel solo exponen la API de lectura; no reciben credenciales de MT5 ni ejecutan operaciones. No abras puertos del router. Quick Tunnels son gratuitos para pruebas/desarrollo y Cloudflare no garantiza disponibilidad continua; [documentación oficial](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

## Pantalla bloqueada

La app publica una notificación persistente con el estado de la señal. HiOS puede cambiar cómo la presenta o pedir expandirla; se debe comprobar en el teléfono. El widget resume la primera operación e indica cuántas más hay; dentro de la app se muestran todas. El punto verde/rojo indica si la API recibe estado válido del MT5 del PC.

## Compilar

Abre el proyecto en Android Studio o ejecuta `gradlew.bat assembleDebug` con JDK 17 y Android SDK 35. El APK se crea en `app\build\outputs\apk\debug\app-debug.apk`. Las actualizaciones publicadas deben conservar la misma clave de firma y aumentar `versionCode`; el manifiesto `OroTradeWidget-update.json` debe incluir `versionName`, `versionCode`, `apkAsset` y `sha256` como archivo adjunto de la GitHub Release.
