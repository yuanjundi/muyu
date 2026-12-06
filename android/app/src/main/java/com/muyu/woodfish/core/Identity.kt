package com.muyu.woodfish.core

import android.util.Base64
import java.security.KeyFactory
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.PKCS8EncodedKeySpec

/**
 * 激活码格式：MUYU1.<base64url(PKCS#8 私钥)>.<base64url(未压缩公钥 65B)>
 * 私钥由 NAS 上的 admin.py 生成，服务端只存公钥；APP 用私钥对每个请求签名。
 */
class IdentityKey(val privateKey: PrivateKey, val publicKey: ByteArray) {

    fun sign(message: ByteArray): ByteArray {
        val signature = Signature.getInstance("SHA256withECDSA")
        signature.initSign(privateKey)
        signature.update(message)
        return signature.sign()
    }
}

object Identity {
    @Volatile
    private var cachedActivation: String? = null
    @Volatile
    private var cachedKey: IdentityKey? = null

    fun of(activation: String): IdentityKey? {
        val trimmed = activation.trim()
        if (trimmed == cachedActivation) return cachedKey
        val parsed = parse(trimmed) ?: return null
        cachedActivation = trimmed
        cachedKey = parsed
        return parsed
    }

    private fun parse(activation: String): IdentityKey? = runCatching {
        val parts = activation.split(".")
        require(parts.size == 3 && parts[0] == "MUYU1") { "激活码格式不正确" }
        val pkcs8 = b64u(parts[1])
        val pub = b64u(parts[2])
        require(pkcs8.isNotEmpty()) { "私钥为空" }
        require(pub.size == 65 && pub[0] == 0x04.toByte()) { "公钥格式不正确" }
        val key = KeyFactory.getInstance("EC")
            .generatePrivate(PKCS8EncodedKeySpec(pkcs8))
        IdentityKey(key, pub)
    }.getOrNull()

    fun b64u(text: String): ByteArray {
        val padded = text + "=".repeat((4 - text.length % 4) % 4)
        return Base64.decode(padded, Base64.NO_WRAP or Base64.URL_SAFE)
    }

    fun looksLikeActivation(text: String): Boolean {
        val t = text.trim()
        return t.startsWith("MUYU1.") && t.count { it == '.' } == 2
    }
}
