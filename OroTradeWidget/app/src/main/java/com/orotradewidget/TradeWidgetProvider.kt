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

class TradeWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        refreshAll(context)
    }

    companion object {
        private const val COMPACT_HEIGHT_DP = 56
        private const val OFFLINE_HEIGHT_DP = 76
        private const val ACTIVE_HEIGHT_DP = 150

        fun refreshAll(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(ComponentName(context, TradeWidgetProvider::class.java))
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
                320,
                cardHeight,
                18f,
            )

            ids.forEach { id ->
                val views = RemoteViews(context.packageName, R.layout.widget_trade)
                views.setImageViewBitmap(R.id.widget_background, background)
                WidgetAppearance.setBackgroundHeight(
                    views,
                    R.id.widget_background,
                    cardHeight,
                )
                views.setTextColor(
                    R.id.widget_connection_dot,
                    if (connected) palette.positive else palette.negative,
                )
                views.setTextColor(R.id.widget_side, palette.primary)
                views.setTextColor(
                    R.id.widget_live,
                    if (connected) palette.positive else palette.negative,
                )
                views.setTextColor(R.id.widget_subtitle, palette.secondary)
                views.setTextColor(R.id.widget_profit, palette.primary)
                views.setTextColor(R.id.widget_pips, palette.secondary)
                views.setTextColor(R.id.widget_sl, palette.negative)
                views.setTextColor(R.id.widget_tp, palette.accent)
                views.setTextColor(R.id.widget_market, palette.secondary)

                if (!connected) {
                    views.setTextViewText(R.id.widget_side, "OroTelegram")
                    views.setTextViewText(R.id.widget_live, "SIN CONEXIÓN")
                    views.setInt(
                        R.id.widget_live,
                        "setBackgroundResource",
                        R.drawable.phase_pill_red,
                    )
                    views.setTextColor(R.id.widget_live, palette.negative)
                    views.setTextViewText(
                        R.id.widget_subtitle,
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
                    views.setTextViewText(R.id.widget_side, "OroTelegram")
                    views.setTextViewText(R.id.widget_live, "EN ESPERA")
                    views.setInt(
                        R.id.widget_live,
                        "setBackgroundResource",
                        R.drawable.phase_pill_green,
                    )
                    views.setTextColor(R.id.widget_live, palette.positive)
                    views.setTextViewText(
                        R.id.widget_subtitle,
                        "Sin operaciones",
                    )
                    setOperationDetailsVisible(views, false)
                } else {
                    setOperationDetailsVisible(views, true)
                    val more = trades.length() - 1
                    views.setTextViewText(
                        R.id.widget_side,
                        trade.symbol + if (more > 0) " · +$more" else "",
                    )
                    views.setTextViewText(R.id.widget_live, trade.phaseText())
                    views.setInt(
                        R.id.widget_live,
                        "setBackgroundResource",
                        WidgetAppearance.phaseBackgroundResource(trade),
                    )
                    views.setTextColor(
                        R.id.widget_live,
                        WidgetAppearance.phaseTextColor(trade, palette),
                    )
                    views.setTextViewText(
                        R.id.widget_subtitle,
                        "${trade.side} · ${trade.volume.volumeText()}",
                    )
                    val currency = root.optString("currency", "USD")
                    val profitText = trade.profit.moneyWithCurrency(currency)
                    val pipsText = trade.pipsText()
                    views.setTextViewText(R.id.widget_profit, profitText)
                    views.setTextColor(
                        R.id.widget_profit,
                        if (trade.profit >= 0) palette.positive else palette.negative,
                    )
                    views.setTextViewText(R.id.widget_pips, pipsText)
                    views.setTextColor(
                        R.id.widget_pips,
                        if (trade.pips >= 0) palette.positive else palette.negative,
                    )
                    views.setContentDescription(
                        R.id.widget_profit,
                        "$profitText, $pipsText",
                    )
                    views.setImageViewBitmap(
                        R.id.widget_entry,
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
                        R.id.widget_entry,
                        if (trade.showEntry) View.VISIBLE else View.GONE,
                    )
                    views.setTextViewText(R.id.widget_sl, trade.stopText())
                    views.setTextColor(
                        R.id.widget_sl,
                        when {
                            trade.isPending || trade.phase == "protected" -> palette.accent
                            trade.phase == "cruise" -> palette.positive
                            else -> palette.negative
                        },
                    )
                    views.setTextViewText(R.id.widget_tp, trade.targetText())
                    views.setTextColor(R.id.widget_tp, when {
                        trade.isPending -> palette.primary
                        trade.phase == "protected" -> palette.positive
                        else -> palette.accent
                    })
                    views.setViewVisibility(
                        R.id.widget_tp,
                        if (trade.phase == "cruise") View.GONE else View.VISIBLE,
                    )
                    views.setTextViewText(R.id.widget_market, trade.marketText())
                    views.setTextColor(
                        R.id.widget_market,
                        if (trade.isPending) palette.accent
                        else if (trade.profit >= 0) palette.positive else palette.negative,
                    )
                    views.setTextViewText(
                        R.id.widget_cruise_gap,
                        "${"%.1f".format(java.util.Locale.US, trade.gapPips)} pips del TP Trailing",
                    )
                    views.setViewVisibility(
                        R.id.widget_cruise_gap,
                        if (trade.phase == "cruise") View.VISIBLE else View.GONE,
                    )
                    views.setImageViewBitmap(
                        R.id.widget_line,
                        TradeLineRenderer.render(context, trade, backgroundColor),
                    )
                    views.setContentDescription(
                        R.id.widget_line,
                        "${trade.stopText()} a la izquierda y ${trade.targetText()} a la derecha",
                    )
                }

                val open = PendingIntent.getActivity(
                    context,
                    0,
                    Intent(context, MainActivity::class.java),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.widget_root, open)
                manager.updateAppWidget(id, views)
            }
        }

        private fun setOperationDetailsVisible(views: RemoteViews, visible: Boolean) {
            val visibility = if (visible) View.VISIBLE else View.GONE
            views.setViewVisibility(R.id.widget_profit_row, visibility)
            views.setViewVisibility(R.id.widget_entry, visibility)
            views.setViewVisibility(R.id.widget_line, visibility)
            views.setViewVisibility(R.id.widget_levels, visibility)
            views.setViewVisibility(R.id.widget_market, visibility)
            if (!visible) views.setViewVisibility(R.id.widget_cruise_gap, View.GONE)
        }
    }
}
