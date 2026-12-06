package com.muyu.woodfish.core

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 用 Android Keystore 里的 AES-256-GCM 密钥加密本地敏感数据。
 * 私钥（激活码）与会话 token 只以密文形式落盘，密钥本身不出 TEE/StrongBox。
 */
object SecureStore {
    private const val ALIAS = "muyu_vault_v1"
    private const val PREF = "muyu_vault"
    private lateinit var sp: SharedPreferences

    fun init(ctx: Context) {
        sp = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE)
    }

    private fun secretKey(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = ks.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry
        if (existing != null) return existing.secretKey
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return generator.generateKey()
    }

    fun put(key: String, value: String) {
        runCatching {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, secretKey())
            val iv = cipher.iv
            val ct = cipher.doFinal(value.toByteArray(Charsets.UTF_8))
            val packed = b64(iv) + "." + b64(ct)
            sp.edit().putString(key, packed).apply()
        }
    }

    fun get(key: String): String? {
        val packed = sp.getString(key, null) ?: return null
        return runCatching {
            val parts = packed.split(".")
            if (parts.size != 2) return null
            val iv = decodeAny(parts[0])
            val ct = decodeAny(parts[1])
            // GCM 的 IV 必须是 12 字节；解错了立刻能发现，别让它静默变成「没登录」
            if (iv.size != 12 || ct.size < 17) return null
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, iv))
            String(cipher.doFinal(ct), Charsets.UTF_8)
        }.getOrNull()
    }

    /**
     * 写入时用的是 URL_SAFE 字母表（含 `-` `_`），解码必须用同一张表。
     * Android 的标准解码器遇到不认识的字符会「静默丢掉」，不是抛异常 ——
     * 所以以前用默认表解 URL_SAFE 数据会得到长度不对的 IV，
     * 解密必然失败，表现就是「每次重开都要重新登录」。
     *
     * 这里两种表都试：先按写入时的 URL_SAFE 解，长度不对再退回标准表（兼容历史数据）。
     */
    private fun decodeAny(text: String): ByteArray {
        val urlSafe = Base64.decode(text, Base64.NO_WRAP or Base64.URL_SAFE)
        if (urlSafe.size >= 12) return urlSafe
        return Base64.decode(text, Base64.NO_WRAP)
    }

    fun remove(key: String) {
        sp.edit().remove(key).apply()
    }

    private fun b64(raw: ByteArray): String =
        Base64.encodeToString(raw, Base64.NO_WRAP or Base64.URL_SAFE)
}
