# Historial de versiones

## 1.62 - 2026-12-31

- Retirar el TP de MT5 10 pips antes del TP individual de la senal y activar Crucero al alcanzar ese precio, protegiendo el TP con el SL
- Para ordenes sin TP, activar Crucero en +100 pips desde su ejecucion y mantener ese nivel como piso
- Cerrar solo la orden afectada si MT5 rechaza el SL protector y reintentar el cierre hasta confirmarlo
- Conservar el BE publicado y el SL a precio de entrada; mostrar el TP de senal en Android hasta iniciar Crucero

## 1.61 - 2026-12-31

- Reintentar cada 10 segundos las entradas rechazadas por MT5 con `Invalid price` (10015), conservando el nivel de entrada de la estrategia y reevaluando en cada intento si corresponde una entrada a mercado

## 1.60 - 2026-12-24

- Anular inmediatamente una cancelación pendiente si la señal alcanza BE durante los 60 segundos de espera; validar de nuevo BE antes de cerrar o reintentar
- Ignorar cancelaciones del experto en señales ya protegidas en BE y mantener vinculada la cancelación a su señal original
- Guardar niveles, patas ejecutadas y eventos para desplegar el detalle de operaciones cerradas en el historial Android

## 1.59 - 2026-12-22

- Agregar a OroTradeWidget una vista paginada con todo el historial de señales registrado en OroTelegramV2
- Sincronizarlo por la API autenticada de solo lectura y conservar una copia local en Android para consulta sin conexión

## 1.58 - 2026-12-22

- Al confirmarse una cancelación del experto, cerrar posiciones activas y cancelar órdenes pendientes de la señal
- Reintentar automáticamente cierres o cancelaciones que MT5 no confirme, sin permitir reentradas

## 1.57 - 2026-12-22

- Esperar 60 segundos antes de ejecutar una cancelación del experto; descartar la cancelación si el mensaje se borra o llega otro mensaje que contiene «dentro»
- Permitir configurar el umbral de caducidad de entradas pendientes, con 40 pips por defecto
- Exponer la configuración de caducidad en el panel de PC y el menú privado del bot de Telegram

## 1.56 - 2026-12-17

- Integrar en el panel la API de solo lectura para la APK y el enlace HTTPS temporal de Cloudflare
- Mostrar y permitir copiar el enlace y token de acceso de la APK desde OroTelegramV2
- Iniciar API y túnel al abrir OroTelegramV2 y detenerlos al cerrar el programa
- Mantener el TP de señal visible en la APK después de BE; ocultar la entrada desde la protección
- Cambiar la referencia visual al piso dinámico +90 pips cuando se activa el Crucero y mostrar la distancia vivo
- Añadir un indicador verde/rojo de conexión MT5 en el widget y en la notificación de pantalla bloqueada

## 1.55 - 2026-12-17

- Mantener el mensaje de operación iniciada al cerrar la señal y detener su seguimiento automático sin borrarlo
- Enviar los estados posteriores de la señal como respuestas citadas al mensaje de operación iniciada
- Conservar el mensaje inicial de entrada cuando se activa la reentrada

## 1.54 - 2026-12-17

- Añadir un botón de Resultados al menú privado de Telegram con consulta por día
- Desglosar entrada inicial y reentrada en líneas separadas con la hora original de la señal y sus pips realizados
- Incluir neto diario y acumulado semanal de pips en los resultados

## 1.53 - 2026-12-17

- Clasificar el cierre individual de un SL protegido con resultado de pips no negativo como breakeven, alineándolo con el cierre de la secuencia

## 1.52 - 2026-12-17

- Ajustar las pendientes de mejora de 1 pip al mínimo real de stops del símbolo más un tick de margen
- Aplicar el cálculo dinámico tanto a la entrada inicial como a la reentrada y recalcular con la cotización justo antes del envío

## 1.51 - 2026-12-17

- Tratar la respuesta `TRADE_RETCODE_NO_CHANGES` de MT5 como actualización correcta cuando SL/TP ya coinciden
- Evitar cerrar la secuencia ni reintentar entradas cuando la modificación solicitada no cambia los niveles existentes

## 1.50 - 2026-12-17

- Añadir un registro diagnóstico local con los mensajes operativos, su clasificación y referencias a respuestas
- Registrar decisiones de entrada, intentos de modificar niveles, respuestas de MT5 y solicitudes/resultados de cierre
- Guardar el diagnóstico solo en AppData con rotación; no se publica en Telegram ni contiene credenciales

## 1.49 - 2026-12-16

- Reconocer «colocamos BE» y «colocamos breakeven» como órdenes manuales para mover a BE
- Esperar 15 segundos antes de ejecutar cancelaciones del experto; si borra el mensaje en ese plazo, descartar la cancelación

## 1.48 - 2026-12-16

- Clasificar como cierre por Crucero las salidas por SL de MT5 cuando el trailing ya estaba activo
- Reflejar el Crucero en el mensaje individual de cierre y priorizarlo en el resultado final de la secuencia

## 1.47 - 2026-12-16

- Corregir el manejo de mensajes editados para que cada grupo use su propio procesador y evitar `NameError: process_message is not defined`

## 1.46 - 2026-12-16

- Mantener activa la pendiente de reentrada mientras la entrada inicial siga pendiente o abierta; cancelarla si la inicial termina sin cerrar por SL
- Aplicar el vencimiento de 40 pips a la reentrada solo después de que las órdenes iniciales cierren efectivamente por SL
- Limitar las tarjetas de seguimiento a las operaciones iniciadas y reentradas iniciadas; reflejar cambios de niveles en la tarjeta activa y borrarla al terminar
- Enviar los demás avisos sin tarjeta ni controles de seguimiento

## 1.45 - 2026-12-15

- Añadir tarjetas de seguimiento de operaciones en Telegram, editadas automáticamente con cotización, niveles, dinero y pips en vivo
- Añadir botones para refrescar al instante y configurar la frecuencia automática (3 segundos por defecto, ajustable de 1 a 60)
- Mantener las tarjetas mientras la señal tenga órdenes activas o pendientes; los avisos de TP, SL, BE y Crucero no llevan botones

## 1.44 - 2026-12-15

- Mostrar entrada, TP, SL y BE con sus pips y estimación monetaria en inicio, reentrada, protección, Crucero y cierres por TP/SL
- Conservar el TP de la señal en los avisos aunque se haya retirado de MT5 al activarse la protección

## 1.43 - 2026-12-15

- Interpretar «invalida» e «invalidada», con o sin tilde, como invalidación de la señal: cerrar posiciones y cancelar órdenes pendientes; avisar el resultado en Telegram
- Mostrar una sola cotización relevante en los avisos, bajo «Precio del mercado», sin indicar Bid o Ask

## 1.42 - 2026-12-15

- Incluir en todas las notificaciones de operación el precio Bid/Ask capturado de MT5 en el momento del evento

## 1.41 - 2026-12-15

- Retirar cualquier TP vigente cuando la operación llegue a +45 pips y proteger +3, para dejarla abierta hasta la gestión del Crucero

## 1.40 - 2026-12-15

- Al alcanzar +100 pips, iniciar el Crucero con SL en +90 pips y trailing dinámico ATR M5, sin retroceder por debajo de ese piso
- Retirar en +45 pips el TP que esté a +100 o más para que MT5 no cierre la operación antes del inicio del Crucero
- Actualizar el aviso de Crucero para mostrar el piso de +90 pips

## 1.39 - 2026-12-15

- Añadir un interruptor opcional para guardar una captura de todos los monitores cuando llegue o se edite un mensaje de un grupo seleccionado
- Guardar las imágenes PNG junto a los medios y stickers de OroTelegramV2, con fecha, hora y referencia al mensaje
- Mantener la función desactivada por defecto y recordar su estado entre reinicios

## 1.38 - 2026-12-15

- Normalizar espacios repetidos al detectar «Coloquen BE» y «Coloquen Breakeven», sin distinguir mayúsculas y minúsculas

## 1.37 - 2026-12-15

- Reconocer mensajes manuales «Coloquen BE», «Coloquen Breakeven» y cualquier mensaje que contenga la palabra «break»
- Si el mensaje responde a una señal ejecutada, mover a breakeven solo sus posiciones abiertas; si no responde, actuar solo sobre la señal ejecutada más reciente del mismo grupo
- Llevar el SL de cada posición a su propio precio de entrada, sin modificar pendientes ni aflojar una protección existente

## 1.36 - 2026-12-15

- Mantener bajo supervisión la entrada inicial cuando la pendiente de reentrada vence por el límite de 40 pips
- Mantener la reentrada bajo supervisión si vence la pendiente de entrada inicial durante la carrera
- Reconciliar sesiones terminales con el historial de MT5 para recuperar cierres no registrados y emitir el resultado correcto
- Calcular el resultado final solo con órdenes que realmente llegaron a ejecutarse

## 1.35 - 2026-12-14

- Reorganizar avisos de operación para separar TP y SL con precio, dinero estimado y pips entre paréntesis
- Mostrar en breakeven el precio del SL protegido y los +3 pips asegurados
- Simplificar avisos de Crucero, cierres por TP/SL y resultado final con pips
- Identificar señales eliminadas como "Eliminado por Experto" y reducir texto redundante en pendientes canceladas

## 1.34 - 2026-12-14

- Evaluar la entrada inicial y la reentrada con las mismas reglas de mercado/pendiente antes de que cualquiera se active
- Si gana la reentrada, descartar la entrada inicial; si gana la entrada inicial, conservar la reentrada para después de que todas las órdenes iniciales cierren por SL
- Volver a aplicar las condiciones de entrada al colocar la reentrada tras el SL inicial
- Diferenciar las órdenes iniciales y de reentrada en MT5 y sus avisos para resolver y mostrar correctamente cuál se activó primero

## 1.33 - 2026-12-14

- Ampliar de 7 a 9 pips el avance máximo a favor para abrir a mercado; el tramo pendiente con mejora ahora empieza por encima de 9 y llega hasta 15 pips

## 1.32 - 2026-12-14

- Mostrar TP y SL sin número cuando la señal tiene un único objetivo; conservar la numeración para secuencias con varios TP

## 1.31 - 2026-12-14

- Actualizar TP, SL y reentrada en la secuencia activa cuando llega otra señal con el mismo sentido y la misma entrada, sin duplicar órdenes
- Informar en Telegram los niveles TP y SL aplicados a la secuencia

## 1.30 - 2026-12-14

- Configurar XAUUSD-VIP como símbolo inicial de OroTelegramV2 para la cuenta demo VT Markets
- Ampliar el campo del símbolo para mostrar el nombre completo y conservar la denominación exacta del broker

## 1.29 - 2026-12-14

- No sumar pips de órdenes distintas en el mensaje de secuencia finalizada; cada cierre conserva sus pips individuales
- No aplicar una actualización de TP a otra señal si la respuesta de Telegram apunta a una señal que ya no está activa

## 1.28 - 2026-12-14

- Aislar por completo la operativa V2 de reglas, cierres por sticker y controles heredados de OroTelegram
- Quitar interruptores heredados de Crucero y stickers; la gestión Crucero V2 queda siempre activa desde +100 pips
- Elegir el TP más cercano cuando una señal abrió con una sola orden y los objetivos llegaron después
- Corregir aplicación de TP y SL en órdenes pendientes que se llenan durante una actualización
- Reintentar una secuencia si MT5 rechaza la actualización de niveles, verificando el cierre antes de recalcular la entrada
- Mantener supervisión de señales y órdenes V2 al detener el lector de Telegram y tras reiniciar la aplicación
- Registrar aperturas, activación de pendientes y cierre final de la secuencia en el historial V2

## 1.27 - 2026-12-14

- OroTelegramV2 queda enfocado en VISIONARIOS VIP y Prueba Alertas; otros grupos quedan en solo lectura y ya no disparan la lógica heredada
- Parser específico para entrada, reentrada, SL independiente y uno o varios TP; los avisos preliminares se ignoran
- Entrada con mejor precio o hasta 7 pips a favor a mercado; entre más de 7 y 15 pips se pone límite con 1 pip de mejora; sobre 15 pips se pone límite al precio señalado
- Pendientes quedan fijas; cancelación al alejarse 40 pips a favor o al alcanzar TP antes del llenado
- Reentrada exacta solo después de que todas las órdenes iniciales cierren por SL; protección BE +3 a +45 pips y crucero a +100 con piso de ganancia de +45
- «cancelada»/«cancelen» retira solo órdenes pendientes; los cierres/editados de Telegram conservan espera/corrección y gestión segura
- Aislar configuración, sesión, historial y estado de OroTelegramV2 en su propia carpeta de AppData
- Mensajes de Telegram muestran pips por orden y estimación monetaria en aperturas, actualizaciones y cierres

## 1.26 - 2026-12-11

- Procesar inmediatamente las ediciones de señales; invertir cierra la secuencia anterior antes de abrir la nueva
- Si MT5 rechaza niveles editados, cerrar la secuencia anterior y reevaluar entrada inmediata o pendiente según el rango
- Esperar 60 segundos tras borrar una señal; conservar la operación si reaparece del mismo sentido y cerrar con causa `Señal Eliminada` si no hay reemplazo
- Cancelar una entrada pendiente MT5 del grupo si llega un sticker TP antes de su activación

## 1.25 - 2026-12-11

- Distinguir explícitamente los mensajes editados de los eliminados; una edición no cierra ni duplica operaciones
- Asociar un cierre por eliminación solo cuando Telegram identifica el grupo exacto, evitando coincidencias de ID entre chats

## 1.24 - 2026-12-10

- Detectar la eliminación del mensaje original o del mensaje con niveles de una señal activa; cancelar pendientes y cerrar las posiciones rastreadas, notificando `Causa: Señal Eliminada`
- Reintentar el cierre si MT5 lo rechaza y avisar si quedan posiciones u órdenes pendientes
- No cerrar automáticamente cuando Telegram omite el grupo del aviso y hay mensajes activos ambiguos

## 1.23 - 2026-12-10

- Asesor opcional MT5: cierra posiciones SELL de OroTelegram al tocar Bid y conserva el TP nativo como respaldo

## 1.22 - 2026-12-09

- Seguimiento y cancelación seguros de órdenes MT5 activadas parcial o completamente

## 1.21 - 2026-12-09

- Señales completas fuera de rango en órdenes pendientes MT5; las alertas inmediatas siguen a mercado

## 1.20 - 2026-12-09

- Interruptores independientes para modo Crucero y cierres por stickers TP

## 1.19 - 2026-12-07

- Esperar 2 segundos y agrupar cierres por SL antes de enviar notificaciones a Telegram

## 1.18 - 2026-12-04

- Notificar por separado cierres TP2 y TP3 en breakeven y mostrar el dinero ganado por orden

## 1.17 - 2026-12-03

- Ajustar textos de protección, detección MT5/Sticker y avisos TP3/crucero sin saldo ni conteo de órdenes

## 1.16 - 2026-12-03

- Muestra entrada promedio y estima P/L por TP y SL con los fills reales de MT5

## 1.15 - 2026-12-03

- Reconoce BUY NOW y SELL NOW como alertas inmediatas y aplica despues los niveles de la señal completa

## 1.14 - 2026-12-03

- Evita avisos genericos duplicados tras breakeven y distingue el cierre protegido de TP3 por piso TP1

## 1.13 - 2026-12-02

- Unifica avisos de operaciones y añade el informe diario automatico de Telegram

## 1.12 — 2026-11-30

- Piso TP3 pasa a TP1 al cierre de TP2; SL movil mas sensible y limitado por distancias MT5

## 1.11 — 2026-11-30

- Ignora stickers animados TGS sin texto antes de descargar o guardar

## 1.10 — 2026-11-30

- Historial y avisos distinguen TP alcanzado, cierre por crucero y protecciones

## 1.9 — 2026-11-30

- Crucero ATR ratchet desde el extremo favorable, pisos protegidos y actualizacion mas sensible del SL

## 1.8 — 2026-11-28

- Mejora visual del filtro, selección neutra y jerarquía tipográfica del registro

## 1.7 — 2026-11-28

- Filtro y puntos de estado en Actividad reciente; panel lateral modernizado

## 1.6 — 2026-11-28

- Actividad y registro en paneles laterales; selector persistente de tema oscuro negro absoluto y claro

## 1.5 — 2026-11-27

- Se estableció el control local de versiones con Git y etiquetas recuperables.
- Se añadió `VERSION` como referencia visible de la versión actual.
- Se añadió `release_version.ps1` para registrar próximas versiones y volver a una versión guardada.
- Se excluyeron del historial las credenciales locales, plantillas privadas, sesiones y archivos de estado.
- Esta etiqueta conserva el estado local completo de OroTelegram que existía al iniciar el sistema de versiones.

## 1.0 — Base anterior

- Snapshot del proyecto local previo a activar el sistema de versiones.
- Se conserva como punto de recuperación del estado anterior.
