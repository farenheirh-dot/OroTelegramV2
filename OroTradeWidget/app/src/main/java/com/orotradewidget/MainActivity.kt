package com.orotradewidget

import android.Manifest
import android.animation.ArgbEvaluator
import android.animation.ValueAnimator
import android.app.Activity
import android.app.AlertDialog
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.animation.DecelerateInterpolator
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.FileProvider
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.util.Locale
import java.util.concurrent.Executors
import kotlin.math.roundToInt

class MainActivity : Activity() {
    private data class TradeCardViews(
        val profit: TextView,
        val pips: TextView,
        val market: TextView,
        val line: ImageView,
    )

    private lateinit var status: TextView
    private lateinit var statusBadge: TextView
    private lateinit var freshness: TextView
    private lateinit var list: LinearLayout
    private lateinit var openSummary: TextView
    private lateinit var pendingSummary: TextView
    private lateinit var profitSummary: TextView
    private val lastTrades = mutableMapOf<String, Trade>()
    private val profitAnimators = mutableMapOf<String, ValueAnimator>()
    private var lastTotalProfit: Double? = null
    private var summaryAnimator: ValueAnimator? = null
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private var pendingInstall: File? = null
    private lateinit var updateButton: Button
    private lateinit var connectButton: Button
    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) { renderSaved() }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
        status = findViewById(R.id.status_text)
        statusBadge = findViewById(R.id.status_badge)
        freshness = findViewById(R.id.freshness_text)
        list = findViewById(R.id.trades_container)
        openSummary = findViewById(R.id.summary_open)
        pendingSummary = findViewById(R.id.summary_pending)
        profitSummary = findViewById(R.id.summary_profit)
        updateButton = findViewById(R.id.update_button)
        connectButton = findViewById(R.id.connect_button)
        findViewById<TextView>(R.id.version_text).text = "v${BuildConfig.VERSION_NAME} · seguimiento y control"
        updateButton.setOnClickListener { checkForUpdate() }
        findViewById<Button>(R.id.history_button).setOnClickListener {
            startActivity(Intent(this, HistoryActivity::class.java))
        }
        findViewById<Button>(R.id.widget_appearance_button).setOnClickListener {
            showWidgetAppearance()
        }
        findViewById<Button>(R.id.tone_button).setOnClickListener {
            TradeAlertNotifications.ensureChannels(this)
            startActivity(
                Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, packageName),
            )
        }
        connectButton.setOnClickListener {
            val host = prefs.getString(MonitorService.HOST, "").orEmpty()
            val token = prefs.getString(MonitorService.TOKEN, "").orEmpty()
            if (host.isBlank() || token.isBlank()) {
                startActivity(Intent(this, ConfigurationActivity::class.java))
                return@setOnClickListener
            }
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 42)
            } else startMonitor()
        }
        findViewById<Button>(R.id.stop_button).setOnClickListener {
            stopService(Intent(this, MonitorService::class.java))
            status.text = "Seguimiento detenido"
            statusBadge.text = "● DETENIDO"
            statusBadge.setTextColor(0xFFE5BF69.toInt())
            statusBadge.background = getDrawable(R.drawable.phase_badge_gold)
            freshness.text = "Sin lectura activa"
            connectButton.text = "Conectar"
        }
        findViewById<Button>(R.id.config_button).setOnClickListener {
            startActivity(Intent(this, ConfigurationActivity::class.java))
        }
        renderSaved()
        if (savedInstanceState == null) showStartupAnimation()
    }

    private fun showStartupAnimation() {
        val content = findViewById<ViewGroup>(android.R.id.content)
        lateinit var splash: GifSplashView
        splash = GifSplashView(this) {
            splash.animate().alpha(0f).setDuration(180).withEndAction {
                content.removeView(splash)
            }.start()
        }
        content.addView(
            splash,
            ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT),
        )
    }

    override fun onStart() {
        super.onStart()
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(receiver, IntentFilter(MonitorService.ACTION_UPDATE), Context.RECEIVER_NOT_EXPORTED)
        else registerReceiver(receiver, IntentFilter(MonitorService.ACTION_UPDATE))
    }

    override fun onStop() { unregisterReceiver(receiver); super.onStop() }

    override fun onDestroy() {
        profitAnimators.values.forEach { it.cancel() }
        profitAnimators.clear()
        summaryAnimator?.cancel()
        summaryAnimator = null
        updateExecutor.shutdownNow()
        super.onDestroy()
    }

    override fun onResume() {
        super.onResume()
        val file = pendingInstall
        if (file != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
            && packageManager.canRequestPackageInstalls()) {
            pendingInstall = null
            launchInstaller(file)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 42) startMonitor()
    }

    private fun startMonitor() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(Intent(this, MonitorService::class.java).setAction(MonitorService.ACTION_START))
        else startService(Intent(this, MonitorService::class.java).setAction(MonitorService.ACTION_START))
        connectButton.text = "Conectando…"
        status.text = "Conectando con MT5…"
        statusBadge.text = "● CONECTANDO"
        statusBadge.setTextColor(0xFFE5BF69.toInt())
        statusBadge.background = getDrawable(R.drawable.phase_badge_gold)
    }

    private fun formatUpdatedTimestamp(value: String): String {
        if (value.isBlank()) return "—"
        return try {
            val localTime = OffsetDateTime.parse(value).atZoneSameInstant(ZoneId.systemDefault())
            DateTimeFormatter.ofPattern("d MMM · HH:mm", Locale("es", "ES")).format(localTime)
        } catch (_: DateTimeParseException) {
            value
        }
    }

    private fun renderSaved() {
        val raw = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE).getString(MonitorService.SNAPSHOT, "") ?: ""
        val root = try { JSONObject(raw) } catch (_: Exception) { JSONObject() }
        val hasSnapshot = root.length() > 0
        val ok = root.optBoolean("ok", false)
        val connected = ok && WidgetAppearance.isSnapshotFresh(root)
        val snapshotTrades = root.optJSONArray("trades") ?: JSONArray()
        val hasOpenTrades = connected && snapshotTrades.length() > 0
        connectButton.text = if (connected) "Reconectar" else "Conectar"
        val receivedAt = root.optLong("received_at_ms", 0L)
        val ageSeconds = if (receivedAt > 0L) {
            ((System.currentTimeMillis() - receivedAt).coerceAtLeast(0L) / 1000L).toInt()
        } else {
            0
        }
        when {
            connected -> {
                statusBadge.text = if (hasOpenTrades) "● EN VIVO" else "● EN ESPERA"
                statusBadge.setTextColor(0xFF50DEA0.toInt())
                statusBadge.background = getDrawable(R.drawable.phase_badge_green)
                freshness.text = "Cada 3 s · hace ${ageSeconds}s"
                status.text = "MT5 · cuenta ${root.optString("account", "—")} · actualizado ${formatUpdatedTimestamp(root.optString("updated"))}"
            }
            hasSnapshot && ok -> {
                statusBadge.text = "● DATOS DESACTUALIZADOS"
                statusBadge.setTextColor(0xFFE5BF69.toInt())
                statusBadge.background = getDrawable(R.drawable.phase_badge_gold)
                freshness.text = "Comprobando conexión…"
                status.text = "MT5 no ha enviado una lectura reciente."
            }
            hasSnapshot -> {
                statusBadge.text = "● SIN CONEXIÓN"
                statusBadge.setTextColor(0xFFF07886.toInt())
                statusBadge.background = getDrawable(R.drawable.phase_badge_red)
                freshness.text = "Esperando datos"
                status.text = root.optString("error", "Sin conexión con el PC")
            }
            else -> {
                statusBadge.text = "● SIN CONEXIÓN"
                statusBadge.setTextColor(0xFFF07886.toInt())
                statusBadge.background = getDrawable(R.drawable.phase_badge_red)
                freshness.text = "Esperando datos"
                status.text = "Configura la conexión desde ⚙."
            }
        }

        list.removeAllViews()
        val tradeArray = if (connected) snapshotTrades else JSONArray()
        val trades = mutableListOf<Trade>()
        for (i in 0 until tradeArray.length()) {
            val item = tradeArray.optJSONObject(i) ?: continue
            trades += Trade.fromJson(item)
        }
        val currency = root.optString("currency", "USD")
        val activeTickets = mutableSetOf<String>()
        val cancelButtonSessions = mutableSetOf<String>()
        val pendingCount = trades.count { it.isPending }
        val openTrades = trades.filterNot { it.isPending }
        openSummary.text = String.format(Locale.US, "%02d", openTrades.size)
        pendingSummary.text = String.format(Locale.US, "%02d", pendingCount)
        val totalProfit = openTrades.sumOf { it.profit }
        val previousTotalProfit = lastTotalProfit
        if (previousTotalProfit == null) {
            profitSummary.text = totalProfit.moneyWithCurrency(currency)
            profitSummary.setTextColor(tradeToneForProfit(totalProfit))
        } else if (previousTotalProfit != totalProfit) {
            animateSummaryProfit(previousTotalProfit, totalProfit, currency)
        }
        lastTotalProfit = totalProfit

        if (trades.isEmpty()) {
            val emptyText = if (connected) {
                "No hay operaciones ni órdenes pendientes."
            } else {
                "Las operaciones aparecerán aquí cuando MT5 vuelva a conectarse."
            }
            val empty = TextView(this).apply {
                text = emptyText
                setTextColor(0xFF93A89E.toInt())
                textSize = 13f
                setPadding(dp(14), dp(15), dp(14), dp(15))
                background = getDrawable(R.drawable.card_bg)
            }
            list.addView(empty)
        }

        for (t in trades) {
            activeTickets.add(t.ticket)
            val previous = lastTrades[t.ticket]
            val showCancelButton = t.isPending && t.sessionKey.isNotBlank() &&
                cancelButtonSessions.add(t.sessionKey)
            val card = createTradeCard(t, currency, showCancelButton)
            val params = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { bottomMargin = dp(10) }
            list.addView(card.first, params)
            if (previous != null) {
                animateTrade(t.ticket, card.second, previous, t, currency)
            }
            lastTrades[t.ticket] = t
        }
        val removedTickets = profitAnimators.keys.filterNot(activeTickets::contains)
        removedTickets.forEach { profitAnimators.remove(it)?.cancel() }
        lastTrades.keys.retainAll(activeTickets)
    }

    private fun createTradeCard(
        trade: Trade,
        currency: String,
        showCancelButton: Boolean,
    ): Pair<LinearLayout, TradeCardViews> {
        val tone = tradeTone(trade)
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(13), dp(14), dp(13))
            background = GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                when {
                    trade.isPending -> intArrayOf(0xFF292419.toInt(), 0xFF101817.toInt())
                    trade.profit < 0 -> intArrayOf(0xFF2B1D21.toInt(), 0xFF101817.toInt())
                    else -> intArrayOf(0xFF1D2B25.toInt(), 0xFF101817.toInt())
                },
            ).apply {
                cornerRadius = dp(19).toFloat()
                setStroke(dp(1), when {
                    trade.isPending -> 0x66E5BF69
                    trade.profit < 0 -> 0x66F07886
                    else -> 0x664A6B5A
                }.toInt())
            }
        }

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        header.addView(makeText("●", 10f, 0xFF50DEA0.toInt(), true))
        val symbol = makeText(trade.symbol, 14f, 0xFFEDF4EF.toInt(), true).apply {
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
            setPadding(dp(5), 0, dp(4), 0)
        }
        header.addView(
            symbol,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        val side = makeText(
            "${trade.side} · ${trade.volume.volumeText()}",
            10f,
            0xFF93A89E.toInt(),
        ).apply {
            background = roundedColor(0xFF0B1211.toInt(), 0xFF243731.toInt(), 9f)
            setPadding(dp(7), dp(4), dp(7), dp(4))
        }
        header.addView(side)
        val phaseColor = phaseColor(trade)
        val phaseBadge = makeText(trade.phaseText(), 9f, phaseColor, true).apply {
            background = roundedColor(phaseBackgroundColor(trade), phaseBorderColor(trade), 999f)
            setPadding(dp(8), dp(4), dp(8), dp(4))
            setLetterSpacing(0.035f)
        }
        header.addView(
            phaseBadge,
            LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { marginStart = dp(7) },
        )
        if (showCancelButton) {
            val cancel = Button(this).apply {
                text = "×"
                contentDescription = "Cancelar entradas pendientes de esta señal"
                textSize = 17f
                setTextColor(0xFFF07886.toInt())
                isAllCaps = false
                minWidth = 0
                minimumWidth = 0
                minHeight = 0
                minimumHeight = 0
                setPadding(0, 0, 0, 0)
                background = roundedColor(0xFF2B1D21.toInt(), 0x66F07886, 999f)
                setOnClickListener { confirmCancelPending(trade) }
            }
            header.addView(
                cancel,
                LinearLayout.LayoutParams(dp(32), dp(32)).apply {
                    marginStart = dp(7)
                },
            )
        }
        card.addView(header)

        val profitRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(11), 0, 0)
        }
        val profit = makeText(trade.profit.moneyWithCurrency(currency), 31f, tone, true).apply {
            includeFontPadding = false
            letterSpacing = -0.02f
        }
        profitRow.addView(
            profit,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        val pips = makeText(trade.pipsText(), 10f, tone, true).apply {
            background = roundedColor(phaseBackgroundColor(trade), 0x00000000, 10f)
            setPadding(dp(9), dp(5), dp(9), dp(5))
        }
        profitRow.addView(pips)
        card.addView(profitRow)

        val market = makeText(trade.marketText(), 11f, tone, true).apply {
            setPadding(0, dp(2), 0, 0)
        }
        card.addView(market)

        val lineContainer = FrameLayout(this)
        val entry = makeText(
            trade.formatPrice(trade.entry),
            10f,
            0xFFE5BF69.toInt(),
        ).apply {
            gravity = Gravity.CENTER
            visibility = if (trade.showEntry && !trade.isPending) View.VISIBLE else View.GONE
        }
        val line = ImageView(this).apply {
            contentDescription = "Posición del precio entre stop loss y objetivo"
            setImageBitmap(TradeLineRenderer.render(this@MainActivity, trade, 0xFF101817.toInt()))
        }
        lineContainer.addView(
            line,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(18),
                Gravity.BOTTOM,
            ),
        )
        lineContainer.addView(
            entry,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP or Gravity.START,
            ).apply { topMargin = dp(2) },
        )
        val positionEntryLabel = {
            val drawable = line.drawable
            if (drawable != null && line.width > 0 && line.height > 0 &&
                entry.width > 0 && lineContainer.width > 0
            ) {
                val sourceWidth = drawable.intrinsicWidth.toFloat()
                val sourceHeight = drawable.intrinsicHeight.toFloat()
                if (sourceWidth > 0f && sourceHeight > 0f) {
                    val scale = minOf(line.width / sourceWidth, line.height / sourceHeight)
                    val drawnWidth = sourceWidth * scale
                    val drawnHeight = sourceHeight * scale
                    val imageLeft = line.left + (line.width - drawnWidth) / 2f
                    val imageTop = line.top + (line.height - drawnHeight) / 2f
                    val pad = 5f * resources.displayMetrics.density
                    val progress = trade.entryProgress.coerceIn(0f, 1f)
                    val markerFraction = (pad + (sourceWidth - 2f * pad) * progress) / sourceWidth
                    val markerX = imageLeft + drawnWidth * markerFraction
                    val markerY = imageTop + drawnHeight / 2f
                    val maximumLeft = (lineContainer.width - entry.width).coerceAtLeast(0).toFloat()
                    val maximumTop = (lineContainer.height - entry.height).coerceAtLeast(0).toFloat()
                    entry.translationX = (markerX - entry.width / 2f).coerceIn(0f, maximumLeft)
                    val labelTop = (markerY - entry.height - dp(11)).coerceIn(0f, maximumTop)
                    entry.translationY = labelTop - entry.top
                }
            }
        }
        line.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> positionEntryLabel() }
        entry.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> positionEntryLabel() }
        lineContainer.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> positionEntryLabel() }
        card.addView(
            lineContainer,
            LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(40),
            ),
        )
        lineContainer.post { positionEntryLabel() }

        val levels = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(1), 0, 0)
        }
        val stopColor = when {
            trade.isPending || trade.phase == "protected" -> 0xFFE5BF69.toInt()
            trade.phase == "cruise" -> 0xFF50DEA0.toInt()
            else -> 0xFFF07886.toInt()
        }
        val stop = makeText(trade.stopText(), 9.5f, stopColor).apply {
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        levels.addView(
            stop,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        val targetText = trade.targetText()
        if (targetText.isNotBlank()) {
            val targetColor = when {
                trade.isPending -> 0xFFEDF4EF.toInt()
                trade.phase == "protected" -> 0xFF50DEA0.toInt()
                else -> 0xFFE5BF69.toInt()
            }
            val target = makeText(targetText, 9.5f, targetColor).apply {
                gravity = Gravity.END
                maxLines = 1
                ellipsize = android.text.TextUtils.TruncateAt.END
            }
            levels.addView(
                target,
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginStart = dp(7)
                },
            )
        }
        card.addView(levels)

        if (trade.phase == "cruise") {
            card.addView(makeText(
                "${"%.1f".format(Locale.US, trade.gapPips)} pips del TP Trailing",
                10f,
                0xFF93A89E.toInt(),
            ).apply {
                setPadding(0, dp(8), 0, 0)
            })
        }

        return card to TradeCardViews(profit, pips, market, line)
    }

    private fun animateTrade(
        ticket: String,
        views: TradeCardViews,
        from: Trade,
        to: Trade,
        currency: String,
    ) {
        if (from.profit == to.profit && from.pips == to.pips &&
            from.market == to.market && from.progress == to.progress
        ) return
        profitAnimators.remove(ticket)?.cancel()
        val oldColor = tradeTone(from)
        val newColor = tradeTone(to)
        val animator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 380
            interpolator = DecelerateInterpolator(2f)
            addUpdateListener {
                val fraction = it.animatedValue as Float
                val profit = from.profit + (to.profit - from.profit) * fraction
                val pips = from.pips + (to.pips - from.pips) * fraction
                val market = from.market + (to.market - from.market) * fraction
                val progress = (from.progress + (to.progress - from.progress) * fraction)
                    .roundToInt().coerceIn(0, 100)
                val animated = to.copy(
                    profit = profit,
                    pips = pips,
                    market = market,
                    progress = progress,
                )
                views.profit.text = profit.moneyWithCurrency(currency)
                views.pips.text = animated.pipsText()
                views.market.text = animated.marketText()
                val currentTone = ArgbEvaluator().evaluate(fraction, oldColor, newColor) as Int
                views.profit.setTextColor(currentTone)
                views.pips.setTextColor(currentTone)
                views.market.setTextColor(currentTone)
                views.line.setImageBitmap(
                    TradeLineRenderer.render(this@MainActivity, animated, 0xFF101817.toInt()),
                )
            }
        }
        profitAnimators[ticket] = animator
        animator.start()
    }

    private fun animateSummaryProfit(from: Double, to: Double, currency: String) {
        summaryAnimator?.cancel()
        val animator = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 380
            interpolator = DecelerateInterpolator(2f)
            addUpdateListener {
                val fraction = it.animatedValue as Float
                val value = from + (to - from) * fraction
                profitSummary.text = value.moneyWithCurrency(currency)
                profitSummary.setTextColor(
                    ArgbEvaluator().evaluate(
                        fraction,
                        tradeToneForProfit(from),
                        tradeToneForProfit(to),
                    ) as Int,
                )
            }
        }
        summaryAnimator = animator
        animator.start()
    }

    private fun makeText(
        text: String,
        sizeSp: Float,
        color: Int,
        bold: Boolean = false,
    ): TextView = TextView(this).apply {
        this.text = text
        textSize = sizeSp
        setTextColor(color)
        typeface = android.graphics.Typeface.create(
            "sans-serif",
            if (bold) android.graphics.Typeface.BOLD else android.graphics.Typeface.NORMAL,
        )
        setFontFeatureSettings("tnum")
        includeFontPadding = false
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun roundedColor(fill: Int, stroke: Int, radiusDp: Float): GradientDrawable =
        GradientDrawable().apply {
            setColor(fill)
            cornerRadius = dp(radiusDp.toInt()).toFloat()
            if (stroke != 0) setStroke(dp(1), stroke)
        }

    private fun tradeTone(trade: Trade): Int = when {
        trade.isPending -> 0xFFE5BF69.toInt()
        else -> tradeToneForProfit(trade.profit)
    }

    private fun tradeToneForProfit(profit: Double): Int =
        if (profit >= 0) 0xFF50DEA0.toInt() else 0xFFF07886.toInt()

    private fun phaseColor(trade: Trade): Int = when {
        trade.isPending || trade.phase == "protected" -> 0xFFE5BF69.toInt()
        trade.profit < 0 -> 0xFFF07886.toInt()
        else -> 0xFF50DEA0.toInt()
    }

    private fun phaseBackgroundColor(trade: Trade): Int = when {
        trade.isPending || trade.phase == "protected" -> 0x262F2818
        trade.profit < 0 -> 0x264F2229
        else -> 0x26153629
    }

    private fun phaseBorderColor(trade: Trade): Int = when {
        trade.isPending || trade.phase == "protected" -> 0x73E5BF69
        trade.profit < 0 -> 0x73F07886
        else -> 0x7350DEA0
    }

    private fun checkForUpdate() {
        updateButton.isEnabled = false
        updateButton.text = "Buscando actualización…"
        updateExecutor.execute {
            try {
                val update = AppUpdater.findUpdate(applicationContext)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    updateButton.isEnabled = true
                    updateButton.text = "Buscar actualización"
                    if (update == null) {
                        Toast.makeText(this, "Ya tienes la versión más reciente.", Toast.LENGTH_SHORT).show()
                    } else {
                        AlertDialog.Builder(this)
                            .setTitle("Actualización ${update.versionName}")
                            .setMessage("Hay una nueva versión de OroTelegram. ¿Descargarla e iniciar el instalador?")
                            .setNegativeButton("Más tarde", null)
                            .setPositiveButton("Descargar") { _, _ -> downloadUpdate(update) }
                            .show()
                    }
                }
            } catch (error: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    updateButton.isEnabled = true
                    updateButton.text = "Buscar actualización"
                    Toast.makeText(this, error.message ?: "No se pudo buscar la actualización.", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun downloadUpdate(update: AppUpdate) {
        updateButton.isEnabled = false
        updateButton.text = "Descargando ${update.versionName}…"
        updateExecutor.execute {
            try {
                val file = AppUpdater.downloadAndVerify(applicationContext, update)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    updateButton.isEnabled = true
                    updateButton.text = "Buscar actualización"
                    beginInstall(file)
                }
            } catch (error: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    updateButton.isEnabled = true
                    updateButton.text = "Buscar actualización"
                    Toast.makeText(this, error.message ?: "No se pudo descargar la actualización.", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun beginInstall(file: File) {
        pendingInstall = file
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !packageManager.canRequestPackageInstalls()) {
            startActivityForResult(
                Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")),
                REQUEST_INSTALL_PERMISSION,
            )
            status.text = "Permite instalaciones desde OroTelegram y vuelve para instalar."
            return
        }
        pendingInstall = null
        launchInstaller(file)
    }

    private fun launchInstaller(file: File) {
        try {
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
            val install = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(install)
        } catch (error: Exception) {
            Toast.makeText(this, error.message ?: "No se pudo abrir el instalador de Android.", Toast.LENGTH_LONG).show()
        }
    }

    private fun confirmCancelPending(trade: Trade) {
        if (trade.sessionKey.isBlank()) {
            Toast.makeText(this, "No se pudo identificar la señal pendiente.", Toast.LENGTH_LONG).show()
            return
        }
        AlertDialog.Builder(this)
            .setTitle("Cancelar entradas pendientes")
            .setMessage(
                "Se cancelarán solo las entradas pendientes de esta señal. " +
                    "Las posiciones ya abiertas permanecerán abiertas y bajo gestión.",
            )
            .setNegativeButton("Volver", null)
            .setPositiveButton("Cancelar pendientes") { _, _ ->
                updateExecutor.execute {
                    try {
                        val response = MobileControlClient.post(
                            this,
                            "cancel_scheduled_signal",
                            JSONObject().put("session_key", trade.sessionKey),
                        )
                        val text = response.optString("text", "Entradas pendientes canceladas.")
                        runOnUiThread {
                            Toast.makeText(this, text, Toast.LENGTH_LONG).show()
                        }
                    } catch (error: Exception) {
                        runOnUiThread {
                            Toast.makeText(
                                this,
                                error.message ?: "No se pudo cancelar la señal pendiente.",
                                Toast.LENGTH_LONG,
                            ).show()
                        }
                    }
                }
            }
            .show()
    }

    private fun showWidgetAppearance() {
        val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
        val selected = WidgetAppearance.baseBackgroundColor(this)
        var transparency = WidgetAppearance.backgroundTransparency(this)
        val hsv = FloatArray(3)
        Color.colorToHSV(selected, hsv)
        val density = resources.displayMetrics.density
        fun dp(value: Int) = (value * density).toInt()

        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), dp(8))
        }
        val preview = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(18), dp(12), dp(18), dp(12))
        }
        val previewTitle = TextView(this).apply {
            text = "XAUUSD-VIP · BUY · ACTIVA"
            textSize = 15f
            setTypeface(null, android.graphics.Typeface.BOLD)
        }
        val previewProfit = TextView(this).apply {
            text = "+$24.80"
            textSize = 25f
            setTypeface(null, android.graphics.Typeface.BOLD)
        }
        val previewPips = TextView(this).apply {
            text = "+18.4 pips"
            textSize = 12f
            setTypeface(null, android.graphics.Typeface.BOLD)
        }
        val previewProfitRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(previewProfit)
            addView(previewPips, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { marginStart = dp(8) })
        }
        val previewDetails = TextView(this).apply {
            text = "2644.34  ·  SL 2637.50  ·  BE 2647.00"
            textSize = 12f
        }
        preview.addView(previewTitle)
        preview.addView(previewProfitRow)
        preview.addView(previewDetails)
        content.addView(
            preview,
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(120)),
        )
        val hexText = TextView(this).apply {
            gravity = Gravity.CENTER
            textSize = 12f
            setPadding(0, dp(6), 0, dp(4))
        }
        content.addView(hexText)
        val transparencyLabel = TextView(this).apply {
            textSize = 13f
            setPadding(0, dp(5), 0, 0)
        }

        fun refreshPreview() {
            val color = Color.HSVToColor(hsv)
            val palette = WidgetAppearance.palette(color)
            val alpha = (255 * (100 - transparency) / 100f).toInt()
            val previewColor = Color.argb(
                alpha,
                Color.red(color),
                Color.green(color),
                Color.blue(color),
            )
            preview.background = GradientDrawable().apply {
                setColor(previewColor)
                cornerRadius = dp(18).toFloat()
                setStroke(dp(1), Color.argb(
                    alpha,
                    Color.red(palette.track),
                    Color.green(palette.track),
                    Color.blue(palette.track),
                ))
            }
            previewTitle.setTextColor(palette.primary)
            previewProfit.setTextColor(palette.positive)
            previewPips.setTextColor(palette.positive)
            previewDetails.setTextColor(palette.secondary)
            hexText.text = String.format(
                java.util.Locale.US,
                "Fondo #%06X · transparencia %d%% · widgets y notificación",
                0xFFFFFF and color,
                transparency,
            )
            transparencyLabel.text = "Transparencia: $transparency%"
        }

        fun addColorSlider(
            label: String,
            max: Int,
            initial: Int,
            onChange: (Int) -> Unit,
        ): SeekBar {
            content.addView(TextView(this).apply {
                text = label
                textSize = 13f
                setPadding(0, dp(5), 0, 0)
            })
            val slider = SeekBar(this).apply {
                this.max = max
                progress = initial.coerceIn(0, max)
                setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                        onChange(progress)
                        refreshPreview()
                    }

                    override fun onStartTrackingTouch(seekBar: SeekBar?) = Unit
                    override fun onStopTrackingTouch(seekBar: SeekBar?) = Unit
                })
            }
            content.addView(slider)
            return slider
        }

        val hueSlider = addColorSlider("Tono", 359, hsv[0].toInt()) {
            hsv[0] = it.toFloat()
        }
        val saturationSlider = addColorSlider("Saturación", 100, (hsv[1] * 100).toInt()) {
            hsv[1] = it / 100f
        }
        val valueSlider = addColorSlider("Brillo", 100, (hsv[2] * 100).toInt()) {
            hsv[2] = it / 100f
        }
        content.addView(transparencyLabel)
        val transparencySlider = SeekBar(this).apply {
            max = 90
            progress = transparency
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(
                    seekBar: SeekBar?,
                    progress: Int,
                    fromUser: Boolean,
                ) {
                    transparency = progress.coerceIn(0, 90)
                    refreshPreview()
                }

                override fun onStartTrackingTouch(seekBar: SeekBar?) = Unit
                override fun onStopTrackingTouch(seekBar: SeekBar?) = Unit
            })
        }
        content.addView(transparencySlider)

        content.addView(TextView(this).apply {
            text = "Preajustes"
            textSize = 13f
            setPadding(0, dp(9), 0, dp(5))
        })
        val swatches = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val presetColors = listOf(
            0xFF101817.toInt(),
            0xFF0C241C.toInt(),
            0xFF211A0E.toInt(),
            0xFFF2F6F4.toInt(),
        )
        val presetNames = listOf("Obsidiana", "Esmeralda", "Oro", "Claro")
        presetColors.forEachIndexed { index, color ->
            val swatch = TextView(this).apply {
                contentDescription = "Preajuste ${presetNames[index]}"
                background = GradientDrawable().apply {
                    shape = GradientDrawable.OVAL
                    setColor(color)
                    setStroke(dp(1), 0xFF8A9290.toInt())
                }
                isClickable = true
                isFocusable = true
                setOnClickListener {
                    Color.colorToHSV(color, hsv)
                    hueSlider.progress = hsv[0].toInt()
                    saturationSlider.progress = (hsv[1] * 100).toInt()
                    valueSlider.progress = (hsv[2] * 100).toInt()
                    refreshPreview()
                }
            }
            swatches.addView(
                swatch,
                LinearLayout.LayoutParams(dp(34), dp(34)).apply {
                    marginEnd = dp(10)
                },
            )
        }
        content.addView(swatches)
        val presetLabels = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(4), 0, 0)
        }
        presetNames.forEach { name ->
            presetLabels.addView(
                TextView(this).apply {
                    text = name
                    gravity = Gravity.CENTER
                    textSize = 9f
                    setTextColor(0xFF93A89E.toInt())
                },
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
            )
        }
        content.addView(presetLabels)
        refreshPreview()

        val scroll = ScrollView(this).apply { addView(content) }
        val dialog = AlertDialog.Builder(this)
            .setTitle("Apariencia de widgets")
            .setMessage("Ajusta el fondo y revisa cómo se adapta el contraste antes de aplicarlo.")
            .setView(scroll)
            .setNegativeButton("Cancelar", null)
            .setPositiveButton("Aplicar", null)
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val color = Color.HSVToColor(hsv)
                prefs.edit()
                    .putInt(WidgetAppearance.BACKGROUND_KEY, color)
                    .putInt(WidgetAppearance.BACKGROUND_TRANSPARENCY_KEY, transparency)
                    .apply()
                TradeWidgetProvider.refreshAll(this)
                SquareTradeWidgetProvider.refreshAll(this)
                dialog.dismiss()
            }
        }
        dialog.show()
    }

    companion object {
        private const val REQUEST_INSTALL_PERMISSION = 43
    }
}
