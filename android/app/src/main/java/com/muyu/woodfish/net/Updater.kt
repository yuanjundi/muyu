package com.muyu.woodfish.net

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.core.content.FileProvider
import com.muyu.woodfish.BuildConfig
import com.muyu.woodfish.core.Cfg
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.Executors

/**
 * 自动升级。
 *
 * 流程：拉 /api/v1/app/latest → 比对 versionCode → 下载 APK → 校验 SHA-256 →
 * 交给系统安装器（用户确认一次）。全程走和应用同一套证书锁定的 HTTPS 连接，
 * 所以服务器是谁、包有没有被换过，都是能验的。
 *
 * 不做静默安装：普通应用没有那个权限，硬来就得申请设备管理员或依赖 root，
 * 对这个项目来说代价大于收益。
 */
object Updater {

    data class Release(
        val code: Int,
        val name: String,
        val size: Long,
        val sha256: String,
        val notes: String,
        /** 管理员推送的时间戳；0 表示不是推送，只是例行检查发现的新版本 */
        val pushedAt: Long = 0,
        val pushMessage: String = "",
        val force: Boolean = false
    ) {
        val isPush: Boolean get() = pushedAt > 0
    }

    private val executor = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    /** 例行检查：3 小时一次，没人催就别老敲服务器。 */
    private const val CHECK_INTERVAL_MS = 3 * 60 * 60 * 1000L

    /** 推送轮询：5 分钟一次。管理员点「推送」后，最迟 5 分钟客户端就会弹窗。 */
    const val PUSH_POLL_MS = 5 * 60 * 1000L

    fun shouldAutoCheck(): Boolean =
        System.currentTimeMillis() - Cfg.lastUpdateCheck > CHECK_INTERVAL_MS

    fun shouldPollPush(): Boolean =
        System.currentTimeMillis() - Cfg.lastPushPoll > PUSH_POLL_MS

    /**
     * 例行检查新版本（3 小时节流）。有更新时在主线程回调 release，否则回调 null。
     * 网络错误静默吞掉 —— 升级检查不该打扰用户。
     */
    // 测试版不接更新通道：包名不同，装官方包会失败；也不该被正式推送打扰
    private fun beta() = com.muyu.woodfish.BuildConfig.BETA

    fun check(manual: Boolean, callback: (Release?) -> Unit) {
        if (beta()) {                       // 测试版：不查、不提示、不下载
            if (manual) callback(null)
            return
        }
        executor.execute {
            val release = runCatching {
                val json = Api.latestApp()
                val code = json.optInt("versionCode", 0)
                val name = json.optString("versionName", code.toString())
                when {
                    code <= BuildConfig.VERSION_CODE -> null
                    // 用户说过「以后再说」的版本，自动检查就别再烦他了；手动检查照弹
                    !manual && code <= Cfg.dismissedCode -> null
                    else -> Release(
                        code = code,
                        name = name,
                        size = json.optLong("size", 0L),
                        sha256 = json.optString("sha256", ""),
                        notes = json.optString("notes", "")
                    )
                }
            }.getOrNull()

            Cfg.lastUpdateCheck = System.currentTimeMillis()
            Cfg.lastPushPoll = System.currentTimeMillis()
            main.post { callback(release) }
            if (manual && release == null) {
                main.post { }
            }
        }
    }

    /**
     * 只问「管理员有没有推送」这一件事，5 分钟一次。
     *
     * 和 [check] 分开是为了互不干扰：推送要快（5 分钟），例行检查要慢（3 小时），
     * 混在一起的话，谁都会把对方的时间戳刷掉。
     */
    fun pollPush(callback: (Release?) -> Unit) {
        executor.execute {
            val release = runCatching {
                val json = Api.latestApp()
                val push = json.optJSONObject("push") ?: return@runCatching null
                val pushCode = push.optInt("versionCode", 0)
                val at = push.optLong("at", 0L)
                val force = push.optBoolean("force", false)
                // 强制更新：无视「已处理」标记 —— 管理员勾了强制，弹窗会一直打断直到升级；
                // 普通推送才尊重 lastPushAt，弹一次就不烦人。
                val stale = !force && at <= Cfg.lastPushAt
                if (pushCode <= BuildConfig.VERSION_CODE || stale) null
                else Release(
                    code = pushCode,
                    name = push.optString("versionName").ifEmpty { pushCode.toString() },
                    size = json.optLong("size", 0L),
                    sha256 = json.optString("sha256", ""),
                    notes = json.optString("notes", ""),
                    pushedAt = at,
                    pushMessage = push.optString("message"),
                    force = force
                )
            }.getOrNull()

            Cfg.lastPushPoll = System.currentTimeMillis()
            main.post { callback(release) }
        }
    }

    /**
     * 弹过窗就算处理过这次推送；同一个 code 也不再从例行检查里重复弹。
     * @param seenPush false 表示用户点了「以后再说」，那这个版本以后也不再自动提示
     */
    fun markHandled(release: Release, seenPush: Boolean = true) {
        if (seenPush && release.pushedAt > 0) Cfg.lastPushAt = release.pushedAt
        if (!seenPush) Cfg.dismissedCode = release.code
    }

    /**
     * 下载并唤起系统安装器。
     * @param onProgress 0..100，主线程回调
     * @param onError 失败原因，主线程回调
     */
    fun downloadAndInstall(
        activity: Activity,
        release: Release,
        onProgress: (Int) -> Unit,
        onError: (String) -> Unit
    ) {
        // 没有「安装未知应用」权限时先去要，回来再走一次
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !activity.packageManager.canRequestPackageInstalls()
        ) {
            main.post {
                activity.startActivity(
                    Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + activity.packageName)
                    )
                )
                onError("请先允许「安装未知应用」，然后重新点更新")
            }
            return
        }

        executor.execute {
            val dir = File(activity.cacheDir, "update").apply { mkdirs() }
            val apk = File(dir, "muyu-${release.code}.apk")
            try {
                Api.downloadApk(apk) { percent -> main.post { onProgress(percent) } }
                val actual = sha256(apk)
                if (release.sha256.isNotEmpty() && !actual.equals(release.sha256, ignoreCase = true)) {
                    apk.delete()
                    main.post { onError("安装包校验失败（SHA-256 不匹配），已删除") }
                    return@execute
                }
                applyOverlay(activity)
                main.post { install(activity, apk, onError) }
            } catch (e: Exception) {
                apk.delete()
                main.post { onError(e.message ?: "下载失败") }
            }
        }
    }

    private fun applyOverlay(activity: Activity) {
        runCatching {
            activity.overridePendingTransition(
                android.R.anim.fade_in, android.R.anim.fade_out
            )
        }
    }

    private fun install(activity: Activity, apk: File, onError: (String) -> Unit) {
        try {
            val uri = FileProvider.getUriForFile(
                activity, activity.packageName + ".fileprovider", apk
            )
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            activity.startActivity(intent)
        } catch (e: Exception) {
            onError("无法唤起安装器：${e.message}")
        }
    }

    /** 装完顺手清掉缓存里的旧包，别一直占着几十 MB。 */
    fun cleanCache(ctx: Context) {
        runCatching {
            val dir = File(ctx.cacheDir, "update")
            if (!dir.isDirectory) return@runCatching
            val newest = dir.listFiles()?.maxByOrNull { it.lastModified() }
            dir.listFiles()?.forEach { if (it != newest) it.delete() }
        }
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(1 shl 16)
            while (true) {
                val read = input.read(buffer)
                if (read <= 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }
}
