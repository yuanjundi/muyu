package com.muyu.admin.net

import android.os.Build
import com.muyu.admin.BuildConfig
import com.muyu.admin.data.Prefs
import org.json.JSONObject
import java.io.BufferedReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.UUID
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

class ApiException(val status: Int, val code: String, override val message: String) :
    Exception(message)

/**
 * 和服务器通信只走这一个类（纯 API，没有任何网页）。
 *
 * 每个请求都带：
 *   X-Muyu-Client  —— 服务端据此认定「这是木鱼管理 App」，脚本/爬虫一律 403
 *   Authorization  —— 30 天令牌
 *   X-Muyu-Ts / X-Muyu-Nonce / X-Muyu-Sign
 *       sign = HMAC-SHA256(令牌, "方法\n路径?查询\n时间戳\n随机数\nbody_sha256")
 * 服务端会重算签名、查时间窗（±300s）、查 nonce 是否用过 —— 抓到明文也改不了参数、
 * 也没法重放。
 */
class Api(val prefs: Prefs) {

    companion object {
        val CLIENT_ID = "admin-android/${BuildConfig.VERSION_NAME} " +
                "(android ${Build.VERSION.SDK_INT}; ${Build.MANUFACTURER} ${Build.MODEL})"
        private const val TIMEOUT = 20000
    }

    // debug 包不钉证书（要在模拟器上连自测服务器）；release 一定钉。
    private val ctx = Secure.sslContext(
        if (BuildConfig.DEBUG) "" else BuildConfig.CERT_PIN_SHA256)

    private fun base(): String {
        val s = prefs.server.trim().trimEnd('/')
        return if (s.startsWith("http")) s else "https://$s"
    }

    private fun sha256Hex(b: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

    private fun sign(token: String, method: String, path: String, ts: Long,
                     nonce: String, body: ByteArray): String {
        val msg = "$method\n$path\n$ts\n$nonce\n${sha256Hex(body)}"
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(token.toByteArray(), "HmacSHA256"))
        return mac.doFinal(msg.toByteArray()).joinToString("") { "%02x".format(it) }
    }

    fun query(vararg pairs: Pair<String, Any?>): String {
        val sb = StringBuilder()
        for ((k, v) in pairs) {
            if (v == null) continue
            sb.append(if (sb.isEmpty()) "?" else "&")
            sb.append(URLEncoder.encode(k, "UTF-8")).append("=")
                .append(URLEncoder.encode(v.toString(), "UTF-8"))
        }
        return sb.toString()
    }

    @Throws(ApiException::class)
    fun get(path: String, query: String = ""): JSONObject =
        send("GET", path + query, null, "application/json")

    @Throws(ApiException::class)
    fun post(path: String, body: JSONObject): JSONObject =
        send("POST", path, body.toString().toByteArray(), "application/json")

    @Throws(ApiException::class)
    fun postRaw(path: String, query: String, bytes: ByteArray, contentType: String): JSONObject =
        send("POST", path + query, bytes, contentType)

    /** 登录：不需要令牌，但仍带客户端标识；服务端按 IP / 账号双计数限流。 */
    @Throws(ApiException::class)
    fun login(user: String, pass: String, device: String): JSONObject {
        val body = JSONObject()
            .put("username", user).put("password", pass).put("device", device)
            .toString().toByteArray()
        return send("POST", "/mapi/login", body, "application/json", withToken = false)
    }

    /**
     * 下载二进制（反馈附件）。附件只对后台开放，必须带令牌 + 签名，
     * 所以不能直接把 URL 丢给 ImageView 或浏览器，只能在这里取字节。
     */
    @Throws(ApiException::class)
    fun getBytes(pathWithQuery: String): ByteArray {
        val token = prefs.token
        val ts = System.currentTimeMillis() / 1000
        val nonce = UUID.randomUUID().toString().replace("-", "")
        val conn = URL(base() + pathWithQuery).openConnection() as HttpURLConnection
        if (conn is javax.net.ssl.HttpsURLConnection) {
            conn.sslSocketFactory = ctx.socketFactory
            conn.hostnameVerifier = Secure.anyHost
        }
        conn.requestMethod = "GET"
        conn.connectTimeout = TIMEOUT
        conn.readTimeout = 30000
        conn.useCaches = false
        conn.setRequestProperty("X-Muyu-Client", CLIENT_ID)
        conn.setRequestProperty("Accept", "*/*")
        conn.setRequestProperty("Authorization", "Bearer $token")
        conn.setRequestProperty("X-Muyu-Ts", ts.toString())
        conn.setRequestProperty("X-Muyu-Nonce", nonce)
        conn.setRequestProperty(
            "X-Muyu-Sign", sign(token, "GET", pathWithQuery, ts, nonce, ByteArray(0)))
        val status = try {
            conn.responseCode
        } catch (e: Exception) {
            throw ApiException(0, "NETWORK", "连不上服务器")
        }
        if (status !in 200..299) {
            val msg = conn.errorStream?.bufferedReader()?.use(BufferedReader::readText).orEmpty()
            if (status == 401) prefs.clearSession()
            throw ApiException(status, "HTTP_$status", msg.take(120).ifBlank { "附件读取失败" })
        }
        return conn.inputStream.use { it.readBytes() }
    }

    private fun send(method: String, path: String, body: ByteArray?,
                     contentType: String, withToken: Boolean = true): JSONObject {
        val token = if (withToken) prefs.token else ""
        val bytes = body ?: ByteArray(0)
        val ts = System.currentTimeMillis() / 1000
        val nonce = UUID.randomUUID().toString().replace("-", "")
        val url = URL(base() + path)
        val raw = url.openConnection()
        val conn = raw as HttpURLConnection
        if (raw is javax.net.ssl.HttpsURLConnection) {
            raw.sslSocketFactory = ctx.socketFactory
            raw.hostnameVerifier = Secure.anyHost
        }
        conn.requestMethod = method
        conn.connectTimeout = TIMEOUT
        conn.readTimeout = TIMEOUT
        conn.useCaches = false
        conn.setRequestProperty("X-Muyu-Client", CLIENT_ID)
        conn.setRequestProperty("Accept", "application/json")
        conn.setRequestProperty("Content-Type", contentType)
        if (token.isNotBlank()) {
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.setRequestProperty("X-Muyu-Ts", ts.toString())
            conn.setRequestProperty("X-Muyu-Nonce", nonce)
            conn.setRequestProperty("X-Muyu-Sign", sign(token, method, path, ts, nonce, bytes))
        }
        if (method != "GET" && bytes.isNotEmpty()) {
            conn.doOutput = true
            conn.setFixedLengthStreamingMode(bytes.size)
            conn.outputStream.use { it.write(bytes) }
        }
        val status = try {
            conn.responseCode
        } catch (e: Exception) {
            throw ApiException(0, "NETWORK", "连不上服务器：${e.message ?: "网络异常"}")
        }
        val stream = if (status in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.bufferedReader()?.use(BufferedReader::readText).orEmpty()
        if (status in 200..299) {
            return try {
                JSONObject(text.ifBlank { "{}" })
            } catch (e: Exception) {
                throw ApiException(status, "BAD_JSON", "服务器返回的内容无法解析")
            }
        }
        var code: String
        var msg: String
        try {
            val o = JSONObject(text)
            code = o.optString("code", "ERROR")
            msg = o.optString("message", "请求失败（$status）")
        } catch (e: Exception) {
            code = "HTTP_$status"
            msg = "请求失败（$status）"
        }
        if (status == 401) prefs.clearSession()   // 令牌失效：让上层走重新登录
        throw ApiException(status, code, msg)
    }
}
