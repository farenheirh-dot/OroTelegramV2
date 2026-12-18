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
                val data = fetchSnapshot()
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(SNAPSHOT, data.toString()).apply()
                handler.post {
                    publish(data)
                    TradeWidgetProvider.refreshAll(this@MonitorService)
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

    private fun publish(data: JSONObject) {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(NOTIFICATION_ID, buildNotification(data))
    }

    private fun buildNotification(data: JSONObject): Notification {
        val arr = data.optJSONArray("trades") ?: JSONArray()
        val ok = data.optBoolean("ok", false)
        val trade = if (arr.length() > 0) Trade.fromJson(arr.optJSONObject(0) ?: JSONObject()) else null
        val expanded = RemoteViews(packageName, R.layout.notification_trade)
        expanded.setTextColor(R.id.notif_connection_dot, if (ok) 0xFF49E3A0.toInt() else 0xFFF05454.toInt())
        expanded.setViewVisibility(R.id.notif_entry, android.view.View.VISIBLE)
        expanded.setViewVisibility(R.id.notif_tp, android.view.View.VISIBLE)
        val title: String
        val subtitle: String
        if (!ok) {
            title = "MT5 · Sin conexión"
            subtitle = data.optString("error", "Revisa MT5 y el Bridge")
            expanded.setTextViewText(R.id.notif_profit, "—")
        } else if (trade == null) {
            title = "MT5 · Sin operaciones"
            subtitle = "Cuenta ${data.optString("account", "—")} · en espera"
            expanded.setTextViewText(R.id.notif_profit, "—")
        } else {
            title = "MT5 · ${trade.side} · ${trade.symbol}" + if (arr.length() > 1) " · +${arr.length() - 1}" else ""
            subtitle = "${trade.phaseText()} · ${trade.status} · ${trade.formatPrice(trade.market)} · ${trade.volume} lotes"
            expanded.setTextViewText(R.id.notif_profit, "${trade.profit.moneyText()} ${data.optString("currency", "USD")}")
            expanded.setTextColor(R.id.notif_profit, if (trade.profit >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt())
            expanded.setTextViewText(R.id.notif_sl, trade.stopText())
            expanded.setTextViewText(R.id.notif_entry, if (trade.showEntry) "Entrada ${trade.formatPrice(trade.entry)}" else "")
            expanded.setViewVisibility(R.id.notif_entry, if (trade.showEntry) android.view.View.VISIBLE else android.view.View.INVISIBLE)
            expanded.setTextViewText(R.id.notif_tp, trade.targetText())
            expanded.setViewVisibility(R.id.notif_tp, if (trade.phase == "cruise") android.view.View.INVISIBLE else android.view.View.VISIBLE)
            expanded.setImageViewBitmap(R.id.notif_line, TradeLineRenderer.render(this, trade))
        }
        expanded.setTextViewText(R.id.notif_title, title)
        expanded.setTextViewText(R.id.notif_subtitle, subtitle)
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
            .setCustomContentView(expanded)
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
