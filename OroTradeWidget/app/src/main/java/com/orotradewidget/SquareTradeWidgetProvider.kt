package com.orotradewidget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.view.View
import android.widget.RemoteViews
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

class SquareTradeWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        refreshAll(context)
    }

    companion object {
        fun refreshAll(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(
                ComponentName(context, SquareTradeWidgetProvider::class.java),
            )
            if (ids.isEmpty()) return

            val backgroundColor = WidgetAppearance.backgroundColor(context)
            val palette = WidgetAppearance.palette(backgroundColor)
            val background = WidgetAppearance.backgroundBitmap(
                context,
                backgroundColor,
                220,
                220,
                22f,
            )
            val raw = context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE)
                .getString(MonitorService.SNAPSHOT, "")
            val root = try {
                JSONObject(raw ?: "")
            } catch (_: Exception) {
                JSONObject()
            }
            val trades = root.optJSONArray("trades") ?: JSONArray()
            val connected = root.optBoolean("ok", false) && WidgetAppearance.isSnapshotFresh(root)

            ids.forEach { id ->
                val views = RemoteViews(context.packageName, R.layout.widget_trade_square)
                views.setImageViewBitmap(R.id.widget_square_background, background)
                views.setTextColor(
                    R.id.widget_square_dot,
                    if (connected) palette.positive else palette.negative,
                )
                views.setTextColor(R.id.widget_square_symbol, palette.primary)
                views.setTextColor(R.id.widget_square_more, palette.secondary)
                views.setTextColor(R.id.widget_square_phase, palette.accent)
                views.setTextColor(R.id.widget_square_gap, palette.secondary)
                views.setTextColor(R.id.widget_square_market_label, palette.secondary)
                views.setTextColor(R.id.widget_square_market, palette.primary)
                views.setTextColor(R.id.widget_square_floor_label, palette.accent)
                views.setTextColor(R.id.widget_square_floor, palette.primary)

                if (!connected) {
                    views.setTextViewText(R.id.widget_square_symbol, "MT5")
                    views.setTextViewText(R.id.widget_square_phase, "SIN CONEXIÓN")
                    views.setTextViewText(R.id.widget_square_profit, "—")
                    views.setTextColor(R.id.widget_square_profit, palette.secondary)
                    views.setTextViewText(
                        R.id.widget_square_gap,
                        root.optString(
                            "error",
                            if (root.optBoolean("ok", false)) "Datos desactualizados · abre la app"
                            else "Revisa la conexión con el PC",
                        ),
                    )
                    views.setTextViewText(R.id.widget_square_market_label, "PRECIO")
                    views.setTextViewText(R.id.widget_square_market, "—")
                    views.setTextViewText(R.id.widget_square_floor_label, "PISO SL")
                    views.setTextViewText(R.id.widget_square_floor, "—")
                    views.setViewVisibility(R.id.widget_square_line, View.GONE)
                } else if (trades.length() == 0) {
                    views.setTextViewText(R.id.widget_square_symbol, "MT5")
                    views.setTextViewText(R.id.widget_square_phase, "EN VIVO · SIN OPERACIONES")
                    views.setTextViewText(R.id.widget_square_profit, "—")
                    views.setTextColor(R.id.widget_square_profit, palette.secondary)
                    views.setTextViewText(R.id.widget_square_gap, "En espera de una operación")
                    views.setTextViewText(R.id.widget_square_market_label, "CUENTA")
                    views.setTextViewText(
                        R.id.widget_square_market,
                        root.optString("account", "—"),
                    )
                    views.setTextViewText(R.id.widget_square_floor_label, "ESTADO")
                    views.setTextViewText(R.id.widget_square_floor, "En vivo")
                    views.setViewVisibility(R.id.widget_square_line, View.GONE)
                } else {
                    val trade = Trade.fromJson(trades.getJSONObject(0))
                    val more = trades.length() - 1
                    views.setTextViewText(R.id.widget_square_symbol, trade.symbol)
                    views.setTextViewText(
                        R.id.widget_square_more,
                        if (more > 0) "+$more" else "",
                    )
                    views.setTextViewText(
                        R.id.widget_square_phase,
                        "${trade.side} · ${trade.phaseText()}",
                    )
                    views.setTextColor(
                        R.id.widget_square_profit,
                        if (trade.profit >= 0) palette.positive else palette.negative,
                    )
                    views.setTextViewText(
                        R.id.widget_square_profit,
                        "${trade.profit.moneyWithCurrency(root.optString("currency", "USD"))} ${trade.profitTrendArrow()}",
                    )
                    views.setContentDescription(
                        R.id.widget_square_profit,
                        "${trade.profit.moneyWithCurrency(root.optString("currency", "USD"))}, ${trade.profitTrendDescription()}",
                    )
                    val gap = when {
                        trade.status.equals("PENDING", ignoreCase = true) ->
                            "TP de señal ${trade.formatPrice(trade.tp)}"
                        trade.phase == "cruise" -> String.format(
                            Locale.US,
                            "%.1f pips sobre el piso",
                            trade.gapPips,
                        )
                        trade.phase == "protected" ->
                            "TP señal ${trade.formatPrice(trade.tp)}"
                        else ->
                            "BE +45 ${trade.formatPrice(trade.beTrigger)}"
                    }
                    views.setTextViewText(R.id.widget_square_gap, gap)
                    views.setTextViewText(
                        R.id.widget_square_market_label,
                        "PRECIO",
                    )
                    views.setTextViewText(
                        R.id.widget_square_market,
                        trade.formatPrice(trade.market),
                    )
                    views.setTextViewText(
                        R.id.widget_square_floor_label,
                        if (trade.phase == "cruise" || trade.phase == "protected") {
                            "PISO SL +${trade.stopPips.toInt()}p"
                        } else {
                            "STOP LOSS"
                        },
                    )
                    views.setTextViewText(
                        R.id.widget_square_floor,
                        trade.formatPrice(trade.sl),
                    )
                    views.setViewVisibility(R.id.widget_square_line, View.VISIBLE)
                    views.setImageViewBitmap(
                        R.id.widget_square_line,
                        TradeLineRenderer.render(context, trade, backgroundColor),
                    )
                }

                val open = PendingIntent.getActivity(
                    context,
                    0,
                    Intent(context, MainActivity::class.java),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.widget_square_root, open)
                manager.updateAppWidget(id, views)
            }
        }
    }
}
