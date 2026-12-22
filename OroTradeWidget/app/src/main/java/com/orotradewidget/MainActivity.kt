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
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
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
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var status: TextView
    private lateinit var list: LinearLayout
    private val lastProfits = mutableMapOf<String, Double>()
    private val profitAnimators = mutableMapOf<String, ValueAnimator>()
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private var pendingInstall: File? = null
    private lateinit var updateButton: Button
    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) { renderSaved() }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
        status = findViewById(R.id.status_text)
        list = findViewById(R.id.trades_container)
        updateButton = findViewById(R.id.update_button)
        findViewById<TextView>(R.id.version_text).text = "Versión ${BuildConfig.VERSION_NAME}"
        updateButton.setOnClickListener { checkForUpdate() }
        findViewById<Button>(R.id.history_button).setOnClickListener {
            startActivity(Intent(this, HistoryActivity::class.java))
        }
        findViewById<Button>(R.id.widget_appearance_button).setOnClickListener {
            showWidgetAppearance()
        }
        findViewById<Button>(R.id.connect_button).setOnClickListener {
            val host = prefs.getString(MonitorService.HOST, "").orEmpty()
            val token = prefs.getString(MonitorService.TOKEN, "").orEmpty()
            if (host.isBlank() || token.isBlank()) {
                showConnectionSettings()
                return@setOnClickListener
            }
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 42)
            } else startMonitor()
        }
        findViewById<Button>(R.id.stop_button).setOnClickListener { stopService(Intent(this, MonitorService::class.java)); status.text = "Seguimiento detenido" }
        findViewById<Button>(R.id.config_button).setOnClickListener { showConnectionSettings() }
        renderSaved()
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
        status.text = "Conectando con MT5…"
    }

    private fun renderSaved() {
        val raw = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE).getString(MonitorService.SNAPSHOT, "") ?: ""
        val root = try { JSONObject(raw) } catch (_: Exception) { JSONObject() }
        if (root.length() == 0) return
        status.text = when {
            !root.optBoolean("ok", false) -> root.optString("error", "Sin conexión")
            !WidgetAppearance.isSnapshotFresh(root) -> "MT5 · datos desactualizados; comprobando conexión…"
            else -> "MT5 en vivo · cuenta ${root.optString("account")} · actualizado ${root.optString("updated")}"
        }
        list.removeAllViews()
        val trades = root.optJSONArray("trades") ?: JSONArray()
        val currency = root.optString("currency", "USD")
        val activeTickets = mutableSetOf<String>()
        if (trades.length() == 0 && root.optBoolean("ok", false)) {
            val empty = TextView(this); empty.text = "No hay operaciones ni órdenes pendientes."; empty.setTextColor(0xFFB4ADC3.toInt()); empty.textSize = 15f; empty.setPadding(4, 14, 4, 14); list.addView(empty)
        }
        for (i in 0 until trades.length()) {
            val t = Trade.fromJson(trades.getJSONObject(i))
            activeTickets.add(t.ticket)
            val card = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(16, 14, 16, 14); background = getDrawable(R.drawable.card_bg) }
            val heading = TextView(this).apply { text = "${t.side} · ${t.symbol} · ${t.phaseText()} · ${t.status}"; setTextColor(0xFFF5F1FF.toInt()); textSize = 16f; setTypeface(null, android.graphics.Typeface.BOLD) }
            val previousProfit = lastProfits.put(t.ticket, t.profit)
            val initialProfit = previousProfit ?: t.profit
            val detail = TextView(this).apply {
                text = "${t.volume} lotes  ·  ${initialProfit.moneyText()} $currency ${t.profitTrendArrow()}"
                contentDescription = "${t.volume} lotes · ${initialProfit.moneyText()} $currency · ${t.profitTrendDescription()}"
                setTextColor(if (initialProfit >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt())
                textSize = 14f
                setPadding(0, 7, 0, 0)
            }
            val line = ImageView(this).apply { setImageBitmap(TradeLineRenderer.render(this@MainActivity, t)); layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, (24 * resources.displayMetrics.density).toInt()).apply { topMargin = 10 } }
            val levels = TextView(this).apply {
                val entryLine = if (t.showEntry) "Entrada ${t.formatPrice(t.entry)}     " else ""
                val targetLine = if (t.phase == "cruise") "" else "\n${t.targetText()}"
                text = "${t.stopText()}     $entryLine${t.marketText()}$targetLine"
                setTextColor(0xFFC8C2D7.toInt()); textSize = 13f; setPadding(0, 7, 0, 0)
            }
            card.addView(heading); card.addView(detail); card.addView(line); card.addView(levels)
            val lp = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT); lp.bottomMargin = (12 * resources.displayMetrics.density).toInt(); list.addView(card, lp)
            if (previousProfit != null && previousProfit != t.profit) {
                animateProfit(t.ticket, detail, previousProfit, t.profit, currency, t.volume, t.profitTrend)
            }
        }
        lastProfits.keys.retainAll(activeTickets)
    }

    private fun animateProfit(
        ticket: String,
        view: TextView,
        from: Double,
        to: Double,
        currency: String,
        volume: Double,
        trend: String,
    ) {
        profitAnimators.remove(ticket)?.cancel()
        val oldColor = if (from >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt()
        val newColor = if (to >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt()
        val arrow = when (trend) {
            "up" -> "↑"
            "down" -> "↓"
            else -> "→"
        }
        val animator = ValueAnimator.ofFloat(from.toFloat(), to.toFloat()).apply {
            duration = 450
            addUpdateListener {
                val value = it.animatedValue as Float
                view.text = "$volume lotes  ·  ${value.toDouble().moneyText()} $currency $arrow"
                view.setTextColor(ArgbEvaluator().evaluate(it.animatedFraction, oldColor, newColor) as Int)
            }
        }
        profitAnimators[ticket] = animator
        animator.start()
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
                            .setMessage("Hay una nueva versión de OroTradeWidget. ¿Descargarla e iniciar el instalador?")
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
            status.text = "Permite instalaciones desde OroTradeWidget y vuelve para instalar."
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

    private fun showConnectionSettings() {
        val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
        val fields = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val padding = (20 * resources.displayMetrics.density).toInt()
            setPadding(padding, 0, padding, 0)
        }
        val hostInput = android.widget.EditText(this).apply {
            hint = "https://...trycloudflare.com"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine(true)
            setText(prefs.getString(MonitorService.HOST, ""))
        }
        val tokenInput = android.widget.EditText(this).apply {
            hint = "Token del Bridge"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setSingleLine(true)
            setText(prefs.getString(MonitorService.TOKEN, ""))
        }
        fields.addView(hostInput)
        fields.addView(tokenInput)
        val dialog = AlertDialog.Builder(this)
            .setTitle("Configuración de conexión")
            .setView(fields)
            .setNegativeButton("Cancelar", null)
            .setPositiveButton("Guardar", null)
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val host = hostInput.text.toString().trim().trimEnd('/')
                val token = tokenInput.text.toString().trim()
                if (host.isBlank() || token.isBlank()) {
                    Toast.makeText(this, "Completa la dirección y el token del Bridge.", Toast.LENGTH_SHORT).show()
                } else {
                    prefs.edit()
                        .putString(MonitorService.HOST, host)
                        .putString(MonitorService.TOKEN, token)
                        .apply()
                    Toast.makeText(this, "Configuración guardada.", Toast.LENGTH_SHORT).show()
                    dialog.dismiss()
                }
            }
        }
        dialog.show()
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
            text = "XAUUSD · BUY · CRUCERO"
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
            text = "Entrada 2,354.42  ·  SL / BE +45"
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
            max = 100
            progress = transparency
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(
                    seekBar: SeekBar?,
                    progress: Int,
                    fromUser: Boolean,
                ) {
                    transparency = progress.coerceIn(0, 100)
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
            0xFF111719.toInt(),
            0xFF172331.toInt(),
            0xFF25372D.toInt(),
            0xFF32283B.toInt(),
            0xFFE9EDE9.toInt(),
            0xFFF0E6D6.toInt(),
        )
        presetColors.forEachIndexed { index, color ->
            val swatch = TextView(this).apply {
                contentDescription = "Preajuste de fondo ${index + 1}"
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
