package com.orotradewidget

import android.content.Context
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL

object MobileControlClient {
    fun post(context: Context, action: String, data: JSONObject = JSONObject()): JSONObject {
        val prefs = context.getSharedPreferences(MonitorService.PREFS, Context.MODE_PRIVATE)
        val host = prefs.getString(MonitorService.HOST, "").orEmpty().trimEnd('/')
        val token = try {
            EncryptedMobileControlToken.load(context).trim()
        } catch (error: Exception) {
            throw IOException("No se pudo descifrar el token de control; vuelve a guardarlo desde Configuración.", error)
        }
        val uri = try {
            URI(host)
        } catch (_: Exception) {
            throw IOException("La dirección del Bridge no es válida.")
        }
        if (uri.scheme?.lowercase() != "https" || uri.host.isNullOrBlank() ||
            (!uri.rawPath.isNullOrBlank() && uri.rawPath != "/") || uri.rawQuery != null ||
            uri.rawFragment != null || uri.userInfo != null
        ) {
            throw IOException("El control remoto requiere la dirección HTTPS del Worker o Quick Tunnel.")
        }
        if (token.length < 32) throw IOException("Falta guardar el token de control del PC.")

        val body = JSONObject()
            .put("action", action)
            .put("data", data)
            .toString()
            .toByteArray(Charsets.UTF_8)
        var connection: HttpURLConnection? = null
        try {
            connection = (URL("$host/api/control").openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 7000
                readTimeout = 25000
                doOutput = true
                setFixedLengthStreamingMode(body.size)
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Accept", "application/json")
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                useCaches = false
            }
            connection.outputStream.use { it.write(body) }
            val status = connection.responseCode
            val stream = if (status in 200..299) connection.inputStream else connection.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
            val response = try {
                JSONObject(text)
            } catch (_: Exception) {
                throw IOException("Bridge respondió HTTP $status con una respuesta inválida.")
            }
            if (status !in 200..299 || !response.optBoolean("ok", true)) {
                val message = response.optString(
                    "error",
                    response.optString("text", "Bridge respondió HTTP $status."),
                )
                throw IOException(message)
            }
            return response
        } finally {
            connection?.disconnect()
        }
    }
}
