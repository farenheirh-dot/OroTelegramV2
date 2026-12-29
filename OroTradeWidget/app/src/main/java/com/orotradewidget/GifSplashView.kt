@file:Suppress("DEPRECATION")

package com.orotradewidget

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Movie
import android.graphics.Paint
import android.os.SystemClock
import android.view.View
import kotlin.math.min

internal class GifSplashView(
    context: Context,
    private val onFinished: () -> Unit,
) : View(context) {
    private val movie = context.resources.openRawResource(R.raw.startup_splash).use { stream ->
        Movie.decodeStream(stream) ?: throw IllegalStateException("No se pudo cargar la animación de inicio.")
    }
    private val startedAt = SystemClock.uptimeMillis()
    private val duration = movie.duration().coerceAtLeast(1)
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
    private var finished = false

    init {
        setBackgroundColor(Color.rgb(8, 13, 12))
        contentDescription = "Animación de inicio de OroTelegram. Toca para omitir."
        isClickable = true
        setOnClickListener { finishAnimation() }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val elapsed = (SystemClock.uptimeMillis() - startedAt).coerceAtLeast(0L)
        movie.setTime(min(elapsed, (duration - 1).toLong()).toInt())

        val movieWidth = movie.width().coerceAtLeast(1).toFloat()
        val movieHeight = movie.height().coerceAtLeast(1).toFloat()
        val scale = min(width / movieWidth, height / movieHeight)
        val left = (width - movieWidth * scale) / 2f
        val top = (height - movieHeight * scale) / 2f
        canvas.save()
        canvas.translate(left, top)
        canvas.scale(scale, scale)
        movie.draw(canvas, 0f, 0f, paint)
        canvas.restore()

        if (elapsed >= duration) finishAnimation() else postInvalidateOnAnimation()
    }

    private fun finishAnimation() {
        if (finished) return
        finished = true
        post { onFinished() }
    }
}
