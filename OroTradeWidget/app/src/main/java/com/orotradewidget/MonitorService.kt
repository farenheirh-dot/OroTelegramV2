package com.orotradewidget

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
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
                val data = withProfitTrends(fetchSnapshot())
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
        startForeground(NOTIFICATION_ID, buildNotification(JSONObject().put("ok", false).put("error", "Conectando con MT5…")))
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
        val previousRaw = getSharedPreferences(PREFS, MODE_PRIVATE).getString(SNAPSHOT, "")
        val previousRoot = try {
            JSONObject(previousRaw ?: "")
        } catch (_: Exception) {
            JSONObject()
        }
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

    private fun publish(data: JSONObject) {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(NOTIFICATION_ID, buildNotification(data))
    }

    private fun buildNotification(data: JSONObject): Notification {
        val arr = data.optJSONArray("trades") ?: JSONArray()
        val ok = data.optBoolean("ok", false)
        val connected = ok && WidgetAppearance.isSnapshotFresh(data)
        val trade = if (arr.length() > 0) Trade.fromJson(arr.optJSONObject(0) ?: JSONObject()) else null
        val compact = RemoteViews(packageName, R.layout.notification_compact)
        val expanded = RemoteViews(packageName, R.layout.notification_trade)
        val connectionColor = if (connected) 0xFF49E3A0.toInt() else 0xFFF05454.toInt()
        compact.setTextColor(R.id.notif_compact_dot, connectionColor)
        expanded.setTextColor(R.id.notif_connection_dot, connectionColor)
        val title: String
        val subtitle: String
        if (!connected) {
            val statusTitle = if (ok) "Datos desactualizados" else "MT5 · Sin conexión"
            val statusMessage = if (ok) {
                "Sin actualización reciente · abre la app para comprobar la conexión"
            } else {
                data.optString("error", "Revisa MT5 y el Bridge")
            }
            title = statusTitle
            subtitle = statusMessage
            compact.setTextViewText(R.id.notif_compact_title, statusTitle)
            compact.setTextViewText(R.id.notif_compact_phase, "OFFLINE")
            compact.setTextColor(R.id.notif_compact_phase, 0xFFFF7894.toInt())
            compact.setTextViewText(R.id.notif_compact_profit, "—")
            compact.setTextColor(R.id.notif_compact_profit, 0xFFB4ADC3.toInt())
            compact.setTextViewText(R.id.notif_compact_subtitle, statusMessage)
            expanded.setTextViewText(R.id.notif_title, statusTitle)
            expanded.setTextViewText(R.id.notif_phase, "OFFLINE")
            expanded.setTextColor(R.id.notif_phase, 0xFFFF7894.toInt())
            expanded.setTextViewText(R.id.notif_subtitle, statusMessage)
            expanded.setTextViewText(R.id.notif_profit, "—")
            expanded.setTextColor(R.id.notif_profit, 0xFFB4ADC3.toInt())
            expanded.setTextViewText(R.id.notif_gap, "Los datos no están actualizados")
            expanded.setViewVisibility(R.id.notif_line, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_sl, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_market, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_entry, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_tp, android.view.View.GONE)
        } else if (trade == null) {
            title = "MT5 · Sin operaciones"
            subtitle = "Cuenta ${data.optString("account", "—")} · en espera"
            compact.setTextViewText(R.id.notif_compact_title, "MT5 · Sin operaciones")
            compact.setTextViewText(R.id.notif_compact_phase, "EN VIVO")
            compact.setTextColor(R.id.notif_compact_phase, 0xFF49E3A0.toInt())
            compact.setTextViewText(R.id.notif_compact_profit, "—")
            compact.setTextColor(R.id.notif_compact_profit, 0xFFB4ADC3.toInt())
            compact.setTextViewText(R.id.notif_compact_subtitle, "En espera de operaciones")
            expanded.setTextViewText(R.id.notif_title, "MT5 · Sin operaciones")
            expanded.setTextViewText(R.id.notif_phase, "EN VIVO")
            expanded.setTextViewText(R.id.notif_subtitle, subtitle)
            expanded.setTextViewText(R.id.notif_profit, "—")
            expanded.setTextColor(R.id.notif_profit, 0xFFB4ADC3.toInt())
            expanded.setTextViewText(R.id.notif_gap, "En espera de una operación")
            expanded.setViewVisibility(R.id.notif_line, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_sl, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_market, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_entry, android.view.View.GONE)
            expanded.setViewVisibility(R.id.notif_tp, android.view.View.GONE)
        } else {
            val more = if (arr.length() > 1) " · +${arr.length() - 1}" else ""
            title = "${trade.symbol} · ${trade.side}$more"
            val distance = if (trade.phase == "cruise") {
                "${"%.1f".format(java.util.Locale.US, trade.gapPips)} pips sobre piso"
            } else {
                "${trade.progress}% del recorrido"
            }
            subtitle = "EN VIVO · ${trade.formatPrice(trade.market)} · $distance"
            val currency = data.optString("currency", "USD")
            val profitText = "${trade.profit.moneyWithCurrency(currency)} ${trade.profitTrendArrow()}"
            compact.setTextViewText(R.id.notif_compact_title, title)
            compact.setTextViewText(R.id.notif_compact_phase, trade.phaseText())
            compact.setTextColor(R.id.notif_compact_phase, 0xFFE9D58E.toInt())
            compact.setTextViewText(
                R.id.notif_compact_profit,
                "${trade.profit.moneyWithCurrency(currency)} ${trade.profitTrendArrow()}",
            )
            compact.setTextColor(
                R.id.notif_compact_profit,
                if (trade.profit >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt(),
            )
            compact.setContentDescription(
                R.id.notif_compact_profit,
                "${trade.profit.moneyWithCurrency(currency)}, ${trade.profitTrendDescription()}",
            )
            compact.setTextViewText(R.id.notif_compact_subtitle, subtitle)
            expanded.setTextViewText(R.id.notif_title, "${trade.symbol} · ${trade.side}$more")
            expanded.setTextViewText(R.id.notif_phase, trade.phaseText())
            expanded.setTextColor(R.id.notif_phase, 0xFFE9D58E.toInt())
            expanded.setTextViewText(R.id.notif_subtitle, "EN VIVO · ${trade.volume} lotes · ${trade.status}")
            expanded.setTextViewText(R.id.notif_profit, profitText)
            expanded.setTextColor(R.id.notif_profit, if (trade.profit >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt())
            expanded.setContentDescription(
                R.id.notif_profit,
                "${trade.profit.moneyWithCurrency(currency)}, ${trade.profitTrendDescription()}",
            )
            expanded.setTextViewText(R.id.notif_gap, distance)
            expanded.setTextViewText(R.id.notif_sl, trade.stopText())
            expanded.setTextColor(
                R.id.notif_sl,
                if (trade.phase == "cruise" || trade.phase == "protected") {
                    0xFF49E3A0.toInt()
                } else {
                    0xFFFF7894.toInt()
                },
            )
            expanded.setTextViewText(R.id.notif_market, "Precio ${trade.formatPrice(trade.market)}")
            expanded.setTextViewText(R.id.notif_entry, if (trade.showEntry) "Entrada ${trade.formatPrice(trade.entry)}" else "")
            expanded.setViewVisibility(R.id.notif_entry, if (trade.showEntry) android.view.View.VISIBLE else android.view.View.INVISIBLE)
            expanded.setTextViewText(R.id.notif_tp, trade.targetText())
            expanded.setViewVisibility(R.id.notif_tp, if (trade.phase == "cruise") android.view.View.INVISIBLE else android.view.View.VISIBLE)
            expanded.setViewVisibility(R.id.notif_line, android.view.View.VISIBLE)
            expanded.setImageViewBitmap(R.id.notif_line, TradeLineRenderer.render(this, trade))
        }
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_compass)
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

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            val channel = NotificationChannel(CHANNEL_ID, "Seguimiento MT5", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Estado de operaciones y línea de precio en vivo"
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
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
        private const val TAG = "OroTradeWidget"
    }
}
