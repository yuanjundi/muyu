package com.muyu.woodfish.core

import org.json.JSONObject

data class Session(val username: String, val token: String, val expiresAt: Long) {
    fun expired(): Boolean = expiresAt > 0 && System.currentTimeMillis() / 1000 > expiresAt
}

/**
 * 会话与激活码的本地保管：
 *  - token / 私钥都在 [SecureStore]（Keystore 加密）里
 *  - 激活码单独存一份，token 过期后重新登录只需再要一个验证码，不用重新粘贴私钥
 */
object SessionStore {
    private const val K_SESSION = "session"
    private const val K_ACTIVATION = "activation"
    private const val K_USER = "user"

    // 每敲一下都会读一次令牌；Keystore 解密是跨进程调用，缓存在内存里避免每次都解。
    @Volatile
    private var memSession: Session? = null
    @Volatile
    private var memActivation: String? = null
    @Volatile
    private var activationLoaded = false

    fun save(session: Session) {
        memSession = session
        val json = JSONObject()
            .put("u", session.username)
            .put("t", session.token)
            .put("e", session.expiresAt)
            .toString()
        SecureStore.put(K_SESSION, json)
        SecureStore.put(K_USER, session.username)
        Cfg.lastUser = session.username
    }

    fun load(): Session? {
        memSession?.let { return it }
        val raw = SecureStore.get(K_SESSION) ?: return null
        val session = runCatching {
            val o = JSONObject(raw)
            Session(o.getString("u"), o.getString("t"), o.optLong("e", 0L))
        }.getOrNull()
        memSession = session
        return session
    }

    fun saveActivation(activation: String) {
        SecureStore.put(K_ACTIVATION, activation)
        memActivation = activation
        activationLoaded = true
    }

    /** 续期成功后只换令牌和到期时间，账号不变。 */
    fun refresh(token: String, expiresAt: Long) {
        val current = load() ?: return
        if (token.isEmpty()) return
        save(Session(current.username, token, expiresAt))
    }

    /** 距离过期还有多少秒；0 或负数表示已过期，Long.MAX_VALUE 表示永不过期。 */
    fun remainingSeconds(): Long {
        val session = load() ?: return Long.MIN_VALUE
        if (session.expiresAt <= 0) return Long.MAX_VALUE
        return session.expiresAt - System.currentTimeMillis() / 1000
    }

    fun activation(): String? {
        if (!activationLoaded) {
            memActivation = SecureStore.get(K_ACTIVATION)
            activationLoaded = true
        }
        return memActivation
    }

    fun username(): String = SecureStore.get(K_USER) ?: Cfg.lastUser

    fun clear(keepActivation: Boolean = true) {
        // 身份展示信息属于「本次云端登录」，退登必须清；否则本地模式会
        // 拿上一个账号的 internal/IP/账号名继续弹欢迎框、画水印。
        Cfg.clearLoginProfile()
        SecureStore.remove(K_SESSION)
        memSession = null
        if (!keepActivation) {
            SecureStore.remove(K_ACTIVATION)
            SecureStore.remove(K_USER)
            memActivation = null
            activationLoaded = true
        }
    }
}
