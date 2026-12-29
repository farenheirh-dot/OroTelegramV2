package com.orotradewidget

import android.content.Context
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

data class AppUpdate(
    val versionName: String,
    val versionCode: Long,
    val apkUrl: String,
    val sha256: String,
)

object AppUpdater {
    private const val RELEASE_URL =
        "https://api.github.com/repos/farenheirh-dot/OroTelegramV2/releases/latest"
    private const val MANIFEST_ASSET = "OroTradeWidget-update.json"
    private const val MAX_APK_BYTES = 100L * 1024 * 1024

    fun findUpdate(context: Context): AppUpdate? {
        val release = getJson(RELEASE_URL)
        val assets = release.optJSONArray("assets") ?: error("La Release no contiene archivos.")
        val manifestAsset = (0 until assets.length())
            .map { assets.getJSONObject(it) }
            .firstOrNull { it.optString("name") == MANIFEST_ASSET }
            ?: error("La última Release no incluye el manifiesto de OroTradeWidget.")
        val manifestUrl = manifestAsset.getString("browser_download_url")
        require(manifestUrl.startsWith("https://github.com/")) { "URL de manifiesto no permitida." }
        val manifest = getJson(manifestUrl)
        val versionCode = manifest.getLong("versionCode")
        val versionName = manifest.getString("versionName")
        val apkName = manifest.getString("apkAsset")
        val sha256 = manifest.getString("sha256").lowercase()
        require((apkName.startsWith("OroTradeWidget-") || apkName.startsWith("OroTelegram-"))
                && apkName.endsWith(".apk")
                && !apkName.contains('/') && !apkName.contains('\\')) {
            "Nombre de APK inválido en el manifiesto."
        }
        require(sha256.matches(Regex("[0-9a-f]{64}"))) { "Checksum SHA-256 inválido." }
        val apkAsset = (0 until assets.length())
            .map { assets.getJSONObject(it) }
            .firstOrNull { it.optString("name") == apkName }
            ?: error("No se encontró el APK de la versión publicada.")
        val apkUrl = apkAsset.getString("browser_download_url")
        require(apkUrl.startsWith("https://github.com/")) { "URL de APK no permitida." }
        val currentVersion = context.packageManager
            .getPackageInfo(context.packageName, 0).longVersionCode
        if (versionCode <= currentVersion) return null
        return AppUpdate(versionName, versionCode, apkUrl, sha256)
    }

    fun downloadAndVerify(context: Context, update: AppUpdate): File {
        val directory = File(context.cacheDir, "updates")
        if (!directory.exists() && !directory.mkdirs()) error("No se pudo crear la carpeta de descarga.")
        val destination = File(directory, "OroTelegram-${update.versionName}.apk")
        val temporary = File(directory, "${destination.name}.part")
        var connection: HttpURLConnection? = null
        try {
            connection = (URL(update.apkUrl).openConnection() as HttpURLConnection).apply {
                connectTimeout = 15000
                readTimeout = 30000
                setRequestProperty("User-Agent", "OroTradeWidget-Android")
                setRequestProperty("Accept", "application/octet-stream")
                instanceFollowRedirects = true
            }
            if (connection.responseCode != HttpURLConnection.HTTP_OK) {
                error("GitHub respondió ${connection.responseCode} al descargar el APK.")
            }
            val length = connection.contentLengthLong
            if (length > MAX_APK_BYTES) error("El APK excede el límite de descarga de 100 MiB.")
            connection.inputStream.use { input ->
                temporary.outputStream().buffered().use { output ->
                    val buffer = ByteArray(16 * 1024)
                    var total = 0L
                    while (true) {
                        val read = input.read(buffer)
                        if (read < 0) break
                        total += read
                        if (total > MAX_APK_BYTES) error("El APK excede el límite de descarga de 100 MiB.")
                        output.write(buffer, 0, read)
                    }
                }
            }
            val digest = MessageDigest.getInstance("SHA-256")
            temporary.inputStream().buffered().use { input ->
                val buffer = ByteArray(16 * 1024)
                while (true) {
                    val read = input.read(buffer)
                    if (read < 0) break
                    digest.update(buffer, 0, read)
                }
            }
            val actualHash = digest.digest().joinToString("") { "%02x".format(it) }
            if (!actualHash.equals(update.sha256, ignoreCase = true)) {
                error("El checksum del APK no coincide; se canceló la instalación.")
            }
            if (destination.exists() && !destination.delete()) error("No se pudo reemplazar el APK anterior.")
            if (!temporary.renameTo(destination)) error("No se pudo guardar el APK descargado.")
            return destination
        } finally {
            connection?.disconnect()
            temporary.delete()
        }
    }

    private fun getJson(url: String): JSONObject {
        var connection: HttpURLConnection? = null
        try {
            connection = (URL(url).openConnection() as HttpURLConnection).apply {
                connectTimeout = 10000
                readTimeout = 15000
                setRequestProperty("User-Agent", "OroTradeWidget-Android")
                setRequestProperty("Accept", "application/vnd.github+json")
                instanceFollowRedirects = true
            }
            if (connection.responseCode != HttpURLConnection.HTTP_OK) {
                error("GitHub respondió ${connection.responseCode} al buscar actualizaciones.")
            }
            return connection.inputStream.bufferedReader(Charsets.UTF_8).use {
                JSONObject(it.readText())
            }
        } finally {
            connection?.disconnect()
        }
    }
}
