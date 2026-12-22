package com.orotradewidget

import android.app.Activity
import android.os.Bundle
import android.util.AtomicFile
import android.view.Gravity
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
import java.util.concurrent.Executors

class HistoryActivity : Activity() {
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var status: TextView
    private lateinit var pageInfo: TextView
    private lateinit var entriesList: LinearLayout
    private lateinit var previousButton: Button
    private lateinit var nextButton: Button
    private lateinit var refreshButton: Button
    private var entries = JSONArray()
    private var page = 0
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

    private fun loadCachedHistory() {
        val cache = AtomicFile(File(filesDir, CACHE_FILE))
        val saved = try {
            cache.openRead().bufferedReader(Charsets.UTF_8).use { it.readText() }
        } catch (_: FileNotFoundException) {
            entries = JSONArray()
            status.text = "Aún no hay historial sincronizado en este teléfono."
            renderPage()
            return
        } catch (_: IOException) {
            entries = JSONArray()
            status.text = "No se pudo leer la copia local del historial."
            renderPage()
            return
        }
        try {
            val root = JSONObject(saved)
            entries = root.optJSONArray("entries") ?: JSONArray()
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
                if (cachedCount > allEntries.length()) {
                    throw IllegalStateException("El PC tiene menos registros que la copia local; se conserva la copia guardada.")
                }
                val syncedAt = java.text.SimpleDateFormat(
                    "yyyy-MM-dd HH:mm:ss",
                    java.util.Locale.getDefault(),
                ).format(java.util.Date())
                saveHistoryCache(allEntries, syncedAt)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    entries = allEntries
                    page = 0
                    status.text = "Historial completo sincronizado · ${entries.length()} registros · $syncedAt"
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

    private fun saveHistoryCache(history: JSONArray, syncedAt: String) {
        val cache = AtomicFile(File(filesDir, CACHE_FILE))
        val stream = cache.startWrite()
        try {
            val content = JSONObject()
                .put("synced_at", syncedAt)
                .put("entries", history)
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
        val pageSize = 20
        val start = page * pageSize
        val end = minOf(start + pageSize, entries.length())
        if (entries.length() == 0) {
            entriesList.addView(TextView(this).apply {
                text = "No hay operaciones registradas."
                setTextColor(0xFFB4ADC3.toInt())
                textSize = 15f
                setPadding(0, 12, 0, 12)
            })
        } else {
            for (index in start until end) {
                entriesList.addView(createEntryCard(entries.getJSONObject(index)))
            }
        }
        previousButton.isEnabled = page > 0
        nextButton.isEnabled = end < entries.length()
        pageInfo.text = if (entries.length() == 0) {
            "0 registros"
        } else {
            "${entries.length()} registros · página ${page + 1} de ${(entries.length() + pageSize - 1) / pageSize}"
        }
    }

    private fun createEntryCard(entry: JSONObject): LinearLayout {
        val density = resources.displayMetrics.density
        fun dp(value: Int) = (value * density).toInt()
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(14))
            setBackgroundColor(0xFF17141F.toInt())
        }
        val side = entry.optString("side", "—")
        val group = entry.optString("group_name", "Señal")
        card.addView(TextView(this).apply {
            text = "$side · $group"
            setTextColor(if (side == "BUY") 0xFF49E3A0.toInt() else 0xFFFF7894.toInt())
            textSize = 16f
            setTypeface(null, android.graphics.Typeface.BOLD)
        })
        val timestamp = entry.optString("signal_at", "").replace('T', ' ').take(19)
        val execution = when (entry.optString("execution_status")) {
            "executed" -> "Ejecutada"
            "ignored" -> "Ignorada"
            else -> "Pendiente"
        }
        val trade = when (entry.optString("trade_status")) {
            "in_progress" -> "En curso"
            "closed" -> "Cerrada"
            "pending" -> "Esperando ejecución"
            else -> ""
        }
        val details = listOf(timestamp, execution, trade, entry.optString("progress"))
            .filter { it.isNotBlank() }
            .joinToString(" · ")
        card.addView(TextView(this).apply {
            text = details
            setTextColor(0xFFC8C2D7.toInt())
            textSize = 13f
            setPadding(0, dp(6), 0, 0)
        })
        val reason = entry.optString("close_reason").ifBlank {
            entry.optString("execution_reason")
        }
        if (reason.isNotBlank()) {
            card.addView(TextView(this).apply {
                text = reason
                setTextColor(0xFFB4ADC3.toInt())
                textSize = 13f
                setPadding(0, dp(5), 0, 0)
            })
        }
        val params = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(10) }
        card.layoutParams = params
        return card
    }

    companion object {
        private const val CACHE_FILE = "trade_history_cache.json"
    }
}
