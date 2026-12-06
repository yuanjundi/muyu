package com.muyu.admin.net

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.X509Certificate
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

/**
 * 证书与本地密钥。
 *
 * 服务端用的是自签证书，系统 CA 链上找不到，所以这里做**固定指纹校验**：
 * 只认 build 时写进来的那一张（muyu.certPin），SPKI 摘要对不上就直接拒连。
 * 这比「信任所有证书」安全得多：中间人换成自己的自签证书也过不去。
 *
 * 账号密码（自动登录用）走 AndroidKeyStore 里的 AES-GCM 密钥加密后再落盘，
 * 明文不落地；密钥不可导出，换机/清数据即失效。
 */
object Secure {

    fun sslContext(pin: String): SSLContext {
        val tm: X509TrustManager = if (pin.isBlank()) {
            // 没配指纹（自测构建）时不做链校验；正式包一定带 pin
            object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {}
                override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {}
                override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            }
        } else {
            object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {}

                override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
                    val leaf = chain.firstOrNull() ?: throw java.security.cert.CertificateException("无证书")
                    val digest = MessageDigest.getInstance("SHA-256")
                        .digest(leaf.publicKey.encoded)
                    val hex = digest.joinToString("") { "%02x".format(it) }
                    if (!hex.equals(pin.replace(":", "").trim(), ignoreCase = true)) {
                        throw java.security.cert.CertificateException("服务器证书指纹不匹配")
                    }
                }

                override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            }
        }
        val ctx = SSLContext.getInstance("TLS")
        ctx.init(null, arrayOf<TrustManager>(tm), SecureRandom())
        return ctx
    }

    /** 指纹校验已经确认了「对面就是那台服务器」，主机名再校验意义不大（内网 IP 会不匹配）。 */
    val anyHost: HostnameVerifier = HostnameVerifier { _, _ -> true }

    // ---- 本地凭据保险箱 ----

    private const val ALIAS = "muyu-admin-secrets"
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        (ks.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        gen.init(
            KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return gen.generateKey()
    }

    fun encrypt(plain: String): String = runCatching {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val iv = cipher.iv
        val ct = cipher.doFinal(plain.toByteArray())
        Base64.encodeToString(iv, Base64.NO_WRAP) + ":" +
                Base64.encodeToString(ct, Base64.NO_WRAP)
    }.getOrDefault("")

    fun decrypt(blob: String): String = runCatching {
        if (blob.isBlank() || !blob.contains(":")) return ""
        val (ivB64, ctB64) = blob.split(":", limit = 2)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(),
            GCMParameterSpec(128, Base64.decode(ivB64, Base64.NO_WRAP)))
        String(cipher.doFinal(Base64.decode(ctB64, Base64.NO_WRAP)))
    }.getOrDefault("")
}
