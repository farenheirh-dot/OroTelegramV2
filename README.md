# OroTelegramV2

**Versión 1.61.** Copiador DEMO especializado en las señales de **VISIONARIOS VIP** y **Prueba Alertas**. Otros grupos se muestran en el lector, pero quedan en solo lectura y no usan la operativa heredada. Las notificaciones muestran niveles con dinero y pips; Telegram ofrece una tarjeta de seguimiento por señal iniciada, actualizada cada 3 segundos por defecto.

Al iniciar OroTelegramV2 también inicia una API local de solo lectura y un túnel HTTPS para OroTradeWidget. En el panel **Conexión APK · solo lectura** copia la dirección y el token y pégalos una vez en la aplicación Android. El enlace temporal de Cloudflare cambia al reiniciar OroTelegramV2. No es necesario ejecutar el puente de MT5 por separado.

## Reglas de operación

- Ignora los avisos preliminares (por ejemplo, «Señal lista» o «Ronda»). Espera el mensaje operativo.
- Si falta la entrada o el SL, no abre y espera una señal completa. Si hay entrada y SL pero faltan TP, abre sin TP y los configura cuando lleguen en un mensaje nuevo o editado.
- Convención de Visionarios: **1 pip = 0,1** de precio; pips = diferencia de precio × 10.
- Entrada inicial: BUY por debajo de la entrada señalada o SELL por encima se abre a mercado por ser mejor precio. Si el precio avanza en la dirección de la señal hasta 15 pips, entra a mercado; si supera ese umbral, coloca una pendiente a 15 pips de la entrada original, sin perseguir el mercado. Si MT5 rechaza una entrada con `Invalid price` (retcode 10015), conserva la señal y reintenta cada 10 segundos con una cotización nueva; vuelve a entrar a mercado si la regla anterior ya lo permite y solo reintenta ese retcode. Las órdenes pendientes iniciales y de reentrada vencen cuando el mercado se aleja a favor el umbral configurable de pips, 40.0 por defecto; se ajusta en el panel de PC o con `/pending_pips 55`.
- Antes de que se active una orden, la entrada inicial y la reentrada pueden competir usando el mismo límite de entrada inmediata configurado. Si la reentrada se activa primero, descarta la entrada inicial y, si luego alcanza su SL, la secuencia termina. Si la entrada inicial se activa primero, cancela cualquier pendiente de reentrada competidora, pero conserva la reentrada para el flujo normal después de que todas las órdenes iniciales cierren por SL. En ese momento vuelve a aplicar el límite configurado al precio de reentrada. Si ambas califican a mercado en el mismo instante, se prioriza la entrada inicial.
- La pendiente de reentrada no vence por alejarse 40 pips mientras la entrada inicial siga pendiente o abierta. Si la entrada inicial termina sin un SL de pérdida, se cancela la reentrada; si todas las órdenes iniciales cierran por SL, la reentrada queda habilitada y entonces sí se aplica su límite de 40 pips.
- Si la entrada inicial llega a +45 pips, cancela la reentrada y mueve el SL de la entrada a BE +3 pips.
- Cada operación ignora el BE publicado. Al alcanzar +45 pips, mueve su SL a +3 pips a favor de su propia entrada; si una entrada inicial llega a ese umbral, cancela las reentradas y protege todas las posiciones iniciales que sigan abiertas. Al llegar una reentrada a BE con Crucero desactivado, fija su TP en +100 pips desde el precio real de entrada, independientemente del TP de señal. Con Crucero activado, la reentrada sigue la misma lógica que las demás operaciones: al llegar a +100 pips mueve el SL a +90 pips y lo sigue a 1,5 × ATR(14) M5; el SL nunca retrocede del piso de +90. El modo Crucero se configura desde el panel de PC o el menú privado del bot de Telegram, y permanece activado por defecto. Desactivado, conserva el TP de señal cuando equivale a +100 pips o más y cierra al alcanzarlo; si es inferior a +100 pips (o no hay TP), retira el TP de MT5 y cierra a mercado al llegar a +100. La preferencia afecta también a las posiciones y pendientes que sigan activas y se guarda en `%APPDATA%\OroTelegramV2\visionarios_settings.json`.
- Cada orden usa el lote configurado (por defecto 0,01). Con dos TP, abre una orden por TP, con el mismo SL del tramo; la reentrada usa la misma distribución. Si la posición se abrió antes de recibir los TP, sigue siendo una sola orden y usa el TP más cercano.
- Una nueva señal del mismo lado con precios distintos es independiente; si repite los mismos precios, se ignora como duplicada. Las actualizaciones asociadas por respuesta se aplican a la señal original; si no responden a ella, se busca la señal activa más reciente del mismo lado.
- «cancelada» o «cancelen» espera 60 segundos; si el aviso se borra o llega un mensaje nuevo del experto que contiene la palabra «dentro» durante ese minuto, conserva la señal. Si la señal llega a BE durante la espera, anula inmediatamente la cancelación; las señales ya protegidas en BE ignoran cancelaciones nuevas. Antes de ejecutar o reintentar, vuelve a comprobar que la señal no esté protegida. Si no, cierra las posiciones abiertas y cancela las órdenes pendientes de la señal identificada; sin respuesta, solo actúa si hay una única señal activa en el grupo. Si MT5 no confirma todo, mantiene la supervisión y reintenta. «invalida» o «invalidada», con o sin tilde, también cierra posiciones y pendientes de la señal citada o, si no cita una, de la señal activa más reciente del grupo. Las ediciones se procesan inmediatamente. Los borrados de señales también esperan 60 segundos por si hay una corrección del experto.
- Las señales que alcancen su primer TP antes de llenar una orden pendiente cancelan esa pendiente. Todos los cierres y modificaciones se gestionan en MT5; OroTelegramV2 debe permanecer abierto para supervisar BE, Crucero y caducidad. Si se detiene solo la lectura de Telegram, la supervisión de operaciones existentes continúa.
- El modo Crucero V2, el máximo de entrada inmediata y el vencimiento de entradas pendientes se guardan en `%APPDATA%\OroTelegramV2\visionarios_settings.json`. El modo Crucero es independiente de los antiguos interruptores de Crucero heredado y de los cierres por stickers, que no intervienen en estas señales.
- La secuencia queda vinculada al número de cuenta y servidor donde se abrió. Si OroTelegramV2 se reinicia, comprueba la conexión y continúa supervisando solo al encontrar esa misma cuenta DEMO Hedge.
- Telegram muestra el dinero y los pips **por orden**: potenciales para pendientes, flotantes al abrir/actualizar y realizados al cerrar. Si la entrada inicial termina en SL y una reentrada se cierra manualmente con ganancia, el resumen de la secuencia indica «Cierre» y conserva el resultado total acumulado.
- Solo «Operación iniciada» y «Reentrada iniciada» llevan la tarjeta de seguimiento editable con precio del mercado, entrada, TP, SL, BE y resultado vivo. Las actualizaciones de niveles se reflejan en esa tarjeta; los demás avisos no llevan seguimiento. Al finalizar la señal, la tarjeta se borra. «Actualizar ahora» fuerza una consulta inmediata; el botón de frecuencia permite elegir 1, 2, 3, 5, 10, 30 o 60 segundos (3 por defecto). La preferencia se guarda en `%APPDATA%\OroTelegramV2`.

## Preparación

Requisitos: Windows 10/11, Python 3.12 de 64 bits, MetaTrader 5 conectado a una cuenta **DEMO Hedge**, y Tesseract OCR para stickers que el lector de otros grupos muestre. Desde PowerShell, en esta carpeta:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\setup.ps1
powershell.exe -ExecutionPolicy Bypass -File .\start.ps1
```

Ingresa API ID y API HASH de [my.telegram.org](https://my.telegram.org), inicia sesión con QR o código, selecciona **VISIONARIOS VIP** y/o **Prueba Alertas**, y activa la copia DEMO. En el panel configura el símbolo de MT5 (por defecto **XAUUSD-VIP**) y el lote por orden (por defecto 0,01). Los secretos, sesión, reglas, estado e historial se guardan bajo `%APPDATA%\OroTelegramV2`, separados de OroTelegram.

El registro diagnóstico local se guarda en `%APPDATA%\OroTelegramV2\diagnostics.jsonl` con rotación automática. Incluye mensajes operativos de los grupos configurados, decisión de entrada, cambios solicitados a MT5 y sus respuestas, y motivo/resultado de cierres. No se envía al chat de Telegram ni incluye API ID, API HASH, códigos o datos de sesión.

Las ediciones o mensajes con TP se vinculan por respuesta al mensaje original cuando exista. Si un TP nuevo no responde a una señal, OroTelegramV2 usa la señal activa más reciente del mismo sentido; si hay varias y el mensaje no permite distinguirlas, deja el cambio sin aplicar.

## Seguridad

El ejecutor Visionarios rechaza cuentas que no sean DEMO y requiere modo Hedge. Prueba primero con señales controladas en **Prueba Alertas** y revisa cada orden en MT5. MT5 puede rechazar una orden si el precio, el nivel de stops, el volumen o el mercado no cumplen las reglas del símbolo; revisa el estado del programa y el historial de MT5.

OroTelegramV2 conserva una carpeta de datos local distinta para no mezclar operaciones, sesión ni configuración con OroTelegram. Al ser un área de datos nueva, la primera ejecución solicita iniciar sesión y elegir los grupos nuevamente.

## Versiones

Las versiones se describen en [CHANGELOG.md](CHANGELOG.md). El archivo `VERSION` contiene la versión activa. La configuración V2 usa su propio directorio `%APPDATA%\OroTelegramV2`.
