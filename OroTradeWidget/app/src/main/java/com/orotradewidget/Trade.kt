package com.orotradewidget

import org.json.JSONObject

data class Trade(
    val ticket: String,
    val sessionKey: String,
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
    val isPending: Boolean
        get() = status.equals("PENDING", ignoreCase = true)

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
            val isPending = j.optString("status").equals("PENDING", ignoreCase = true)
            val target = when {
                isPending -> entry
                phase == "active" && tp <= 0.0 -> beTrigger
                phase != "cruise" && tp > 0.0 -> tp
                phase == "active" -> beTrigger
                else -> tp
            }
            val e = if (sl > 0 && target > 0 && sl != target) {
                if (side.startsWith("BUY")) (entry - sl) / (target - sl) else (sl - entry) / (sl - target)
            } else 0.5
            val market = j.optDouble("market", 0.0)
            val cruiseFloor = j.optDouble("cruise_floor", if (side.startsWith("BUY")) entry + 9.0 else entry - 9.0)
            val calculatedProgress = when {
                isPending && sl > 0 && entry > 0 && sl != entry -> {
                    val low = minOf(sl, entry)
                    val high = maxOf(sl, entry)
                    (((market - low) / (high - low)) * 100).toInt().coerceIn(0, 100)
                }
                phase == "cruise" -> gap.toInt().coerceIn(0, 100)
                sl > 0 && target > 0 && sl != target -> {
                    val ratio = if (side.startsWith("BUY")) (market - sl) / (target - sl)
                        else (sl - market) / (sl - target)
                    (ratio * 100).toInt().coerceIn(0, 100)
                }
                else -> j.optInt("progress", 50)
            }
            return Trade(
                j.optString("ticket"), j.optString("session_key"), j.optString("symbol"), side, j.optString("status"),
                j.optDouble("volume"), entry, sl, tp, market,
                j.optDouble("profit"), j.optDouble("pips"), calculatedProgress, e.toFloat(),
                j.optInt("digits", 2).coerceIn(0, 8),
                phase, j.optBoolean("show_entry", phase == "active") && !isPending,
                j.optString("sl_label", "SL"), j.optString("tp_label", "TP de señal"), gap, stopPips,
                beTrigger, cruiseFloor, j.optString("profit_trend", "steady"),
            )
        }
    }

    fun formatPrice(value: Double): String = if (value == 0.0) "—" else String.format(java.util.Locale.US, "% .${digits}f", value).trim()
    fun phaseText(): String = when {
        isPending -> "PENDIENTE"
        phase == "protected" -> "BE"
        phase == "cruise" -> "CRUCERO"
        else -> "ACTIVA"
    }
    fun stopText(): String = when {
        isPending -> "✕ ${formatPrice(sl)}"
        phase == "cruise" -> "TP Trailing ${formatPrice(sl)}"
        phase == "protected" -> "BE ${formatPrice(sl)}"
        else -> "SL ${formatPrice(sl)}"
    }
    fun targetText(): String = when {
        isPending -> formatPrice(entry)
        phase == "active" && tp > 0.0 -> "TP ${formatPrice(tp)}"
        phase == "active" -> "BE ${formatPrice(beTrigger)}"
        phase == "protected" -> "TP ${formatPrice(tp)}"
        phase == "cruise" -> ""
        else -> "TP ${formatPrice(tp)}"
    }
    fun marketText(): String = formatPrice(market)

    fun pipsText(): String = if (isPending) {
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
fun Double.volumeText(): String =
    String.format(java.util.Locale.US, "%.2f", this).trimEnd('0').trimEnd('.')

fun Double.moneyWithCurrency(currency: String): String {
    val absolute = String.format(java.util.Locale.US, "%.2f", kotlin.math.abs(this))
    if (kotlin.math.abs(this) < 0.005) {
        return when (currency.uppercase(java.util.Locale.US)) {
            "USD" -> "$0.00"
            "EUR" -> "€0.00"
            "GBP" -> "£0.00"
            "JPY" -> "¥0.00"
            else -> "0.00 $currency"
        }
    }
    val sign = if (this > 0) "+" else "-"
    return when (currency.uppercase(java.util.Locale.US)) {
        "USD" -> "$sign\$$absolute"
        "EUR" -> "$sign€$absolute"
        "GBP" -> "$sign£$absolute"
        "JPY" -> "$sign¥$absolute"
        else -> "$sign$absolute $currency"
    }
}
