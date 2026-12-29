package com.orotradewidget

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Shader
import android.os.Build
import android.util.TypedValue
import android.util.LruCache
import android.widget.RemoteViews
import org.json.JSONObject

data class WidgetTextPalette(
    val primary: Int,
    val secondary: Int,
    val positive: Int,
    val negative: Int,
    val accent: Int,
    val track: Int,
)

object WidgetAppearance {
    const val BACKGROUND_KEY = "widget_background_color"
    const val BACKGROUND_TRANSPARENCY_KEY = "widget_background_transparency"
    private const val DEFAULT_BACKGROUND = 0xFF101817.toInt()
    private val backgroundCache = LruCache<String, Bitmap>(4)

    fun baseBackgroundColor(context: Context): Int =
        context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE)
            .getInt(BACKGROUND_KEY, DEFAULT_BACKGROUND)

    fun backgroundTransparency(context: Context): Int =
        context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE)
            .getInt(BACKGROUND_TRANSPARENCY_KEY, 10)
            .coerceIn(0, 90)

    fun backgroundColor(context: Context): Int {
        val base = baseBackgroundColor(context)
        val alpha = (255 * (100 - backgroundTransparency(context)) / 100f).toInt()
        return Color.argb(alpha, Color.red(base), Color.green(base), Color.blue(base))
    }

    fun setBackgroundHeight(views: RemoteViews, viewId: Int, heightDp: Int) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            views.setViewLayoutHeight(
                viewId,
                heightDp.toFloat(),
                TypedValue.COMPLEX_UNIT_DIP,
            )
        }
    }

    fun isSnapshotFresh(snapshot: JSONObject, now: Long = System.currentTimeMillis()): Boolean {
        val receivedAt = snapshot.optLong("received_at_ms", 0L)
        return receivedAt > 0L && now >= receivedAt && now - receivedAt <= 15_000L
    }

    fun palette(background: Int): WidgetTextPalette {
        val primary = if (contrastRatio(Color.BLACK, background) >= contrastRatio(Color.WHITE, background)) {
            Color.BLACK
        } else {
            Color.WHITE
        }
        val secondary = readableMutedColor(background, primary)
        return WidgetTextPalette(
            primary = primary,
            secondary = secondary,
            positive = bestContrast(background, Color.rgb(80, 222, 160), Color.rgb(0, 105, 57)),
            negative = bestContrast(background, Color.rgb(240, 120, 134), Color.rgb(166, 25, 55)),
            accent = bestContrast(background, Color.rgb(229, 191, 105), Color.rgb(111, 75, 0)),
            track = bestContrast(background, Color.rgb(45, 66, 59), Color.rgb(200, 213, 207)),
        )
    }

    fun backgroundBitmap(
        context: Context,
        color: Int,
        widthDp: Int,
        heightDp: Int,
        cornerRadiusDp: Float,
    ): Bitmap {
        val density = context.resources.displayMetrics.density
        val cacheKey = "$color:$widthDp:$heightDp:$cornerRadiusDp:$density"
        backgroundCache.get(cacheKey)?.let { return it }
        val width = (widthDp * density).toInt().coerceAtLeast(1)
        val height = (heightDp * density).toInt().coerceAtLeast(1)
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        bitmap.density = context.resources.displayMetrics.densityDpi
        val canvas = Canvas(bitmap)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        val bounds = RectF(
            density,
            density,
            width - density,
            height - density,
        )
        val radius = cornerRadiusDp * density
        val base = Color.rgb(Color.red(color), Color.green(color), Color.blue(color))
        val green = blend(base, Color.rgb(80, 222, 160), 0.075f)
        val gold = blend(base, Color.rgb(229, 191, 105), 0.045f)
        paint.shader = LinearGradient(
            0f,
            0f,
            width.toFloat(),
            height.toFloat(),
            intArrayOf(
                Color.argb(Color.alpha(color), Color.red(green), Color.green(green), Color.blue(green)),
                color,
                Color.argb(Color.alpha(color), Color.red(gold), Color.green(gold), Color.blue(gold)),
            ),
            null,
            Shader.TileMode.CLAMP,
        )
        canvas.drawRoundRect(bounds, radius, radius, paint)
        paint.shader = null
        paint.style = Paint.Style.STROKE
        paint.strokeWidth = density
        val track = palette(color).track
        paint.color = Color.argb(
            Color.alpha(color),
            Color.red(track),
            Color.green(track),
            Color.blue(track),
        )
        canvas.drawRoundRect(bounds, radius, radius, paint)
        backgroundCache.put(cacheKey, bitmap)
        return bitmap
    }

    private fun readableMutedColor(background: Int, foreground: Int): Int {
        var amount = 0.55f
        var result = blend(background, foreground, amount)
        while (contrastRatio(result, background) < 4.5 && amount < 1f) {
            amount = (amount + 0.05f).coerceAtMost(1f)
            result = blend(background, foreground, amount)
        }
        return result
    }

    private fun bestContrast(background: Int, light: Int, dark: Int): Int =
        if (contrastRatio(light, background) >= contrastRatio(dark, background)) light else dark

    private fun blend(background: Int, foreground: Int, amount: Float): Int {
        fun channel(backgroundChannel: Int, foregroundChannel: Int): Int =
            (backgroundChannel + (foregroundChannel - backgroundChannel) * amount).toInt()

        return Color.rgb(
            channel(Color.red(background), Color.red(foreground)),
            channel(Color.green(background), Color.green(foreground)),
            channel(Color.blue(background), Color.blue(foreground)),
        )
    }

    fun phaseBackgroundResource(trade: Trade): Int = when {
        trade.isPending || trade.phase == "protected" -> R.drawable.phase_pill_gold
        trade.profit < 0 -> R.drawable.phase_pill_red
        else -> R.drawable.phase_pill_green
    }

    fun phaseTextColor(trade: Trade, palette: WidgetTextPalette): Int = when {
        trade.isPending || trade.phase == "protected" -> palette.accent
        trade.profit < 0 -> palette.negative
        else -> palette.positive
    }

    private fun contrastRatio(first: Int, second: Int): Double {
        val firstLuminance = luminance(first)
        val secondLuminance = luminance(second)
        return (maxOf(firstLuminance, secondLuminance) + 0.05) /
            (minOf(firstLuminance, secondLuminance) + 0.05)
    }

    private fun luminance(color: Int): Double {
        fun linear(channel: Int): Double {
            val value = channel / 255.0
            return if (value <= 0.04045) value / 12.92 else Math.pow((value + 0.055) / 1.055, 2.4)
        }

        return 0.2126 * linear(Color.red(color)) +
            0.7152 * linear(Color.green(color)) +
            0.0722 * linear(Color.blue(color))
    }
}
