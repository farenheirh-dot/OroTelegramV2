package com.orotradewidget

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.util.TypedValue

object TradeLineRenderer {
    fun renderEntryLabel(
        context: Context,
        trade: Trade,
        label: String,
        color: Int,
    ): Bitmap {
        val density = context.resources.displayMetrics.density
        val width = (320 * density).toInt().coerceAtLeast(320)
        val height = (18 * density).toInt().coerceAtLeast(18)
        val bmp = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bmp)
        val pad = 5 * density
        val entryX = pad + (width - 2 * pad) * trade.entryProgress.coerceIn(0f, 1f)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.color = color
            textAlign = Paint.Align.CENTER
            textSize = TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_SP,
                10f,
                context.resources.displayMetrics,
            )
            typeface = android.graphics.Typeface.create(
                android.graphics.Typeface.DEFAULT,
                android.graphics.Typeface.NORMAL,
            )
        }
        val baseline = height / 2f - (paint.ascent() + paint.descent()) / 2f
        canvas.drawText(label, entryX, baseline, paint)
        return bmp
    }

    fun render(context: Context, trade: Trade, backgroundColor: Int? = null): Bitmap {
        val density = context.resources.displayMetrics.density
        val width = (320 * density).toInt().coerceAtLeast(320)
        val height = (24 * density).toInt().coerceAtLeast(24)
        val bmp = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bmp)
        val p = Paint(Paint.ANTI_ALIAS_FLAG)
        val y = height / 2f
        val pad = 5 * density
        val radius = 4 * density
        val bar = RectF(pad, y - radius, width - pad, y + radius)
        val palette = backgroundColor?.let(WidgetAppearance::palette)
        p.color = palette?.track ?: 0xFF2D423B.toInt()
        canvas.drawRoundRect(bar, radius, radius, p)
        val span = width - 2 * pad
        val color = if (trade.isPending) {
            palette?.accent ?: 0xFFE5BF69.toInt()
        } else if (trade.profit >= 0) {
            palette?.positive ?: 0xFF50DEA0.toInt()
        } else {
            palette?.negative ?: 0xFFF07886.toInt()
        }
        val marketX: Float
        if (trade.isPending) {
            marketX = pad + span * trade.progress.coerceIn(0, 100) / 100f
        } else if (trade.phase == "cruise") {
            val floorX = pad
            marketX = pad + span * trade.progress.coerceIn(0, 100) / 100f
            p.color = color
            canvas.drawRoundRect(RectF(minOf(marketX, floorX), y - radius, maxOf(marketX, floorX), y + radius), radius, radius, p)
            p.color = palette?.positive ?: 0xFF50DEA0.toInt()
            p.strokeWidth = 2 * density
            canvas.drawLine(floorX, y - 9 * density, floorX, y + 9 * density, p)
        } else {
            val stopX = pad
            val targetX = width - pad
            marketX = pad + span * (trade.progress.coerceIn(0, 100) / 100f)
            p.color = color
            canvas.drawRoundRect(
                RectF(minOf(stopX, marketX), y - radius, maxOf(stopX, marketX), y + radius),
                radius,
                radius,
                p,
            )
            p.color = palette?.negative ?: 0xFFF07886.toInt()
            p.strokeWidth = 2 * density
            canvas.drawLine(stopX, y - 9 * density, stopX, y + 9 * density, p)
            p.color = if (trade.phase == "protected") {
                palette?.positive ?: 0xFF50DEA0.toInt()
            } else {
                palette?.accent ?: 0xFFFFD166.toInt()
            }
            canvas.drawLine(targetX, y - 9 * density, targetX, y + 9 * density, p)
            if (trade.showEntry) {
                val entryX = pad + span * trade.entryProgress.coerceIn(0f, 1f)
                p.color = palette?.accent ?: 0xFFE9D58E.toInt()
                p.strokeWidth = 2 * density
                canvas.drawLine(entryX, y - 9 * density, entryX, y + 9 * density, p)
            }
        }
        p.color = if (trade.isPending) {
            palette?.accent ?: 0xFFE5BF69.toInt()
        } else {
            palette?.primary ?: 0xFFEDF4EF.toInt()
        }
        canvas.drawCircle(marketX, y, 6 * density, p)
        p.color = color
        canvas.drawCircle(marketX, y, 3.5f * density, p)
        return bmp
    }
}
