package com.muyu.woodfish.net

import android.util.Base64
import com.muyu.woodfish.App
import com.muyu.woodfish.BuildConfig
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.DeviceId
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.data.Op
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

class ApiException(
    val code: String,
    override val message: String,
    val status: Int,
    val payload: JSONObject? = null
) : Exception(message)

/**
 * HTTPS 客户端：
 *  - 证书锁定（只认 gradle.properties 里配置的 SHA-256 指纹）
 *  - 每个请求都用用户私钥签名：MUYU1\n方法\n路径\n时间戳\nnonce\nbody的sha256
 *  - 服务端返回 CLOCK_SKEW 时用 serverTime 自动校准本机时间再重试一次
 */
object Api {
    @Volatile
    private var clockOffsetMs: Long = 0L
    private val random = SecureRandom()

    /** 刚升级后的首个请求带上 X-Muyu-Upgrade，服务端据此清理旧版本的影子设备。 */
    @Volatile
    private var upgraded = false

    fun markUpgraded() {
        upgraded = true
    }

    private fun nowSeconds(): Long = (System.currentTimeMillis() + clockOffsetMs) / 1000

    private fun sslContext(): SSLContext {
        val pins = BuildConfig.CERT_PIN_SHA256
            .split(",", ";")
            .map { it.trim().replace(":", "").lowercase() }
            .filter { it.length == 64 }
        if (pins.isEmpty()) {
            return SSLContext.getDefault()
        }
        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit

            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                val leaf = chain?.firstOrNull() ?: throw CertificateException("服务器未提供证书")
                // pin 支持两种：整证书 SHA-256，以及 SPKI（SubjectPublicKeyInfo）SHA-256。
                // 之前只算整证书，但打包时填的是 SPKI 指纹，导致真机 TLS 握手永远失败
                // （报「检查网络」，请求根本到不了服务端）。这里两种都算，任一命中即可，
                // 既修好了 SPKI pin，也兼容历史用整证书指纹打的包。
                fun hex(bytes: ByteArray) =
                    MessageDigest.getInstance("SHA-256").digest(bytes)
                        .joinToString("") { "%02x".format(it) }
                val certFp = hex(leaf.encoded)
                val spkiFp = hex(leaf.publicKey.encoded)
                if (pins.none { it.equals(certFp, true) || it.equals(spkiFp, true) }) {
                    throw CertificateException("服务器证书指纹不匹配，可能被中间人劫持")
                }
                leaf.checkValidity()
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }
        val ctx = SSLContext.getInstance("TLS")
        ctx.init(null, arrayOf(trustManager), SecureRandom())
        return ctx
    }

    private val defaultSsl: SSLContext by lazy { sslContext() }

    fun login(username: String, otp: String, key: IdentityKey, deviceId: String): JSONObject {
        val body = JSONObject().put("username", username).put("otp", otp)
            .put("deviceId", deviceId)
            .put("client", "android/" + BuildConfig.VERSION_NAME)
        return request("POST", "/api/v1/auth/login", body, username, key, null)
    }

    /** 滑动续期：拿私钥 + 现有令牌换一个新的长期令牌，用户无感。 */
    fun renew(session: Session, key: IdentityKey, deviceId: String): JSONObject {
        val body = JSONObject().put("deviceId", deviceId)
        return request("POST", "/api/v1/auth/renew", body, session.username, key, session.token)
    }

    /** 账号档案：内部研发标记 + 登录来源（升级后没重新登录也能拿到）。 */
    fun profile(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/profile", null, session.username, key, session.token)

    fun count(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/count", null, session.username, key, session.token)

    fun sync(session: Session, key: IdentityKey, ops: List<Op>): JSONObject {
        val array = JSONArray()
        ops.forEach { op ->
            array.put(JSONObject().put("id", op.id).put("delta", op.delta).put("ts", op.ts / 1000))
        }
        val body = JSONObject().put("ops", array)
        return request("POST", "/api/v1/count/sync", body, session.username, key, session.token)
    }

    fun reset(session: Session, key: IdentityKey, expectedRev: Long): JSONObject {
        val body = JSONObject().put("expectedRev", expectedRev)
        return request("POST", "/api/v1/count/reset", body, session.username, key, session.token)
    }

    /** 改用户名（登录态，签名请求）。 */
    fun setUsername(session: Session, key: IdentityKey, name: String): JSONObject =
        request("POST", "/api/v1/user/name", JSONObject().put("username", name),
            session.username, key, session.token)

    /** 改密码第一步：给绑定手机号发验证码。 */
    fun pwdSend(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/user/pwd/send", JSONObject(),
            session.username, key, session.token)

    /** 改密码第二步：验证码 + 新密码。 */
    fun pwdChange(session: Session, key: IdentityKey, code: String, pwd: String): JSONObject =
        request("POST", "/api/v1/user/pwd", JSONObject()
            .put("code", code).put("password", pwd),
            session.username, key, session.token)

    /**
     * 提交意见反馈：详细描述 + 截图（base64，至少 1 张）+ 可选视频（base64）。
     * 联网慢/视频大，读超时单独放宽到 120 秒。
     * 具体字数、文件类型、大小全部由服务端再校验一遍，客户端校验只是提前提示。
     */
    fun feedback(session: Session, key: IdentityKey, text: String,
                 images: List<String>, video: String): JSONObject {
        val arr = org.json.JSONArray()
        images.forEach { arr.put(it) }
        val body = JSONObject().put("text", text).put("images", arr)
        if (video.isNotEmpty()) body.put("video", video)
        return request("POST", "/api/v1/feedback", body,
            session.username, key, session.token, timeoutMs = 120000)
    }

    fun logout(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/auth/logout", JSONObject(), session.username, key, session.token)

    /**
     * 心跳：前台每分钟一次，服务端据此算在线人数。
     * 顺带把当前版本报上去，后台就能看到「谁还在 1.7.1」。
     */
    fun presence(session: Session, key: IdentityKey): JSONObject {
        val body = JSONObject()
            .put("appVersion", BuildConfig.VERSION_NAME)
            .put("versionCode", BuildConfig.VERSION_CODE)
            .put("deviceId", deviceId())
            // 已处理过的最新推送时间：后台用它算「多少台收到了通知」
            .put("pushAck", Cfg.lastPushAt)
        return request("POST", "/api/v1/presence", body, session.username, key, session.token)
    }

    // ---- 2.0.0 装扮商店 + 房间展示事件 ----

    fun shopCatalog(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/shop/catalog", null, session.username, key, session.token)

    fun shopBuy(session: Session, key: IdentityKey, itemId: String): JSONObject =
        request("POST", "/api/v1/shop/buy",
            JSONObject().put("itemId", itemId), session.username, key, session.token)

    fun shopEquip(session: Session, key: IdentityKey, slot: String,
                  itemId: String): JSONObject =
        request("POST", "/api/v1/shop/equip",
            JSONObject().put("slot", slot).put("itemId", itemId),
            session.username, key, session.token)

    /** 房间内入场特效与敲击事件的增量拉取（query 不参与签名）。 */
    fun roomEvents(session: Session, key: IdentityKey, kind: String,
                   roomId: Long, after: Long): JSONObject {
        val q = "?kind=$kind&roomId=$roomId&after=$after"
        return request("GET", "/api/v1/room/events", null, session.username, key,
            session.token, query = q)
    }

    /** 合奏批量上报自己的敲击（服务端按 seq 转发给同房间其他人）。 */
    fun roomTaps(session: Session, key: IdentityKey, kind: String,
                 roomId: Long, serverTimes: LongArray): JSONObject {
        val arr = JSONArray()
        serverTimes.forEach { arr.put(it) }
        return request("POST", "/api/v1/room/taps",
            JSONObject().put("kind", kind).put("roomId", roomId).put("taps", arr),
            session.username, key, session.token)
    }

    // ---- 全网匹配池（自愿；只传用户名 + 历史功德 + 最近 5 分钟敲击次数） ----
    fun poolStats(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/pool/stats", null, session.username, key, session.token)

    fun poolContribute(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/pool/contribute", JSONObject(), session.username, key, session.token)

    fun poolLeave(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/pool/leave", JSONObject(), session.username, key, session.token)

    // ---- PK 对战（服务器中继，全部走 HTTPS + 签名） ----

    /** 创建房间。signal: {ssids:[...], gps:[lat,lng]}，服务端会脱敏（SSID 哈希、坐标粗化）。 */
    fun pkCreate(session: Session, key: IdentityKey, signal: JSONObject): JSONObject =
        request("POST", "/api/v1/pk/create",
            JSONObject().put("signal", signal), session.username, key, session.token)

    fun pkJoin(session: Session, key: IdentityKey, code: String,
               signal: JSONObject? = null): JSONObject {
        val body = JSONObject().put("code", code)
        if (signal != null && signal.length() > 0) body.put("signal", signal)
        return request("POST", "/api/v1/pk/join", body, session.username, key, session.token)
    }

    /**
     * 查附近等待中的房间。phase: "nearby" 只返回附近（同WiFi/同蓝牙/GPS≤5km），
     * "any" 随机匹配 —— 返回全部等待中的房间（附近排前）。
     *
     * 隐私边界（2026-12-09 修正）：经纬度、Wi-Fi SSID、蓝牙名只发给本台服务器，
     * 用于「匹配附近的人」排序。服务端存的是 round(坐标,2) 粗化值与 SSID 哈希，
     * 不会随全网匹配池同步到总服务器。之前这里被砍成只传 phase，导致
     * 服务端 pk_nearby 的 isNearby 恒 false，附近匹配永远空转 60 秒。
     */
    fun pkNearby(session: Session, key: IdentityKey, lat: Double?, lng: Double?,
                 ssids: List<String>, btName: String? = null,
                 phase: String = "nearby"): JSONObject {
        val parts = mutableListOf<String>()
        if (phase == "any") parts.add("phase=any")
        if (ssids.isNotEmpty()) {
            parts.add("ssids=" + ssids.take(40).joinToString(",") {
                java.net.URLEncoder.encode(it, "UTF-8")
            })
        }
        if (lat != null && lng != null) {
            parts.add("lat=$lat")
            parts.add("lng=$lng")
        }
        if (!btName.isNullOrBlank()) {
            parts.add("bt=" + java.net.URLEncoder.encode(btName, "UTF-8"))
        }
        val q = if (parts.isEmpty()) "" else "?" + parts.joinToString("&")
        // query 不参与签名，签名只覆盖路径
        return request("GET", "/api/v1/pk/nearby", null, session.username, key,
            session.token, query = q)
    }

    /** 上报一次敲击。intervalMs 是与上一击的间隔，服务端据此防连点器。 */
    fun pkHit(session: Session, key: IdentityKey, roomId: Long,
              clientTs: Long, intervalMs: Long): JSONObject =
        request("POST", "/api/v1/pk/hit", JSONObject()
            .put("roomId", roomId)
            .put("clientTs", clientTs / 1000)
            .put("intervalMs", intervalMs),
            session.username, key, session.token)

    /** 网络恢复后把本地攒下的一批击打补传上去（最多 60 击/次）。 */
    fun pkHits(session: Session, key: IdentityKey, roomId: Long,
               hits: List<LongArray>): JSONObject {
        val arr = org.json.JSONArray()
        for (h in hits) {
            arr.put(JSONObject().put("clientTs", h[0] / 1000).put("intervalMs", h[1]))
        }
        return request("POST", "/api/v1/pk/hits", JSONObject()
            .put("roomId", roomId)
            .put("hits", arr),
            session.username, key, session.token)
    }

    /** 密码登录第一步：账号/手机号 + 密码，返回下一步要验什么。 */
    fun pwdLogin(login: String, password: String): JSONObject =
        request("POST", "/api/v1/auth/pwd", JSONObject()
            .put("login", login).put("password", password), null, null, null)

    /** 密码登录第二步：用户名登录验后四位，手机号登录验短信码。 */
    fun pwdStep2(ticket: String, last4: String, code: String): JSONObject {
        val body = JSONObject().put("ticket", ticket)
        if (last4.isNotEmpty()) body.put("last4", last4)
        if (code.isNotEmpty()) body.put("code", code)
        return request("POST", "/api/v1/auth/pwd/step2", body, null, null, null)
    }

    /** 验证码登录 / 改密码：发短信。 */
    fun smsSend(phone: String): JSONObject =
        request("POST", "/api/v1/auth/sms/send", JSONObject().put("phone", phone),
            null, null, null)

    /** 验证码登录：手机号 + 码，直接换会话。 */
    fun smsLogin(phone: String, code: String): JSONObject =
        request("POST", "/api/v1/auth/sms/login", JSONObject()
            .put("phone", phone).put("code", code), null, null, null)

    /** 注册第二步：验证码通过后凭票据设密码。 */
    fun registerCheck(phone: String, code: String): JSONObject =
        request("POST", "/api/v1/register/check", JSONObject()
            .put("phone", phone).put("code", code), null, null, null)

    fun registerComplete(ticket: String, password: String, username: String): JSONObject =
        request("POST", "/api/v1/register/complete", JSONObject()
            .put("ticket", ticket).put("password", password).put("username", username),
            null, null, null)

    /** 注册：发短信验证码（无签名，靠服务端频控防刷）。 */
    fun registerSms(phone: String): JSONObject =
        request("POST", "/api/v1/register/sms", JSONObject().put("phone", phone),
            null, null, null)

    /** 注册：校验验证码并建号，返回激活信息（MUYU1.…）。 */
    fun register(phone: String, code: String, username: String): JSONObject =
        request("POST", "/api/v1/register", JSONObject()
            .put("phone", phone).put("code", code).put("username", username),
            null, null, null)

    fun pkState(session: Session, key: IdentityKey, roomId: Long): JSONObject =
        request("GET", "/api/v1/pk/state", null, session.username, key,
            session.token, query = "?roomId=$roomId")

    /** 点/取消「准备」。双方都就绪后服务端把房间转 active（含 3 秒开局倒计时）。 */
    fun pkReady(session: Session, key: IdentityKey, roomId: Long, ready: Boolean): JSONObject =
        request("POST", "/api/v1/pk/ready", JSONObject()
            .put("roomId", roomId)
            .put("ready", ready),
            session.username, key, session.token)

    fun pkCancel(session: Session, key: IdentityKey, roomId: Long): JSONObject =
        request("POST", "/api/v1/pk/cancel", JSONObject().put("roomId", roomId),
            session.username, key, session.token)

    /** 3.1.0：被判定连点器后主动退出房间（判对方胜）。 */
    fun pkKick(session: Session, key: IdentityKey, roomId: Long): JSONObject =
        request("POST", "/api/v1/pk/kick", JSONObject().put("roomId", roomId),
            session.username, key, session.token)

    // ---- 多人合奏（服务器中继 + 服务端时钟锚定） ----

    fun jamCreate(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/jam/create", JSONObject(), session.username, key, session.token)

    fun jamJoin(session: Session, key: IdentityKey, code: String): JSONObject =
        request("POST", "/api/v1/jam/join", JSONObject().put("code", code.trim().uppercase()),
            session.username, key, session.token)

    fun jamState(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/jam/state", null, session.username, key, session.token)

    fun jamScores(session: Session, key: IdentityKey, query: String): JSONObject {
        val q = if (query.isBlank()) ""
        else "?q=" + java.net.URLEncoder.encode(query, "UTF-8")
        return request("GET", "/api/v1/jam/scores", null, session.username, key,
            session.token, query = q)
    }

    fun jamScore(session: Session, key: IdentityKey, id: String): JSONObject =
        request("GET", "/api/v1/jam/score", null, session.username, key,
            session.token, query = "?id=" + java.net.URLEncoder.encode(id, "UTF-8"))

    fun jamSelect(session: Session, key: IdentityKey, scoreId: String): JSONObject =
        request("POST", "/api/v1/jam/select", JSONObject().put("scoreId", scoreId),
            session.username, key, session.token)

    /** 云端曲目的木鱼节奏谱（服务端 onset 分析；还在算时 notes 为空）。 */
    fun jamAudioScore(session: Session, key: IdentityKey, audioId: String): JSONObject =
        request("GET", "/api/v1/jam/score", null, session.username, key,
            session.token, query = "?audioId=" + java.net.URLEncoder.encode(audioId, "UTF-8"))

    /** 云端曲库（NAS 自有音乐）搜索：房主选歌用。 */
    fun jamLibrary(session: Session, key: IdentityKey, query: String,
                   offset: Int = 0, limit: Int = 40): JSONObject {
        val q = "?offset=$offset&limit=$limit" +
            (if (query.isBlank()) "" else "&q=" + java.net.URLEncoder.encode(query, "UTF-8"))
        return request("GET", "/api/v1/jam/library", null, session.username, key,
            session.token, query = q)
    }

    /** 选云端曲库里的音频：服务端记元数据，各端下载后本地播放。 */
    fun jamSelectAudio(session: Session, key: IdentityKey, audioId: String): JSONObject =
        request("POST", "/api/v1/jam/select", JSONObject().put("audioId", audioId),
            session.username, key, session.token)

    /** 下载器复用应用的证书锁定。 */
    fun sslSocketFactory() = defaultSsl.socketFactory

    fun jamPlay(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/jam/play", JSONObject(), session.username, key, session.token)

    fun jamPause(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/jam/pause", JSONObject(), session.username, key, session.token)

    fun jamStop(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/jam/stop", JSONObject(), session.username, key, session.token)

    fun jamLeave(session: Session, key: IdentityKey): JSONObject =
        request("POST", "/api/v1/jam/leave", JSONObject(), session.username, key, session.token)

    /** 时钟同步：响应 srvMs 是服务端毫秒时间，配合本地发送/接收时刻算偏差。 */
    fun jamClock(session: Session, key: IdentityKey): JSONObject =
        request("GET", "/api/v1/jam/clock", null, session.username, key, session.token)



    private fun deviceId(): String = runCatching { DeviceId.get(App.instance) }.getOrDefault("")

    /** 供激活码登录使用（那里需要显式传设备标识）。 */
    fun deviceIdCached(): String = deviceId()

    /**
     * 服务端当前的登录方式（公开接口，不需要签名）：
     * `mode` = sms / activation，`register` 表示能否自助注册。
     * 登录页据此渲染「手机号 + 验证码」还是「激活码」。
     */
    fun authMode(): JSONObject =
        request("GET", "/api/v1/auth/mode", null, null, null, null)

    fun health(): JSONObject = request("GET", "/api/v1/health", null, null, null, null)

    /** 最新版本信息（公开接口，不需要签名）。 */
    fun latestApp(): JSONObject =
        request("GET", "/api/v1/app/latest", null, null, null, null)

    /**
     * 下载安装包。走和应用同一套证书锁定的连接，所以下载源是可验证的。
     * @return 实际写入的字节数
     */
    fun downloadApk(dest: File, onProgress: (Int) -> Unit): Long {
        val url = URL(Cfg.serverUrl + "/api/v1/app/download")
        val conn = (url.openConnection() as HttpsURLConnection).apply {
            sslSocketFactory = defaultSsl.socketFactory
            connectTimeout = 8000
            readTimeout = 60000
            requestMethod = "GET"
            instanceFollowRedirects = false
            useCaches = false
            setRequestProperty("Connection", "close")
        }
        try {
            val status = conn.responseCode
            if (status !in 200..299) {
                throw ApiException("HTTP_$status", "下载失败（$status）", status, null)
            }
            val total = conn.contentLength.toLong()
            var written = 0L
            var lastPercent = -1
            conn.inputStream.use { input ->
                dest.outputStream().use { output ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val read = input.read(buffer)
                        if (read <= 0) break
                        output.write(buffer, 0, read)
                        written += read
                        if (total > 0) {
                            val percent = ((written * 100) / total).toInt()
                            if (percent != lastPercent) {
                                lastPercent = percent
                                onProgress(percent)
                            }
                        }
                    }
                }
            }
            return written
        } finally {
            conn.disconnect()
        }
    }

    private fun request(
        method: String,
        path: String,
        bodyObj: JSONObject?,
        username: String?,
        key: IdentityKey?,
        token: String?,
        retried: Boolean = false,
        query: String = "",
        timeoutMs: Int = 10000
    ): JSONObject {
        val body: ByteArray = bodyObj?.toString()?.toByteArray(Charsets.UTF_8) ?: ByteArray(0)
        val ts = nowSeconds()
        val nonce = newNonce()
        val headers = HashMap<String, String>()
        headers["Accept"] = "application/json"
        // 版本与设备固定带上：服务端在验签之后顺手记一笔，后台的在线人数与版本分布就有着落了。
        // 旧版本客户端没有这两个头，服务端会忽略。
        headers["X-Muyu-App"] = BuildConfig.VERSION_NAME + "/" + BuildConfig.VERSION_CODE
        deviceId().takeIf { it.isNotEmpty() }?.let { headers["X-Muyu-Device"] = it }
        if (upgraded) headers["X-Muyu-Upgrade"] = "1"
        if (body.isNotEmpty()) headers["Content-Type"] = "application/json; charset=utf-8"
        if (username != null && key != null) {
            val canonical = buildString {
                append("MUYU1\n").append(method).append('\n').append(path).append('\n')
                append(ts).append('\n').append(nonce).append('\n')
                append(sha256Hex(body))
            }.toByteArray(Charsets.UTF_8)
            val signature = key.sign(canonical)
            headers["X-Muyu-User"] = username
            headers["X-Muyu-Ts"] = ts.toString()
            headers["X-Muyu-Nonce"] = nonce
            headers["X-Muyu-Sig"] = Base64.encodeToString(signature, Base64.NO_WRAP)
        }
        if (token != null) headers["Authorization"] = "Bearer $token"

        // query 不参与签名（服务端验签只用 path 部分），只拼进实际 URL
        val url = URL(Cfg.serverUrl + path + query)
        val conn = (url.openConnection() as HttpsURLConnection).apply {
            sslSocketFactory = defaultSsl.socketFactory
            connectTimeout = 6000
            readTimeout = timeoutMs
            requestMethod = method
            instanceFollowRedirects = false
            useCaches = false
            // 不复用连接：移动网络换基站/切 WiFi 后，连接池里的旧连接是半死的，
            // 复用它只会一直卡到读超时。每次新建连接慢一点，但不会假死。
            setRequestProperty("Connection", "close")
            headers.forEach { (k, v) -> setRequestProperty(k, v) }
        }
        try {
            if (body.isNotEmpty()) {
                conn.doOutput = true
                conn.setFixedLengthStreamingMode(body.size)
                conn.outputStream.use { it.write(body) }
            }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            val json = runCatching { JSONObject(text) }.getOrNull()
            if (status in 200..299) {
                upgraded = false          // 服务端已经收到升级标记，后续请求不用再带
            }
            if (status in 200..299 && json?.optBoolean("ok") == true) {
                return json
            }
            val code = json?.optString("code").orEmpty().ifEmpty { "HTTP_$status" }
            val message = json?.optString("message").orEmpty().ifEmpty { "网络请求失败（$status）" }
            json?.optLong("serverTime")?.takeIf { it > 0 }?.let { serverTime ->
                if (code == "CLOCK_SKEW") {
                    clockOffsetMs = serverTime * 1000 - System.currentTimeMillis()
                }
            }
            if (code == "CLOCK_SKEW" && !retried) {
                return request(method, path, bodyObj, username, key, token, true, query)
            }
            throw ApiException(code, message, status, json)
        } catch (e: ApiException) {
            throw e
        } catch (e: IOException) {
            throw e
        } finally {
            conn.disconnect()
        }
    }

    private fun newNonce(): String {
        val raw = ByteArray(18)
        random.nextBytes(raw)
        return Base64.encodeToString(raw, Base64.NO_WRAP or Base64.URL_SAFE or Base64.NO_PADDING)
    }

    private fun sha256Hex(data: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(data)
        val sb = StringBuilder(digest.size * 2)
        for (b in digest) sb.append("%02x".format(b))
        return sb.toString()
    }
}
