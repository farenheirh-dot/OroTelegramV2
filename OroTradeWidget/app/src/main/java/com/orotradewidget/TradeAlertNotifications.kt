package com.orotradewidget

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.net.Uri
import android.os.Build
import org.json.JSONObject
import java.util.Locale

enum class TradeAlertType(
    val channelId: String,
    val channelName: String,
    val description: String,
    val title: String,
    val soundResource: Int,
) {
    OPEN(
        "trade_open",
        "Apertura de operación",
        "Avisos sonoros al abrir una operación",
        "Operación abierta",
        R.raw.trade_open,
    ),
    REENTRY(
        "trade_reentry",
        "Reentrada",
        "Avisos sonoros al ejecutar una reentrada",
        "Reentrada abierta",
        R.raw.trade_reentry,
    ),
    CLOSE(
        "trade_close",
        "Cierre de operación",
        "Avisos sonoros al cerrar una operación",
        "Operación cerrada",
        R.raw.trade_close,
    ),
}

object TradeAlertNotifications {
    fun ensureChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return

        val manager = context.getSystemService(NotificationManager::class.java)
        val audioAttributes = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        TradeAlertType.values().forEach { type ->
            val sound = Uri.parse("android.resource://${context.packageName}/${type.soundResource}")
            val channel = NotificationChannel(
                type.channelId,
                type.channelName,
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply {
                description = type.description
                setSound(sound, audioAttributes)
            }
            manager.createNotificationChannel(channel)
        }
    }

    fun post(
        context: Context,
        type: TradeAlertType,
        trade: JSONObject,
        notificationId: Int,
    ) {
        val symbol = trade.optString("symbol").ifBlank { "XAUUSD" }
        val side = trade.optString("side")
        val volume = trade.optDouble("volume", 0.0)
        val volumeText = if (volume > 0.0) {
            String.format(Locale.US, "%.2f lotes", volume)
        } else {
            ""
        }
        val details = listOf(symbol, side, volumeText)
            .filter(String::isNotBlank)
            .joinToString(" · ")
        val open = PendingIntent.getActivity(
            context,
            notificationId,
            Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = Notification.Builder(context, type.channelId)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(type.title)
            .setContentText(details)
            .setContentIntent(open)
            .setCategory(Notification.CATEGORY_EVENT)
            .setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .build()

        context.getSystemService(NotificationManager::class.java)
            .notify(notificationId, notification)
    }
}
