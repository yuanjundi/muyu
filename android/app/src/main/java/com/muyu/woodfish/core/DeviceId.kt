package com.muyu.woodfish.core

import android.content.Context
import android.os.Build
import android.provider.Settings
import java.security.MessageDigest
import java.util.UUID

/**
 * 设备指纹。
 *
 * 同一台手机 + 同一个签名 + 同一个包名 → 同一个 id：
 *  - `ANDROID_ID` 从 Android 8 起是按「应用签名 + 用户 + 设备」派生的，卸载重装不变，恢复出厂才变
 *  - 再拼上厂商/型号/设备代号，避免某些定制 ROM 把 ANDROID_ID 搞成同一个值
 *
 * 服务端把会话绑到这个 id 上，于是：
 *  - 换手机 / 恢复出厂 → id 变了 → 需要重新要验证码（合理，私钥可能也带过去了但不是同一台机）
 *  - 同一台手机卸了重装 → id 不变 → 粘回激活码就能续上，不用再找管理员
 *
 * 注意：这不是安全边界，真正的身份凭据是 ECDSA 私钥；设备指纹只用来
 * 拦住「私钥被复制到另一台手机」这种情况，以及让续期有个稳定的锚点。
 */
object DeviceId {
    @Volatile
    private var cached: String? = null

    fun get(ctx: Context): String {
        cached?.let { return it }
        val app = ctx.applicationContext
        val androidId = runCatching {
            Settings.Secure.getString(app.contentResolver, Settings.Secure.ANDROID_ID)
        }.getOrNull().orEmpty()

        // 极少数 ROM 会返回空或全 0，那种情况用本地持久化的随机种子兜底
        val seed = if (androidId.isBlank() || androidId.all { it == '0' }) {
            fallbackSeed(app)
        } else {
            androidId
        }

        val raw = listOf(
            seed,
            Build.MANUFACTURER, Build.BRAND, Build.MODEL, Build.DEVICE,
            app.packageName
        ).joinToString("|")
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        val id = digest.joinToString("") { "%02x".format(it) }.take(48)
        cached = id
        return id
    }

    private fun fallbackSeed(ctx: Context): String {
        val sp = ctx.getSharedPreferences("muyu_cfg", Context.MODE_PRIVATE)
        sp.getString("device_seed", null)?.let { return it }
        val value = UUID.randomUUID().toString()
        sp.edit().putString("device_seed", value).apply()
        return value
    }
}
