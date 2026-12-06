package com.muyu.admin.data

import android.content.Context
import com.muyu.admin.BuildConfig
import com.muyu.admin.net.Secure

/**
 * 本地配置。两条硬规矩：
 *  1. 令牌只存有效期内的那一串，过期后不再用它去试 —— 直接走自动登录。
 *  2. 账号密码只有在勾了「自动登录」时才落盘，而且是 Keystore 加密后的密文。
 */
class Prefs(ctx: Context) {

    private val sp = ctx.applicationContext.getSharedPreferences("muyu_admin", Context.MODE_PRIVATE)

    /**
     * 服务器地址。编译版（LOCK_SERVER=true）永远用打包时写进来的值，
     * 本地存什么都不算数；通用版才允许用户在登录页改。
     */
    var server: String
        get() = if (BuildConfig.LOCK_SERVER) BuildConfig.DEFAULT_SERVER_URL.trimEnd('/')
                else (sp.getString("server", BuildConfig.DEFAULT_SERVER_URL)
                        ?: BuildConfig.DEFAULT_SERVER_URL)
        set(v) {
            if (BuildConfig.LOCK_SERVER) return
            sp.edit().putString("server", v.trim().trimEnd('/')).apply()
        }

    var username: String
        get() = sp.getString("username", "") ?: ""
        set(v) = sp.edit().putString("username", v).apply()

    /** 令牌和密码一样按密文落盘（KeyStore AES-GCM），库/备份泄露也拿不到明文。 */
    var token: String
        get() {
            val enc = sp.getString("token", "") ?: ""
            if (enc.isBlank()) return ""
            val plain = Secure.decrypt(enc)
            return if (plain.isBlank()) "" else plain
        }
        set(v) = sp.edit().putString("token", if (v.isBlank()) "" else Secure.encrypt(v)).apply()

    var tokenExpires: Long
        get() = sp.getLong("tokenExpires", 0L)
        set(v) = sp.edit().putLong("tokenExpires", v).apply()

    /** 液态玻璃按钮（默认开）。 */
    var glassUi: Boolean
        get() = sp.getBoolean("glass_ui", true)
        set(v) = sp.edit().putBoolean("glass_ui", v).apply()

    var autoLogin: Boolean
        get() = sp.getBoolean("autoLogin", true)
        set(v) = sp.edit().putBoolean("autoLogin", v).apply()

    /** 勾了自动登录才保存（加密存储）。 */
    var password: String
        get() = Secure.decrypt(sp.getString("password", "") ?: "")
        set(v) {
            sp.edit().putString("password", if (v.isBlank()) "" else Secure.encrypt(v)).apply()
        }

    val deviceName: String
        get() = sp.getString("device", "")?.takeIf { it.isNotBlank() }
            ?: (android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL).trim()

    /** 令牌是否还能用（留 60 秒余量，免得刚好卡在过期那一秒）。 */
    val tokenAlive: Boolean
        get() = token.isNotBlank() && tokenExpires > System.currentTimeMillis() / 1000 + 60

    fun saveSession(tok: String, expiresAt: Long, user: String) {
        token = tok
        tokenExpires = expiresAt
        username = user
    }

    fun clearSession() {
        token = ""
        tokenExpires = 0L
    }

    fun clearAll() {
        sp.edit().clear().apply()
    }
}
