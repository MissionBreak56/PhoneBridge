package com.phonebridge

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.content.pm.Signature
import android.os.Build
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import org.json.JSONObject

internal data class AvailableUpdate(
    val tag: String,
    val notes: String,
    val downloadUrl: String,
    val sha256: String,
    val size: Long
)

/**
 * Atualizador Android. Consulta a API JSON do GitHub com o media type correto,
 * baixa o APK diretamente para o cache e valida hash, pacote, versão e certificado
 * de assinatura antes de abrir o instalador do Android.
 */
internal object AppUpdater {
    private const val API_URL = "https://api.github.com/repos/MissionBreak56/PhoneBridge/releases/latest"
    private const val API_VERSION = "2026-03-10"
    private const val USER_AGENT = "PhoneBridge-Android/3.1.1"
    private const val MAX_JSON_BYTES = 512 * 1024
    private const val MAX_APK_BYTES = 250L * 1024L * 1024L
    private const val MAX_REDIRECTS = 5

    // Mesmo certificado fixado no job Android do workflow de release.
    private const val RELEASE_CERT_SHA256 =
        "67c057bb6382db6c3faa3c3b40e3a8fdec2ea42daeacfd059231c331e8084813"

    private val allowedHosts = setOf(
        "api.github.com",
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com"
    )

    fun checkLatest(): AvailableUpdate? {
        val connection = openConnection(API_URL, "application/vnd.github+json")
        val jsonBytes = try {
            connection.inputStream.use { readBounded(it, MAX_JSON_BYTES) }
        } finally {
            connection.disconnect()
        }

        val release = try {
            JSONObject(String(jsonBytes, Charsets.UTF_8))
        } catch (e: Exception) {
            throw IOException("A resposta do GitHub não é um JSON válido.", e)
        }

        val tag = release.optString("tag_name", "")
        if (tag.isBlank()) throw IOException("A resposta do GitHub não contém a versão da release.")
        if (release.optBoolean("draft", false) || release.optBoolean("prerelease", false)) return null
        if (!isNewerVersion(tag, BuildConfig.VERSION_NAME)) return null

        val assets = release.optJSONArray("assets") ?: throw IOException("A release não contém arquivos.")
        var apk: JSONObject? = null
        for (index in 0 until assets.length()) {
            val asset = assets.optJSONObject(index) ?: continue
            if (asset.optString("name") == "PhoneBridge-android.apk") {
                apk = asset
                break
            }
        }
        val asset = apk ?: throw IOException("A release não contém PhoneBridge-android.apk.")

        val url = asset.optString("browser_download_url", "")
        validateUrl(url)
        val digest = parseSha256Digest(asset.optString("digest", ""))
            ?: throw IOException("O GitHub não informou um SHA-256 válido para o APK.")
        val size = asset.optLong("size", -1L)
        if (size <= 0L || size > MAX_APK_BYTES) throw IOException("Tamanho do APK fora do limite permitido.")

        return AvailableUpdate(
            tag = tag,
            notes = release.optString("body", "").take(3000),
            downloadUrl = url,
            sha256 = digest,
            size = size
        )
    }

    /**
     * Baixa e valida o APK. A assinatura do APK é verificada contra o certificado oficial
     * fixado no CI; o instalador Android valida novamente a assinatura antes de atualizar.
     */
    fun downloadAndValidate(
        context: Context,
        update: AvailableUpdate,
        onProgress: (downloaded: Long, total: Long) -> Unit
    ): File {
        if (!isCurrentInstallOfficial(context)) {
            throw SecurityException(
                "Esta instalação está assinada com uma chave diferente da versão oficial. " +
                    "Ela não pode receber atualizações oficiais por cima."
            )
        }

        val directory = File(context.cacheDir, "updates")
        if (!directory.exists() && !directory.mkdirs()) {
            throw IOException("Não foi possível criar a pasta temporária da atualização.")
        }

        val temporary = File(directory, "PhoneBridge-update.apk.part")
        val target = File(directory, "PhoneBridge-${safeFileVersion(update.tag)}.apk")
        temporary.delete()

        val connection = openConnection(update.downloadUrl, "application/octet-stream")
        val digest = MessageDigest.getInstance("SHA-256")
        var downloaded = 0L
        try {
            connection.inputStream.use { input ->
                temporary.outputStream().buffered().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        downloaded += count
                        if (downloaded > MAX_APK_BYTES || downloaded > update.size) {
                            throw IOException("O download excedeu o tamanho anunciado pelo GitHub.")
                        }
                        digest.update(buffer, 0, count)
                        output.write(buffer, 0, count)
                        onProgress(downloaded, update.size)
                    }
                }
            }
        } catch (e: Exception) {
            temporary.delete()
            throw e
        } finally {
            connection.disconnect()
        }

        val actualHash = digest.digest().toHex()
        if (downloaded != update.size || actualHash != update.sha256) {
            temporary.delete()
            throw SecurityException("O SHA-256 ou o tamanho do APK não confere. A atualização foi recusada.")
        }

        validateApk(context, temporary)
        if (target.exists() && !target.delete()) {
            temporary.delete()
            throw IOException("Não foi possível substituir o APK temporário anterior.")
        }
        if (!temporary.renameTo(target)) {
            temporary.delete()
            throw IOException("Não foi possível finalizar o arquivo de atualização.")
        }
        return target
    }

    private data class ParsedVersion(
        val major: Int,
        val minor: Int,
        val patch: Int,
        val prerelease: String?
    )

    internal fun isNewerVersion(candidate: String, current: String): Boolean {
        val next = parseVersion(candidate) ?: return false
        val installed = parseVersion(current) ?: return false
        if (next.major != installed.major) return next.major > installed.major
        if (next.minor != installed.minor) return next.minor > installed.minor
        if (next.patch != installed.patch) return next.patch > installed.patch
        return when {
            next.prerelease == null && installed.prerelease != null -> true
            next.prerelease != null && installed.prerelease == null -> false
            next.prerelease == null -> false
            else -> next.prerelease.compareTo(installed.prerelease!!, ignoreCase = true) > 0
        }
    }

    internal fun parseSha256Digest(value: String): String? {
        val match = Regex("^sha256:([0-9a-fA-F]{64})$").matchEntire(value.trim()) ?: return null
        return match.groupValues[1].lowercase(Locale.ROOT)
    }

    private fun parseVersion(value: String): ParsedVersion? {
        val match = Regex("^v?(\\d+)\\.(\\d+)\\.(\\d+)(?:-([0-9A-Za-z.]+))?$")
            .matchEntire(value.trim()) ?: return null
        return ParsedVersion(
            major = match.groupValues[1].toIntOrNull() ?: return null,
            minor = match.groupValues[2].toIntOrNull() ?: return null,
            patch = match.groupValues[3].toIntOrNull() ?: return null,
            prerelease = match.groupValues[4].takeIf { it.isNotBlank() }
        )
    }

    private fun safeFileVersion(tag: String): String =
        tag.replace(Regex("[^A-Za-z0-9._-]"), "_").take(48).ifBlank { "update" }

    private fun openConnection(urlText: String, accept: String): HttpURLConnection {
        var current = URL(urlText)
        for (redirect in 0..MAX_REDIRECTS) {
            validateUrl(current.toString())
            val connection = (current.openConnection() as? HttpURLConnection)
                ?: throw IOException("Tipo de conexão HTTP inválido.")
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 15_000
            connection.readTimeout = 30_000
            connection.requestMethod = "GET"
            connection.setRequestProperty("User-Agent", USER_AGENT)
            connection.setRequestProperty("Accept", accept)
            if (current.host.equals("api.github.com", ignoreCase = true)) {
                connection.setRequestProperty("X-GitHub-Api-Version", API_VERSION)
            }

            val code = connection.responseCode
            if (code in 300..399) {
                val location = connection.getHeaderField("Location")
                connection.disconnect()
                if (location.isNullOrBlank() || redirect == MAX_REDIRECTS) {
                    throw IOException("Redirecionamento inválido ao baixar a atualização.")
                }
                current = URL(current, location)
                continue
            }
            if (code !in 200..299) {
                val message = try {
                    connection.errorStream?.use { String(readBounded(it, 2048), Charsets.UTF_8) }.orEmpty()
                } catch (_: Exception) {
                    ""
                }
                connection.disconnect()
                throw IOException("GitHub respondeu HTTP $code" + if (message.isBlank()) "." else ": ${message.take(300)}")
            }
            return connection
        }
        throw IOException("Número excessivo de redirecionamentos.")
    }

    private fun validateUrl(value: String) {
        val parsed = try { URL(value) } catch (e: Exception) {
            throw IOException("URL de atualização inválida.", e)
        }
        if (parsed.protocol != "https" || parsed.host.lowercase(Locale.ROOT) !in allowedHosts ||
            parsed.userInfo != null || (parsed.port != -1 && parsed.port != 443)
        ) {
            throw SecurityException("O servidor de atualização apontou para um endereço não permitido.")
        }
    }

    private fun readBounded(input: java.io.InputStream, limit: Int): ByteArray {
        val output = ByteArrayOutputStream()
        val buffer = ByteArray(8192)
        var total = 0
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            total += count
            if (total > limit) throw IOException("Resposta do servidor excedeu o limite permitido.")
            output.write(buffer, 0, count)
        }
        return output.toByteArray()
    }

    private fun validateApk(context: Context, apk: File) {
        val packageManager = context.packageManager
        val flags = if (Build.VERSION.SDK_INT >= 28) {
            PackageManager.GET_SIGNING_CERTIFICATES
        } else {
            @Suppress("DEPRECATION")
            PackageManager.GET_SIGNATURES
        }
        @Suppress("DEPRECATION")
        val archive = packageManager.getPackageArchiveInfo(apk.absolutePath, flags)
            ?: throw SecurityException("O arquivo baixado não é um APK Android válido.")

        if (archive.packageName != context.packageName) {
            throw SecurityException("O APK pertence a outro aplicativo.")
        }
        val installedInfo = packageManager.getPackageInfo(context.packageName, flags)
        val candidateCode = packageLongVersionCode(archive)
        val installedCode = packageLongVersionCode(installedInfo)
        if (candidateCode <= installedCode) {
            throw SecurityException("O APK não possui uma versão mais recente que a instalada.")
        }

        val candidateSigners = signerDigests(archive)
        if (candidateSigners.isEmpty() || candidateSigners.any { it != RELEASE_CERT_SHA256 }) {
            throw SecurityException("A assinatura do APK não corresponde à chave oficial do PhoneBridge.")
        }
    }

    private fun isCurrentInstallOfficial(context: Context): Boolean {
        val flags = if (Build.VERSION.SDK_INT >= 28) {
            PackageManager.GET_SIGNING_CERTIFICATES
        } else {
            @Suppress("DEPRECATION")
            PackageManager.GET_SIGNATURES
        }
        return try {
            @Suppress("DEPRECATION")
            val info = context.packageManager.getPackageInfo(context.packageName, flags)
            signerDigests(info).isNotEmpty() && signerDigests(info).all { it == RELEASE_CERT_SHA256 }
        } catch (_: Exception) {
            false
        }
    }

    @Suppress("DEPRECATION")
    private fun packageLongVersionCode(info: PackageInfo): Long {
        return if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()
    }

    @Suppress("DEPRECATION")
    private fun signerDigests(info: PackageInfo): Set<String> {
        val signatures: Array<Signature> = if (Build.VERSION.SDK_INT >= 28) {
            info.signingInfo?.apkContentsSigners ?: emptyArray()
        } else {
            info.signatures ?: emptyArray()
        }
        return signatures.map { signature ->
            MessageDigest.getInstance("SHA-256").digest(signature.toByteArray()).toHex()
        }.toSet()
    }

    private fun ByteArray.toHex(): String = joinToString("") { "%02x".format(it) }
}
