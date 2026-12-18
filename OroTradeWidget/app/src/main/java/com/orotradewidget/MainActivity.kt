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
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.ViewGroup
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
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
        updateButton.setOnClickListener { checkForUpdate() }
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
        status.text = if (root.optBoolean("ok", false)) "MT5 conectado · cuenta ${root.optString("account")} · actualizado ${root.optString("updated")}" else root.optString("error", "Sin conexión")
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
            val detail = TextView(this).apply { text = "${t.volume} lotes  ·  ${initialProfit.moneyText()} $currency"; setTextColor(if (initialProfit >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt()); textSize = 14f; setPadding(0, 7, 0, 0) }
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
                animateProfit(t.ticket, detail, previousProfit, t.profit, currency)
            }
        }
        lastProfits.keys.retainAll(activeTickets)
    }

    private fun animateProfit(ticket: String, view: TextView, from: Double, to: Double, currency: String) {
        profitAnimators.remove(ticket)?.cancel()
        val oldColor = if (from >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt()
        val newColor = if (to >= 0) 0xFF49E3A0.toInt() else 0xFFFF7894.toInt()
        val animator = ValueAnimator.ofFloat(from.toFloat(), to.toFloat()).apply {
            duration = 450
            addUpdateListener {
                val value = it.animatedValue as Float
                view.text = "${view.text.toString().substringBefore(" · ")} · ${value.toDouble().moneyText()} $currency"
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

    companion object {
        private const val REQUEST_INSTALL_PERMISSION = 43
    }
}
