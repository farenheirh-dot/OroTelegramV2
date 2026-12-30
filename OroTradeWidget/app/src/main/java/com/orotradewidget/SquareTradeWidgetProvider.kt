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

class SquareTradeWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        refreshAll(context)
    }

    companion object {
        private const val COMPACT_HEIGHT_DP = 62
        private const val OFFLINE_HEIGHT_DP = 76
        private const val ACTIVE_HEIGHT_DP = 214

        fun refreshAll(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(
                ComponentName(context, SquareTradeWidgetProvider::class.java),
            )
            if (ids.isEmpty()) return

            val backgroundColor = WidgetAppearance.backgroundColor(context)
            val palette = WidgetAppearance.palette(backgroundColor)
            val raw = context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE)
                .getString(MonitorService.SNAPSHOT, "")
            val root = try {
                JSONObject(raw ?: "")
            } catch (_: Exception) {
                JSONObject()
            }
            val trades = root.optJSONArray("trades") ?: JSONArray()
            val connected = root.optBoolean("ok", false) &&
                WidgetAppearance.isSnapshotFresh(root)
            val trade = if (connected && trades.length() > 0) {
                Trade.fromJson(trades.getJSONObject(0))
            } else {
                null
            }
            val cardHeight = when {
                !connected -> OFFLINE_HEIGHT_DP
                trade == null -> COMPACT_HEIGHT_DP
                else -> ACTIVE_HEIGHT_DP
            }
            val background = WidgetAppearance.backgroundBitmap(
                context,
                backgroundColor,
                220,
                cardHeight,
                22f,
            )

            ids.forEach { id ->
                val views = RemoteViews(context.packageName, R.layout.widget_trade_square)
                views.setImageViewBitmap(R.id.widget_square_background, background)
                WidgetAppearance.setBackgroundHeight(
                    views,
                    R.id.widget_square_background,
                    cardHeight,
                )
                views.setTextColor(
                    R.id.widget_square_dot,
                    if (connected) palette.positive else palette.negative,
                )
                views.setTextColor(R.id.widget_square_symbol, palette.primary)
                views.setTextColor(R.id.widget_square_more, palette.secondary)
                views.setTextColor(
                    R.id.widget_square_live,
                    if (connected) palette.positive else palette.negative,
                )
                views.setTextColor(R.id.widget_square_phase, palette.secondary)
                views.setTextColor(R.id.widget_square_profit, palette.primary)
                views.setTextColor(R.id.widget_square_pips, palette.secondary)
                views.setTextColor(R.id.widget_square_stop, palette.negative)
                views.setTextColor(R.id.widget_square_target, palette.accent)
                views.setTextColor(R.id.widget_square_market, palette.secondary)

                if (!connected) {
                    views.setTextViewText(R.id.widget_square_symbol, "OroTelegram")
                    views.setTextViewText(R.id.widget_square_more, "")
                    views.setTextViewText(R.id.widget_square_live, "SIN CONEXIÓN")
                    views.setTextColor(R.id.widget_square_live, palette.negative)
                    views.setTextViewText(
                        R.id.widget_square_phase,
                        root.optString(
                            "error",
                            if (root.optBoolean("ok", false)) {
                                "Datos desactualizados"
                            } else {
                                "Revisa la conexión con el PC"
                            },
                        ),
                    )
                    setOperationDetailsVisible(views, false)
                } else if (trade == null) {
                    views.setTextViewText(R.id.widget_square_symbol, "OroTelegram")
                    views.setTextViewText(R.id.widget_square_more, "")
                    views.setTextViewText(R.id.widget_square_live, "EN ESPERA")
                    views.setTextColor(R.id.widget_square_live, palette.positive)
                    views.setTextViewText(
                        R.id.widget_square_phase,
                        "Sin operaciones",
                    )
                    setOperationDetailsVisible(views, false)
                } else {
                    val more = trades.length() - 1
                    val currency = root.optString("currency", "USD")
                    val profitText = trade.profit.moneyWithCurrency(currency)
                    val pipsText = trade.pipsText()
                    views.setTextViewText(
                        R.id.widget_square_symbol,
                        trade.symbol,
                    )
                    views.setTextViewText(
                        R.id.widget_square_more,
                        if (more > 0) "+$more" else "",
                    )
                    views.setTextViewText(R.id.widget_square_live, "EN VIVO")
                    views.setTextViewText(
                        R.id.widget_square_phase,
                        trade.phaseText(),
                    )
                    views.setTextColor(
                        R.id.widget_square_phase,
                        WidgetAppearance.phaseTextColor(trade, palette),
                    )
                    views.setTextViewText(R.id.widget_square_profit, profitText)
                    views.setTextColor(
                        R.id.widget_square_profit,
                        if (trade.profit >= 0) palette.positive else palette.negative,
                    )
                    views.setTextViewText(R.id.widget_square_pips, pipsText)
                    views.setTextColor(
                        R.id.widget_square_pips,
                        if (trade.pips >= 0) palette.positive else palette.negative,
                    )
                    views.setContentDescription(
                        R.id.widget_square_profit,
                        "$profitText, $pipsText",
                    )
                    views.setImageViewBitmap(
                        R.id.widget_square_entry,
                        if (trade.showEntry) {
                            TradeLineRenderer.renderEntryLabel(
                                context,
                                trade,
                                trade.formatPrice(trade.entry),
                                palette.accent,
                            )
                        } else {
                            null
                        },
                    )
                    views.setViewVisibility(
                        R.id.widget_square_entry,
                        if (trade.showEntry) View.VISIBLE else View.GONE,
                    )
                    views.setTextViewText(
                        R.id.widget_square_stop,
                        trade.stopText(),
                    )
                    views.setTextColor(
                        R.id.widget_square_stop,
                        when {
                            trade.isPending || trade.phase == "protected" -> palette.accent
                            trade.phase == "cruise" -> palette.positive
                            else -> palette.negative
                        },
                    )
                    views.setTextViewText(
                        R.id.widget_square_target,
                        trade.targetText(),
                    )
                    views.setTextColor(R.id.widget_square_target, when {
                        trade.isPending -> palette.primary
                        trade.phase == "protected" -> palette.positive
                        else -> palette.accent
                    })
                    views.setTextViewText(
                        R.id.widget_square_market,
                        trade.marketText(),
                    )
                    views.setTextColor(
                        R.id.widget_square_market,
                        if (trade.isPending) palette.accent
                        else if (trade.profit >= 0) palette.positive else palette.negative,
                    )
                    views.setTextViewText(
                        R.id.widget_square_cruise_gap,
                        "${"%.1f".format(java.util.Locale.US, trade.gapPips)} pips del trailing",
                    )
                    views.setViewVisibility(
                        R.id.widget_square_cruise_gap,
                        if (trade.phase == "cruise") View.VISIBLE else View.GONE,
                    )
                    views.setImageViewBitmap(
                        R.id.widget_square_line,
                        TradeLineRenderer.render(context, trade, backgroundColor),
                    )
                    views.setContentDescription(
                        R.id.widget_square_line,
                        "${trade.stopText()} a la izquierda y ${trade.targetText()} a la derecha",
                    )
                    setOperationDetailsVisible(views, true)
                    views.setViewVisibility(
                        R.id.widget_square_entry,
                        if (trade.showEntry) View.VISIBLE else View.GONE,
                    )
                    views.setViewVisibility(
                        R.id.widget_square_target,
                        if (trade.phase == "cruise") View.GONE else View.VISIBLE,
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

        private fun setOperationDetailsVisible(views: RemoteViews, visible: Boolean) {
            val visibility = if (visible) View.VISIBLE else View.GONE
            views.setViewVisibility(R.id.widget_square_profit_row, visibility)
            views.setViewVisibility(R.id.widget_square_profit, visibility)
            views.setViewVisibility(R.id.widget_square_entry, visibility)
            views.setViewVisibility(R.id.widget_square_line, visibility)
            views.setViewVisibility(R.id.widget_square_levels, visibility)
            views.setViewVisibility(R.id.widget_square_market, visibility)
            if (!visible) views.setViewVisibility(R.id.widget_square_cruise_gap, View.GONE)
        }
    }
}
