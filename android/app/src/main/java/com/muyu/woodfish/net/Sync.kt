package com.muyu.woodfish.net

import android.content.Context
import android.content.SharedPreferences
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.DeviceId
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.data.Repo
import java.io.IOException
import java.util.concurrent.Executors

/**
 * 同步引擎：单线程串行执行，保证「先落库再上传」的顺序。
 *
 *  - 敲击：只写本地 SQLite，界面立刻反映；上传走 [onTap] 的合并上传（停手 1.2s 后一次性打包）
 *  - 启动/回到前台 → forcePull，先拉服务端权威计数再叠加本地未上传增量
 *  - 断网 → 本地照常用，指数退避重试；网络恢复由 ConnectivityManager 回调触发
 *  - token 过期 → 通知 UI 重新登录（私钥还在，只需要新验证码）
 *
 * 计数显示永远以 [Repo] 为准：这里发出的 Status.count 只是参考值，
 * UI 不要拿它覆盖界面，否则迟到的异步回调会把刚 +1 的数字按回去。
 */
object Sync {
    enum class State { IDLE, SYNCING, OFFLINE, ERROR, NEED_LOGIN }

    data class Status(val state: State, val pending: Int = 0, val count: Long = -1, val message: String? = null)

    @Volatile
    var listener: ((Status) -> Unit)? = null

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "muyu-sync").apply { isDaemon = true }
    }
    private val presenceExecutor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "muyu-presence").apply { isDaemon = true }
    }
    private val main = Handler(Looper.getMainLooper())
    private val lock = Object()
    private var running = false
    private var again = false
    private var forcePull = false
    private var started = false
    private var appContext: Context? = null
    private var backoffMs = 1000L
    private var retryPending = false

    // ---- 合并上传用的节流器 ----
    private val debounce = Handler(Looper.getMainLooper())
    private var lastUploadAt = 0L
    private var firstPendingAt = 0L
    private var flushScheduled = false

    private val flushTask = Runnable {
        flushScheduled = false
        firstPendingAt = 0L
        requestSync()
    }

    fun start(ctx: Context) {
        if (started) return
        started = true
        appContext = ctx.applicationContext
        runCatching {
            val cm = ctx.getSystemService(ConnectivityManager::class.java)
            cm?.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    retryPending = false
                    requestSync()
                }
            })
        }
        // 先看令牌要不要续命，再拉数据 —— 免得到期那天连拉都拉不动
        executor.execute { renewIfNeeded() }
        forcePull = true
        requestSync()
    }

    /**
     * 令牌快到期就悄悄续一次。
     *
     * 服务端令牌本身 365 天，宽限期 30 天；这里在剩余不足 300 天时续，
     * 相当于「只要 300 天里开过一次 APP，登录状态就永远在」。
     * 同一台设备一天最多续一次，别每次启动都去敲服务器。
     *
     * @param force 业务请求撞上 TOKEN_EXPIRED 时用，跳过冷却立刻续
     * @return 是否续到了新令牌
     */
    private fun renewIfNeeded(force: Boolean = false): Boolean {
        val session = SessionStore.load() ?: return false
        val key = SessionStore.activation()?.let { Identity.of(it) } ?: return false
        val ctx = appContext ?: return false
        val now = System.currentTimeMillis() / 1000
        val left = if (session.expiresAt > 0) session.expiresAt - now else Long.MAX_VALUE
        if (!force) {
            if (left > RENEW_BEFORE_SECONDS) return false
            if (now - Cfg.lastRenewAt < RENEW_COOLDOWN_SECONDS) return false
        }
        return try {
            val response = Api.renew(session, key, DeviceId.get(ctx))
            val token = response.optString("token")
            val expiresAt = response.optLong("expiresAt", 0L)
            if (token.isNotEmpty() && expiresAt > 0) {
                SessionStore.refresh(token, expiresAt)
                Cfg.lastRenewAt = now
                true
            } else {
                false
            }
        } catch (e: ApiException) {
            when (e.code) {
                "TOKEN_REVOKED", "TOKEN_INVALID", "DEVICE_MISMATCH", "FORBIDDEN" ->
                    notify(Status(State.NEED_LOGIN))
                else -> Unit   // 网络问题就算了，下次启动再说
            }
            false
        } catch (e: Exception) {
            // 静默：续期失败不该打扰用户，本地私钥还在，过期前还有的是机会
            false
        }
    }

    fun requestSync(pull: Boolean = false) {
        if (pull) forcePull = true
        synchronized(lock) {
            if (running) {
                again = true
                return
            }
            running = true
        }
        executor.execute { drain() }
    }

    /**
     * 敲一下。**不立刻发请求**：等停手 1.2 秒再把这一串敲击打包成一次上传。
     *
     * 连击时最多每 2.5 秒发一次、且一直敲个不停时 8 秒强制送一次 ——
     * 网差的时候十下变一个请求，比十个小包互相挤压稳得多。
     */
    fun onTap() {
        val now = SystemClock.elapsedRealtime()
        if (firstPendingAt == 0L) firstPendingAt = now
        debounce.removeCallbacks(flushTask)

        var delay = DEBOUNCE_MS
        val sinceLast = now - lastUploadAt
        if (lastUploadAt > 0 && sinceLast < MIN_GAP_MS) {
            delay = delay.coerceAtLeast(MIN_GAP_MS - sinceLast)
        }
        if (now - firstPendingAt >= MAX_HOLD_MS) delay = 150L
        debounce.postDelayed(flushTask, delay)
        flushScheduled = true
    }

    /** 退到后台、退出、下拉刷新时立刻把队列送出去（不等防抖）。 */
    fun flushNow() {
        debounce.removeCallbacks(flushTask)
        flushScheduled = false
        firstPendingAt = 0L
        val user = SessionStore.load()?.username
        if (user != null && Repo.pendingCount(user) == 0) {
            // 没有待传的东西就不用白跑一趟网络
            if (!forcePull) return
        }
        requestSync()
    }

    /**
     * 心跳：只要 APP 在前台就每分钟报一次，后台据此算在线人数。
     *
     * 单独一条线程，不跟计数同步抢队列 —— 网差的时候同步会占着线程等超时，
     * 心跳排在后面就会一起卡住，在线人数就失真了。
     */
    fun heartbeat() {
        val session = SessionStore.load() ?: return
        val key = SessionStore.activation()?.let { Identity.of(it) } ?: return
        presenceExecutor.execute {
            runCatching {
                val json = Api.presence(session, key)
                val online = json.optInt("online", -1)
                if (online >= 0) onlineCount = online
            }
        }
    }

    /** 服务端回报的在线人数（最近一次心跳的结果，-1 表示还没拿到）。 */
    @Volatile
    var onlineCount: Int = -1
        private set

    private fun drain() {
        try {
            do {
                synchronized(lock) { again = false }
                work()
            } while (synchronized(lock) { again })
        } finally {
            // 收尾竞态：如果在「检查 again」和「释放 running」之间又来了请求，
            // 这里必须补发一次，否则那次敲击会一直躺在 outbox 里。
            var reschedule = false
            synchronized(lock) {
                running = false
                if (again) {
                    again = false
                    running = true
                    reschedule = true
                }
            }
            if (reschedule) executor.execute { drain() }
        }
    }

    private fun work() {
        val session = SessionStore.load()
        val activation = SessionStore.activation()
        val key: IdentityKey? = activation?.let { Identity.of(it) }
        if (session == null || key == null) {
            notify(Status(State.NEED_LOGIN))
            return
        }
        val user = session.username
        val ops = Repo.pending(user)
        val pull = forcePull
        forcePull = false
        if (ops.isEmpty() && !pull) {
            notify(Status(State.IDLE, Repo.pendingCount(user), Repo.count(user)))
            return
        }
        notify(Status(State.SYNCING, Repo.pendingCount(user), Repo.count(user)))
        try {
            val response = if (ops.isEmpty()) Api.count(session, key) else Api.sync(session, key, ops)
            val serverCount = response.optLong("count", -1)
            val serverRev = response.optLong("rev", 0)
            if (ops.isNotEmpty()) Repo.ack(user, ops.map { it.id })
            val shown = if (serverCount >= 0) Repo.applyServer(user, serverCount, serverRev) else Repo.count(user)
            backoffMs = 1000
            retryPending = false
            lastUploadAt = SystemClock.elapsedRealtime()
            synchronized(lock) { if (Repo.pendingCount(user) > 0) again = true }
            notify(Status(State.IDLE, Repo.pendingCount(user), shown))
        } catch (e: ApiException) {
            // 失败就别在 drain() 的循环里空转了：网差的时候每转一圈都要等满超时，
            // 二十下敲击能把线程堵上几分钟，后面的请求全排不上。
            synchronized(lock) { again = false }
            when (e.code) {
                "TOKEN_EXPIRED" -> {
                    // 令牌过期但私钥还在：立刻续一次再来，别急着让人重新登录
                    if (renewIfNeeded(force = true)) {
                        synchronized(lock) { again = true }
                        notify(Status(State.SYNCING, Repo.pendingCount(user), Repo.count(user)))
                    } else {
                        notify(Status(State.NEED_LOGIN))
                    }
                }
                "TOKEN_INVALID", "TOKEN_REVOKED" -> notify(Status(State.NEED_LOGIN))
                "BAD_SIGNATURE" -> {
                    notify(Status(State.ERROR, Repo.pendingCount(user), Repo.count(user), "私钥与账号不匹配"))
                    SessionStore.clear(keepActivation = false)
                }
                "RATE_LIMITED" -> {
                    notify(Status(State.SYNCING, Repo.pendingCount(user), Repo.count(user)))
                    scheduleRetry(1500)
                }
                else -> {
                    notify(Status(State.ERROR, Repo.pendingCount(user), Repo.count(user), e.message))
                    scheduleRetry(backoffMs)
                }
            }
        } catch (e: IOException) {
            synchronized(lock) { again = false }
            notify(Status(State.OFFLINE, Repo.pendingCount(user), Repo.count(user), "离线"))
            scheduleRetry(backoffMs)
        } catch (e: Exception) {
            synchronized(lock) { again = false }
            notify(Status(State.ERROR, Repo.pendingCount(user), Repo.count(user), e.message ?: "同步失败"))
            scheduleRetry(backoffMs)
        }
    }

    private fun scheduleRetry(delay: Long) {
        if (retryPending) return
        retryPending = true
        backoffMs = (backoffMs * 2).coerceAtMost(30_000)
        main.postDelayed({
            retryPending = false
            requestSync()
        }, delay)
    }

    private fun notify(status: Status) {
        listener?.let { callback -> main.post { callback(status) } }
    }

    /** 归零：先清本地队列，再用服务端 rev 做乐观并发。 */
    fun reset(onDone: (Boolean, String?) -> Unit) {
        val session = SessionStore.load()
        val activation = SessionStore.activation()
        val key = activation?.let { Identity.of(it) }
        if (session == null || key == null) {
            onDone(false, "请先登录")
            return
        }
        executor.execute {
            val rev = Repo.rev(session.username)
            try {
                val response = Api.reset(session, key, rev)
                Repo.clearOps(session.username)
                Repo.forceZero(session.username, response.optLong("rev", rev + 1))
                notify(Status(State.IDLE, 0, 0))
                main.post { onDone(true, null) }
            } catch (e: ApiException) {
                if (e.code == "CONFLICT") {
                    val count = e.payload?.optLong("count", -1) ?: -1
                    val serverRev = e.payload?.optLong("rev", 0) ?: 0
                    if (count >= 0) {
                        Repo.clearOps(session.username)
                        Repo.forceZero(session.username, serverRev)
                        notify(Status(State.IDLE, 0, 0))
                    }
                    main.post { onDone(false, "服务端计数已变化，已同步为最新值") }
                } else {
                    main.post { onDone(false, e.message) }
                }
            } catch (e: Exception) {
                main.post { onDone(false, "归零失败：${e.message ?: "网络异常"}") }
            }
        }
    }

    fun logout() {
        val session = SessionStore.load()
        val key = SessionStore.activation()?.let { Identity.of(it) }
        SessionStore.clear(keepActivation = true)
        if (session != null && key != null) {
            executor.execute { runCatching { Api.logout(session, key) } }
        }
    }

    private const val DEBOUNCE_MS = 1200L   // 停手多久后上传
    private const val MIN_GAP_MS = 2500L    // 两次上传的最小间隔
    private const val MAX_HOLD_MS = 8000L   // 一直敲个不停时，最多攒这么久
    private const val RENEW_BEFORE_SECONDS = 300L * 86400   // 令牌剩余不足 300 天就续
    private const val RENEW_COOLDOWN_SECONDS = 86400L       // 一台设备一天最多续一次
}
