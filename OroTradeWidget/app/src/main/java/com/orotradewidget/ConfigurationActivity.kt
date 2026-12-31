package com.orotradewidget

import android.app.Activity
import android.app.AlertDialog
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.transition.AutoTransition
import android.transition.TransitionManager
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.animation.DecelerateInterpolator
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.widget.NestedScrollView
import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import java.util.concurrent.Executors

class ConfigurationActivity : Activity() {
    private val executor = Executors.newSingleThreadExecutor()
    private lateinit var statusText: TextView
    private lateinit var hostInput: EditText
    private lateinit var readTokenInput: EditText
    private lateinit var controlTokenInput: EditText
    private lateinit var cruiseButton: Button
    private lateinit var copyButton: Button
    private lateinit var entryPipsInput: EditText
    private lateinit var entryPipsSaveButton: Button
    private lateinit var expirationInput: EditText
    private lateinit var expirationSaveButton: Button
    private lateinit var volumeInput: EditText
    private lateinit var volumeSaveButton: Button
    private lateinit var groupsContainer: LinearLayout
    private lateinit var recentMessagesText: TextView
    private lateinit var recentMessagesRefreshButton: Button
    private var currentState = JSONObject()
    private var controlTokenLoadError: String? = null
    private var controlRequestInFlight = false
    private var recentMessagesLoaded = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val scroll = ScrollView(this).apply {
            setBackgroundColor(0xFF080D0C.toInt())
            isFillViewport = true
        }
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(24))
        }
        scroll.addView(content)
        setContentView(scroll)

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val back = makeButton("‹").apply {
            textSize = 25f
            setOnClickListener { finish() }
        }
        header.addView(back, LinearLayout.LayoutParams(dp(42), dp(42)))
        val title = TextView(this).apply {
            text = "Configuración"
            textSize = 20f
            setTextColor(0xFFEDF4EF.toInt())
            setTypeface(null, android.graphics.Typeface.BOLD)
            setPadding(dp(12), 0, 0, 0)
        }
        header.addView(title, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val refresh = makeButton("Actualizar").apply {
            setOnClickListener { refreshState() }
        }
        header.addView(refresh)
        content.addView(header)

        statusText = makeText("Configurando controles…", 12f, 0xFFE5BF69.toInt())
        statusText.setPadding(dp(4), dp(10), dp(4), dp(8))
        content.addView(statusText)

        buildConnectionSection(content)
        buildCopySection(content)
        buildNumericSection(content)
        buildGroupsSection(content)
        buildRecentMessagesSection(content)
        refreshState()
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }

    private fun buildConnectionSection(parent: LinearLayout) {
        val content = collapsibleSection(
            parent,
            "Conexión del APK",
            "URL del Worker y códigos de acceso. El token de control es distinto del de lectura.",
        )
        val prefs = getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE)
        hostInput = addField(
            content,
            "Host HTTPS del Worker o Quick Tunnel",
            "https://...",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI,
            prefs.getString(MonitorService.HOST, "").orEmpty(),
        )
        readTokenInput = addField(
            content,
            "Token de lectura (MOBILE_API_TOKEN)",
            "Token de acceso",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD,
            prefs.getString(MonitorService.TOKEN, "").orEmpty(),
        )
        controlTokenInput = addField(
            content,
            "Token de control copiado desde el PC",
            "Token de control",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD,
            "",
        )
        try {
            controlTokenInput.setText(EncryptedMobileControlToken.load(this))
        } catch (_: Exception) {
            controlTokenLoadError = "No se pudo descifrar el token guardado; vuelve a pegarlo."
        }
        content.addView(makeButton("Guardar conexión").apply {
            setOnClickListener { saveConnection() }
        })
    }

    private fun buildCopySection(parent: LinearLayout) {
        val card = section(parent, "Copia DEMO y estrategia", "Armar la copia vuelve a validar la cuenta DEMO en el PC.")
        cruiseButton = makeButton("Modo Crucero")
        cruiseButton.setOnClickListener {
            val enabled = !currentState.optBoolean("cruise_enabled", false)
            sendControl("set_cruise_mode", JSONObject().put("enabled", enabled))
        }
        card.addView(cruiseButton)

        copyButton = makeButton("Armar copia DEMO")
        copyButton.setOnClickListener {
            if (currentState.optBoolean("copy_armed", false)) {
                sendControl("pause_copy")
            } else {
                AlertDialog.Builder(this)
                    .setTitle("Armar copia DEMO")
                    .setMessage(
                        "OroTelegramV2 comprobará en el PC que la cuenta de MT5 sea DEMO " +
                            "antes de armar la copia. ¿Continuar?",
                    )
                    .setNegativeButton("Volver", null)
                    .setPositiveButton("Validar y armar") { _, _ -> sendControl("arm_copy") }
                    .show()
            }
        }
        card.addView(copyButton, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { topMargin = dp(8) })
    }

    private fun buildNumericSection(parent: LinearLayout) {
        val card = section(parent, "Ajustes de señales", "Los cambios se aplican en OroTelegramV2.")
        entryPipsInput = addNumericRow(card, "Entrada inmediata (pips)", "15")
        entryPipsSaveButton = makeButton("Guardar pips de entrada").apply {
            setOnClickListener {
                sendControl(
                    "set_entry_pips",
                    JSONObject().put("value", entryPipsInput.text.toString().trim()),
                    feedbackButton = entryPipsSaveButton,
                    feedbackInput = entryPipsInput,
                    feedbackLabel = "Guardar pips de entrada",
                )
            }
        }
        card.addView(entryPipsSaveButton)
        resetButtonFeedbackOnEdit(entryPipsInput, entryPipsSaveButton, "Guardar pips de entrada")

        expirationInput = addNumericRow(card, "Caducidad de pendientes (pips)", "40")
        expirationSaveButton = makeButton("Guardar caducidad").apply {
            setOnClickListener {
                sendControl(
                    "set_pending_expiration_pips",
                    JSONObject().put("value", expirationInput.text.toString().trim()),
                    feedbackButton = expirationSaveButton,
                    feedbackInput = expirationInput,
                    feedbackLabel = "Guardar caducidad",
                )
            }
        }
        card.addView(expirationSaveButton)
        resetButtonFeedbackOnEdit(expirationInput, expirationSaveButton, "Guardar caducidad")

        volumeInput = addNumericRow(card, "Lote por orden", "0.01")
        volumeSaveButton = makeButton("Guardar lote").apply {
            setOnClickListener {
                sendControl(
                    "set_volume",
                    JSONObject().put("value", volumeInput.text.toString().trim()),
                    feedbackButton = volumeSaveButton,
                    feedbackInput = volumeInput,
                    feedbackLabel = "Guardar lote",
                )
            }
        }
        card.addView(volumeSaveButton)
        resetButtonFeedbackOnEdit(volumeInput, volumeSaveButton, "Guardar lote")
    }

    private fun buildGroupsSection(parent: LinearLayout) {
        val content = collapsibleSection(
            parent,
            "Grupos de Telegram",
            "Solo se pueden editar con la copia pausada y la lectura detenida.",
        )
        groupsContainer = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val groupsScroll = NestedScrollView(this).apply {
            isFillViewport = true
            isNestedScrollingEnabled = true
            addView(groupsContainer, FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ))
        }
        content.addView(groupsScroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            dp(220),
        ))
    }

    private fun buildRecentMessagesSection(parent: LinearLayout) {
        val content = collapsibleSection(
            parent,
            "Mensajes recientes",
            "Últimos mensajes recibidos por el lector.",
            onExpanded = {
                if (!recentMessagesLoaded) loadRecentMessages()
            },
        )
        recentMessagesRefreshButton = makeButton("Actualizar mensajes").apply {
            setOnClickListener { loadRecentMessages() }
        }
        content.addView(recentMessagesRefreshButton)

        recentMessagesText = makeText("Despliega esta sección para consultar los mensajes.", 12f, TEXT).apply {
            setPadding(dp(4), dp(10), dp(4), dp(10))
            setTextIsSelectable(true)
        }
        val messagesScroll = NestedScrollView(this).apply {
            isFillViewport = true
            isNestedScrollingEnabled = true
            addView(recentMessagesText, FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ))
        }
        content.addView(messagesScroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            dp(180),
        ).apply { topMargin = dp(6) })
    }

    private fun loadRecentMessages() {
        if (controlRequestInFlight) {
            recentMessagesText.text = "Espera a que termine la solicitud actual."
            return
        }
        controlRequestInFlight = true
        recentMessagesLoaded = false
        recentMessagesRefreshButton.isEnabled = false
        recentMessagesRefreshButton.alpha = 0.6f
        recentMessagesRefreshButton.text = "Cargando…"
        recentMessagesText.text = "Consultando mensajes recientes…"
        executor.execute {
            try {
                val response = MobileControlClient.post(this, "recent_messages")
                runOnUiThread {
                    controlRequestInFlight = false
                    recentMessagesLoaded = true
                    recentMessagesText.text = response.optString("text", "Sin mensajes recientes.")
                    recentMessagesRefreshButton.isEnabled = true
                    recentMessagesRefreshButton.alpha = 1f
                    recentMessagesRefreshButton.text = "Actualizar mensajes"
                }
            } catch (error: Exception) {
                runOnUiThread {
                    controlRequestInFlight = false
                    recentMessagesText.text =
                        error.message ?: "No se pudieron cargar los mensajes recientes."
                    recentMessagesRefreshButton.isEnabled = true
                    recentMessagesRefreshButton.alpha = 1f
                    recentMessagesRefreshButton.text = "Reintentar"
                }
            }
        }
    }

    private fun saveConnection() {
        val host = hostInput.text.toString().trim().trimEnd('/')
        val token = readTokenInput.text.toString().trim()
        val controlToken = controlTokenInput.text.toString().trim()
        val uri = try {
            URI(host)
        } catch (_: Exception) {
            null
        }
        val validUri = uri?.let {
            it.scheme?.lowercase() == "https" && !it.host.isNullOrBlank() &&
                (it.rawPath.isNullOrBlank() || it.rawPath == "/") &&
                it.rawQuery == null && it.rawFragment == null && it.userInfo == null
        } == true
        if (!validUri) {
            statusText.text = "Usa un host HTTPS válido, sin ruta, usuario, consulta ni fragmento."
            return
        }
        if (token.isBlank()) {
            statusText.text = "Completa el token de lectura del Bridge."
            return
        }
        if (controlToken.isNotBlank() && controlToken.length < 32) {
            statusText.text = "El token de control debe tener al menos 32 caracteres."
            return
        }
        try {
            if (controlToken.isNotBlank()) EncryptedMobileControlToken.save(this, controlToken)
        } catch (error: Exception) {
            statusText.text = "No se pudo proteger el token de control: ${error.message ?: "error del Android Keystore"}"
            return
        }
        controlTokenLoadError = null
        getSharedPreferences(MonitorService.PREFS, MODE_PRIVATE).edit()
            .putString(MonitorService.HOST, host)
            .putString(MonitorService.TOKEN, token)
            .apply()
        statusText.text = "Conexión guardada. Comprueba el estado del control remoto."
        refreshState()
    }

    private fun refreshState() {
        statusText.text = "Consultando OroTelegramV2…"
        statusText.setTextColor(GOLD)
        executor.execute {
            try {
                val state = MobileControlClient.post(this, "configuration_state")
                runOnUiThread { renderState(state) }
            } catch (error: Exception) {
                runOnUiThread {
                    statusText.text = error.message ?: "No se pudo consultar la configuración del PC."
                    groupsContainer.removeAllViews()
                }
            }
        }
    }

    private fun renderState(state: JSONObject) {
        currentState = state
        val copyArmed = state.optBoolean("copy_armed", false)
        val readerActive = state.optBoolean("reader_active", false)
        statusText.setTextColor(GOLD)
        statusText.text = buildString {
            append(if (state.optBoolean("telegram_connected", false)) "Telegram conectado" else "Telegram desconectado")
            append(" · lectura ")
            append(if (readerActive) "activa" else "detenida")
            append(" · copia ")
            append(if (copyArmed) "armada" else "pausada")
            append(" · ")
            append(state.optString("symbol", ""))
            append(" · lote ")
            append(state.optString("volume", ""))
            controlTokenLoadError?.let {
                append(" · ")
                append(it)
            }
        }
        cruiseButton.text = "Crucero: " +
            if (state.optBoolean("cruise_enabled", false)) "ACTIVADO" else "DESACTIVADO"
        copyButton.text = if (copyArmed) "Pausar copia" else "Armar copia DEMO"
        entryPipsInput.setText(state.optString("max_immediate_entry_pips", ""))
        expirationInput.setText(state.optString("pending_expiration_pips", ""))
        volumeInput.setText(state.optString("volume", ""))
        volumeSaveButton.isEnabled = !copyArmed
        volumeSaveButton.alpha = if (copyArmed) 0.5f else 1f
        renderGroups(state.optJSONArray("groups") ?: JSONArray(), !copyArmed && !readerActive)
    }

    private fun renderGroups(groups: JSONArray, editable: Boolean) {
        groupsContainer.removeAllViews()
        if (groups.length() == 0) {
            groupsContainer.addView(makeText("No hay grupos cargados en OroTelegramV2.", 12f, MUTED))
            return
        }
        if (!editable) {
            groupsContainer.addView(
                makeText("Pausa la copia y detén la lectura en el PC para editar grupos.", 11f, GOLD),
            )
        }
        for (index in 0 until groups.length()) {
            val group = groups.optJSONObject(index) ?: continue
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, dp(7), 0, dp(7))
            }
            val name = group.optString("name", "Grupo")
            val selected = group.optBoolean("selected", false)
            val mode = if (group.optString("mode") == "operable") "Operable" else "Solo lectura"
            val label = makeText(
                "$name\n${if (selected) "Seleccionado" else "No seleccionado"} · $mode",
                12f,
                if (selected) TEXT else MUTED,
            )
            row.addView(label, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            val toggle = makeButton(if (selected) "Quitar" else "Usar").apply {
                isEnabled = editable
                alpha = if (editable) 1f else 0.5f
                setOnClickListener {
                    sendControl(
                        "toggle_group",
                        JSONObject().put("index", group.optInt("index"))
                            .put("expected_name", name),
                    )
                }
            }
            row.addView(toggle)
            groupsContainer.addView(row)
            if (index < groups.length() - 1) {
                val divider = View(this).apply { setBackgroundColor(0xFF243731.toInt()) }
                groupsContainer.addView(divider, LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    dp(1),
                ))
            }
        }
    }

    private fun sendControl(
        action: String,
        data: JSONObject = JSONObject(),
        feedbackButton: Button? = null,
        feedbackInput: EditText? = null,
        feedbackLabel: String? = null,
    ) {
        if (controlRequestInFlight) {
            statusText.text = "Espera a que termine la solicitud actual."
            return
        }
        controlRequestInFlight = true
        feedbackButton?.apply {
            isEnabled = false
            alpha = 0.6f
            text = "Aplicando…"
            background = rounded(BUTTON_PENDING, GOLD, 10)
        }
        feedbackInput?.isEnabled = false
        statusText.text = "Enviando acción al PC…"
        statusText.setTextColor(GOLD)
        executor.execute {
            try {
                val response = MobileControlClient.post(this, action, data)
                var state: JSONObject? = null
                var stateError: String? = null
                try {
                    state = MobileControlClient.post(this, "configuration_state")
                } catch (error: Exception) {
                    stateError = error.message ?: "No se pudo actualizar el estado."
                }
                runOnUiThread {
                    controlRequestInFlight = false
                    if (state != null) renderState(state)
                    feedbackInput?.isEnabled = true
                    statusText.text = response.optString(
                        "text",
                        if (feedbackButton != null) "Ajuste aplicado en el PC." else "Acción completada.",
                    )
                    statusText.setTextColor(SUCCESS)
                    stateError?.let {
                        statusText.append(" · La acción se completó, pero no se pudo actualizar el estado: $it")
                        statusText.setTextColor(GOLD)
                    }
                    if (feedbackButton != null && feedbackLabel != null) {
                        showButtonFeedback(feedbackButton, succeeded = true)
                    }
                }
            } catch (error: Exception) {
                runOnUiThread {
                    controlRequestInFlight = false
                    feedbackInput?.isEnabled = true
                    statusText.text = error.message ?: "No se pudo completar la acción."
                    statusText.setTextColor(ERROR)
                    renderGroups(
                        currentState.optJSONArray("groups") ?: JSONArray(),
                        !currentState.optBoolean("copy_armed", false) &&
                            !currentState.optBoolean("reader_active", false),
                    )
                    if (feedbackButton != null && feedbackLabel != null) {
                        showButtonFeedback(feedbackButton, succeeded = false)
                    }
                }
            }
        }
    }

    private fun showButtonFeedback(button: Button, succeeded: Boolean) {
        val enabled = button !== volumeSaveButton || !currentState.optBoolean("copy_armed", false)
        button.isEnabled = enabled
        button.alpha = if (enabled) 1f else 0.5f
        button.text = if (succeeded) "Aplicado ✓" else "Error · Reintentar"
        button.background = rounded(
            if (succeeded) BUTTON_SUCCESS else BUTTON_ERROR,
            if (succeeded) SUCCESS else ERROR,
            10,
        )
    }

    private fun resetButtonFeedbackOnEdit(input: EditText, button: Button, label: String) {
        input.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(s: Editable?) {
                button.text = label
                button.background = rounded(BUTTON_BACKGROUND, BUTTON_BORDER, 10)
                val enabled = button !== volumeSaveButton ||
                    !currentState.optBoolean("copy_armed", false)
                button.isEnabled = enabled
                button.alpha = if (enabled) 1f else 0.5f
            }
        })
    }

    private fun section(parent: LinearLayout, title: String, subtitle: String): LinearLayout {
        val card = createSectionCard(parent)
        val heading = makeText(title, 14f, TEXT).apply {
            setTypeface(null, android.graphics.Typeface.BOLD)
        }
        card.addView(heading)
        card.addView(makeText(subtitle, 11f, MUTED).apply {
            setPadding(0, dp(4), 0, dp(10))
        })
        return card
    }

    private fun collapsibleSection(
        parent: LinearLayout,
        title: String,
        subtitle: String,
        onExpanded: () -> Unit = {},
    ): LinearLayout {
        val card = createSectionCard(parent)
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            isClickable = true
            isFocusable = true
            contentDescription = "Expandir $title"
        }
        val labels = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        labels.addView(makeText(title, 14f, TEXT).apply {
            setTypeface(null, android.graphics.Typeface.BOLD)
        })
        labels.addView(makeText(subtitle, 11f, MUTED).apply {
            setPadding(0, dp(4), 0, 0)
        })
        header.addView(labels, LinearLayout.LayoutParams(
            0,
            ViewGroup.LayoutParams.WRAP_CONTENT,
            1f,
        ))
        val chevron = makeText("⌄", 20f, MUTED).apply {
            gravity = Gravity.CENTER
        }
        header.addView(chevron, LinearLayout.LayoutParams(dp(32), dp(40)))
        card.addView(header)

        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
        }
        card.addView(content)
        header.setOnClickListener {
            val expanded = content.visibility != View.VISIBLE
            TransitionManager.beginDelayedTransition(card, AutoTransition().apply {
                duration = 260
                interpolator = DecelerateInterpolator()
            })
            content.visibility = if (expanded) View.VISIBLE else View.GONE
            header.contentDescription = if (expanded) "Contraer $title" else "Expandir $title"
            chevron.animate()
                .rotation(if (expanded) 180f else 0f)
                .setDuration(240)
                .setInterpolator(DecelerateInterpolator())
                .start()
            if (expanded) onExpanded()
        }
        return content
    }

    private fun createSectionCard(parent: LinearLayout): LinearLayout {
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(13), dp(14), dp(14))
            background = getDrawable(R.drawable.card_bg)
        }
        parent.addView(card, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(10) })
        return card
    }

    private fun addField(
        parent: LinearLayout,
        label: String,
        hint: String,
        inputType: Int,
        value: String,
    ): EditText {
        parent.addView(makeText(label, 11f, MUTED).apply { setPadding(0, dp(7), 0, dp(4)) })
        return EditText(this).apply {
            this.hint = hint
            setHintTextColor(0xFF6F847B.toInt())
            setTextColor(TEXT)
            textSize = 13f
            this.inputType = inputType
            setSingleLine(true)
            setText(value)
            setPadding(dp(10), dp(7), dp(10), dp(7))
            background = rounded(0xFF0B1211.toInt(), 0xFF243731.toInt(), 9)
            parent.addView(this, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { bottomMargin = dp(3) })
        }
    }

    private fun addNumericRow(parent: LinearLayout, label: String, hint: String): EditText =
        addField(
            parent,
            label,
            hint,
            InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL,
            "",
        )

    private fun makeText(text: String, size: Float, color: Int): TextView =
        TextView(this).apply {
            this.text = text
            textSize = size
            setTextColor(color)
            includeFontPadding = false
        }

    private fun makeButton(text: String): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 12f
        setTextColor(TEXT)
        setPadding(dp(12), dp(5), dp(12), dp(5))
        background = rounded(BUTTON_BACKGROUND, BUTTON_BORDER, 10)
        minHeight = dp(38)
    }

    private fun rounded(fill: Int, stroke: Int, radiusDp: Int): GradientDrawable =
        GradientDrawable().apply {
            setColor(fill)
            cornerRadius = dp(radiusDp).toFloat()
            setStroke(dp(1), stroke)
        }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        private const val TEXT = 0xFFEDF4EF.toInt()
        private const val MUTED = 0xFF93A89E.toInt()
        private const val GOLD = 0xFFE5BF69.toInt()
        private const val SUCCESS = 0xFF50DEA0.toInt()
        private const val ERROR = 0xFFF07886.toInt()
        private const val BUTTON_BACKGROUND = 0xFF16221F.toInt()
        private const val BUTTON_BORDER = 0xFF243731.toInt()
        private const val BUTTON_PENDING = 0xFF382F1B.toInt()
        private const val BUTTON_SUCCESS = 0xFF153629.toInt()
        private const val BUTTON_ERROR = 0xFF402127.toInt()
    }
}
