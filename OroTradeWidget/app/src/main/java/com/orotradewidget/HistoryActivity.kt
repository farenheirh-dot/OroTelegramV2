package com.orotradewidget

import android.app.Activity
import android.os.Bundle
import android.util.AtomicFile
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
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
        val profit: TextView,
        val pips: TextView,
        val note: TextView,
    )

    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var status: TextView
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
        val density = resources.displayMetrics.density
        fun dp(value: Int) = (value * density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(18), dp(20), dp(20))
            setBackgroundColor(0xFF0A0910.toInt())
        }
        root.addView(TextView(this).apply {
            text = "Historial de operaciones"
            setTextColor(0xFFF5F1FF.toInt())
            textSize = 23f
            setTypeface(null, android.graphics.Typeface.BOLD)
        })
        status = TextView(this).apply {
            setTextColor(0xFFE8C977.toInt())
            textSize = 13f
            setPadding(0, dp(8), 0, dp(6))
        }
        root.addView(status)
        root.addView(createSummaryRow { value -> dp(value) })
        pageInfo = TextView(this).apply {
            setTextColor(0xFF8F879E.toInt())
            textSize = 12f
            setPadding(0, dp(4), 0, dp(6))
        }
        refreshButton = Button(this).apply {
            text = "Sincronizar historial"
            setOnClickListener { syncHistory() }
        }
        root.addView(refreshButton)

        val navigation = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        previousButton = Button(this).apply {
            text = "Más recientes"
            isEnabled = false
            setOnClickListener { showPage(page - 1) }
        }
        nextButton = Button(this).apply {
            text = "Más antiguos"
            isEnabled = false
            setOnClickListener { showPage(page + 1) }
        }
        navigation.addView(previousButton, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        navigation.addView(nextButton, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        root.addView(navigation)
        root.addView(pageInfo)

        entriesList = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(8), 0, 0)
        }
        root.addView(entriesList)

        return ScrollView(this).apply { addView(root) }
    }

    private fun createSummaryRow(dp: (Int) -> Int): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(4), 0, dp(8))
        }
        listOf("day" to "Día", "week" to "Semana", "month" to "Mes").forEachIndexed { index, (key, title) ->
            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(9), dp(10), dp(7), dp(10))
                setBackgroundColor(0xFF17141F.toInt())
                isClickable = true
                isFocusable = true
                foreground = getDrawable(android.R.drawable.list_selector_background)
            }
            card.addView(TextView(this).apply {
                text = title
                setTextColor(0xFFB4ADC3.toInt())
                textSize = 12f
                setTypeface(null, android.graphics.Typeface.BOLD)
            })
            val profit = TextView(this).apply {
                text = "—"
                textSize = 12f
                setPadding(0, dp(5), 0, 0)
            }
            val pips = TextView(this).apply {
                text = "—"
                textSize = 11f
            }
            val note = TextView(this).apply {
                textSize = 9f
                setTextColor(0xFFE8C977.toInt())
            }
            card.addView(profit)
            card.addView(pips)
            card.addView(note)
            val params = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            if (index > 0) params.leftMargin = dp(6)
            row.addView(card, params)
            card.setOnClickListener {
                periodFilter = if (periodFilter == key) null else key
                page = 0
                renderPage()
            }
            summaryViews.add(SummaryViews(key, card, profit, pips, note))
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
            status.text = "Aún no hay historial sincronizado en este teléfono."
            renderPage()
            return
        } catch (_: IOException) {
            entries = JSONArray()
            summary = null
            status.text = "No se pudo leer la copia local del historial."
            renderPage()
            return
        }
        try {
            val root = JSONObject(saved)
            entries = closedOperations(root.optJSONArray("entries") ?: JSONArray())
            summary = root.optJSONObject("summary")
            val syncedAt = root.optString("synced_at", "")
            status.text = if (syncedAt.isBlank()) {
                "Historial guardado en este teléfono."
            } else {
                "Copia local · sincronizada $syncedAt"
            }
            renderPage()
        } catch (_: JSONException) {
            status.text = "No se pudo leer la copia local del historial."
            entries = JSONArray()
            summary = null
            renderPage()
        }
    }

    private fun syncHistory() {
        if (syncing) return
        syncing = true
        refreshButton.isEnabled = false
        status.text = "Sincronizando todo el historial…"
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
                    status.text = "Historial sincronizado · ${entries.length()} operaciones cerradas · $syncedAt"
                    finishSync()
                    renderPage()
                }
            } catch (error: Exception) {
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    status.text = if (entries.length() > 0) {
                        "${error.message ?: "No se pudo sincronizar"} · conservando ${entries.length()} registros guardados."
                    } else {
                        error.message ?: "No se pudo sincronizar el historial."
                    }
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
    }

    private fun showPage(requestedPage: Int) {
        page = requestedPage.coerceAtLeast(0)
        renderPage()
    }

    private fun renderPage() {
        entriesList.removeAllViews()
        renderSummary()
        val pageSize = 20
        val visibleEntries = filteredEntries()
        val totalPages = ((visibleEntries.size + pageSize - 1) / pageSize).coerceAtLeast(1)
        page = page.coerceIn(0, totalPages - 1)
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
                setTextColor(0xFFB4ADC3.toInt())
                textSize = 15f
                setPadding(0, 12, 0, 12)
            })
        } else {
            for (index in start until end) {
                entriesList.addView(createEntryCard(visibleEntries[index]))
            }
        }
        previousButton.isEnabled = page > 0
        nextButton.isEnabled = end < visibleEntries.size
        pageInfo.text = if (visibleEntries.isEmpty()) {
            "0 registros"
        } else {
            val filterLabel = periodFilter?.let { "${periodTitle(it)} · " }.orEmpty()
            "$filterLabel${visibleEntries.size} registros · página ${page + 1} de ${totalPages}"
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

    private fun createEntryCard(entry: JSONObject): LinearLayout {
        val density = resources.displayMetrics.density
        fun dp(value: Int) = (value * density).toInt()
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(14))
            setBackgroundColor(0xFF17141F.toInt())
        }
        val side = entry.nonNullText("side") ?: "—"
        val profit = entry.optDouble("realized_profit", Double.NaN)
        val pips = entry.optDouble("realized_pips", Double.NaN)
        val currency = entry.nonNullText("currency")
        val amountText = if (profit.isFinite()) {
            "${formatSigned(profit, 2)}${currency?.let { " $it" }.orEmpty()}"
        } else {
            "P/L n/d"
        }
        val pipsText = if (pips.isFinite()) "${formatSigned(pips, 2)} pips" else "pips n/d"
        val resultText = if (profit.isFinite() || pips.isFinite()) {
            "$amountText ($pipsText)"
        } else {
            "Resultado n/d"
        }
        val colorMetric = if (profit.isFinite() && profit != 0.0) profit else pips
        val resultColor = metricColor(colorMetric)
        val heading = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val symbolAndSide = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        symbolAndSide.addView(TextView(this).apply {
            text = entry.nonNullText("symbol") ?: "PAR n/d"
            setTextColor(0xFFE8C977.toInt())
            textSize = 11f
            setTypeface(null, android.graphics.Typeface.BOLD)
            setPadding(0, 0, dp(7), 0)
        })
        symbolAndSide.addView(TextView(this).apply {
            text = side
            setTextColor(0xFFF5F1FF.toInt())
            textSize = 16f
            setTypeface(null, android.graphics.Typeface.BOLD)
        })
        heading.addView(
            symbolAndSide,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )
        val resultView = TextView(this).apply {
            text = "$resultText  ▾"
            setTextColor(resultColor)
            textSize = 13f
            setTypeface(null, android.graphics.Typeface.BOLD)
            gravity = Gravity.END
            isClickable = true
            isFocusable = true
            contentDescription = "Mostrar detalle de $resultText"
        }
        heading.addView(resultView)
        card.addView(heading)

        val closedAt = entry.nonNullText("closed_at")
        val timestamp = closedAt?.let { "Cierre: ${formatTimestamp(it)}" }
            ?: formatTimestamp(entry.nonNullText("signal_at"))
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
            setTextColor(0xFFC8C2D7.toInt())
            textSize = 13f
            setPadding(0, dp(7), 0, 0)
        })
        card.addView(TextView(this).apply {
            text = "Grupo: $group"
            setTextColor(0xFFC8C2D7.toInt())
            textSize = 13f
            setPadding(0, dp(3), 0, 0)
        })
        val expandedDetails = createExpandedDetails(entry) { value -> dp(value) }.apply {
            visibility = View.GONE
        }
        resultView.setOnClickListener {
            val expanded = expandedDetails.visibility != View.VISIBLE
            expandedDetails.visibility = if (expanded) View.VISIBLE else View.GONE
            resultView.text = "$resultText  ${if (expanded) "▴" else "▾"}"
            resultView.contentDescription = if (expanded) {
                "Ocultar detalle de $resultText"
            } else {
                "Mostrar detalle de $resultText"
            }
        }
        card.addView(expandedDetails)
        val params = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(10) }
        card.layoutParams = params
        return card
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
                    0xFFE8C977.toInt(),
                    if (actualEntry.isFinite()) {
                        "Ejecutada: ${formatDetailNumber(actualEntry, 5)}"
                    } else null,
                )
            }
            val stopLoss = price("entry_sl")
            if (stopLoss != "—") fields += DetailField("STOP LOSS", stopLoss, 0xFFFF7894.toInt())
            val targets = prices("targets")
            if (targets != "—") fields += DetailField("TAKE PROFIT", targets, 0xFF49E3A0.toInt())

            val reentry = price("reentry")
            val reentryStop = price("reentry_sl")
            val reentryTargets = prices("reentry_targets")
            if (reentry != "—") fields += DetailField("REENTRADA", reentry, 0xFFE8C977.toInt())
            if (reentryStop != "—") fields += DetailField("SL REENTRADA", reentryStop, 0xFFFF7894.toInt())
            if (reentryTargets != "—") {
                fields += DetailField("TP REENTRADA", reentryTargets, 0xFF49E3A0.toInt())
            }
        }

        val closeReason = entry.nonNullText("close_reason")
        val events = entry.optJSONArray("events") ?: JSONArray()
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
                    panel.addView(detailBodyText(formatLegDetails(leg, details), dp))
                }
            }
            if (!closeReason.isNullOrBlank()) {
                panel.addView(detailBodyText("Cierre: $closeReason", dp))
            }
            if (events.length() > 0) {
                panel.addView(detailSectionTitle("CRONOLOGÍA", dp))
                for (index in 0 until events.length()) {
                    val event = events.optJSONObject(index) ?: continue
                    panel.addView(timelineRow(event, details, dp))
                }
            }
        }
        return panel
    }

    private fun detailSectionTitle(text: String, dp: (Int) -> Int): TextView =
        TextView(this).apply {
            this.text = text
            setTextColor(0xFF8F879E.toInt())
            textSize = 10f
            setTypeface(null, android.graphics.Typeface.BOLD)
            setPadding(0, dp(7), 0, dp(6))
        }

    private fun detailFieldView(field: DetailField, dp: (Int) -> Int): LinearLayout {
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(0xFF100E16.toInt())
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
            setTextColor(0xFF8F879E.toInt())
            textSize = 9f
            setTypeface(null, android.graphics.Typeface.BOLD)
            maxLines = 1
        })
        textColumn.addView(TextView(this).apply {
            text = field.value
            setTextColor(0xFFF5F1FF.toInt())
            textSize = 12f
            setTypeface(null, android.graphics.Typeface.BOLD)
            maxLines = 1
        })
        field.note?.let { note ->
            textColumn.addView(TextView(this).apply {
                text = note
                setTextColor(0xFFC8C2D7.toInt())
                textSize = 9f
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
            setTextColor(0xFFC8C2D7.toInt())
            textSize = 11f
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
            !leg.nonNullText("exit_reason").isNullOrBlank() ->
                leg.nonNullText("exit_reason")!!.uppercase(Locale.getDefault())
            else -> "En curso"
        }
        val title = buildString {
            append(stage)
            if (tpIndex > 0) append(" · TP$tpIndex")
            if (volume.isFinite()) append(" · ${formatDetailNumber(volume, 3)} lotes")
            append(" · $status")
        }
        val prices = buildList {
            if (entry.isFinite()) add("Entrada ${formatDetailNumber(entry, 5)}")
            if (sl.isFinite()) add("SL ${formatDetailNumber(sl, 5)}")
            if (tp.isFinite()) add("TP ${formatDetailNumber(tp, 5)}")
            if (exit.isFinite()) add("Salida ${formatDetailNumber(exit, 5)}")
            if (profit.isFinite()) {
                add("P/L ${formatSigned(profit, 2)}${currency?.let { " $it" }.orEmpty()}")
            }
        }.joinToString(" · ")
        return if (prices.isBlank()) title else "$title\n$prices"
    }

    private fun timelineRow(
        event: JSONObject,
        details: JSONObject?,
        dp: (Int) -> Int,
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
        if (tpIndex > 0) parts += "TP$tpIndex"
        val volume = event.optDouble("volume", Double.NaN)
        if (volume.isFinite()) parts += "${formatDetailNumber(volume, 3)} lotes"
        val entry = event.optDouble("entry_price", Double.NaN)
        val exit = event.optDouble("exit_price", Double.NaN)
        if (entry.isFinite()) parts += "Entrada ${formatDetailNumber(entry, 5)}"
        if (exit.isFinite()) parts += "Salida ${formatDetailNumber(exit, 5)}"
        val profit = event.optDouble("profit", Double.NaN)
        if (profit.isFinite()) {
            val currency = details?.nonNullText("currency")
            parts += "${formatSigned(profit, 2)}${currency?.let { " $it" }.orEmpty()}"
        }
        val pips = event.optDouble("pips", Double.NaN)
        if (pips.isFinite()) parts += "${formatSigned(pips, 2)} pips"
        event.nonNullText("outcome")?.let(parts::add)

        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.TOP
            setPadding(0, dp(2), 0, dp(7))
        }
        row.addView(TextView(this).apply {
            text = "●"
            setTextColor(when (type) {
                "visionarios_be", "visionarios_cruise", "tp_hit", "visionarios_closed" -> 0xFF49E3A0.toInt()
                "sl_hit" -> 0xFFFF7894.toInt()
                else -> 0xFFE8C977.toInt()
            })
            textSize = 10f
            setPadding(0, 0, dp(7), 0)
        })
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        content.addView(TextView(this).apply {
            text = title
            setTextColor(0xFFF5F1FF.toInt())
            textSize = 11f
            setTypeface(null, android.graphics.Typeface.BOLD)
        })
        val timestamp = event.nonNullText("occurred_at")?.let(::formatTimestamp)
        val subtitle = listOfNotNull(
            parts.joinToString(" · ").takeIf { it.isNotBlank() },
            timestamp,
        ).joinToString("  ·  ")
        if (subtitle.isNotBlank()) {
            content.addView(TextView(this).apply {
                text = subtitle
                setTextColor(0xFFB4ADC3.toInt())
                textSize = 10f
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

    private fun renderSummary() {
        summaryViews.forEach { views ->
            views.card.setBackgroundColor(
                if (periodFilter == views.key) 0xFF312A40.toInt() else 0xFF17141F.toInt(),
            )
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
                views.profit.setTextColor(0xFF8F879E.toInt())
                views.pips.setTextColor(0xFF8F879E.toInt())
                return@forEach
            }
            val profit = values.optDouble("profit", Double.NaN)
            val pips = values.optDouble("pips", Double.NaN)
            val currency = values.optString("currency").takeUnless { it.isBlank() || it == "null" }
            views.profit.text = if (profit.isFinite()) {
                "${formatSigned(profit, 2)}${currency?.let { " $it" }.orEmpty()}"
            } else {
                "—"
            }
            views.pips.text = if (pips.isFinite()) {
                "${formatSigned(pips, 2)} pips"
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
        !value.isFinite() -> 0xFF8F879E.toInt()
        value > 0 -> 0xFF49E3A0.toInt()
        value < 0 -> 0xFFFF7894.toInt()
        else -> 0xFFB4ADC3.toInt()
    }

    private fun formatSigned(value: Double, maximumFractionDigits: Int): String {
        val formatter = java.text.NumberFormat.getNumberInstance(Locale.getDefault()).apply {
            minimumFractionDigits = if (maximumFractionDigits == 2) 2 else 0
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
