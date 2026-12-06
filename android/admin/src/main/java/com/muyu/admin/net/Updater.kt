package com.muyu.admin.net

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import androidx.core.content.FileProvider
import com.muyu.admin.BuildConfig
import com.muyu.admin.data.Prefs
import com.muyu.admin.ui.Ui
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import javax.net.ssl.HttpsURLConnection

/**
 * 管理 App 的自动更新。
 *
 * 和游戏客户端共用一台服务器，但走**独立通道**：
 *   GET /mapi/app/latest    → { versionCode, versionName, notes, size, sha256 }
 *   GET /mapi/app/download  → 安装包本体
 * 这两个接口不要令牌（登录页也要能升级），只认 `X-Muyu-Client` 头，
 * 所以爬虫/脚本照样进不来；下载完按服务端给的 SHA-256 校验，对不上直接丢弃。
 *
 * 触发点：启动时静默检查一次（10 分钟内不重复），「更多 → 检查更新」手动检查。
 * 「以后再说」会记住这个版本号，自动检查不再打扰；手动检查仍会提示。
 */
object Updater {

    data class Info(
        val code: Int,
        val name: String,
        val notes: String,
        val size: Long,
        val sha256: String
    )

    private const val PATH_LATEST = "/mapi/app/latest"
    private const val PATH_DOWNLOAD = "/mapi/app/download"
    private const val PREFS = "muyu_admin_update"
    private const val KEY_SKIP = "skipCode"

    private val ui = Handler(Looper.getMainLooper())
    private val ssl by lazy {
        Secure.sslContext(if (BuildConfig.DEBUG) "" else BuildConfig.CERT_PIN_SHA256)
    }

    @Volatile private var checking = false
    @Volatile private var lastAutoAt = 0L
    private var dialog: AlertDialog? = null

    /** 启动时静默检查：有新版本才弹窗，失败不打扰。 */
    fun autoCheck(act: Activity) {
        val now = SystemClock.elapsedRealtime()
        if (now - lastAutoAt < 10 * 60_000L) return
        lastAutoAt = now
        check(act, quiet = true)
    }

    /** 「检查更新」按钮：无论有没有新版都给反馈。 */
    fun manualCheck(act: Activity) = check(act, quiet = false)

    private fun check(act: Activity, quiet: Boolean) {
        if (checking) return
        checking = true
        val base = normalize(Prefs(act).server)
        Thread {
            val result = runCatching { fetchLatest(base) }
            ui.post {
                checking = false
                if (act.isFinishing || (Build.VERSION.SDK_INT >= 17 && act.isDestroyed)) return@post
                result.onSuccess { info ->
                    when {
                        info == null -> if (!quiet) toast(act, "服务端还没发布过管理端安装包")
                        info.code <= BuildConfig.VERSION_CODE -> {
                            if (!quiet) toast(act, "已是最新版本 v" + BuildConfig.VERSION_NAME)
                        }
                        else -> {
                            val skip = act.getSharedPreferences(PREFS, 0).getInt(KEY_SKIP, 0)
                            if (quiet && skip == info.code) return@onSuccess
                            showUpdate(act, info, base)
                        }
                    }
                }.onFailure { e ->
                    if (!quiet) toast(act, "检查更新失败：" + friendly(e))
                }
            }
        }.start()
    }

    private fun showUpdate(act: Activity, info: Info, base: String) {
        if (dialog?.isShowing == true) return
        val msg = buildString {
            append("当前 v").append(BuildConfig.VERSION_NAME)
                .append("（").append(BuildConfig.VERSION_CODE).append("）→ v")
                .append(info.name).append('\n')
            if (info.notes.isNotBlank()) append('\n').append(info.notes).append('\n')
            if (info.size > 0) append("\n大小 ").append(String.format("%.1f MB", info.size / 1048576.0))
        }
        dialog = AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("管理端有新版本")
            .setMessage(msg)
            .setPositiveButton("立即更新") { _, _ -> download(act, info, base) }
            .setNegativeButton("以后再说") { _, _ ->
                act.getSharedPreferences(PREFS, 0).edit()
                    .putInt(KEY_SKIP, info.code).apply()
            }
            .setCancelable(true)
            .show()
    }

    private fun download(act: Activity, info: Info, base: String) {
        val progress = AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("正在下载 v" + info.name)
            .setMessage("0%")
            .setCancelable(false)
            .create()
        progress.show()

        Thread {
            var file: File? = null
            val err = runCatching {
                val dir = File(act.cacheDir, "update").apply { mkdirs() }
                val out = File(dir, "muyu-admin.apk")
                val tmp = File(dir, "muyu-admin.apk.part")
                val conn = open(base + PATH_DOWNLOAD)
                try {
                    val code = conn.responseCode
                    if (code !in 200..299) throw IOException("HTTP $code")
                    val total = conn.contentLengthLong.coerceAtLeast(info.size)
                    val digest = MessageDigest.getInstance("SHA-256")
                    var done = 0L
                    var lastPct = -1
                    conn.inputStream.use { input ->
                        tmp.outputStream().use { output ->
                            val buf = ByteArray(64 * 1024)
                            while (true) {
                                val n = input.read(buf)
                                if (n <= 0) break
                                output.write(buf, 0, n)
                                digest.update(buf, 0, n)
                                done += n
                                val pct = if (total > 0) (done * 100 / total).toInt() else 0
                                if (pct != lastPct) {
                                    lastPct = pct
                                    ui.post { progress.setMessage("$pct%") }
                                }
                            }
                        }
                    }
                    val hex = digest.digest().joinToString("") { "%02x".format(it) }
                    if (info.sha256.isNotBlank() && !hex.equals(info.sha256, ignoreCase = true)) {
                        tmp.delete()
                        throw IOException("安装包校验失败，已丢弃")
                    }
                    if (out.exists()) out.delete()
                    if (!tmp.renameTo(out)) throw IOException("保存安装包失败")
                    file = out
                } finally {
                    conn.disconnect()
                }
            }
            ui.post {
                progress.dismiss()
                if (act.isFinishing || (Build.VERSION.SDK_INT >= 17 && act.isDestroyed)) return@post
                err.onSuccess {
                    val f = file
                    if (f == null) toast(act, "下载失败")
                    else install(act, f)
                }.onFailure { e -> toast(act, "下载失败：" + friendly(e)) }
            }
        }.start()
    }

    private fun install(act: Activity, file: File) {
        if (Build.VERSION.SDK_INT >= 26 && !act.packageManager.canRequestPackageInstalls()) {
            AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
                .setTitle("需要安装权限")
                .setMessage("系统要求先允许「安装未知应用」，开启后返回这里会继续安装。")
                .setPositiveButton("去开启") { _, _ ->
                    runCatching {
                        act.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            Uri.parse("package:" + act.packageName)))
                    }
                }
                .setNegativeButton("取消", null)
                .show()
            return
        }
        runCatching {
            val uri = FileProvider.getUriForFile(act, act.packageName + ".fileprovider", file)
            act.startActivity(Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            })
        }.onFailure { toast(act, "调起安装失败：" + friendly(it)) }
    }

    // ---- 网络 ----

    private fun fetchLatest(base: String): Info? {
        val conn = open(base + PATH_LATEST)
        return try {
            val code = conn.responseCode
            if (code == 404) return null            // 还没发布过
            if (code !in 200..299) throw IOException("HTTP $code")
            val text = conn.inputStream.bufferedReader().use { it.readText() }
            val o = JSONObject(text)
            if (!o.optBoolean("ok")) throw IOException(o.optString("message", "服务端返回错误"))
            val vc = o.optInt("versionCode", 0)
            if (vc <= 0) return null
            Info(vc, o.optString("versionName"), o.optString("notes"),
                o.optLong("size"), o.optString("sha256"))
        } finally {
            conn.disconnect()
        }
    }

    private fun open(url: String): HttpURLConnection {
        val raw = URL(url).openConnection()
        val conn = raw as HttpURLConnection
        if (raw is HttpsURLConnection) {
            raw.sslSocketFactory = ssl.socketFactory
            raw.hostnameVerifier = Secure.anyHost
        }
        conn.connectTimeout = 15000
        conn.readTimeout = 60000
        conn.setRequestProperty("X-Muyu-Client", Api.CLIENT_ID)
        conn.setRequestProperty("Accept", "application/json")
        conn.setRequestProperty("Connection", "close")
        return conn
    }

    private fun normalize(server: String): String {
        val s = server.trim().trimEnd('/')
        return if (s.startsWith("http")) s else "https://$s"
    }

    private fun friendly(e: Throwable): String = when (e) {
        is java.net.UnknownHostException -> "连不上服务器"
        is java.net.SocketTimeoutException -> "连接超时"
        is javax.net.ssl.SSLException -> "证书校验失败"
        else -> e.message ?: "网络错误"
    }

    private fun toast(act: Activity, msg: String) = Ui.toast(act, msg)
}
