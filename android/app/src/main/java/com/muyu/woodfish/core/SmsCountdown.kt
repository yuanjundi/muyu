package com.muyu.woodfish.core

import android.content.Context
import android.widget.TextView

/**
 * 短信验证码「重新获取」倒计时。
 *
 * 服务端频控：同号 120 秒 1 条，这里同步 120 秒，倒计时期间按钮禁用，避免狂点。
 * 到期时间存 SharedPreferences，切页面 / 重进页面不会重置。
 *
 * key 传手机号时，多个页面之间共享同一条倒计时；改密码这类场景可传固定标识。
 */
object SmsCountdown {
    const val SECONDS = 120
    private const val PREF = "sms_countdown"

    private fun sp(c: Context) = c.getSharedPreferences(PREF, Context.MODE_PRIVATE)

    /** 记录一次成功发送，返回倒计时秒数。 */
    fun mark(c: Context, key: String): Int {
        sp(c).edit().putLong(key, System.currentTimeMillis() + SECONDS * 1000L).apply()
        return SECONDS
    }

    /** 剩余秒数，0 表示可以重发。 */
    fun remaining(c: Context, key: String): Int {
        val until = sp(c).getLong(key, 0L)
        return ((until - System.currentTimeMillis()) / 1000L).toInt().coerceAtLeast(0)
    }

    class Handle internal constructor(
        private val button: TextView,
        private val keyProvider: () -> String,
        private val idleText: String,
    ) {
        private val ctx = button.context
        private var cancelled = false
        private val tick = object : Runnable {
            override fun run() {
                if (cancelled) return
                val left = remaining(ctx, keyProvider())
                if (left > 0) {
                    button.isEnabled = false
                    button.text = "${left}s 后重发"
                    button.postDelayed(this, 1000)
                } else {
                    button.isEnabled = true
                    button.text = idleText
                    // 继续低频轮询：用户换手机号后能自动恢复/进入倒计时
                    button.postDelayed(this, 1000)
                }
            }
        }

        internal fun start() { tick.run() }

        /** 发送成功后立即刷新按钮，不必等下一次 tick。 */
        fun refresh() { if (!cancelled) tick.run() }

        /** 页面销毁 / 弹窗关闭时调用，停止轮询，避免持有 Activity。 */
        fun cancel() {
            cancelled = true
            button.removeCallbacks(tick)
        }
    }

    /**
     * 绑定按钮，自动刷新文案与可点状态。
     * keyProvider 每次重新取值，适配用户输入 / 修改手机号的场景。
     */
    fun bind(button: TextView, keyProvider: () -> String, idleText: String = "获取验证码"): Handle =
        Handle(button, keyProvider, idleText).also { it.start() }
}
