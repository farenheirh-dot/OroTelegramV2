package com.orotradewidget

import org.json.JSONObject

data class Trade(
    val ticket: String,
    val symbol: String,
    val side: String,
    val status: String,
    val volume: Double,
    val entry: Double,
    val sl: Double,
    val tp: Double,
    val market: Double,
    val profit: Double,
    val pips: Double,
    val progress: Int,
    val entryProgress: Float,
    val digits: Int,
    val phase: String,
    val showEntry: Boolean,
    val slLabel: String,
    val tpLabel: String,
    val gapPips: Double,
    val stopPips: Double,
    val beTrigger: Double,
    val cruiseFloor: Double,
    val profitTrend: String,
) {
    companion object {
        fun fromJson(j: JSONObject): Trade {
            val side = j.optString("side", "BUY")
            val entry = j.optDouble("entry", 0.0)
            val sl = j.optDouble("sl", 0.0)
            val tp = j.optDouble("tp", 0.0)
            val phase = j.optString("phase", "active")
            val beTrigger = j.optDouble(
                "be_trigger",
                entry + (if (side.startsWith("BUY")) 4.5 else -4.5),
            )
            val gap = j.optDouble("gap_pips", 0.0)
            val stopPips = j.optDouble("stop_pips", 0.0)
            val target = if (phase == "active") beTrigger else tp
            val e = if (sl > 0 && target > 0 && sl != target) {
                if (side.startsWith("BUY")) (entry - sl) / (target - sl) else (sl - entry) / (sl - target)
            } else 0.5
            val market = j.optDouble("market", 0.0)
            val cruiseFloor = j.optDouble("cruise_floor", if (side.startsWith("BUY")) entry + 9.0 else entry - 9.0)
            val calculatedProgress = when (phase) {
                "cruise" -> (gap / 100.0 * 100).toInt().coerceIn(0, 100)
                else -> if (sl > 0 && target > 0 && sl != target) {
                    val ratio = if (side.startsWith("BUY")) (market - sl) / (target - sl)
                        else (sl - market) / (sl - target)
                    (ratio * 100).toInt().coerceIn(0, 100)
                } else j.optInt("progress", 50)
            }
            return Trade(
                j.optString("ticket"), j.optString("symbol"), side, j.optString("status"),
                j.optDouble("volume"), entry, sl, tp, market,
                j.optDouble("profit"), j.optDouble("pips"), calculatedProgress, e.toFloat(),
                j.optInt("digits", 2).coerceIn(0, 8),
                phase, j.optBoolean("show_entry", phase == "active"),
                j.optString("sl_label", "SL"), j.optString("tp_label", "TP de señal"), gap, stopPips,
                beTrigger, cruiseFloor, j.optString("profit_trend", "steady"),
            )
        }
    }

    fun formatPrice(value: Double): String = if (value == 0.0) "—" else String.format(java.util.Locale.US, "% .${digits}f", value).trim()
    fun phaseText(): String = when {
        status.equals("PENDING", ignoreCase = true) -> "PENDIENTE"
        phase == "protected" -> "BE PROTEGIDO"
        phase == "cruise" -> "CRUCERO"
        else -> "ACTIVA"
    }
    fun stopText(): String = when (phase) {
        "cruise" -> "Piso dinámico ${formatPrice(sl)} (+${stopPips.toInt()} pips)"
        "protected" -> "BE ${formatPrice(sl)} (+${stopPips.toInt()} pips)"
        else -> "SL ${formatPrice(sl)}"
    }
    fun targetText(): String = when (phase) {
        "active" -> "BE +45 ${formatPrice(beTrigger)}"
        "protected" -> "TP señal ${formatPrice(tp)}"
        "cruise" -> ""
        else -> "TP ${formatPrice(tp)}"
    }
    fun marketText(): String = if (phase == "cruise") {
        "Precio ${formatPrice(market)} · ${"%.1f".format(java.util.Locale.US, gapPips)} pips del piso"
    } else "Precio ${formatPrice(market)} · ${progress}% del recorrido"

    fun pipsText(): String = if (status.equals("PENDING", ignoreCase = true)) {
        "— pips"
    } else {
        String.format(java.util.Locale.US, "%+.1f pips", pips)
    }

    fun entryText(): String = "Entrada ${formatPrice(entry)}"

    fun profitTrendArrow(): String = when (profitTrend) {
        "up" -> "↑"
        "down" -> "↓"
        else -> "→"
    }

    fun profitTrendDescription(): String = when (profitTrend) {
        "up" -> "P/L subiendo"
        "down" -> "P/L bajando"
        else -> "P/L estable"
    }
}

fun Double.priceText(): String = if (this == 0.0) "—" else String.format(java.util.Locale.US, "%.2f", this)
fun Double.moneyText(): String = String.format(java.util.Locale.US, "%+.2f", this)
fun Double.moneyWithCurrency(currency: String): String {
    val amount = moneyText()
    return when (currency.uppercase(java.util.Locale.US)) {
        "USD" -> "\$$amount"
        "EUR" -> "€$amount"
        "GBP" -> "£$amount"
        "JPY" -> "¥$amount"
        else -> "$amount $currency"
    }
}
