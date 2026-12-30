package com.orotradewidget

import android.app.Activity
import android.content.res.ColorStateList
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Bundle
import android.transition.AutoTransition
import android.transition.TransitionManager
import android.util.AtomicFile
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.animation.DecelerateInterpolator
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.FileNotFoundException
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.concurrent.Executors

class HistoryActivity : Activity() {
    private data class DetailField(
        val label: String,
        val value: String,
        val accent: Int,
        val note: String? = null,
    )

    private data class SummaryViews(
        val key: String,
        val card: LinearLayout,
        val title: TextView,
        val profit: TextView,
        val pips: TextView,
        val note: TextView,
    )

    private data class BadgeStyle(
        val label: String,
        val foreground: Int,
        val background: Int,
    )

    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var status: TextView
    private lateinit var statusMeta: TextView
    private lateinit var statusDot: View
    private lateinit var pageInfo: TextView
    private lateinit var entriesList: LinearLayout
    private lateinit var previousButton: Button
    private lateinit var nextButton: Button
    private lateinit var refreshButton: Button
    private val summaryViews = mutableListOf<SummaryViews>()
    private var entries = JSONArray()
    private var summary: JSONObject? = null
    private var page = 0
    private var periodFilter: String? = null
    private var expandedEntryId: Int? = null
    private var syncing = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(createContent())
        loadCachedHistory()
        syncHistory()
    }

    override fun onDestroy() {
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun createContent(): ScrollView {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(12), dp(16), dp(20))
            setBackgroundColor(0xFF080D0C.toInt())
            clipToPadding = false
        }

        val appBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, dp(12))
        }
        val backButton = TextView(this).apply {
            text = "←"
            textSize = 19f
            gravity = Gravity.CENTER
            setTextColor(0xFFEDF4EF.toInt())
            background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 12)
            foreground = rippleForeground(12)
            isClickable = true
            isFocusable = true
            contentDescription = "Volver"
            setOnClickListener { finish() }
        }
        appBar.addView(backButton, LinearLayout.LayoutParams(dp(38), dp(38)).apply {
            rightMargin = dp(10)
        })
        val titleColumn = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        titleColumn.addView(TextView(this).apply {
            text = "Historial"
            setTextColor(0xFFEDF4EF.toInt())
            textSize = 17f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
        })
        titleColumn.addView(TextView(this).apply {
            text = "Operaciones cerradas"
            setTextColor(0xFF93A89E.toInt())
            textSize = 11f
            setPadding(0, dp(2), 0, 0)
            includeFontPadding = false
        })
        appBar.addView(
            titleColumn,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        refreshButton = Button(this).apply {
            text = "Sincronizar"
            textSize = 11f
            setTextColor(0xFFFFFFFF.toInt())
            setTypeface(null, android.graphics.Typeface.BOLD)
            isAllCaps = false
            minWidth = 0
            minimumHeight = 0
            includeFontPadding = false
            compoundDrawablePadding = dp(5)
            setCompoundDrawablesWithIntrinsicBounds(
                getDrawable(R.drawable.ic_update)?.mutate()?.apply {
                    setTint(0xFFFFFFFF.toInt())
                },
                null,
                null,
                null,
            )
            setPadding(dp(10), dp(3), dp(10), dp(3))
            background = GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                intArrayOf(0xFF1D8C61.toInt(), 0xFF136B49.toInt()),
            ).apply { cornerRadius = dp(12).toFloat() }
            setOnClickListener { syncHistory() }
        }
        appBar.addView(
            refreshButton,
            LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                dp(36),
            ),
        )
        root.addView(appBar)

        status = TextView(this).apply {
            setTextColor(0xFF93A89E.toInt())
            textSize = 11f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
            maxLines = 2
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        statusMeta = TextView(this).apply {
            setTextColor(0xFF93A89E.toInt())
            textSize = 10f
            includeFontPadding = false
            gravity = Gravity.END
            setFontFeatureSettings("'tnum'")
        }
        statusDot = View(this).apply {
            background = ovalBackground(0xFF6F847B.toInt())
        }
        val statusBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(11), dp(9), dp(11), dp(9))
            background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 12)
        }
        statusBar.addView(statusDot, LinearLayout.LayoutParams(dp(7), dp(7)).apply {
            rightMargin = dp(7)
        })
        statusBar.addView(
            status,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        statusBar.addView(statusMeta)
        root.addView(statusBar)
        root.addView(createSummaryRow())

        pageInfo = TextView(this).apply {
            setTextColor(0xFF93A89E.toInt())
            textSize = 12f
            setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL))
            includeFontPadding = false
            setFontFeatureSettings("'tnum'")
        }
        val navigation = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(1), dp(3), 0, dp(5))
        }
        previousButton = Button(this).apply {
            text = "‹ Recientes"
            stylePageButton(this)
            isEnabled = false
            setOnClickListener { showPage(page - 1) }
        }
        nextButton = Button(this).apply {
            text = "Antiguos ›"
            stylePageButton(this)
            isEnabled = false
            setOnClickListener { showPage(page + 1) }
        }
        navigation.addView(
            pageInfo,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        navigation.addView(previousButton, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ))
        navigation.addView(nextButton, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply {
            leftMargin = dp(6)
        })
        root.addView(navigation)

        entriesList = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(2), 0, 0)
        }
        root.addView(entriesList)

        return ScrollView(this).apply {
            isFillViewport = true
            clipToPadding = false
            addView(root)
        }
    }

    private fun createSummaryRow(): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(10), 0, dp(8))
        }
        listOf("day" to "Día", "week" to "Semana", "month" to "Mes").forEachIndexed { index, (key, title) ->
            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(9), dp(9), dp(7), dp(8))
                minimumHeight = dp(79)
                background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 12)
                isClickable = true
                isFocusable = true
                foreground = rippleForeground(12)
            }
            val titleView = TextView(this).apply {
                text = title
                setTextColor(0xFF93A89E.toInt())
                textSize = 12f
                setTypeface(null, android.graphics.Typeface.BOLD)
                isAllCaps = true
                letterSpacing = 0.05f
                includeFontPadding = false
            }
            card.addView(titleView)
            val profit = TextView(this).apply {
                text = "—"
                textSize = 13f
                setTypeface(null, android.graphics.Typeface.BOLD)
                setPadding(0, dp(6), 0, 0)
                includeFontPadding = false
                setFontFeatureSettings("'tnum'")
            }
            val pips = TextView(this).apply {
                text = "—"
                textSize = 11f
                includeFontPadding = false
                setFontFeatureSettings("'tnum'")
            }
            val note = TextView(this).apply {
                textSize = 9f
                setTextColor(0xFFE5BF69.toInt())
                includeFontPadding = false
            }
            card.addView(profit)
            card.addView(pips)
            card.addView(note)
            val params = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            if (index > 0) params.leftMargin = dp(7)
            row.addView(card, params)
            card.setOnClickListener {
                periodFilter = if (periodFilter == key) null else key
                page = 0
                expandedEntryId = null
                renderPage()
            }
            summaryViews.add(SummaryViews(key, card, titleView, profit, pips, note))
        }
        return row
    }

    private fun loadCachedHistory() {
        val cache = AtomicFile(File(filesDir, CACHE_FILE))
        val saved = try {
            cache.openRead().bufferedReader(Charsets.UTF_8).use { it.readText() }
        } catch (_: FileNotFoundException) {
            entries = JSONArray()
            summary = null
            setHistoryStatus("Aún no hay historial sincronizado", 0xFF93A89E.toInt(), "0 cerradas")
            renderPage()
            return
        } catch (_: IOException) {
            entries = JSONArray()
            summary = null
            setHistoryStatus("No se pudo leer la copia local", 0xFFF07886.toInt(), "0 cerradas")
            renderPage()
            return
        }
        try {
            val root = JSONObject(saved)
            entries = closedOperations(root.optJSONArray("entries") ?: JSONArray())
            summary = root.optJSONObject("summary")
            val syncedAt = root.optString("synced_at", "")
            val label = "Copia local"
            val meta = "${entries.length()} cerradas" +
                syncedAt.takeLast(8).take(5).takeIf { syncedAt.isNotBlank() }?.let { " · $it" }.orEmpty()
            setHistoryStatus(label, 0xFFE5BF69.toInt(), meta)
            renderPage()
        } catch (_: JSONException) {
            entries = JSONArray()
            summary = null
            setHistoryStatus("No se pudo leer la copia local", 0xFFF07886.toInt(), "0 cerradas")
            renderPage()
        }
    }

    private fun syncHistory() {
        if (syncing) return
        syncing = true
        refreshButton.isEnabled = false
        refreshButton.text = "Sincronizando…"
        refreshButton.alpha = 0.7f
        setHistoryStatus("Sincronizando historial…", 0xFFE5BF69.toInt(), "${entries.length()} cerradas")
        val cachedCount = entries.length()
        worker.execute {
            try {
                val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
                val host = prefs.getString(MonitorService.HOST, "")?.trimEnd('/').orEmpty()
                val token = prefs.getString(MonitorService.TOKEN, "").orEmpty()
                if (host.isBlank() || token.isBlank()) {
                    throw IllegalStateException("Configura la conexión con el PC en la pantalla principal.")
                }

                val allEntries = JSONArray()
                var currentPage = 0
                var expectedTotal = -1
                var hasMore: Boolean
                var syncedSummary: JSONObject? = null
                do {
                    val response = fetchHistoryPage(host, token, currentPage)
                    if (!response.optBoolean("ok", false)) {
                        throw IllegalStateException(response.optString("error", "El Bridge rechazó el historial."))
                    }
                    if (response.optInt("page", -1) != currentPage) {
                        throw IllegalStateException("El servidor devolvió una página de historial inesperada.")
                    }
                    val pageEntries = response.optJSONArray("entries")
                        ?: throw IllegalStateException("El servidor devolvió un historial inválido.")
                    val pageTotal = response.optInt("total", -1)
                    if (pageTotal < 0) {
                        throw IllegalStateException("El servidor no informó el total del historial.")
                    }
                    if (expectedTotal >= 0 && pageTotal != expectedTotal) {
                        throw IllegalStateException("El historial cambió durante la sincronización. Intenta actualizar de nuevo.")
                    }
                    expectedTotal = pageTotal
                    if (currentPage == 0) syncedSummary = response.optJSONObject("summary")
                    for (index in 0 until pageEntries.length()) {
                        allEntries.put(pageEntries.getJSONObject(index))
                    }
                    hasMore = response.optBoolean("has_more", false)
                    if (hasMore && pageEntries.length() != response.optInt("page_size", -1)) {
                        throw IllegalStateException("La sincronización del historial quedó incompleta.")
                    }
                    currentPage += 1
                } while (hasMore)

                if (expectedTotal >= 0 && allEntries.length() != expectedTotal) {
                    throw IllegalStateException("La cantidad de registros cambió durante la sincronización. Intenta actualizar de nuevo.")
                }
                val closedEntries = closedOperations(allEntries)
                if (cachedCount > closedEntries.length()) {
                    throw IllegalStateException("El PC tiene menos registros que la copia local; se conserva la copia guardada.")
                }
                val syncedAt = java.text.SimpleDateFormat(
                    "yyyy-MM-dd HH:mm:ss",
                    java.util.Locale.getDefault(),
                ).format(java.util.Date())
                saveHistoryCache(closedEntries, syncedAt, syncedSummary)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    entries = closedEntries
                    summary = syncedSummary
                    page = 0
                    expandedEntryId = null
                    setHistoryStatus(
                        "Sincronizado",
                        0xFF50DEA0.toInt(),
                        "${entries.length()} cerradas · ${syncedAt.takeLast(8).take(5)}",
                    )
                    finishSync()
                    renderPage()
                }
            } catch (error: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    val message = if (entries.length() > 0) {
                        "${error.message ?: "No se pudo sincronizar"} · conservando ${entries.length()} registros guardados."
                    } else {
                        error.message ?: "No se pudo sincronizar el historial."
                    }
                    setHistoryStatus(message, 0xFFF07886.toInt(), "${entries.length()} cerradas")
                    finishSync()
                }
            }
        }
    }

    private fun closedOperations(source: JSONArray): JSONArray {
        val closed = JSONArray()
        for (index in 0 until source.length()) {
            val entry = source.optJSONObject(index) ?: continue
            if (
                entry.nonNullText("execution_status") == "executed"
                && entry.nonNullText("trade_status") == "closed"
            ) {
                closed.put(entry)
            }
        }
        return closed
    }

    private fun fetchHistoryPage(host: String, token: String, page: Int): JSONObject {
        var connection: HttpURLConnection? = null
        try {
            connection = (URL("$host/api/history?page=$page").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 10_000
                readTimeout = 10_000
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Accept", "application/json")
                useCaches = false
            }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val body = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
            if (code !in 200..299) {
                throw IllegalStateException("El Bridge respondió HTTP $code al consultar el historial.")
            }
            return JSONObject(body)
        } finally {
            connection?.disconnect()
        }
    }

    private fun saveHistoryCache(
        history: JSONArray,
        syncedAt: String,
        summary: JSONObject?,
    ) {
        val cache = AtomicFile(File(filesDir, CACHE_FILE))
        val stream = cache.startWrite()
        try {
            val content = JSONObject()
                .put("synced_at", syncedAt)
                .put("entries", history)
                .put("summary", summary ?: JSONObject.NULL)
                .toString()
                .toByteArray(Charsets.UTF_8)
            stream.write(content)
            cache.finishWrite(stream)
        } catch (error: Exception) {
            cache.failWrite(stream)
            throw error
        }
    }

    private fun finishSync() {
        syncing = false
        refreshButton.isEnabled = true
        refreshButton.text = "Sincronizar"
        refreshButton.alpha = 1f
    }

    private fun showPage(requestedPage: Int) {
        val newPage = requestedPage.coerceAtLeast(0)
        if (newPage != page) expandedEntryId = null
        page = newPage
        renderPage()
    }

    private fun renderPage() {
        entriesList.removeAllViews()
        renderSummary()
        val pageSize = 20
        val visibleEntries = filteredEntries()
        val totalPages = ((visibleEntries.size + pageSize - 1) / pageSize).coerceAtLeast(1)
        page = page.coerceIn(0, totalPages - 1)
        if (visibleEntries.none { it.optInt("id", -1) == expandedEntryId }) {
            expandedEntryId = null
        }
        val start = page * pageSize
        val end = minOf(start + pageSize, visibleEntries.size)
        if (visibleEntries.isEmpty()) {
            entriesList.addView(TextView(this).apply {
                text = when {
                    periodFilter != null
                        && summary?.optJSONObject(periodFilter!!)?.optJSONArray("record_ids") == null ->
                        "El servidor todavía no entrega los registros de esta sumatoria."
                    periodFilter != null -> "No hay operaciones incluidas en esta sumatoria."
                    else -> "No hay operaciones registradas."
                }
                setTextColor(0xFF93A89E.toInt())
                textSize = 12f
                setPadding(dp(13), dp(14), dp(13), dp(14))
                background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 14)
            })
        } else {
            for (index in start until end) {
                val entry = visibleEntries[index]
                entriesList.addView(createEntryCard(entry, entry.optInt("id", -1) == expandedEntryId))
            }
        }
        previousButton.isEnabled = page > 0
        nextButton.isEnabled = end < visibleEntries.size
        previousButton.alpha = if (previousButton.isEnabled) 1f else 0.48f
        nextButton.alpha = if (nextButton.isEnabled) 1f else 0.48f
        pageInfo.text = if (visibleEntries.isEmpty()) {
            "0 registros"
        } else {
            val filterLabel = periodFilter?.let { "${periodTitle(it)} · " }.orEmpty()
            "$filterLabel${visibleEntries.size} registros · pág. ${page + 1}/$totalPages"
        }
    }

    private fun filteredEntries(): List<JSONObject> {
        val filter = periodFilter
        val includedIds = if (filter == null) {
            null
        } else {
            val ids = summary?.optJSONObject(filter)?.optJSONArray("record_ids")
                ?: return emptyList()
            buildSet<Int> {
                for (index in 0 until ids.length()) {
                    add(ids.optInt(index, -1))
                }
            }
        }
        return (0 until entries.length())
            .map { entries.getJSONObject(it) }
            .filter { includedIds == null || it.optInt("id", -1) in includedIds }
    }

    private fun periodTitle(key: String): String = when (key) {
        "day" -> "Día"
        "week" -> "Semana"
        "month" -> "Mes"
        else -> key
    }

    private fun createEntryCard(entry: JSONObject, isExpanded: Boolean): LinearLayout {
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(13), dp(12), dp(13), dp(12))
            background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 16)
            foreground = rippleForeground(16)
            isClickable = true
            isFocusable = true
        }
        val side = entry.nonNullText("side")?.uppercase(Locale.ROOT) ?: "—"
        val profit = entry.optDouble("realized_profit", Double.NaN)
        val pips = entry.optDouble("realized_pips", Double.NaN)
        val currency = entry.nonNullText("currency")
        val amountText = if (profit.isFinite()) {
            formatMoneySigned(profit, currency)
        } else {
            "P/L n/d"
        }
        val pipsText = if (pips.isFinite()) "${formatSigned(pips, 1)} pips" else "pips n/d"
        val resultText = if (profit.isFinite() || pips.isFinite()) {
            "$amountText ($pipsText)"
        } else {
            "Resultado n/d"
        }
        val colorMetric = if (profit.isFinite() && profit != 0.0) profit else pips
        val badge = outcomeBadge(entry)
        val resultColor = if (badge.label == "BE") badge.foreground else metricColor(colorMetric)
        val heading = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.TOP
        }
        val identity = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val chips = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val symbol = TextView(this).apply {
            text = entry.nonNullText("symbol") ?: "PAR n/d"
            setTextColor(0xFFE5BF69.toInt())
            textSize = 11f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        chips.addView(symbol, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { rightMargin = dp(5) })
        val sideStyle = when (side) {
            "BUY" -> BadgeStyle("BUY", 0xFF50DEA0.toInt(), 0xFF153629.toInt())
            "SELL" -> BadgeStyle("SELL", 0xFFF07886.toInt(), 0xFF4F2229.toInt())
            else -> BadgeStyle(side, 0xFF93A89E.toInt(), 0xFF202B27.toInt())
        }
        chips.addView(createChip(sideStyle, 9))
        chips.addView(createChip(badge, 9), LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { leftMargin = dp(4) })
        identity.addView(chips)
        val amountView = TextView(this).apply {
            text = amountText
            setTextColor(resultColor)
            textSize = 14f
            setTypeface(null, android.graphics.Typeface.BOLD)
            gravity = Gravity.END
            includeFontPadding = false
            setFontFeatureSettings("'tnum'")
            maxLines = 1
        }
        val pipsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL or Gravity.END
        }
        val pipsView = TextView(this).apply {
            text = pipsText
            setTextColor(resultColor)
            textSize = 10f
            setTypeface(null, android.graphics.Typeface.BOLD)
            gravity = Gravity.END
            includeFontPadding = false
            setFontFeatureSettings("'tnum'")
            maxLines = 1
        }
        val chevron = TextView(this).apply {
            text = "▾"
            setTextColor(0xFF93A89E.toInt())
            textSize = 13f
            gravity = Gravity.CENTER
            includeFontPadding = false
            rotation = if (isExpanded) 180f else 0f
            contentDescription = "Mostrar u ocultar detalle"
        }
        pipsRow.addView(pipsView)
        pipsRow.addView(chevron, LinearLayout.LayoutParams(dp(18), dp(16)).apply {
            leftMargin = dp(2)
        })
        val resultColumn = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.END
            setPadding(dp(4), 0, 0, 0)
        }
        resultColumn.addView(amountView)
        resultColumn.addView(pipsRow)
        heading.addView(
            identity,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        heading.addView(resultColumn)
        card.addView(heading)

        val closedAt = entry.nonNullText("closed_at")
        val timestamp = closedAt?.let { "Cierre: ${formatCloseDate(it)}" }
            ?: "Cierre: ${formatCloseDate(entry.nonNullText("signal_at"))}"
        val lotSize = entry.optDouble("lot_size", Double.NaN)
        val lotText = if (lotSize.isFinite()) {
            "${formatSigned(lotSize, 3).removePrefix("+")} lotes"
        } else {
            "Lote n/d"
        }
        val group = entry.nonNullText("group_name") ?: "Señal"
        val details = listOf(timestamp, lotText).joinToString(" · ")
        card.addView(TextView(this).apply {
            text = details
            setTextColor(0xFF93A89E.toInt())
            textSize = 10f
            includeFontPadding = false
            setFontFeatureSettings("'tnum'")
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
            setPadding(0, dp(6), 0, 0)
        })
        card.addView(TextView(this).apply {
            text = group
            setTextColor(0xFF6F847B.toInt())
            textSize = 10f
            includeFontPadding = false
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
            setPadding(0, dp(3), 0, 0)
        })
        val expandedDetails = createExpandedDetails(entry, ::dp).apply {
            visibility = if (isExpanded) View.VISIBLE else View.GONE
        }
        fun toggleDetails() {
            val expanded = expandedDetails.visibility != View.VISIBLE
            TransitionManager.beginDelayedTransition(card, AutoTransition().apply {
                duration = 260
                interpolator = DecelerateInterpolator()
            })
            expandedDetails.visibility = if (expanded) View.VISIBLE else View.GONE
            expandedEntryId = if (expanded) entry.optInt("id", -1) else null
            chevron.animate()
                .rotation(if (expanded) 180f else 0f)
                .setDuration(240)
                .setInterpolator(DecelerateInterpolator())
                .start()
        }
        card.addView(expandedDetails)
        card.contentDescription = "Operación ${entry.nonNullText("symbol") ?: ""}, $side, $resultText. Toca para ver detalles."
        card.setOnClickListener { toggleDetails() }
        val params = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(9) }
        card.layoutParams = params
        return card
    }

    private fun outcomeBadge(entry: JSONObject): BadgeStyle {
        val events = entry.optJSONArray("events")
        val lastCloseEvent = events?.let { eventList ->
            (0 until eventList.length())
                .mapNotNull { eventList.optJSONObject(it) }
                .lastOrNull { it.nonNullText("type") in setOf("visionarios_closed", "tp_hit", "sl_hit") }
        }
        val raw = entry.nonNullText("close_reason")
            ?: lastCloseEvent?.nonNullText("outcome")
            ?: lastCloseEvent?.nonNullText("type")
        val normalized = raw.orEmpty()
            .uppercase(Locale.ROOT)
            .replace('_', ' ')
            .trim()
        val label = when {
            normalized.contains("CRUISE") || normalized.contains("CRUCERO") ||
                normalized.contains("TRAIL") -> "CRUCERO"
            normalized == "BE" || normalized.contains("BREAK EVEN") || normalized.contains("BREAKEVEN") -> "BE"
            normalized == "SL" || normalized.startsWith("SL ") ||
                normalized.contains("STOP LOSS") || normalized.contains(" BY SL") -> "SL"
            normalized == "TP" || normalized.startsWith("TP ") ||
                normalized.contains("TAKE PROFIT") || normalized.contains(" BY TP") -> "TP"
            normalized == "VISIONARIOS CLOSED" -> "CERRADA"
            normalized.isNotBlank() -> normalized.take(16)
            else -> "CERRADA"
        }
        return when (label) {
            "BE" -> BadgeStyle(label, 0xFFE5BF69.toInt(), 0xFF2F2818.toInt())
            "SL" -> BadgeStyle(label, 0xFFF07886.toInt(), 0xFF4F2229.toInt())
            "TP", "CRUCERO" -> BadgeStyle(label, 0xFF50DEA0.toInt(), 0xFF153629.toInt())
            else -> BadgeStyle(label, 0xFF93A89E.toInt(), 0xFF202B27.toInt())
        }
    }

    private fun createChip(style: BadgeStyle, textSize: Int): TextView =
        TextView(this).apply {
            text = style.label
            setTextColor(style.foreground)
            this.textSize = textSize.toFloat()
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
            setPadding(dp(5), dp(3), dp(5), dp(3))
            background = roundedBackground(style.background, 0, 5)
            maxLines = 1
        }

    private fun createExpandedDetails(
        entry: JSONObject,
        dp: (Int) -> Int,
    ): LinearLayout {
        val panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(12), 0, dp(2))
        }
        val details = entry.optJSONObject("details")
        val legs = details?.optJSONArray("legs") ?: JSONArray()
        val fields = mutableListOf<DetailField>()

        fun price(key: String): String {
            val value = details?.optDouble(key, Double.NaN) ?: Double.NaN
            return if (value.isFinite()) formatDetailNumber(value, 5) else "—"
        }

        fun prices(key: String): String {
            val values = details?.optJSONArray(key) ?: return "—"
            return (0 until values.length())
                .mapNotNull { index ->
                    val value = values.optDouble(index, Double.NaN)
                    if (value.isFinite()) formatDetailNumber(value, 5) else null
                }
                .joinToString(" / ")
                .ifBlank { "—" }
        }

        val initialLeg = (0 until legs.length())
            .map { legs.optJSONObject(it) }
            .filterNotNull()
            .firstOrNull { it.nonNullText("stage")?.equals("initial", ignoreCase = true) == true }
        val actualEntry = initialLeg?.optDouble("entry_price", Double.NaN) ?: Double.NaN
        if (details != null) {
            val plannedEntry = price("entry")
            if (plannedEntry != "—" || actualEntry.isFinite()) {
                fields += DetailField(
                    "ENTRADA",
                    plannedEntry.takeUnless { it == "—" }
                        ?: formatDetailNumber(actualEntry, 5),
                    0xFFE5BF69.toInt(),
                    if (actualEntry.isFinite()) {
                        "Ejec. ${formatDetailNumber(actualEntry, 5)}"
                    } else null,
                )
            }
            val stopLoss = price("entry_sl")
            if (stopLoss != "—") fields += DetailField("SL", stopLoss, 0xFFF07886.toInt())
            val targets = prices("targets")
            if (targets != "—") fields += DetailField("TP", targets, 0xFF50DEA0.toInt())

            val reentry = price("reentry")
            val reentryStop = price("reentry_sl")
            val reentryTargets = prices("reentry_targets")
            if (reentry != "—") fields += DetailField("REENTRADA", reentry, 0xFFE5BF69.toInt())
            if (reentryStop != "—") fields += DetailField("SL REENT.", reentryStop, 0xFFF07886.toInt())
            if (reentryTargets != "—") {
                fields += DetailField("TP REENT.", reentryTargets, 0xFF50DEA0.toInt())
            }
        }

        val closeReason = entry.nonNullText("close_reason")
        val events = entry.optJSONArray("events") ?: JSONArray()
        panel.addView(View(this).apply {
            setBackgroundColor(0xFF1C2C26.toInt())
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)))
        if (details == null && events.length() == 0) {
            panel.addView(detailSectionTitle("DETALLE", dp))
            panel.addView(detailBodyText(
                "Este registro no tiene detalle guardado. Las operaciones antiguas no se pueden reconstruir.",
                dp,
            ))
        } else {
            if (fields.isNotEmpty()) {
                panel.addView(detailSectionTitle("NIVELES DE LA SEÑAL", dp))
                fields.chunked(3).forEach { rowFields ->
                    val row = LinearLayout(this).apply {
                        orientation = LinearLayout.HORIZONTAL
                    }
                    rowFields.forEachIndexed { index, field ->
                        val params = LinearLayout.LayoutParams(
                            0,
                            ViewGroup.LayoutParams.WRAP_CONTENT,
                            1f,
                        ).apply {
                            if (index > 0) marginStart = dp(6)
                            bottomMargin = dp(6)
                        }
                        row.addView(detailFieldView(field, dp), params)
                    }
                    while (row.childCount < 3) {
                        row.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
                    }
                    panel.addView(row)
                }
            }
            if (legs.length() > 0) {
                panel.addView(detailSectionTitle("EJECUCIÓN", dp))
                for (index in 0 until legs.length()) {
                    val leg = legs.optJSONObject(index) ?: continue
                    panel.addView(executionLegCard(leg, details, dp), LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT,
                    ).apply { bottomMargin = dp(6) })
                }
            }
            if (!closeReason.isNullOrBlank()) {
                panel.addView(detailSectionTitle("CIERRE", dp))
                panel.addView(detailBodyText(closeReason, dp))
            }
            if (events.length() > 0) {
                panel.addView(detailSectionTitle("CRONOLOGÍA", dp))
                for (index in 0 until events.length()) {
                    val event = events.optJSONObject(index) ?: continue
                    val isLast = (index + 1 until events.length())
                        .none { events.optJSONObject(it)?.nonNullText("type") != null }
                    panel.addView(timelineRow(event, details, dp, isLast))
                }
            }
        }
        return panel
    }

    private fun executionLegCard(
        leg: JSONObject,
        details: JSONObject?,
        dp: (Int) -> Int,
    ): LinearLayout {
        val stage = leg.nonNullText("stage")
            ?.replaceFirstChar { if (it.isLowerCase()) it.titlecase(Locale.getDefault()) else it.toString() }
            ?: "Etapa"
        val volume = leg.optDouble("volume", Double.NaN)
        val title = buildString {
            append(stage)
            if (volume.isFinite()) append(" · ${formatDetailNumber(volume, 3)} lotes")
        }
        val exitReason = leg.nonNullText("exit_reason").orEmpty().uppercase(Locale.ROOT)
        val state = when {
            leg.optBoolean("pending", false) -> BadgeStyle("PENDIENTE", 0xFFE5BF69.toInt(), 0xFF2F2818.toInt())
            leg.optBoolean("cruise", false) -> BadgeStyle("TP TRAILING", 0xFF50DEA0.toInt(), 0xFF153629.toInt())
            leg.optBoolean("be_done", false) -> BadgeStyle("BE", 0xFFE5BF69.toInt(), 0xFF2F2818.toInt())
            exitReason.contains("SL") -> BadgeStyle("SL", 0xFFF07886.toInt(), 0xFF4F2229.toInt())
            exitReason.contains("TP") -> BadgeStyle("TP", 0xFF50DEA0.toInt(), 0xFF153629.toInt())
            !exitReason.isBlank() -> BadgeStyle(exitReason.take(12), 0xFF93A89E.toInt(), 0xFF202B27.toInt())
            else -> BadgeStyle("EJECUTADA", 0xFF50DEA0.toInt(), 0xFF153629.toInt())
        }
        val formatted = formatLegDetails(leg, details)
        val priceLine = formatted.substringAfter('\n', "").ifBlank { "Sin detalle de precios." }
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(9), dp(8), dp(9), dp(8))
            background = roundedBackground(0xFF0B1211.toInt(), 0xFF1E2E28.toInt(), 11)
            val heading = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            heading.addView(TextView(context).apply {
                text = title
                setTextColor(0xFFEDF4EF.toInt())
                textSize = 11f
                setTypeface(null, android.graphics.Typeface.BOLD)
                includeFontPadding = false
                maxLines = 1
                ellipsize = android.text.TextUtils.TruncateAt.END
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            heading.addView(createChip(state, 8))
            addView(heading)
            addView(TextView(context).apply {
                text = priceLine
                setTextColor(0xFF93A89E.toInt())
                textSize = 10f
                includeFontPadding = false
                setFontFeatureSettings("'tnum'")
                setPadding(0, dp(5), 0, 0)
            })
        }
    }

    private fun detailSectionTitle(text: String, dp: (Int) -> Int): TextView =
        TextView(this).apply {
            this.text = text
            setTextColor(0xFF6F847B.toInt())
            textSize = 10f
            setTypeface(null, android.graphics.Typeface.BOLD)
            letterSpacing = 0.06f
            includeFontPadding = false
            setPadding(0, dp(7), 0, dp(6))
        }

    private fun detailFieldView(field: DetailField, dp: (Int) -> Int): LinearLayout {
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundedBackground(0xFF0B1211.toInt(), 0xFF1E2E28.toInt(), 9)
            setPadding(dp(7), dp(7), dp(5), dp(7))
        }
        container.addView(View(this).apply {
            setBackgroundColor(field.accent)
        }, LinearLayout.LayoutParams(dp(2), ViewGroup.LayoutParams.MATCH_PARENT))
        val textColumn = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(6), 0, 0, 0)
        }
        textColumn.addView(TextView(this).apply {
            text = field.label
            setTextColor(0xFF6F847B.toInt())
            textSize = 9f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
            maxLines = 1
        })
        textColumn.addView(TextView(this).apply {
            text = field.value
            setTextColor(0xFFEDF4EF.toInt())
            textSize = 12f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
            setFontFeatureSettings("'tnum'")
            maxLines = 1
        })
        field.note?.let { note ->
            textColumn.addView(TextView(this).apply {
                text = note
                setTextColor(0xFF93A89E.toInt())
                textSize = 9f
                includeFontPadding = false
                maxLines = 1
            })
        }
        container.addView(
            textColumn,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        return container
    }

    private fun detailBodyText(text: String, dp: (Int) -> Int): TextView =
        TextView(this).apply {
            this.text = text
            setTextColor(0xFF93A89E.toInt())
            textSize = 11f
            includeFontPadding = false
            setPadding(0, 0, 0, dp(5))
        }

    private fun formatLegDetails(
        leg: JSONObject,
        details: JSONObject?,
    ): String {
        val stage = leg.nonNullText("stage")
            ?.replaceFirstChar { if (it.isLowerCase()) it.titlecase(Locale.getDefault()) else it.toString() }
            ?: "Etapa"
        val tpIndex = leg.optInt("tp_index", 0)
        val exitReason = leg.nonNullText("exit_reason").orEmpty()
        val volume = leg.optDouble("volume", Double.NaN)
        val entry = leg.optDouble("entry_price", Double.NaN)
        val exit = leg.optDouble("exit_price", Double.NaN)
        val sl = leg.optDouble("sl", Double.NaN)
        val tp = leg.optDouble("tp", Double.NaN)
        val profit = leg.optDouble("realized_profit", Double.NaN)
        val currency = details?.nonNullText("currency")
        val status = when {
            leg.optBoolean("pending", false) -> "Pendiente"
            leg.optBoolean("cruise", false) -> "Crucero"
            leg.optBoolean("be_done", false) -> "Break even aplicado"
            exitReason.isNotBlank() -> exitReason.uppercase(Locale.getDefault())
            else -> "En curso"
        }
        val title = buildString {
            append(stage)
            if (tpIndex > 0 && (exitReason.startsWith("TP", ignoreCase = true) ||
                    exitReason.contains("TAKE PROFIT", ignoreCase = true))
            ) append(" · TP$tpIndex")
            if (volume.isFinite()) append(" · ${formatDetailNumber(volume, 3)} lotes")
            append(" · $status")
        }
        val prices = buildList {
            if (entry.isFinite()) add("Entrada ${formatDetailNumber(entry, 5)}")
            if (sl.isFinite()) add("SL ${formatDetailNumber(sl, 5)}")
            if (tp.isFinite()) add("TP ${formatDetailNumber(tp, 5)}")
            if (exit.isFinite()) add("Salida ${formatDetailNumber(exit, 5)}")
            if (profit.isFinite()) {
                add("P/L ${formatMoneySigned(profit, currency)}")
            }
        }.joinToString(" · ")
        return if (prices.isBlank()) title else "$title\n$prices"
    }

    private fun timelineRow(
        event: JSONObject,
        details: JSONObject?,
        dp: (Int) -> Int,
        isLast: Boolean,
    ): LinearLayout {
        val type = event.nonNullText("type").orEmpty()
        val stage = event.nonNullText("stage")
        val title = when (type) {
            "opened" -> "Operación abierta"
            "visionarios_opened" -> if (event.optBoolean("pending", false)) "Entrada pendiente" else "Operación abierta"
            "visionarios_pending_filled" -> "Entrada pendiente activada"
            "visionarios_reentry_pending" -> "Reentrada pendiente"
            "visionarios_reentry_opened" -> "Reentrada ejecutada"
            "visionarios_be" -> "Break even aplicado"
            "visionarios_cruise" -> "Modo Crucero activado"
            "visionarios_leg_closed" -> "Cierre de ${stage ?: "etapa"}"
            "visionarios_closed" -> "Operación finalizada"
            "visionarios_expert_cancelled", "visionarios_reentry_cancelled" -> "Orden pendiente cancelada"
            "tp_hit" -> "Take profit alcanzado"
            "sl_hit" -> "Stop loss alcanzado"
            else -> "Evento de operación"
        }
        val parts = mutableListOf<String>()
        val tpIndex = event.optInt("tp_index", 0)
        val outcome = event.nonNullText("outcome")
        val takeProfitReached = type == "tp_hit" ||
            outcome?.startsWith("TP", ignoreCase = true) == true ||
            outcome?.contains("TAKE PROFIT", ignoreCase = true) == true
        if (tpIndex > 0 && takeProfitReached) parts += "TP$tpIndex"
        val volume = event.optDouble("volume", Double.NaN)
        if (volume.isFinite()) parts += "${formatDetailNumber(volume, 3)} lotes"
        val entry = event.optDouble("entry_price", Double.NaN)
        val exit = event.optDouble("exit_price", Double.NaN)
        if (entry.isFinite()) parts += "Entrada ${formatDetailNumber(entry, 5)}"
        if (exit.isFinite()) parts += "Salida ${formatDetailNumber(exit, 5)}"
        val profit = event.optDouble("profit", Double.NaN)
        if (profit.isFinite()) {
            val currency = details?.nonNullText("currency")
            parts += formatMoneySigned(profit, currency)
        }
        val pips = event.optDouble("pips", Double.NaN)
        if (pips.isFinite()) parts += "${formatSigned(pips, 1)} pips"
        outcome?.takeUnless {
            tpIndex > 0 && takeProfitReached &&
                (it.startsWith("TP", ignoreCase = true) || it.contains("TAKE PROFIT", ignoreCase = true))
        }?.let(parts::add)

        val eventColor = when (type) {
            "visionarios_be" -> 0xFFE5BF69.toInt()
            "sl_hit" -> 0xFFF07886.toInt()
            "visionarios_cruise", "tp_hit" -> 0xFF50DEA0.toInt()
            "visionarios_closed" -> metricColor(event.optDouble("profit", Double.NaN))
            "visionarios_expert_cancelled", "visionarios_reentry_cancelled" -> 0xFFE5BF69.toInt()
            else -> 0xFF50DEA0.toInt()
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.TOP
            setPadding(0, dp(1), 0, dp(9))
        }
        val marker = FrameLayout(this)
        if (!isLast) {
            marker.addView(View(this).apply {
                setBackgroundColor(0xFF243731.toInt())
            }, FrameLayout.LayoutParams(dp(1), ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER_HORIZONTAL))
        }
        marker.addView(View(this).apply {
            background = ovalBackground(eventColor)
        }, FrameLayout.LayoutParams(dp(8), dp(8), Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply {
            topMargin = dp(2)
        })
        row.addView(marker, LinearLayout.LayoutParams(dp(14), ViewGroup.LayoutParams.MATCH_PARENT))
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        content.addView(TextView(this).apply {
            text = title
            setTextColor(0xFFEDF4EF.toInt())
            textSize = 11f
            setTypeface(null, android.graphics.Typeface.BOLD)
            includeFontPadding = false
        })
        val timestamp = event.nonNullText("occurred_at")?.let(::formatTimestamp)
        val subtitle = listOfNotNull(
            parts.joinToString(" · ").takeIf { it.isNotBlank() },
            timestamp,
        ).joinToString("  ·  ")
        if (subtitle.isNotBlank()) {
            content.addView(TextView(this).apply {
                text = subtitle
                setTextColor(0xFF93A89E.toInt())
                textSize = 10f
                includeFontPadding = false
                setFontFeatureSettings("'tnum'")
            })
        }
        row.addView(content)
        return row
    }

    private fun formatDetailNumber(value: Double, maximumFractionDigits: Int): String {
        return java.text.NumberFormat.getNumberInstance(Locale.getDefault()).apply {
            minimumFractionDigits = 2
            this.maximumFractionDigits = maximumFractionDigits
        }.format(value)
    }

    private fun setHistoryStatus(message: String, color: Int, meta: String) {
        status.text = message
        status.contentDescription = message
        status.setTextColor(color)
        statusDot.background = ovalBackground(color)
        statusMeta.text = meta
    }

    private fun stylePageButton(button: Button) {
        button.textSize = 9f
        button.setTextColor(0xFFEDF4EF.toInt())
        button.setTypeface(null, android.graphics.Typeface.BOLD)
        button.isAllCaps = false
        button.minWidth = 0
        button.minimumHeight = 0
        button.setPadding(dp(7), dp(6), dp(7), dp(6))
        button.background = roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 9)
    }

    private fun roundedBackground(fill: Int, stroke: Int, radiusDp: Int): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radiusDp).toFloat()
            setColor(fill)
            if (stroke != 0) setStroke(dp(1), stroke)
        }

    private fun rippleForeground(radiusDp: Int): RippleDrawable =
        RippleDrawable(
            ColorStateList.valueOf(0x3350DEA0),
            null,
            roundedBackground(0xFFFFFFFF.toInt(), 0, radiusDp),
        )

    private fun ovalBackground(color: Int): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(color)
        }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt()

    private fun formatMoneySigned(value: Double, currencyCode: String?): String {
        val number = java.text.NumberFormat.getNumberInstance(Locale.getDefault()).apply {
            minimumFractionDigits = 2
            maximumFractionDigits = 2
        }.format(kotlin.math.abs(value))
        val sign = if (value >= 0) "+" else "-"
        val symbol = when (currencyCode?.uppercase(Locale.ROOT)) {
            "USD" -> "$"
            "EUR" -> "€"
            "GBP" -> "£"
            "JPY" -> "¥"
            else -> null
        }
        return if (symbol != null) {
            "$sign$symbol$number"
        } else {
            "$sign$number${currencyCode?.let { " $it" }.orEmpty()}"
        }
    }

    private fun formatCloseDate(value: String?): String {
        if (value.isNullOrBlank()) return "Fecha n/d"
        return try {
            DateTimeFormatter.ofPattern("d MMM · HH:mm", Locale.getDefault())
                .format(OffsetDateTime.parse(value))
        } catch (_: java.time.format.DateTimeParseException) {
            try {
                val localDateTime = java.time.LocalDateTime.parse(
                    value.replace(' ', 'T').take(19),
                )
                DateTimeFormatter.ofPattern("d MMM · HH:mm", Locale.getDefault())
                    .format(localDateTime)
            } catch (_: java.time.format.DateTimeParseException) {
                value.replace('T', ' ').take(16)
            }
        }
    }

    private fun renderSummary() {
        summaryViews.forEach { views ->
            val active = periodFilter == views.key
            views.card.background = if (active) {
                GradientDrawable(
                    GradientDrawable.Orientation.TL_BR,
                    intArrayOf(0xFF153629.toInt(), 0xFF101817.toInt()),
                ).apply {
                    cornerRadius = dp(12).toFloat()
                    setStroke(dp(1), 0x8C50DEA0.toInt())
                }
            } else {
                roundedBackground(0xFF101817.toInt(), 0xFF243731.toInt(), 12)
            }
            views.title.setTextColor(if (active) 0xFFEDF4EF.toInt() else 0xFF93A89E.toInt())
            val title = periodTitle(views.key)
            views.card.contentDescription = if (periodFilter == views.key) {
                "Filtro por $title activo. Toca para ver todo el historial."
            } else {
                "Filtrar historial por $title."
            }
            val values = summary?.optJSONObject(views.key)
            if (values == null) {
                views.profit.text = "—"
                views.pips.text = "—"
                views.note.text = ""
                views.profit.setTextColor(0xFF6F847B.toInt())
                views.pips.setTextColor(0xFF6F847B.toInt())
                return@forEach
            }
            val profit = values.optDouble("profit", Double.NaN)
            val pips = values.optDouble("pips", Double.NaN)
            val currency = values.optString("currency").takeUnless { it.isBlank() || it == "null" }
            views.profit.text = if (profit.isFinite()) {
                formatMoneySigned(profit, currency)
            } else {
                "—"
            }
            views.pips.text = if (pips.isFinite()) {
                "${formatSigned(pips, 1)} pips"
            } else {
                "—"
            }
            val colorMetric = if (profit.isFinite() && profit != 0.0) profit else pips
            val color = metricColor(colorMetric)
            views.profit.setTextColor(color)
            views.pips.setTextColor(color)
            val partial = values.optInt("missing", 0) > 0
                || (summary?.optInt("unattributed", 0) ?: 0) > 0
            views.note.text = if (partial) "Parcial" else ""
        }
    }

    private fun metricColor(value: Double): Int = when {
        !value.isFinite() -> 0xFF6F847B.toInt()
        value > 0 -> 0xFF50DEA0.toInt()
        value < 0 -> 0xFFF07886.toInt()
        else -> 0xFF93A89E.toInt()
    }

    private fun formatSigned(value: Double, maximumFractionDigits: Int): String {
        val formatter = java.text.NumberFormat.getNumberInstance(Locale.getDefault()).apply {
            minimumFractionDigits = when (maximumFractionDigits) {
                1 -> 1
                2 -> 2
                else -> 0
            }
            this.maximumFractionDigits = maximumFractionDigits
        }
        val sign = if (value >= 0) "+" else "-"
        return sign + formatter.format(kotlin.math.abs(value))
    }

    private fun formatTimestamp(value: String?): String {
        if (value == null) return "Fecha n/d"
        return try {
            DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss", Locale.getDefault())
                .format(OffsetDateTime.parse(value))
        } catch (_: java.time.format.DateTimeParseException) {
            value.replace('T', ' ').take(19)
        }
    }

    private fun JSONObject.nonNullText(key: String): String? {
        return optString(key).takeUnless { it.isBlank() || it.equals("null", ignoreCase = true) }
    }

    companion object {
        private const val CACHE_FILE = "trade_history_cache.json"
    }
}
