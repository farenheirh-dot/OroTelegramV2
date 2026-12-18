package com.orotradewidget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews
import org.json.JSONArray
import org.json.JSONObject

class TradeWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        refreshAll(context)
    }

    companion object {
        fun refreshAll(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(ComponentName(context, TradeWidgetProvider::class.java))
            if (ids.isEmpty()) return
            val backgroundColor = WidgetAppearance.backgroundColor(context)
            val palette = WidgetAppearance.palette(backgroundColor)
            val background = WidgetAppearance.backgroundBitmap(context, backgroundColor, 320, 140, 18f)
            ids.forEach { id ->
                val views = RemoteViews(context.packageName, R.layout.widget_trade)
                views.setImageViewBitmap(R.id.widget_background, background)
                val data = context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE).getString(MonitorService.SNAPSHOT, "")
                val root = try { JSONObject(data ?: "") } catch (_: Exception) { JSONObject() }
                val arr = root.optJSONArray("trades") ?: JSONArray()
                val connected = root.optBoolean("ok", false) && WidgetAppearance.isSnapshotFresh(root)
                views.setTextColor(R.id.widget_connection_dot, if (connected) palette.positive else palette.negative)
                views.setTextColor(R.id.widget_side, palette.primary)
                views.setTextColor(R.id.widget_subtitle, palette.secondary)
                views.setTextColor(R.id.widget_sl, palette.accent)
                views.setTextColor(R.id.widget_entry, palette.accent)
                views.setTextColor(R.id.widget_tp, palette.positive)
                views.setTextColor(R.id.widget_market, palette.secondary)
                views.setViewVisibility(R.id.widget_entry, android.view.View.VISIBLE)
                views.setViewVisibility(R.id.widget_tp, android.view.View.VISIBLE)
                if (!connected) {
                    views.setTextViewText(R.id.widget_side, "MT5 · SIN CONEXIÓN")
                    views.setTextViewText(
                        R.id.widget_subtitle,
                        root.optString(
                            "error",
                            if (root.optBoolean("ok", false)) "Datos desactualizados · abre la app"
                            else "Abre la app para conectar el puente",
                        ),
                    )
                    views.setTextViewText(R.id.widget_profit, "—")
                    views.setTextColor(R.id.widget_profit, palette.secondary)
                    views.setTextViewText(R.id.widget_sl, "SL —")
                    views.setTextViewText(R.id.widget_entry, "Entrada —")
                    views.setTextViewText(R.id.widget_tp, "TP —")
                    views.setTextViewText(R.id.widget_market, "Sin cotización")
                } else if (arr.length() == 0) {
                    views.setTextViewText(R.id.widget_side, "MT5 · SIN OPERACIONES")
                    views.setTextViewText(R.id.widget_subtitle, "Cuenta ${root.optString("account", "—")} · todo despejado")
                    views.setTextViewText(R.id.widget_profit, "—")
                    views.setTextColor(R.id.widget_profit, palette.secondary)
                    views.setTextViewText(R.id.widget_sl, "SL —")
                    views.setTextViewText(R.id.widget_entry, "Entrada —")
                    views.setTextViewText(R.id.widget_tp, "TP —")
                    views.setTextViewText(R.id.widget_market, "En espera de operaciones")
                    views.setImageViewBitmap(R.id.widget_line, null)
                } else {
                    val t = Trade.fromJson(arr.getJSONObject(0))
                    val more = arr.length() - 1
                    views.setTextViewText(R.id.widget_side, "MT5 · ${t.side} · ${t.symbol}" + if (more > 0) " · +$more" else "")
                    views.setTextViewText(R.id.widget_subtitle, "${t.phaseText()} · ${t.volume} lotes · ${t.status}")
                    val currency = root.optString("currency", "USD")
                    views.setTextViewText(
                        R.id.widget_profit,
                        "${t.profit.moneyWithCurrency(currency)} ${t.profitTrendArrow()}",
                    )
                    views.setTextColor(R.id.widget_profit, if (t.profit >= 0) palette.positive else palette.negative)
                    views.setContentDescription(
                        R.id.widget_profit,
                        "${t.profit.moneyWithCurrency(currency)}, ${t.profitTrendDescription()}",
                    )
                    views.setTextViewText(R.id.widget_sl, t.stopText())
                    views.setTextColor(R.id.widget_sl, if (t.phase == "cruise" || t.phase == "protected") palette.positive else palette.negative)
                    views.setTextViewText(R.id.widget_entry, if (t.showEntry) "Entrada ${t.formatPrice(t.entry)}" else "")
                    views.setViewVisibility(R.id.widget_entry, if (t.showEntry) android.view.View.VISIBLE else android.view.View.INVISIBLE)
                    views.setTextViewText(R.id.widget_tp, t.targetText())
                    views.setViewVisibility(R.id.widget_tp, if (t.phase == "cruise") android.view.View.INVISIBLE else android.view.View.VISIBLE)
                    views.setTextViewText(R.id.widget_market, t.marketText())
                    views.setImageViewBitmap(R.id.widget_line, TradeLineRenderer.render(context, t, backgroundColor))
                }
                val open = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
                views.setOnClickPendingIntent(R.id.widget_root, open)
                manager.updateAppWidget(id, views)
            }
        }
    }
}
