# Historial de versiones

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

