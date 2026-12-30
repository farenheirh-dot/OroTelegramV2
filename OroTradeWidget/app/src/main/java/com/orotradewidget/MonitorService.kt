package com.orotradewidget

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import android.widget.RemoteViews
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class MonitorService : Service() {
    private val handler = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private var stopped = false
    private val loop: Runnable = object : Runnable {
        override fun run() {
            if (stopped) return
            worker.execute {
                val previous = readSnapshot()
                val data = withProfitTrends(fetchSnapshot())
                notifyTradeChanges(previous, data)
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(SNAPSHOT, data.toString()).apply()
                handler.post {
                    publish(data)
                    TradeWidgetProvider.refreshAll(this@MonitorService)
                    SquareTradeWidgetProvider.refreshAll(this@MonitorService)
                    sendBroadcast(Intent(ACTION_UPDATE).setPackage(packageName))
                    if (!stopped) handler.postDelayed(loop, UPDATE_MS)
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        createChannel()
        startForeground(NOTIFICATION_ID, buildNotification(JSONObject().put("ok", false).put("error", "Conectando…")))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        stopped = false
        handler.removeCallbacks(loop)
        handler.post(loop)
        return START_STICKY
    }

    private fun fetchSnapshot(): JSONObject {
        val prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        val host = prefs.getString(HOST, "")?.trimEnd('/') ?: ""
        val token = prefs.getString(TOKEN, "") ?: ""
        if (host.isBlank() || token.isBlank()) return JSONObject().put("ok", false).put("error", "Configura el Bridge MT5 en la app")
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("$host/api/status").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 2500
                readTimeout = 2500
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Accept", "application/json")
                useCaches = false
            }
            if (conn.responseCode != 200) throw IllegalStateException("Bridge respondió ${conn.responseCode}")
            val text = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            JSONObject(text)
        } catch (e: Exception) {
            Log.w(TAG, "Lectura MT5 fallida", e)
            JSONObject().put("ok", false).put("error", "Sin conexión con el PC · ${e.message ?: "error de red"}").put("trades", JSONArray())
        } finally { conn?.disconnect() }
    }

    private fun withProfitTrends(data: JSONObject): JSONObject {
        val previousRoot = readSnapshot()
        val previousProfits = mutableMapOf<String, Double>()
        if (previousRoot.optBoolean("ok", false)) {
            val previousTrades = previousRoot.optJSONArray("trades") ?: JSONArray()
            for (index in 0 until previousTrades.length()) {
                val previousTrade = previousTrades.optJSONObject(index) ?: continue
                previousProfits[previousTrade.optString("ticket")] =
                    previousTrade.optDouble("profit", 0.0)
            }
        }
        val trades = data.optJSONArray("trades") ?: JSONArray()
        for (index in 0 until trades.length()) {
            val trade = trades.optJSONObject(index) ?: continue
            val previous = previousProfits[trade.optString("ticket")]
            val current = trade.optDouble("profit", 0.0)
            val trend = when {
                previous == null -> "steady"
                current > previous -> "up"
                current < previous -> "down"
                else -> "steady"
            }
            trade.put("profit_trend", trend)
        }
        data.put("received_at_ms", System.currentTimeMillis())
        return data
    }

    private fun readSnapshot(): JSONObject {
        val previousRaw = getSharedPreferences(PREFS, MODE_PRIVATE).getString(SNAPSHOT, "")
        return try {
            JSONObject(previousRaw ?: "")
        } catch (_: Exception) {
            JSONObject()
        }
    }

    private fun notifyTradeChanges(previous: JSONObject, current: JSONObject) {
        if (!previous.optBoolean("ok", false) ||
            !current.optBoolean("ok", false) ||
            !WidgetAppearance.isSnapshotFresh(previous) ||
            !WidgetAppearance.isSnapshotFresh(current)
        ) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return

        val previousTrades = tradeMap(previous)
        val currentTrades = tradeMap(current)
        currentTrades.forEach { (key, trade) ->
            val previousTrade = previousTrades[key]
            val newlyOpened = previousTrade == null && !isPending(trade)
            val pendingWasFilled = previousTrade != null &&
                isPending(previousTrade) &&
                !isPending(trade)
            if (!newlyOpened && !pendingWasFilled) return@forEach
            val type = if (trade.optString("stage").equals("reentry", ignoreCase = true)) {
                TradeAlertType.REENTRY
            } else {
                TradeAlertType.OPEN
            }
            TradeAlertNotifications.post(this, type, trade, nextEventNotificationId())
        }
        previousTrades.forEach { (key, trade) ->
            if (key in currentTrades || isPending(trade)) return@forEach
            TradeAlertNotifications.post(
                this,
                TradeAlertType.CLOSE,
                trade,
                nextEventNotificationId(),
            )
        }
    }

    private fun isPending(trade: JSONObject): Boolean =
        trade.optString("status").equals("PENDING", ignoreCase = true)

    private fun tradeMap(snapshot: JSONObject): Map<String, JSONObject> {
        val trades = snapshot.optJSONArray("trades") ?: JSONArray()
        val result = linkedMapOf<String, JSONObject>()
        for (index in 0 until trades.length()) {
            val trade = trades.optJSONObject(index) ?: continue
            val ticket = trade.optString("ticket")
            val sessionKey = trade.optString("session_key")
            val generatedTicket = sessionKey.isNotBlank() &&
                ticket.startsWith("$sessionKey-") &&
                ticket.removePrefix("$sessionKey-").toIntOrNull() != null
            val key = if (generatedTicket) {
                "$sessionKey:${trade.optString("stage", "initial")}"
            } else {
                ticket.ifBlank { "missing:$index" }
            }
            result[key] = trade
        }
        return result
    }

    private fun nextEventNotificationId(): Int {
        val result = nextEventId
        nextEventId = if (nextEventId == Int.MAX_VALUE) 10_000 else nextEventId + 1
        return result
    }

    private fun publish(data: JSONObject) {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(NOTIFICATION_ID, buildNotification(data))
    }

    private fun buildNotification(data: JSONObject): Notification {
        val arr = data.optJSONArray("trades") ?: JSONArray()
        val ok = data.optBoolean("ok", false)
        val connected = ok && WidgetAppearance.isSnapshotFresh(data)
        val trade = if (connected && arr.length() > 0) {
            Trade.fromJson(arr.optJSONObject(0) ?: JSONObject())
        } else {
            null
        }
        val backgroundColor = WidgetAppearance.backgroundColor(this)
        val palette = WidgetAppearance.palette(backgroundColor)
        val compact = RemoteViews(packageName, R.layout.notification_compact)
        val expanded = RemoteViews(packageName, R.layout.notification_trade)
        compact.setImageViewBitmap(
            R.id.notif_compact_background,
            WidgetAppearance.backgroundBitmap(
                this,
                backgroundColor,
                360,
                if (trade == null) 84 else 96,
                18f,
            ),
        )
        expanded.setImageViewBitmap(
            R.id.notif_background,
            WidgetAppearance.backgroundBitmap(
                this,
                backgroundColor,
                360,
                when {
                    trade == null -> 86
                    trade.phase == "cruise" -> 236
                    else -> 220
                },
                18f,
            ),
        )
        compact.setTextColor(
            R.id.notif_compact_dot,
            if (connected) palette.positive else palette.negative,
        )
        compact.setTextColor(R.id.notif_compact_title, palette.primary)
        compact.setTextColor(R.id.notif_compact_live, palette.positive)
        compact.setTextColor(R.id.notif_compact_profit, palette.positive)
        compact.setTextColor(R.id.notif_compact_pips, palette.positive)
        compact.setTextColor(R.id.notif_compact_market, palette.positive)
        compact.setTextColor(R.id.notif_compact_subtitle, palette.secondary)
        expanded.setTextColor(
            R.id.notif_connection_dot,
            if (connected) palette.positive else palette.negative,
        )
        expanded.setTextColor(R.id.notif_title, palette.primary)
        expanded.setTextColor(R.id.notif_live, palette.positive)
        expanded.setTextColor(R.id.notif_subtitle, palette.secondary)
        expanded.setTextColor(R.id.notif_profit, palette.positive)
        expanded.setTextColor(R.id.notif_profit_pips, palette.positive)
        expanded.setTextColor(R.id.notif_sl, palette.negative)
        expanded.setTextColor(R.id.notif_tp, palette.accent)
        expanded.setTextColor(R.id.notif_market, palette.positive)
        val title: String
        val subtitle: String
        if (!connected) {
            title = "OroTelegram"
            subtitle = if (ok) {
                "Datos desactualizados · comprobando conexión"
            } else {
                data.optString("error", "Sin conexión con el PC")
            }
            compact.setTextViewText(R.id.notif_compact_title, title)
            compact.setTextViewText(R.id.notif_compact_live, "SIN CONEXIÓN")
            compact.setInt(
                R.id.notif_compact_live,
                "setBackgroundResource",
                R.drawable.phase_pill_red,
            )
            compact.setTextColor(R.id.notif_compact_live, palette.negative)
            compact.setTextViewText(R.id.notif_compact_subtitle, subtitle)
            compact.setViewVisibility(R.id.notif_compact_profit_row, android.view.View.GONE)
            compact.setViewVisibility(R.id.notif_compact_market, android.view.View.GONE)
            expanded.setTextViewText(R.id.notif_title, title)
            expanded.setTextViewText(R.id.notif_live, "SIN CONEXIÓN")
            expanded.setInt(
                R.id.notif_live,
                "setBackgroundResource",
                R.drawable.phase_pill_red,
            )
            expanded.setTextColor(R.id.notif_live, palette.negative)
            expanded.setTextViewText(R.id.notif_subtitle, subtitle)
            setTradeDetailsVisible(expanded, false)
        } else if (trade == null) {
            title = "OroTelegram"
            subtitle = "Sin operaciones"
            compact.setTextViewText(R.id.notif_compact_title, title)
            compact.setTextViewText(R.id.notif_compact_live, "EN ESPERA")
            compact.setInt(
                R.id.notif_compact_live,
                "setBackgroundResource",
                R.drawable.phase_pill_green,
            )
            compact.setTextViewText(R.id.notif_compact_subtitle, subtitle)
            compact.setViewVisibility(R.id.notif_compact_profit_row, android.view.View.GONE)
            compact.setViewVisibility(R.id.notif_compact_market, android.view.View.GONE)
            expanded.setTextViewText(R.id.notif_title, title)
            expanded.setTextViewText(R.id.notif_live, "EN ESPERA")
            expanded.setInt(
                R.id.notif_live,
                "setBackgroundResource",
                R.drawable.phase_pill_green,
            )
            expanded.setTextViewText(R.id.notif_subtitle, subtitle)
            setTradeDetailsVisible(expanded, false)
        } else {
            val more = if (arr.length() > 1) " · +${arr.length() - 1}" else ""
            title = "${trade.symbol}$more"
            val volume = trade.volume.volumeText()
            val sideVolume = "${trade.side} · $volume"
            subtitle = "$sideVolume · ${if (trade.isPending) "EN ESPERA" else "EN VIVO"}"
            val currency = data.optString("currency", "USD")
            val profitText = trade.profit.moneyWithCurrency(currency)
            val pipsText = trade.pipsText()
            compact.setTextViewText(R.id.notif_compact_title, title)
            compact.setTextViewText(R.id.notif_compact_live, trade.phaseText())
            compact.setInt(
                R.id.notif_compact_live,
                "setBackgroundResource",
                WidgetAppearance.phaseBackgroundResource(trade),
            )
            compact.setTextColor(
                R.id.notif_compact_live,
                WidgetAppearance.phaseTextColor(trade, palette),
            )
            compact.setTextViewText(R.id.notif_compact_profit, profitText)
            compact.setTextViewText(R.id.notif_compact_pips, pipsText)
            compact.setTextColor(
                R.id.notif_compact_profit,
                if (trade.profit >= 0) palette.positive else palette.negative,
            )
            compact.setTextColor(
                R.id.notif_compact_pips,
                if (trade.isPending) palette.secondary
                else if (trade.pips >= 0) palette.positive else palette.negative,
            )
            compact.setTextViewText(R.id.notif_compact_market, trade.marketText())
            compact.setTextColor(
                R.id.notif_compact_market,
                if (trade.isPending) palette.accent
                else if (trade.profit >= 0) palette.positive else palette.negative,
            )
            compact.setContentDescription(
                R.id.notif_compact_profit,
                "$profitText, $pipsText",
            )
            compact.setTextViewText(R.id.notif_compact_subtitle, sideVolume)
            expanded.setTextViewText(R.id.notif_title, title)
            expanded.setTextViewText(R.id.notif_live, trade.phaseText())
            expanded.setInt(
                R.id.notif_live,
                "setBackgroundResource",
                WidgetAppearance.phaseBackgroundResource(trade),
            )
            expanded.setTextColor(
                R.id.notif_live,
                WidgetAppearance.phaseTextColor(trade, palette),
            )
            expanded.setTextViewText(R.id.notif_subtitle, subtitle)
            expanded.setTextViewText(R.id.notif_profit, profitText)
            expanded.setTextColor(
                R.id.notif_profit,
                if (trade.profit >= 0) palette.positive else palette.negative,
            )
            expanded.setTextViewText(R.id.notif_profit_pips, pipsText)
            expanded.setTextColor(
                R.id.notif_profit_pips,
                if (trade.isPending) palette.secondary
                else if (trade.pips >= 0) palette.positive else palette.negative,
            )
            expanded.setContentDescription(
                R.id.notif_profit,
                "$profitText, $pipsText",
            )
            expanded.setTextViewText(R.id.notif_sl, trade.stopText())
            expanded.setTextColor(
                R.id.notif_sl,
                when {
                    trade.isPending || trade.phase == "protected" -> palette.accent
                    trade.phase == "cruise" -> palette.positive
                    else -> palette.negative
                },
            )
            expanded.setTextViewText(R.id.notif_tp, trade.targetText())
            expanded.setTextColor(R.id.notif_tp, when {
                trade.isPending -> palette.primary
                trade.phase == "protected" -> palette.positive
                else -> palette.accent
            })
            expanded.setViewVisibility(
                R.id.notif_tp,
                if (trade.phase == "cruise") android.view.View.GONE else android.view.View.VISIBLE,
            )
            expanded.setImageViewBitmap(
                R.id.notif_entry,
                if (trade.showEntry && !trade.isPending) {
                    TradeLineRenderer.renderEntryLabel(
                        this,
                        trade,
                        trade.formatPrice(trade.entry),
                        palette.accent,
                    )
                } else {
                    null
                },
            )
            expanded.setViewVisibility(
                R.id.notif_entry,
                if (trade.showEntry && !trade.isPending) android.view.View.VISIBLE else android.view.View.GONE,
            )
            expanded.setTextViewText(R.id.notif_market, trade.marketText())
            expanded.setTextColor(
                R.id.notif_market,
                if (trade.isPending) palette.accent
                else if (trade.profit >= 0) palette.positive else palette.negative,
            )
            expanded.setTextViewText(
                R.id.notif_cruise_gap,
                "${"%.1f".format(java.util.Locale.US, trade.gapPips)} pips del TP Trailing",
            )
            expanded.setViewVisibility(
                R.id.notif_cruise_gap,
                if (trade.phase == "cruise") android.view.View.VISIBLE else android.view.View.GONE,
            )
            expanded.setImageViewBitmap(
                R.id.notif_line,
                TradeLineRenderer.render(this, trade, backgroundColor),
            )
            expanded.setContentDescription(
                R.id.notif_line,
                "${trade.stopText()} a la izquierda y ${trade.targetText()} a la derecha",
            )
        }
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(subtitle)
            .setContentIntent(open)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setOnlyAlertOnce(true)
            .setOngoing(true)
            .setShowWhen(false)
            .setStyle(Notification.DecoratedCustomViewStyle())
            .setCustomContentView(compact)
            .setCustomBigContentView(expanded)
            .build()
    }

    private fun setTradeDetailsVisible(views: RemoteViews, visible: Boolean) {
        val visibility = if (visible) android.view.View.VISIBLE else android.view.View.GONE
        views.setViewVisibility(R.id.notif_profit_row, visibility)
        views.setViewVisibility(R.id.notif_entry, visibility)
        views.setViewVisibility(R.id.notif_line, visibility)
        views.setViewVisibility(R.id.notif_levels, visibility)
        views.setViewVisibility(R.id.notif_market, visibility)
        views.setViewVisibility(R.id.notif_tp, visibility)
        views.setViewVisibility(R.id.notif_cruise_gap, android.view.View.GONE)
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            val channel = NotificationChannel(CHANNEL_ID, "Seguimiento OroTelegram", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Estado de operaciones y línea de precio en vivo"
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
        TradeAlertNotifications.ensureChannels(this)
    }

    override fun onDestroy() {
        stopped = true
        handler.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(SNAPSHOT, JSONObject().put("ok", false).put("error", "Seguimiento detenido").put("trades", JSONArray()).toString()).apply()
        TradeWidgetProvider.refreshAll(this)
        SquareTradeWidgetProvider.refreshAll(this)
        (getSystemService(NotificationManager::class.java)).cancel(NOTIFICATION_ID)
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val PREFS = "orotradewidget"
        const val HOST = "host"
        const val TOKEN = "token"
        const val SNAPSHOT = "snapshot"
        const val ACTION_UPDATE = "com.orotradewidget.UPDATE"
        const val ACTION_START = "com.orotradewidget.START"
        private const val CHANNEL_ID = "mt5_live"
        private const val NOTIFICATION_ID = 7102
        private const val UPDATE_MS = 3000L
        private const val TAG = "OroTelegram"
        private var nextEventId = 10_000
    }
}
